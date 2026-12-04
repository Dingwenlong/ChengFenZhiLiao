"""Bind checked article versions and customer fields to scheduled work and its call history."""
import hashlib
import json
import secrets
from datetime import date

from article_book import inspect_article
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
    UPDATE daily_queue SET params_json='{}',article_basis=NULL WHERE id=NEW.queue_id AND article_id IS NOT NULL;
END;
"""


def member_basis(db, person, title, day, fields):
    # Only an unambiguous appointment of the same name can supply suggested fields.
    sources = db.execute("""SELECT q.id,q.params_json FROM daily_queue q
        WHERE q.contact_id=? AND q.day=? AND q.purpose='notice' AND q.article_id IS NULL
        AND q.status='queued' AND (SELECT name FROM notice_versions WHERE code=q.notice_code
        ORDER BY version DESC LIMIT 1)=? ORDER BY q.id""", (person['id'], day, title)).fetchall() if fields else []
    values = json.loads(sources[0]['params_json']) if len(sources) == 1 else {}
    suggestions = {k:str(values[k]) for k in fields if k in values}
    if '姓名' in fields and person['name']:
        suggestions['姓名'] = person['name']
    basis = digest([list(person), [[s['id'], s['params_json']] for s in sources]])
    return basis, suggestions


PERSON = 'SELECT id,name,phone,permission,evidence,permission_updated_at FROM contacts'


def current_task(db, qid, revision):
    row = db.execute("""SELECT q.*,v.title,v.fields,v.purpose AS version_purpose,a.enabled,a.current_version
        FROM daily_queue q JOIN articles a ON a.id=q.article_id JOIN article_versions v
        ON v.article_id=q.article_id AND v.version=q.article_version WHERE q.id=?""", (qid,)).fetchone()
    if not row or not row['enabled'] or row['article_version'] != row['current_version'] or row['purpose'] != row['version_purpose']:
        return False
    person = db.execute(PERSON+' WHERE id=?', (row['contact_id'],)).fetchone()
    if not person or person['permission'] != 'allowed' or not person['evidence'].strip():
        return False
    basis, _ = member_basis(db, person, row['title'], row['day'], json.loads(row['fields']))
    actual = digest([row['article_id'], row['article_version'], basis, json.loads(row['params_json'])])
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
            people = db.execute(PERSON+" WHERE permission='allowed' AND trim(evidence)<>'' ORDER BY id").fetchall()
            queued = {r[0] for r in db.execute("""SELECT q.contact_id FROM daily_queue q WHERE q.day=? AND q.status='queued'
                AND q.purpose=? AND (q.article_id=? OR (q.article_id IS NULL AND (q.purpose='product' OR
                (SELECT name FROM notice_versions WHERE code=q.notice_code ORDER BY version DESC LIMIT 1)=?)))""",
                (day,article['purpose'],article_id,article['title']))}
            existing = {r['contact_id']:r for r in db.execute('SELECT * FROM daily_queue WHERE day=? AND article_id=?',(day,article_id))}
            result = []
            for p in people:
                prior = existing.get(p['id'])
                if prior and prior['status'] != 'queued':
                    continue
                _, params = member_basis(db,p,article['title'],day,article['fields'])
                if prior and prior['article_version'] == article['version']:
                    params.update(json.loads(prior['params_json']))
                result.append(dict(contact_id=p['id'],name=p['name'],phone=p['phone'],scheduled=p['id'] in queued,params=params))
            return result

    def _review(self, db, article, recipients, day):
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
        existing = {r[0] for r in db.execute('SELECT DISTINCT contact_id FROM daily_queue WHERE day=?',(day,))}
        for item in recipients:
            cid = item.get('contact_id') if isinstance(item,dict) else None
            if type(cid) is not int or cid in seen:
                block('本批名单','客户无效或重复。','重新选择客户。')
                continue
            seen.add(cid)
            person = db.execute(PERSON+' WHERE id=?',(cid,)).fetchone()
            if not person or person['permission'] != 'allowed' or not person['evidence'].strip():
                block('本批名单','有客户的联系许可已变化。','刷新名单并核实许可。')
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
            prior = db.execute('SELECT id,status,article_basis,params_json FROM daily_queue WHERE day=? AND contact_id=? AND article_id=?',
                               (day,cid,article['id'])).fetchone()
            if prior and prior['status'] != 'queued':
                block(name,'今天已处理过这篇文章。','移除此客户以避免重复外呼。')
            basis, _ = member_basis(db,person,article['title'],day,article['fields'])
            signature = digest([article['id'],article['version'],basis,params])
            checked.append(dict(contact_id=cid,phone=person['phone'],params=params,signature=signature))
            fingerprints.append([cid,signature,list(prior) if prior else None])
        if len(existing | seen) > 300:
            block('今日名单','当日排期超过 300 位不同客户。','缩小本批名单或调整排期。')
        return issues, checked, digest([day,article['id'],article['version'],fingerprints])

    def check(self, article_id, recipients):
        self.checked = None
        article = self.book.get(article_id)
        day = date.today().isoformat()
        with self.store._db() as db:
            issues, people, stamp = self._review(db,article,recipients,day)
        token = None
        if not any(i['severity']=='error' for i in issues):
            token = secrets.token_urlsafe(24)
            self.checked = (token,article,recipients,stamp)
        return dict(token=token,issues=issues,count=len(people),title=article['title'],version=article['version'],purpose=article['purpose'])

    def peek(self, token):
        if not isinstance(token,str) or not self.checked or self.checked[0] != token:
            raise ValueError('请先对当前文章和名单完成拨前检查。')
        return self.checked[1]

    def activate(self, token):
        article = self.peek(token)
        _, _, recipients, previous = self.checked
        day = date.today().isoformat()
        with self.store._db(write=True) as db:
            issues, people, stamp = self._review(db,article,recipients,day)
            if stamp != previous or any(i['severity']=='error' for i in issues):
                raise ValueError('文章、名单或客户资料已变化，请重新检查。')
            aid, version, purpose = article['id'],article['version'],article['purpose']
            batch = db.execute('INSERT INTO article_batches(article_id,version,day,checked_at,fingerprint) VALUES(?,?,?,?,?)',
                               (aid,version,day,_now(),stamp)).lastrowid
            tasks = []
            for p in people:
                cid, params, signature = p['contact_id'],encode(p['params']),p['signature']
                old = db.execute('SELECT id FROM daily_queue WHERE day=? AND contact_id=? AND article_id=?',(day,cid,aid)).fetchone()
                code, case = ('article-'+str(aid),day) if purpose=='notice' else ('','')
                if old:
                    qid = old['id']
                    db.execute('UPDATE daily_queue SET article_batch_id=?,article_version=?,article_basis=?,params_json=?,purpose=?,notice_code=?,case_ref=? WHERE id=?',
                               (batch,version,signature,params,purpose,code,case,qid))
                else:
                    qid = db.execute("""INSERT INTO daily_queue(day,contact_id,status,purpose,notice_code,case_ref,
                        params_json,article_id,article_version,article_batch_id,article_basis)
                        VALUES(?,?,'queued',?,?,?,?,?,?,?,?)""",(day,cid,purpose,code,case,params,aid,version,batch,signature)).lastrowid
                tasks.append((qid,cid,p['phone'],purpose,signature))
        self.checked = None
        return tasks

    def detail(self, db, call_id):
        row = db.execute("""SELECT v.title,v.version,v.body,v.source,v.purpose,q.article_basis,
            n.suggested_quote,n.confirmed_quote,n.confirmed_at,n.follow_up FROM calls c
            JOIN daily_queue q ON c.queue_id=q.id JOIN article_versions v
            ON q.article_id=v.article_id AND v.version=q.article_version
            LEFT JOIN notice_receipts n ON n.call_id=c.id WHERE c.id=?""",(call_id,)).fetchone()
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
        with self.store._db(write=True) as db:
            row = db.execute("""SELECT c.queue_id,c.phone_ended_at,c.outcome,c.recording_consent,c.sdk_consent_at,q.article_basis FROM calls c
                JOIN daily_queue q ON q.id=c.queue_id WHERE c.id=?""",(call_id,)).fetchone()
            if not row or not row['article_basis'] or not row['recording_consent'] or not row['sdk_consent_at']:
                return False
            if event!='interrupted' and (row['outcome']!='active' or row['phone_ended_at'] or
                                          not current_task(db,row['queue_id'],row['article_basis'])):
                return False
            db.execute("""INSERT OR IGNORE INTO article_turns(call_id,turn_id,event,at,text,question,quote,citations)
                VALUES(?,?,?,?,?,?,?,?)""",(call_id,plan['turn_id'],event,_now(),plan['text'],plan.get('question',''),
                    plan.get('quote',''),encode(plan.get('citations',[]))))
            if event=='ack' and plan.get('quote'):
                db.execute('UPDATE notice_receipts SET suggested_quote=? WHERE call_id=?',(plan['quote'],call_id))
            return True
