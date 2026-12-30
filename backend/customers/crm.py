"""Local customer profiles, operator-confirmed reminders and call review."""
import hashlib
import json
import re
import sqlite3
from datetime import datetime

from backend.storage.store import _now


OPS = ('crm_profiles', 'crm_save_profile', 'crm_context', 'crm_followups',
       'crm_create', 'crm_close', 'crm_reviews', 'crm_review_product')
INTENTS = ('unknown', 'low', 'medium', 'high', 'customer')

# Reminders deliberately have no outbound queue entry. Changes of permission,
# withdrawal and erasure must also work when initiated by the voice worker.
_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS crm_profiles (
    contact_id INTEGER PRIMARY KEY REFERENCES contacts(id),
    tags TEXT NOT NULL, intent TEXT NOT NULL, note TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS crm_followups (
    id INTEGER PRIMARY KEY AUTOINCREMENT, contact_id INTEGER NOT NULL REFERENCES contacts(id),
    call_id INTEGER REFERENCES calls(id), kind TEXT NOT NULL CHECK(kind IN ('callback','followup')),
    due_at TEXT NOT NULL, note TEXT NOT NULL, created_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','done','cancelled')),
    result TEXT NOT NULL DEFAULT '', closed_at TEXT
);
CREATE INDEX IF NOT EXISTS crm_due ON crm_followups(status,due_at);
CREATE INDEX IF NOT EXISTS crm_source ON crm_followups(call_id,status);
CREATE UNIQUE INDEX IF NOT EXISTS crm_active_reminders
    ON crm_followups(contact_id,kind,due_at) WHERE status='open';
CREATE TABLE IF NOT EXISTS crm_product_reviews (
    call_id INTEGER PRIMARY KEY REFERENCES calls(id), reviewed_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS crm_cancel_on_stop AFTER UPDATE OF permission ON contacts
WHEN NEW.permission <> 'allowed'
BEGIN
    UPDATE crm_followups SET status='cancelled', result='联系许可已变更',
        closed_at=NEW.permission_updated_at WHERE contact_id=NEW.id AND status='open';
END;
CREATE TRIGGER IF NOT EXISTS crm_erase_call AFTER UPDATE OF recording,transcript,recording_consent ON calls
WHEN NEW.recording='' AND NEW.transcript='' AND NEW.analysis='{}'
    AND (NEW.outcome<>'active' OR NEW.recording_consent=0)
BEGIN
    DELETE FROM crm_followups WHERE call_id=NEW.id;
    DELETE FROM crm_product_reviews WHERE call_id=NEW.id;
END;

DROP VIEW IF EXISTS crm_call_reviews;
CREATE VIEW crm_call_reviews AS
SELECT r.*, (permission='allowed' AND followup_status IS NOT 'open' AND
    stage IN ('notice_pending','notice_followup','product_pending')) AS needs_review
FROM (
    SELECT c.id AS call_id, c.contact_id, c.queue_id, c.purpose, c.started_at, c.outcome,
           p.permission, p.name, p.phone, v.title AS article_title,
           CASE WHEN c.purpose='notice' THEN
              CASE WHEN n.confirmed_at IS NOT NULL THEN 'notice_confirmed'
                   WHEN n.follow_up=1 THEN 'notice_followup' ELSE 'notice_pending' END
                WHEN c.converted=1 THEN 'product_won'
                WHEN c.connected_at IS NULL THEN 'product_other'
                WHEN m.call_id IS NOT NULL THEN 'product_lost' ELSE 'product_pending' END AS stage,
           (SELECT f.status FROM crm_followups f WHERE f.call_id=c.id AND f.status IN ('open','done')
            ORDER BY f.status='open' DESC, f.id DESC LIMIT 1) AS followup_status
    FROM calls c JOIN contacts p ON p.id=c.contact_id
    JOIN daily_queue q ON q.id=c.queue_id AND q.contact_id=c.contact_id
    JOIN article_versions v ON v.article_id=q.article_id AND v.version=q.article_version
    LEFT JOIN article_receipts n ON n.call_id=c.id
    LEFT JOIN crm_product_reviews m ON m.call_id=c.id
    WHERE c.id>(SELECT historical_call_limit FROM article_workspace WHERE id=1)
      AND c.outcome<>'active' AND c.ended_at IS NOT NULL AND c.dialed_at IS NOT NULL
      AND q.article_basis IS NOT NULL AND c.automated_post IS NOT -1
) r;
COMMIT;
"""


def _id(value):
    if type(value) is not int or not 0 < value < 2**63:
        raise ValueError('请选择有效的记录。')
    return value


def _text(value, limit, required=False):
    if not isinstance(value, str) or len(value.strip()) > limit or '\0' in value:
        raise ValueError(f'请填写不超过 {limit} 字的文字。')
    if required and not value.strip():
        raise ValueError('请填写跟进事项。')
    return value.strip()


def _contact(db, contact_id):
    row = db.execute("""SELECT id,name,phone,permission,evidence,permission_updated_at
                        FROM contacts WHERE id=?""", (_id(contact_id),)).fetchone()
    if not row:
        raise ValueError('客户不存在。')
    return dict(row)


def _minute():
    return datetime.now().isoformat(timespec='minutes')


def _page(db, sql, params, order, offset, limit):
    if type(offset) is not int or not 0 <= offset < 2**63 or type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError('分页范围无效。')
    total = db.execute('SELECT count(*) FROM (' + sql + ')', params).fetchone()[0]
    rows = db.execute(sql + ' ORDER BY ' + order + ' LIMIT :limit OFFSET :offset',
                      dict(params, limit=limit, offset=offset))
    return dict(total=total, rows=[dict(r) for r in rows])


def _call_context(db, contact_id, call_id):
    row = db.execute("""SELECT r.*, c.analysis, c.transcript, n.suggested_quote, n.confirmed_quote
        FROM crm_call_reviews r JOIN calls c ON c.id=r.call_id
        LEFT JOIN article_receipts n ON n.call_id=r.call_id
        WHERE r.contact_id=? AND r.call_id=?""", (contact_id, _id(call_id))).fetchone()
    if not row:
        raise ValueError('通话与客户不符，或记录为历史、已清除、未结束或授权待复核。')
    # Only cite customer-labelled transcript segments and actual customer turns.
    # Do not treat the agent's words as a request to call back.
    transcript = row['transcript'] or ''
    spoken = re.findall(r'^\[\d+:\d+-\d+:\d+ 客户\][ \t]*([^\r\n]+)', transcript, re.M)
    turns = db.execute("""SELECT question,quote FROM article_turns WHERE call_id=? AND event<>'preview'
                           ORDER BY id DESC LIMIT 60""", (call_id,))
    quotes = [row['confirmed_quote'], row['suggested_quote']]
    for turn in turns:
        quotes.extend((turn['quote'], turn['question']))
    quotes.extend(reversed(spoken))
    quotes = list(dict.fromkeys(q.strip() for q in quotes if q and q.strip()))
    try:
        facts = json.loads(row['analysis'])
    except (ValueError, TypeError):
        facts = {}
    suggestions = []
    for key in ('next_action', 'follow_up_time', 'needs', 'customer_intent'):
        item = facts.get(key) if isinstance(facts, dict) else None
        if not isinstance(item, dict):
            continue
        value, evidence = item.get('value'), item.get('evidence')
        if (isinstance(value, str) and value.strip() and isinstance(evidence, str)
                and evidence.strip() and any(evidence in q for q in spoken)):
            suggestions.append(dict(field=key, value=value[:500], evidence=evidence[:500]))
    data = dict(call_id=call_id, outcome=row['outcome'], started_at=row['started_at'],
                title=row['article_title'], quotes=[q[:500] for q in quotes[:10]], suggestions=suggestions)
    # Recheck the source on save without duplicating the transcript or evidence.
    data['basis'] = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    return data


class Crm:
    def __init__(self, store):
        self.store = store
        with store._db() as db:
            db.executescript(_SCHEMA)

    def summary(self):
        with self.store._db() as db:
            return dict(db.execute("""SELECT count(*) AS open, count(CASE WHEN due_at<=? THEN 1 END) AS due,
                (SELECT count(*) FROM crm_call_reviews WHERE needs_review=1) AS review
                FROM crm_followups WHERE status='open'""", (_minute(),)).fetchone())

    def op_crm_profiles(self):
        with self.store._db() as db:
            rows = db.execute("""SELECT c.id AS contact_id,p.tags,p.intent,
                (SELECT count(*) FROM crm_followups f WHERE f.contact_id=c.id AND f.status='open') AS open
                FROM contacts c LEFT JOIN crm_profiles p ON p.contact_id=c.id""")
            return [dict(r, tags=json.loads(r['tags'] or '[]'), intent=r['intent'] or 'unknown') for r in rows]

    def op_crm_save_profile(self, contact_id, tags, intent, note):
        if not isinstance(tags, list) or len(tags) > 10 or intent not in INTENTS:
            raise ValueError('请选择有效的意向，最多填写 10 个标签。')
        tags = list(dict.fromkeys(_text(t, 20) for t in tags))
        if any(not t or re.search(r'[,，、\n]', t) for t in tags):
            raise ValueError('每个标签应为独立的非空短语。')
        with self.store._db(write=True) as db:
            _contact(db, contact_id)
            db.execute("""INSERT INTO crm_profiles(contact_id,tags,intent,note) VALUES(?,?,?,?)
                        ON CONFLICT(contact_id) DO UPDATE SET
                        tags=excluded.tags,intent=excluded.intent,note=excluded.note""",
                       (contact_id, json.dumps(tags, ensure_ascii=False), intent, _text(note, 1000)))
            self.store._log(db, 'crm', '已更新客户档案。', contact_id=contact_id)
        return True

    def op_crm_context(self, contact_id, call_id=None, include_sources=False):
        with self.store._db() as db:
            person = _contact(db, contact_id)
            profile = db.execute('SELECT * FROM crm_profiles WHERE contact_id=?', (contact_id,)).fetchone()
            history = db.execute("""SELECT permission, contact_scope, evidence, changed_at FROM permissions_history
                WHERE contact_id=? ORDER BY id DESC LIMIT 5""", (contact_id,))
            sources = db.execute("""SELECT call_id,started_at,article_title,outcome FROM crm_call_reviews
                WHERE contact_id=? ORDER BY call_id DESC""", (contact_id,)) if include_sources else ()
            return dict(contact=person, tags=json.loads(profile['tags']) if profile else [],
                        intent=profile['intent'] if profile else 'unknown', note=profile['note'] if profile else '',
                        history=[dict(h) for h in history], sources=[dict(s) for s in sources],
                        call=_call_context(db, contact_id, call_id) if call_id is not None else None)

    def op_crm_create(self, contact_id, kind, due_at, note, confirmed=False, call_id=None, basis=None):
        if confirmed is not True or kind not in ('followup', 'callback'):
            raise ValueError('请人工核对客户、事项与时间后确认。')
        note = _text(note, 500, True)
        try:
            if datetime.fromisoformat(due_at).strftime('%Y-%m-%dT%H:%M') != due_at:
                raise ValueError
        except (TypeError, ValueError):
            raise ValueError('请填写有效的本地日期和时间，精确到分钟。') from None
        with self.store._db(write=True) as db:
            person = _contact(db, contact_id)
            if person['permission'] != 'allowed' or not (person['evidence'] or '').strip():
                raise ValueError('客户已停联或许可待确认，不能安排跟进或回拨。')
            if call_id is not None:
                source = _call_context(db, contact_id, call_id)
                if basis != source['basis']:
                    raise ValueError('通话依据已变化，请重新打开并核对。')
            elif basis is not None:
                raise ValueError('请选择跟进来源。')
            try:
                ident = db.execute("""INSERT INTO crm_followups(contact_id,call_id,kind,due_at,note,created_at)
                    VALUES(?,?,?,?,?,?)""", (contact_id, call_id, kind, due_at, note, _now())).lastrowid
            except sqlite3.IntegrityError:
                raise ValueError('该客户在相同时间已有同类待办。') from None
            self.store._log(db, 'crm', '已安排人工回拨。' if kind=='callback' else '已安排人工跟进。', call_id, contact_id)
            return dict(id=ident)

    def op_crm_close(self, followup_id, status, result=''):
        if status not in ('done', 'cancelled'):
            raise ValueError('请选择完成或取消。')
        with self.store._db(write=True) as db:
            row = db.execute("""UPDATE crm_followups SET status=?,result=?,closed_at=?
                WHERE id=? AND status='open' RETURNING call_id,contact_id""",
                (status, _text(result, 500), _now(), _id(followup_id))).fetchone()
            if not row:
                raise ValueError('待办已处理或已清除，请刷新后重试。')
            self.store._log(db, 'crm', '已完成跟进。' if status=='done' else '已取消跟进。', row['call_id'], row['contact_id'])
        return True

    def op_crm_followups(self, keyword='', status='open', kind='', contact_id=None, offset=0, limit=50):
        if status not in ('open', 'due', 'today', 'done', 'cancelled', 'all') or kind not in ('', 'callback', 'followup'):
            raise ValueError('跟进筛选条件无效。')
        now = _minute()
        params = dict(keyword=_text(keyword, 100), status=status, kind=kind, now=now, day=now[:10],
                      person=None if contact_id is None else _id(contact_id))
        sql = """SELECT f.*,p.name,p.phone,p.permission, (f.status='open' AND f.due_at<=:now) AS due
            FROM crm_followups f JOIN contacts p ON p.id=f.contact_id
            WHERE (:person IS NULL OR f.contact_id=:person) AND (:kind='' OR f.kind=:kind)
              AND (:status='all' OR f.status=:status OR (:status='due' AND f.status='open' AND f.due_at<=:now)
                   OR (:status='today' AND f.status='open' AND substr(f.due_at,1,10)=:day))
              AND (instr(p.name,:keyword)>0 OR instr(p.phone,:keyword)>0 OR instr(f.note,:keyword)>0)"""
        with self.store._db() as db:
            order = 'f.due_at,f.id' if status in ('open', 'due', 'today') else 'coalesce(f.closed_at,f.created_at) DESC,f.id DESC'
            return _page(db, sql, params, order, offset, limit)

    def op_crm_reviews(self, keyword='', stage='pending', offset=0, limit=50):
        if stage not in ('pending', 'all', 'notice_pending', 'notice_followup', 'notice_confirmed',
                         'product_pending', 'product_won', 'product_lost', 'product_other'):
            raise ValueError('复盘筛选条件无效。')
        sql = """SELECT * FROM crm_call_reviews
            WHERE (:stage='all' OR stage=:stage OR (:stage='pending' AND needs_review=1))
              AND (instr(name,:keyword)>0 OR instr(phone,:keyword)>0 OR instr(article_title,:keyword)>0)"""
        with self.store._db() as db:
            return _page(db, sql, dict(keyword=_text(keyword, 100), stage=stage), 'call_id DESC', offset, limit)

    def op_crm_review_product(self, call_id, reviewed):
        if type(reviewed) is not bool:
            raise ValueError('请确认复盘结果。')
        with self.store._db(write=True) as db:
            row = db.execute("""SELECT contact_id FROM crm_call_reviews WHERE call_id=?
                                AND stage IN ('product_pending','product_lost')""", (_id(call_id),)).fetchone()
            if not row:
                raise ValueError('仅可复盘保留内容且已接通、未成交的产品通话。')
            if reviewed:
                db.execute('INSERT OR IGNORE INTO crm_product_reviews VALUES(?,?)', (call_id, _now()))
            else:
                db.execute('DELETE FROM crm_product_reviews WHERE call_id=?', (call_id,))
            self.store._log(db, 'crm', '已核实未成交。' if reviewed else '已重开产品复盘。', call_id, row['contact_id'])
        return True
