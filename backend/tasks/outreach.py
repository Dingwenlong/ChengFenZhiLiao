"""Durable customer tasks. The existing day queue remains the only dial authority."""
import json
from datetime import date, datetime, time
from pathlib import Path
from backend.tasks import dispatch_review

from backend.dialogue.article_dialogue import ArticleDialogue
from backend.customers.contact_permissions import import_contact, require_scope
from backend.tasks.article_runs import ArticleRuns
from backend.tasks.eligibility import digest, encode
from backend.storage.store import normalize_phone, _now


_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS outreach_tasks(
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
    state TEXT NOT NULL CHECK(state IN ('draft','running','paused','completed','cancelled')),
    article_id INTEGER NOT NULL, article_version INTEGER NOT NULL,
    assistant_id INTEGER, assistant_revision INTEGER, assistant_name TEXT NOT NULL,
    goal TEXT NOT NULL, dialogue_provider TEXT NOT NULL,
    ring_timeout INTEGER NOT NULL DEFAULT 45 CHECK(ring_timeout IN (30,45,60)),
    interval_seconds INTEGER NOT NULL DEFAULT 3 CHECK(interval_seconds IN (1,3,5,10,30,60)),
    caller_name TEXT NOT NULL, record_calls INTEGER NOT NULL, consent_note TEXT NOT NULL,
    scheduled_day TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    message TEXT NOT NULL DEFAULT '',
    FOREIGN KEY(article_id,article_version) REFERENCES article_versions(article_id,version)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_running_task ON outreach_tasks(state) WHERE state='running';
CREATE TABLE IF NOT EXISTS task_members(
    task_id INTEGER NOT NULL REFERENCES outreach_tasks(id), position INTEGER NOT NULL,
    contact_id INTEGER NOT NULL REFERENCES contacts(id), params_json TEXT NOT NULL,
    queue_id INTEGER UNIQUE REFERENCES daily_queue(id) ON DELETE SET NULL,
    PRIMARY KEY(task_id,contact_id)
);
CREATE INDEX IF NOT EXISTS task_member_order ON task_members(task_id, position);
CREATE INDEX IF NOT EXISTS task_member_contact ON task_members(contact_id);
CREATE INDEX IF NOT EXISTS pending_dispatch ON calls(id) WHERE outcome='dispatch_pending';
CREATE TRIGGER IF NOT EXISTS hold_pending_fields BEFORE DELETE ON daily_queue
WHEN OLD.status='queued'
    AND EXISTS(SELECT 1 FROM contacts WHERE id=OLD.contact_id AND permission='pending')
    AND NOT EXISTS(SELECT 1 FROM calls WHERE queue_id=OLD.id)
BEGIN
    UPDATE task_members SET params_json=OLD.params_json WHERE queue_id=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS forget_blocked_fields AFTER UPDATE OF permission ON contacts
WHEN NEW.permission='blocked'
BEGIN
    UPDATE task_members SET params_json='{}' WHERE contact_id=NEW.id;
END;
DROP VIEW IF EXISTS task_progress;
CREATE VIEW task_progress AS
    SELECT m.task_id,m.contact_id,m.position,m.queue_id,p.name,p.phone,p.permission,
        COALESCE(q.params_json,m.params_json) AS params_json,c.id AS call_id,c.outcome,
        COALESCE(c.converted,0) AS converted,(c.connected_at IS NOT NULL) AS connected,
        CASE WHEN c.outcome='dispatch_pending' THEN 'unresolved'
             WHEN c.outcome='active' THEN 'active' WHEN c.id IS NOT NULL THEN 'done'
             WHEN p.permission<>'allowed' THEN 'blocked' ELSE 'pending' END AS status,
        CASE WHEN n.confirmed_at IS NOT NULL THEN 'confirmed' WHEN n.follow_up THEN 'follow_up'
             WHEN n.suggested_quote<>'' THEN 'suggested' ELSE '' END AS receipt,
        COALESCE(r.needs_review,0) AS needs_review,r.followup_status,
        (r.call_id IS NOT NULL AND p.permission='allowed') AS can_followup
    FROM task_members m JOIN contacts p ON p.id=m.contact_id
    LEFT JOIN daily_queue q ON q.id=m.queue_id
    LEFT JOIN calls c ON c.queue_id=q.id
    LEFT JOIN article_receipts n ON n.call_id=c.id
    LEFT JOIN crm_call_reviews r ON r.call_id=c.id;
COMMIT;
"""
_SUMMARY = """
SELECT t.*,v.title AS article_title,v.purpose,
    count(m.contact_id) AS total, count(CASE WHEN m.status='pending' THEN 1 END) AS pending,
    count(CASE WHEN m.status='active' THEN 1 END) AS active,
    count(CASE WHEN m.status='unresolved' THEN 1 END) AS unresolved,
    count(CASE WHEN m.status='done' THEN 1 END) AS done,
    count(CASE WHEN m.status='blocked' THEN 1 END) AS blocked,
    count(CASE WHEN m.connected THEN 1 END) AS connected,
    count(CASE WHEN m.converted THEN 1 END) AS converted,
    count(CASE WHEN m.receipt='confirmed' THEN 1 END) AS confirmed,
    count(CASE WHEN m.needs_review THEN 1 END) AS needs_review
FROM outreach_tasks t JOIN article_versions v
    ON v.article_id=t.article_id AND v.version=t.article_version
LEFT JOIN task_progress m ON m.task_id=t.id
"""


def ident(n):
    if type(n) is not int or not 0 < n < 2**63:
        raise ValueError('任务、客户或版本编号无效。')
    return n


def _text(value, limit, label, required=False):
    if not isinstance(value, str) or '\0' in value or len(value) > limit or (required and not value.strip()):
        raise ValueError(f'请核对{label}，最多 {limit} 字。')
    return value.strip()


def _format_field(value):
    if value is None:
        return ''
    if isinstance(value, (datetime, time)):
        return value.isoformat(timespec='minutes').replace('T',' ')
    return str(value).strip()


def _member_rows(article, recipients):
    if not isinstance(recipients, list) or len(recipients)>300:
        raise ValueError('每个任务最多选择 300 位客户。')
    seen = set()
    for position, item in enumerate(recipients):
        cid = ident(item.get('contact_id') if isinstance(item,dict) else None)
        if cid in seen:
            raise ValueError('名单中有重复客户，请核对。')
        seen.add(cid)
        values = item.get('params', {})
        if not isinstance(values,dict) or set(values)-set(article['fields']):
            raise ValueError('客户字段与所选文章不符，请重新选择。')
        params = {k:_text(v,200,k) for k,v in values.items()}
        yield position, cid, encode(params)


def _fetch(db, task_id, revision=None):
    row = db.execute(_SUMMARY+' WHERE t.id=? GROUP BY t.id', (ident(task_id),)).fetchone()
    if not row:
        raise ValueError('任务不存在。')
    if revision is not None and row['revision']!=ident(revision):
        raise ValueError('任务已变化，请刷新后重新核对。')
    return dict(row)


def _members(db, task_id):
    for row in db.execute('SELECT * FROM task_progress WHERE task_id=? ORDER BY position',(task_id,)):
        person = dict(row)
        person['params'] = json.loads(person.pop('params_json'))
        yield person


def _insert(db, values):
    keys = ','.join(values)
    slots = ','.join('?' for _ in values)
    return db.execute(f'INSERT INTO outreach_tasks({keys}) VALUES({slots})',tuple(values.values())).lastrowid


class TaskCenter:
    def __init__(self, store, book, profiles):
        self.store, self.book, self.profiles = store, book, profiles
        # A task check must never authorize the legacy quick-call operation.
        self.runs = ArticleRuns(store,book)
        self.checked = None
        with store._db() as db:
            db.executescript(_SCHEMA)
            running = [r[0] for r in db.execute("""SELECT t.id FROM outreach_tasks t WHERE t.state='running'
                       OR (t.state='paused' AND EXISTS (
                           SELECT 1 FROM task_progress p WHERE p.task_id=t.id AND p.status='unresolved'))
                       OR (t.state='paused' AND NOT EXISTS (
                           SELECT 1 FROM task_progress p WHERE p.task_id=t.id
                           AND p.status IN ('pending','active')))""")]
        for tid in running:
            self.settle(tid,'上次运行中断。请核对手机线路和已拨记录，重新检查剩余客户。')

    def list(self):
        with self.store._db() as db:
            rows = db.execute(_SUMMARY+""" GROUP BY t.id
                ORDER BY (t.state='running') DESC,(t.state='paused') DESC,t.updated_at DESC,t.id DESC""")
            return [dict(r) for r in rows]

    def get(self, task_id, revision=None):
        with self.store._db() as db:
            task = _fetch(db,task_id,revision)
            task['recipients'] = list(_members(db,task_id))
            return task

    def save(self, name, article_id, article_version, recipients, dialogue_provider, *,
             task_id=None, revision=None, assistant_id=None, goal='', caller_name='',
             record_calls=False, consent_note='', scheduled_day=None, ring_timeout=45, interval_seconds=3):
        article = self.book.get(ident(article_id))
        if not article['enabled'] or article['version']!=ident(article_version):
            raise ValueError('所选文章已更新或停用，请重新选择文章。')
        if type(record_calls) is not bool or dialogue_provider not in ('ark','gemini_live'):
            raise ValueError('请核对录音和对话模式。')
        if (type(ring_timeout) is not int or ring_timeout not in (30,45,60)
                or type(interval_seconds) is not int or interval_seconds not in (1,3,5,10,30,60)):
            raise ValueError('请核对等待接听时长和两通之间的间隔。')
        if scheduled_day is None:
            scheduled_day = date.today().isoformat()
        try:
            if date.fromisoformat(scheduled_day).isoformat()!=scheduled_day:
                raise ValueError
        except (ValueError, TypeError):
            raise ValueError('请填写有效的计划日期。') from None
        profile = self.profiles.resolve(ident(assistant_id),article_id) if assistant_id is not None else {}
        values = dict(name=_text(name,80,'任务名称',True),article_id=article_id,article_version=article_version,
                      assistant_id=assistant_id,assistant_revision=profile.get('revision'),assistant_name=profile.get('name',''),
                      dialogue_provider=dialogue_provider,goal=_text(goal,400,'业务目标'),
                      caller_name=_text(caller_name,60,'来电单位'),record_calls=int(record_calls),
                      ring_timeout=ring_timeout,interval_seconds=interval_seconds,
                      consent_note=_text(consent_note,400,'录音告知') if record_calls else '',
                      scheduled_day=scheduled_day,updated_at=_now())
        with self.store._db(write=True) as db:
            if task_id is None:
                if revision is not None:
                    raise ValueError('新任务不能指定旧版本。')
                task_id = _insert(db,dict(**values,state='draft',created_at=values['updated_at']))
            else:
                task = _fetch(db,task_id,ident(revision))
                if task['state']!='draft':
                    raise ValueError('仅可编辑草稿，已启动的任务请另存为新任务。')
                sets = ','.join(k+'=?' for k in values)
                db.execute(f'UPDATE outreach_tasks SET {sets},revision=revision+1 WHERE id=?',
                           (*values.values(),task_id))
                db.execute('DELETE FROM task_members WHERE task_id=?',(task_id,))
            for pos,cid,params in _member_rows(article,recipients):
                if not db.execute('SELECT 1 FROM contacts WHERE id=?',(cid,)).fetchone():
                    raise ValueError('客户不存在，请重新选择。')
                db.execute('INSERT INTO task_members(task_id,position,contact_id,params_json) VALUES(?,?,?,?)',
                           (task_id,pos,cid,params))
        self.checked = None
        return self.get(task_id)

    def import_rows(self, article_id, path):
        """Import a single sheet atomically. Match columns by name, never by position."""
        article = self.book.get(ident(article_id))
        if not article['enabled']:
            raise ValueError('请先启用文章。')
        path = Path(path)
        if not path.is_file() or path.stat().st_size>30*1024*1024:
            raise ValueError('请选择 30 MB 以内的 CSV 或 XLSX 文件。')
        with self.store.contact_rows(path) as stream:
            rows = iter(stream)
            labels = [str(s or '').strip() for s in next(rows, ())]
            phones = [i for i,k in enumerate(labels) if k.lower() in ('手机号','手机号码','phone','mobile','电话')]
            names = [i for i,k in enumerate(labels) if k.lower() in ('姓名','客户姓名','名称','name')]
            if len(phones)!=1 or len(names)>1 or any(labels.count(k)>1 for k in article['fields']):
                raise ValueError('首行需包含唯一的手机号列，姓名和每个文章字段最多出现一次。')
            fields = {k:labels.index(k) for k in article['fields'] if k!='姓名' and k in labels}
            result = dict(added=0,duplicate=0,pending=0,blocked=0,invalid=0,recipients=[],
                          missing=[k for k in article['fields'] if k!='姓名' and k not in fields])
            seen = {}
            with self.store._db(write=True) as db:
                for line,row in enumerate(rows,2):
                    if not any(_format_field(v) for v in row):
                        continue
                    number = normalize_phone(row[phones[0]] if len(row)>phones[0] else None)
                    if not number:
                        result['invalid']+=1
                        continue
                    name = _format_field(row[names[0]]) if names and len(row)>names[0] else ''
                    params = {k:_text(_format_field(row[i]),200,k) if i<len(row) else '' for k,i in fields.items()}
                    if number in seen:
                        if seen[number]!=(name,params):
                            raise ValueError(f'第 {line} 行与同一号码的其他记录内容不同。请核对后重新导入，本次未写入。')
                        result['duplicate']+=1
                        continue
                    seen[number]=(name,params.copy())
                    if len(seen)>300:
                        raise ValueError('单次导入最多 300 个不同号码，请分批导入。本次未写入。')
                    at = _now()
                    result['added']+=import_contact(db,name,number,path.name,at)
                    person = db.execute('SELECT id,name,permission,contact_scope FROM contacts WHERE phone=?',(number,)).fetchone()
                    if person['permission']=='blocked':
                        result['blocked']+=1
                        continue
                    if person['permission']=='pending':
                        result['pending']+=1
                    if '姓名' in article['fields']:
                        params['姓名']=person['name'] or name
                    result['recipients'].append(dict(contact_id=person['id'],name=person['name'],phone=number,permission=person['permission'],contact_scope=person['contact_scope'],params=params))
        return result

    def profile(self, task):
        if task['assistant_id'] is None:
            return None
        profile = self.profiles.resolve(task['assistant_id'],task['article_id'])
        if profile['revision']!=task['assistant_revision']:
            raise ValueError('助手配置已变化，请重新保存草稿或复制任务并核对。')
        return profile

    def ensure_current(self,task_id,revision):
        with self.store._db() as db:
            task = _fetch(db,task_id,revision)
        if task['state']!='running':
            raise ValueError('任务已暂停。')
        self.profile(task)

    def _current_article(self,task):
        article = self.book.get(task['article_id'])
        if not article['enabled'] or article['version']!=task['article_version']:
            raise ValueError('任务文章已更新或停用，请重新选择版本。')
        return article

    def dialogue(self, task, article, params, **kwargs):
        profile = self.profile(task) if task else None
        if profile:
            return self.profiles.dialogue(article,params,profile,goal=' '.join(task['goal'].split()),**kwargs)
        return ArticleDialogue(article,params,**kwargs)

    def preview(self,task_id,contact_id,question=''):
        task = self.get(task_id)
        person = next((p for p in task['recipients'] if p['contact_id']==ident(contact_id)),None)
        if not person or person['status']!='pending':
            raise ValueError('请从待拨名单中选择一位客户。')
        question = _text(question,500,'试问内容')
        agent = self.dialogue(task,self._current_article(task),person['params'],customer_name=person['name'])
        plan = agent.initial()
        if question:
            plan = agent.reply(question)
        return {k:plan[k] for k in ('kind','text','citations')}

    @staticmethod
    def _pending(task):
        return [dict(contact_id=p['contact_id'],params=p['params']) for p in task['recipients'] if p['status']=='pending']

    def check(self,task_id,revision,provider,settings_stamp):
        self.checked = None
        self.store.ensure_dispatch_clear()
        task = self.get(task_id,ident(revision))
        if task['state'] not in ('draft','paused') or task['active']:
            raise ValueError('请先核实并结束当前通话，选择草稿或已暂停的任务。')
        pending = self._pending(task)
        result = self.runs.check(task['article_id'],pending,task_id=task_id)
        def issue(message, fix, severity='error'):
            result['issues'].append(dict(severity=severity,location='任务',message=message,fix=fix))
        if task['blocked']:
            issue(f"已排除 {task['blocked']} 位无有效联系许可的客户。",'仅检查其余待拨客户。','warning')
        if not task['caller_name']:
            issue('缺少来电单位。','请在草稿填写本次来电单位。')
        if task['dialogue_provider']!=provider:
            issue('任务对话模式与设备设置不一致。','请核对设备设置中的实时对话模式。')
        if task['scheduled_day']>date.today().isoformat():
            issue('还没到计划日期。','到期后请重新检查，确认后才会拨号。')
        if task['scheduled_day']<date.today().isoformat():
            issue('原计划日期已过，将按今天的日期安排剩余客户。','请确认本次联系仍然适用。','warning')
        try:
            self._current_article(task)
            self.profile(task)
        except ValueError as error:
            issue(str(error),'请核对助手和文章版本。')
        if any(i['severity']=='error' for i in result['issues']):
            result['token'] = None
            self.runs.checked = None
        if result['token']:
            self.checked = (task_id,revision,result['token'],settings_stamp,digest(pending))
        return result

    def checked_task(self,task_id,revision,token,scope_checked,settings_stamp):
        require_scope(scope_checked)
        task = self.get(task_id,ident(revision))
        expected = (task_id,revision,token,settings_stamp,digest(self._pending(task)))
        if self.checked!=expected or task['state'] not in ('draft','paused') or task['active']:
            raise ValueError('任务、设置或名单已变化，请重新检查。')
        self._current_article(task)
        self.profile(task)
        return task

    def schedule(self,runs,token,provider,caller,record,note,scope,task=None):
        """Publish the day queue, batch ownership and task state in one transaction."""
        require_scope(scope)
        def bind(db,batch,article,rows):
            if self.store.dispatch_review(db):
                raise ValueError('上次拨号待核实，请先核对手机记录。')
            now = _now()
            if task is None:
                tid = _insert(db,dict(name=article['title'][:80],article_id=article['id'],
                    article_version=article['version'],assistant_name='',goal='',dialogue_provider=provider,
                    caller_name=caller,record_calls=int(record),consent_note=note if record else '',
                    state='running',interval_seconds=1,scheduled_day=date.today().isoformat(),created_at=now,updated_at=now))
                rev = 1
                db.executemany("""INSERT INTO task_members(task_id,position,contact_id,params_json,queue_id)
                               VALUES(?,?,?,'{}',?)""",[(tid,i,row[1],row[0]) for i,row in enumerate(rows)])
            else:
                tid = task['id']
                rev = task['revision']+1
                previous = _fetch(db,tid,task['revision'])
                if previous['state'] not in ('draft','paused') or previous['active']:
                    raise ValueError('任务已变化，无法继续拨打。')
                db.execute("""UPDATE outreach_tasks SET state='running',revision=?,message='',updated_at=?
                              WHERE id=?""",(rev,now,tid))
                for qid,cid,*_ in rows:
                    old = db.execute('SELECT queue_id FROM task_members WHERE task_id=? AND contact_id=?',
                                     (tid,cid)).fetchone()
                    if not old:
                        raise ValueError('任务名单已变化。')
                    if old[0] and old[0]!=qid:
                        if not db.execute("DELETE FROM daily_queue WHERE id=? AND status='queued'",(old[0],)).rowcount:
                            raise ValueError('该客户已经处理，请重新核对。')
                    # Only one copy of customer fields survives activation. The existing
                    # consent-revocation and erase triggers then cover task details too.
                    db.execute("UPDATE task_members SET queue_id=?,params_json='{}' WHERE task_id=? AND contact_id=?",
                               (qid,tid,cid))
            db.execute('INSERT INTO task_runs(batch_id,task_id,scope_checked_at) VALUES(?,?,?)',
                       (batch,tid,now if scope else None))
            identity.append((tid,rev))
        identity = []
        scheduled = runs.activate(token,on_schedule=bind)
        self.checked = None
        return scheduled, identity[0]

    def for_queue(self,queue_id):
        with self.store._db() as db:
            row = db.execute('''SELECT t.* FROM outreach_tasks t JOIN task_members m ON m.task_id=t.id
                                WHERE m.queue_id=?''',(queue_id,)).fetchone()
            return dict(row) if row else None

    def abort_before_dispatch(self,call_id):
        """Keep the audit record, but release the original slot only before the ADB send."""
        with self.store._db(write=True) as db:
            row=db.execute("""SELECT c.id,q.id AS queue_id,q.contact_id,q.day,q.purpose FROM daily_queue q
                JOIN calls c ON c.queue_id=q.id JOIN task_members m ON m.queue_id=q.id
                WHERE c.id=? AND c.outcome='active' AND q.status='active'
                  AND c.dialed_at IS NULL AND c.connected_at IS NULL""",(call_id,)).fetchone()
            if not row:
                raise ValueError('请核实当前呼叫，未释放本通排期。')
            dispatch_review.release_slot(db,row,'interrupted')
            self.store._log(db,'call','在提交拨号前暂停，客户仍在待拨名单中。',call_id,row['contact_id'])

    def resolve_dispatch(self,call_id,outcome,phone_checked=False,correct_end=False):
        with self.store._db(write=True) as db:
            tid=dispatch_review.resolve(self.store,db,ident(call_id),outcome,phone_checked,correct_end)
            if tid:
                self._settle(db,tid,'已核实上次拨号，请重新检查剩余客户。')
        self.checked=None
        return True

    def settle(self,task_id,message):
        with self.store._db(write=True) as db:
            self._settle(db,task_id,message)

    @staticmethod
    def _settle(db,task_id,message):
        row = _fetch(db,task_id)
        if row['state'] not in ('running','paused'):
            return
        complete = not (row['pending'] or row['active'] or row['unresolved'])
        if row['unresolved']:
            message='上次拨号待核实。请核对手机通话记录后再继续。'
        if complete and row['blocked'] and db.execute("""SELECT 1 FROM task_progress
                WHERE task_id=? AND status='blocked' AND permission='pending'""",(task_id,)).fetchone():
            complete=False
            message='剩余客户许可待核实，已暂停任务。'
        state = 'completed' if complete else 'paused'
        if complete:
            message='所有名单已处理。' if not row['blocked'] else '任务结束，已排除无有效许可的客户。'
        if row['state']!=state or row['message']!=message:
            db.execute('UPDATE outreach_tasks SET state=?,message=?,updated_at=?,revision=revision+1 WHERE id=?',
                       (state,message[:350],_now(),task_id))

    def cancel(self,task_id,revision):
        with self.store._db(write=True) as db:
            row=_fetch(db,task_id,ident(revision))
            if row['state'] not in ('draft','paused') or row['active'] or row['unresolved']:
                raise ValueError('请先暂停任务并核实当前通话的结果。')
            db.execute("""DELETE FROM daily_queue WHERE status='queued'
                          AND id IN (SELECT queue_id FROM task_members WHERE task_id=?)""",(task_id,))
            db.execute("""UPDATE outreach_tasks SET state='cancelled',revision=revision+1,message='任务已取消。',
                          updated_at=? WHERE id=?""",(_now(),task_id))
        self.checked=None
        return True
