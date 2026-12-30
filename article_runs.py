"""Bind checked article versions and customer fields to scheduled work and its call history."""
import hashlib
import json
import secrets
from datetime import date

from article_book import inspect_article
from article_dialogue import ArticleDialogue
from contact_permissions import covers, PERSON
from store import _now


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


SCHEMA = """
CREATE TABLE IF NOT EXISTS article_batches (
    id INTEGER PRIMARY KEY, article_id INTEGER NOT NULL, version INTEGER NOT NULL,
    day TEXT NOT NULL, checked_at TEXT NOT NULL, fingerprint TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS task_runs (
    batch_id INTEGER PRIMARY KEY REFERENCES article_batches(id),
    task_id INTEGER NOT NULL, scope_checked_at TEXT
);
CREATE INDEX IF NOT EXISTS task_runs_by_task ON task_runs(task_id);
CREATE TABLE IF NOT EXISTS article_turns (
    id INTEGER PRIMARY KEY,call_id INTEGER NOT NULL REFERENCES calls(id),turn_id TEXT NOT NULL,
    event TEXT NOT NULL,at TEXT NOT NULL,text TEXT NOT NULL,question TEXT NOT NULL,
    quote TEXT NOT NULL,citations TEXT NOT NULL,UNIQUE(call_id,turn_id,event)
);
CREATE TRIGGER IF NOT EXISTS close_article_turns AFTER UPDATE OF outcome ON calls
WHEN OLD.outcome='active' AND NEW.outcome<>'active'
BEGIN
    INSERT OR IGNORE INTO article_turns(call_id,turn_id,event,at,text,question,quote,citations)
    SELECT t.call_id,t.turn_id,'interrupted',NEW.ended_at,t.text,t.question,t.quote,t.citations
    FROM article_turns t WHERE t.call_id=NEW.id AND t.event='started'
    AND NOT EXISTS (SELECT 1 FROM article_turns e WHERE e.call_id=t.call_id AND e.turn_id=t.turn_id
      AND e.event IN ('played','interrupted'));
END;
CREATE TRIGGER IF NOT EXISTS clear_article_details AFTER UPDATE OF recording,transcript ON calls
WHEN NEW.recording='' AND NEW.transcript='' AND NEW.analysis='{}'
 AND (NEW.outcome<>'active' OR NEW.recording_consent=0)
BEGIN
    DELETE FROM article_turns WHERE call_id=NEW.id;
    UPDATE article_receipts SET suggested_quote='',confirmed_quote='' WHERE call_id=NEW.id;
    UPDATE daily_queue SET params_json='{}',article_basis=NULL WHERE id=NEW.queue_id AND article_id IS NOT NULL;
END;
"""


def task_signature(article_id, version, person, params):
    return digest([article_id, version, list(person), params])


def current_task(db, qid, revision):
    row = db.execute("""SELECT q.*,v.purpose AS version_purpose,a.enabled,a.current_version
        FROM daily_queue q JOIN articles a ON a.id=q.article_id JOIN article_versions v
        ON v.article_id=q.article_id AND v.version=q.article_version WHERE q.id=?""", (qid,)).fetchone()
    if not row or not row['enabled'] or row['article_version'] != row['current_version'] or row['purpose'] != row['version_purpose']:
        return False
    person = db.execute(PERSON+' WHERE id=?', (row['contact_id'],)).fetchone()
    if not covers(person, row['purpose']):
        return False
    actual = task_signature(row['article_id'], row['article_version'], person, json.loads(row['params_json']))
    return actual == row['article_basis'] == revision


class ArticleRuns:
    def __init__(self, store, book):
        self.store, self.book = store, book
        self.checked = None
        with store._db() as db:
            db.executescript(SCHEMA)

    def candidates(self, article_id):
        article = self.book.get(article_id)
        day = date.today().isoformat()
        with self.store._db() as db:
            people = db.execute(PERSON+" WHERE permission='allowed' ORDER BY id").fetchall()
            existing = {r['contact_id']:r for r in db.execute('''SELECT q.*,r.task_id FROM daily_queue q
                LEFT JOIN task_runs r ON r.batch_id=q.article_batch_id WHERE q.day=? AND q.article_id=?''',(day,article_id))}
            result = []
            for p in people:
                if not covers(p, article['purpose']):
                    continue
                prior = existing.get(p['id'])
                if prior and (prior['status'] != 'queued' or prior['task_id'] is not None):
                    continue
                params = {'姓名': p['name']} if '姓名' in article['fields'] and p['name'] else {}
                if prior and prior['article_version'] == article['version']:
                    params.update(json.loads(prior['params_json']))
                result.append(dict(contact_id=p['id'],name=p['name'],phone=p['phone'],scheduled=bool(prior),params=params))
            return result

    def _review(self, db, article, recipients, day, task_id=None):
        issues = list(inspect_article(article['body'],article['purpose']))
        def block(location,message,fix):
            issues.append(dict(severity='error',location=location,message=message,fix=fix))
        active = db.execute('SELECT enabled,current_version FROM articles WHERE id=?',(article['id'],)).fetchone()
        if not active or not active['enabled'] or active['current_version'] != article['version']:
            block('文章版本','文章未启用或已更新。','重新选择已启用的版本。')
        if not isinstance(recipients,list) or not 1 <= len(recipients) <= 300:
            block('本批名单','请选择 1 至 300 位客户。','调整本批名单。')
            return issues, [], ''
        checked, fingerprints, seen = [], [], set()
        notice_checks = {}
        existing = {r[0] for r in db.execute("SELECT DISTINCT contact_id FROM daily_queue WHERE day=? AND (article_id IS NOT NULL OR status <> 'queued')",(day,))}
        for item in recipients:
            cid = item.get('contact_id') if isinstance(item,dict) else None
            if type(cid) is not int or cid in seen:
                block('本批名单','客户无效或重复。','重新选择客户。')
                continue
            seen.add(cid)
            person = db.execute(PERSON+' WHERE id=?',(cid,)).fetchone()
            if not covers(person, article['purpose']):
                block((person['name'] or '尾号 '+person['phone'][-4:]) if person else '本批名单',
                      '客户未许可本次用途或已停止联系。','请到客户资料核实许可范围，或移除此客户。')
                continue
            name = person['name'] or '尾号 '+person['phone'][-4:]
            values = item.get('params',{})
            if not isinstance(values,dict) or set(values)-set(article['fields']):
                block(name,'字段与文章不符。','重新选择文章并核对专属字段。')
                continue
            params = {}
            for k in article['fields']:
                value = values.get(k)
                if not isinstance(value,str) or not value.strip() or len(value)>200 or any(c in value for c in '{}\n\r'):
                    block(name,'缺少或无效的客户字段：'+k,'填写本客户的'+k+'。')
                else:
                    params[k] = value.strip()
            if article['purpose']=='notice' and len(params)==len(article['fields']):
                key = tuple(params.items())
                if key not in notice_checks:
                    try:
                        opening = ArticleDialogue(article,params).initial()
                        # Reserve room for the optional assistant greeting and follow-up.
                        notice_checks[key] = opening.get('notice_delivery') and len(opening['text']) <= 1950
                    except ValueError:
                        notice_checks[key] = False
                if not notice_checks[key]:
                    block(name,'通知必播部分无法完整播出。','请检查有效期和必播内容，替换字段后连同标题、开场控制在 1950 字以内。')
            prior = db.execute('''SELECT q.id,q.status,q.article_basis,q.params_json,r.task_id FROM daily_queue q
                               LEFT JOIN task_runs r ON r.batch_id=q.article_batch_id
                               WHERE q.day=? AND q.contact_id=? AND q.article_id=?''',
                               (day,cid,article['id'])).fetchone()
            if prior and prior['status'] != 'queued':
                block(name,'今天已处理过这篇文章。','移除此客户以避免重复外呼。')
            elif prior and prior['task_id'] not in (None, task_id):
                block(name,'今天已有其他任务安排这篇文章。','在任务中心核对原任务后再安排。')
            signature = task_signature(article['id'], article['version'], person, params)
            checked.append(dict(contact_id=cid,phone=person['phone'],params=params,signature=signature))
            fingerprints.append([cid,signature,list(prior) if prior else None])
        if len(existing | seen) > 300:
            block('今日名单','当日排期超过 300 位不同客户。','缩小本批名单或调整排期。')
        return issues, checked, digest([day,article['id'],article['version'],fingerprints])

    def check(self, article_id, recipients, *, task_id=None):
        self.checked = None
        article = self.book.get(article_id)
        day = date.today().isoformat()
        with self.store._db() as db:
            issues, people, stamp = self._review(db,article,recipients,day,task_id)
        token = None
        if not any(i['severity']=='error' for i in issues):
            token = secrets.token_urlsafe(24)
            self.checked = (token,article,recipients,stamp,task_id)
        return dict(token=token,issues=issues,count=len(people),title=article['title'],version=article['version'],purpose=article['purpose'])

    def peek(self, token):
        if not isinstance(token,str) or not self.checked or self.checked[0] != token:
            raise ValueError('请先对当前文章和名单完成拨前检查。')
        return self.checked[1]

    def activate(self, token, *, on_schedule=None):
        article = self.peek(token)
        _, _, recipients, previous, task_id = self.checked
        if task_id is not None and on_schedule is None:
            raise ValueError('请从任务中心确认本次外呼。')
        day = date.today().isoformat()
        with self.store._db(write=True) as db:
            issues, people, stamp = self._review(db,article,recipients,day,task_id)
            if stamp != previous or any(i['severity']=='error' for i in issues):
                raise ValueError('文章、名单或客户资料已变化，请重新检查。')
            aid, version, purpose = article['id'],article['version'],article['purpose']
            batch = db.execute('INSERT INTO article_batches(article_id,version,day,checked_at,fingerprint) VALUES(?,?,?,?,?)',
                               (aid,version,day,_now(),stamp)).lastrowid
            tasks = []
            for p in people:
                cid, params, signature = p['contact_id'],encode(p['params']),p['signature']
                old = db.execute('SELECT id FROM daily_queue WHERE day=? AND contact_id=? AND article_id=?',(day,cid,aid)).fetchone()
                if old:
                    qid = old['id']
                    db.execute('UPDATE daily_queue SET article_batch_id=?,article_version=?,article_basis=?,params_json=?,purpose=? WHERE id=?',
                               (batch,version,signature,params,purpose,qid))
                else:
                    qid = db.execute("""INSERT INTO daily_queue(day,contact_id,status,purpose,
                        params_json,article_id,article_version,article_batch_id,article_basis)
                        VALUES(?,?,'queued',?,?,?,?,?,?)""",(day,cid,purpose,params,aid,version,batch,signature)).lastrowid
                tasks.append((qid,cid,p['phone'],purpose,signature))
            if on_schedule:
                on_schedule(db, batch, article, tasks)
        self.checked = None
        return tasks

    def detail(self, db, call_id):
        row = db.execute("""SELECT v.title,v.version,v.body,v.source,v.purpose,q.article_basis,
            n.suggested_quote,n.confirmed_quote,n.confirmed_at,n.follow_up,
            n.played_at,n.manual_delivery_at,n.delivery_mode FROM calls c
            JOIN daily_queue q ON c.queue_id=q.id JOIN article_versions v
            ON q.article_id=v.article_id AND v.version=q.article_version
            LEFT JOIN article_receipts n ON n.call_id=c.id WHERE c.id=?""",(call_id,)).fetchone()
        if not row:
            return None
        result = dict(row)
        if result.pop('article_basis') is None:result['body']=''
        turns = [dict(t) for t in db.execute('SELECT turn_id,event,at,text,question,quote,citations FROM article_turns WHERE call_id=? ORDER BY id',(call_id,))]
        for t in turns:
            t['citations'] = json.loads(t['citations'])
        result['turns'] = turns
        return result

    def record(self, call_id, event, plan):
        if call_id <= self.store.historical_call_limit:
            return False
        with self.store._db(write=True) as db:
            row = db.execute("""SELECT c.queue_id,c.phone_ended_at,c.outcome,c.recording_consent,c.article_consent_at,q.article_basis FROM calls c
                JOIN daily_queue q ON q.id=c.queue_id WHERE c.id=?""",(call_id,)).fetchone()
            if not row or not row['article_basis'] or not row['recording_consent'] or not row['article_consent_at']:
                return False
            if event!='interrupted' and (row['outcome']!='active' or row['phone_ended_at'] or
                                          not current_task(db,row['queue_id'],row['article_basis'])):
                return False
            if event in ('played','interrupted'):
                events = dict(db.execute('SELECT event,text FROM article_turns WHERE call_id=? AND turn_id=?',
                                         (call_id,plan['turn_id'])))
                if events.get('started') != plan['text'] or 'interrupted' in events or 'played' in events:
                    return False
            at = _now()
            db.execute("""INSERT OR IGNORE INTO article_turns(call_id,turn_id,event,at,text,question,quote,citations)
                VALUES(?,?,?,?,?,?,?,?)""",(call_id,plan['turn_id'],event,at,plan['text'],plan.get('question',''),
                    plan.get('quote',''),encode(plan.get('citations',[]))))
            if event=='played' and plan.get('notice_delivery') and plan.get('kind')=='intro':
                db.execute("""UPDATE article_receipts SET played_at=COALESCE(played_at,?)
                              WHERE call_id=? AND delivery_mode='phone'""",(at,call_id))
            if event=='ack' and plan.get('quote'):
                db.execute('UPDATE article_receipts SET suggested_quote=? WHERE call_id=?',(plan['quote'],call_id))
            return True
