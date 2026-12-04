"""Local records and a single-line outbound queue. No outbound network calls."""
from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
import unicodedata
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path


def _now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _today():
    return date.today().isoformat()


def normalize_phone(raw):
    """Normalize a mainland mobile number and reject other number formats."""
    if raw is None:
        return None
    if isinstance(raw, float) and raw.is_integer():
        raw = int(raw)
    value = unicodedata.normalize("NFKC", str(raw)).strip()
    value = re.sub(r"[\s()\-]", "", value)
    for prefix in ("+86", "0086", "86"):
        if value.startswith(prefix) and len(value) == len(prefix) + 11:
            value = value[len(prefix):]
            break
    return value if re.fullmatch(r"1[3-9][0-9]{9}", value) else None


_SCHEMA = """
CREATE TABLE IF NOT EXISTS contacts (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL UNIQUE,
    permission TEXT NOT NULL DEFAULT 'pending'
        CHECK(permission IN ('pending','allowed','blocked')),
    evidence TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL, permission_updated_at TEXT
);
CREATE TABLE IF NOT EXISTS permissions_history (
    id INTEGER PRIMARY KEY, contact_id INTEGER NOT NULL REFERENCES contacts(id),
    permission TEXT NOT NULL, evidence TEXT NOT NULL, changed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS daily_queue (
    id INTEGER PRIMARY KEY, day TEXT NOT NULL,
    contact_id INTEGER NOT NULL REFERENCES contacts(id),
    status TEXT NOT NULL CHECK(status IN ('queued','active','done')),
    UNIQUE(day,contact_id)
);
CREATE INDEX IF NOT EXISTS queue_by_contact_day ON daily_queue(contact_id,day);
CREATE TABLE IF NOT EXISTS calls (
    id INTEGER PRIMARY KEY, queue_id INTEGER UNIQUE NOT NULL REFERENCES daily_queue(id),
    contact_id INTEGER NOT NULL REFERENCES contacts(id), started_at TEXT NOT NULL,
    ended_at TEXT, outcome TEXT NOT NULL DEFAULT 'active',
    recording_consent INTEGER NOT NULL DEFAULT 0, recording_consent_at TEXT,
    recording TEXT NOT NULL DEFAULT '', transcript TEXT NOT NULL DEFAULT '',
    analysis TEXT NOT NULL DEFAULT '{}', analysis_updated_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS only_one_active ON calls(outcome) WHERE outcome='active';
CREATE INDEX IF NOT EXISTS calls_by_contact ON calls(contact_id);
CREATE TABLE IF NOT EXISTS call_facts (
    call_id INTEGER NOT NULL REFERENCES calls(id) ON DELETE CASCADE,
    field TEXT NOT NULL, value_json TEXT NOT NULL,
    PRIMARY KEY(call_id,field)
);
CREATE INDEX IF NOT EXISTS facts_by_field ON call_facts(field);
CREATE TABLE IF NOT EXISTS running_log (
    id INTEGER PRIMARY KEY, at TEXT NOT NULL, kind TEXT NOT NULL,
    message TEXT NOT NULL, call_id INTEGER, contact_id INTEGER
);
CREATE INDEX IF NOT EXISTS running_log_time ON running_log(at);
"""


class Store:
    """Each action is atomic. Instances can be used from multiple UI threads."""

    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "calls.sqlite3"
        with self._db() as db:
            db.executescript(_SCHEMA)
            from notice_schema import migrate_queue, NOTICE_SCHEMA
            migrate_queue(db)
            db.executescript(NOTICE_SCHEMA)
        with self._db(write=True) as db:
            columns = {r["name"] for r in db.execute("PRAGMA table_info(calls)")}
            if "dialed_at" not in columns:
                db.execute("ALTER TABLE calls ADD COLUMN dialed_at TEXT")
                # Previous releases created records before actual dialing. Only migrate
                # rows with an observed telephone result or an in-call consent.
                db.execute("""UPDATE calls SET dialed_at=started_at
                    WHERE outcome IN ('connected','no_answer','busy') OR recording_consent_at IS NOT NULL""")
            if "connected_at" not in columns:
                db.execute("ALTER TABLE calls ADD COLUMN connected_at TEXT")
                db.execute("""UPDATE calls SET connected_at=COALESCE(recording_consent_at,ended_at,started_at)
                    WHERE outcome='connected' OR recording_consent_at IS NOT NULL""")
            if "converted" not in columns:
                db.execute("ALTER TABLE calls ADD COLUMN converted INTEGER NOT NULL DEFAULT 0 CHECK(converted IN (0,1))")
            if 'sdk_consent_at' not in columns:
                db.execute('ALTER TABLE calls ADD COLUMN sdk_consent_at TEXT')
            if 'seat_confirmed_connection_at' not in columns:
                db.execute('ALTER TABLE calls ADD COLUMN seat_confirmed_connection_at TEXT')
            if 'purpose' not in columns:
                db.execute("ALTER TABLE calls ADD COLUMN purpose TEXT NOT NULL DEFAULT 'product'")
            for column in ('automated_record','automated_post'):
                if column not in columns:db.execute(f'ALTER TABLE calls ADD COLUMN {column} INTEGER')
            for column in ('voice_id','voice_provider','voice_reference','fish_consent_at','rtc_consent_at','ark_analysis_consent_at',
                           'phone_connected_at','phone_ended_at','phone_disconnect_cause','automated_consent_quote','automated_consent_prompt'):
                if column not in columns:
                    db.execute(f'ALTER TABLE calls ADD COLUMN {column} TEXT')
            if 'inference_provider' not in columns:
                db.execute("ALTER TABLE calls ADD COLUMN inference_provider TEXT NOT NULL DEFAULT 'openai'")
            if 'audio_transport' not in columns:
                db.execute("ALTER TABLE calls ADD COLUMN audio_transport TEXT NOT NULL DEFAULT 'local'")
            db.execute('''CREATE TABLE IF NOT EXISTS connection_defaults(
                id INTEGER PRIMARY KEY CHECK(id=1), inference_provider TEXT NOT NULL, audio_transport TEXT NOT NULL,
                rtc_app_id TEXT NOT NULL, rtc_budget INTEGER NOT NULL)''')
            db.execute('''CREATE TABLE IF NOT EXISTS rtc_usage(
                app_id TEXT NOT NULL, month TEXT NOT NULL, minutes INTEGER NOT NULL,
                PRIMARY KEY(app_id,month))''')
            db.execute('''CREATE TABLE IF NOT EXISTS voice_defaults(
                id INTEGER PRIMARY KEY CHECK(id=1), voice_id TEXT NOT NULL, provider TEXT NOT NULL)''')
            db.execute("CREATE INDEX IF NOT EXISTS calls_dialed_at ON calls(dialed_at)")

    @contextmanager
    def _db(self, write=False):
        with closing(sqlite3.connect(self.path, timeout=8, isolation_level=None)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            if write:
                db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                if write:
                    db.commit()
            except Exception:
                if write:
                    db.rollback()
                raise

    def import_file(self, path):
        path = Path(path)
        if path.suffix.lower() == ".xlsx":
            try:
                from openpyxl import load_workbook
            except ImportError as exc:
                raise ValueError("这台电脑暂不支持 XLSX，请另存为 CSV。") from exc
            book = load_workbook(path, read_only=True, data_only=True)
            try:
                return self._import_rows(book.active.values, path.name)
            finally:
                book.close()
        if path.suffix.lower() != ".csv":
            raise ValueError("请选择 CSV 或 XLSX 文件。")
        raw = path.read_bytes()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            try:
                text = raw.decode("gb18030")
            except UnicodeDecodeError as exc:
                raise ValueError("请将 CSV 另存为 UTF-8 或 GB18030。") from exc
        return self._import_rows(csv.reader(io.StringIO(text, newline=""), strict=True), path.name)

    def _import_rows(self, rows, source):
        rows = iter(rows)
        header = next(rows, None)
        if header is None:
            raise ValueError("导入文件为空。")
        labels = [str(item or "").strip().lower() for item in header]
        pi = next((i for i, v in enumerate(labels) if v in ("手机号","手机号码","phone","mobile","电话")), None)
        ni = next((i for i, v in enumerate(labels) if v in ("姓名","名称","name","客户姓名")), None)
        if pi is None:
            raise ValueError("首行需要包含“手机号”或“phone”列。")
        counts = {"added": 0, "duplicate": 0, "invalid": 0}
        at = _now()
        with self._db(write=True) as db:
            for row in rows:
                if not any(v is not None and str(v).strip() for v in row):
                    continue
                phone = normalize_phone(row[pi] if pi < len(row) else None)
                if phone is None:
                    counts["invalid"] += 1
                    continue
                name = str(row[ni] or "").strip() if ni is not None and ni < len(row) else ""
                inserted = db.execute(
                    "INSERT INTO contacts(name,phone,source,created_at) VALUES(?,?,?,?) "
                    "ON CONFLICT(phone) DO NOTHING", (name, phone, source, at)
                ).rowcount
                counts["added" if inserted else "duplicate"] += 1
        return counts

    def contacts(self, search=""):
        search = str(search).strip()
        with self._db() as db:
            rows = db.execute(
                "SELECT * FROM contacts WHERE instr(name,?)>0 OR instr(phone,?)>0 ORDER BY id",
                (search, search)
            )
            return [dict(r) for r in rows]

    def search_contacts(self, keyword="", day="", permission="", status=""):
        """List notice cases separately alongside each customer's latest product task."""
        if not all(isinstance(value, str) for value in (keyword, day, permission, status)):
            raise ValueError("搜索条件格式不正确。")
        if permission not in ("", "pending", "allowed", "blocked") or status not in ("", "queued", "active", "done"):
            raise ValueError("请选择有效的联系许可和名单状态。")
        if day:
            try:
                if date.fromisoformat(day).isoformat() != day:
                    raise ValueError
            except ValueError:
                raise ValueError("排期请使用 YYYY-MM-DD。") from None
            join_queue = "JOIN daily_queue q ON q.contact_id=c.id AND q.day=:day"
        else:
            # An undialed customer can appear on lists for more than one day.
            join_queue = """LEFT JOIN daily_queue q ON q.contact_id=c.id AND (q.purpose='notice' OR q.article_id IS NOT NULL OR q.id=(
                SELECT latest.id FROM daily_queue latest
                WHERE latest.contact_id=c.id AND latest.purpose='product' AND latest.article_id IS NULL ORDER BY latest.day DESC LIMIT 1
            ))"""
        params = {"keyword": keyword.strip(), "day": day, "permission": permission, "status": status}
        with self._db() as db:
            rows = db.execute(f"""
                SELECT c.id, c.name, c.phone, c.permission, c.evidence,
                       q.id AS queue_id, q.day AS scheduled_day, q.status AS queue_status,
                       q.purpose,q.notice_code,q.case_ref,q.params_json,q.article_id,q.article_version,
                       COALESCE((SELECT n.name FROM calls a JOIN notice_receipts n ON n.call_id=a.id WHERE a.queue_id=q.id),
                           (SELECT v.name FROM notice_versions v WHERE v.code=q.notice_code ORDER BY version DESC LIMIT 1)) AS notice_name
                FROM contacts c {join_queue}
                WHERE (instr(c.name,:keyword)>0 OR instr(c.phone,:keyword)>0)
                  AND (:permission='' OR c.permission=:permission)
                  AND (:status='' OR q.status=:status)
                ORDER BY c.id,q.day DESC,q.id
            """, params)
            return [dict(row) for row in rows]

    @staticmethod
    def _log(db, kind, message, call_id=None, contact_id=None):
        db.execute("INSERT INTO running_log(at,kind,message,call_id,contact_id) VALUES(?,?,?,?,?)",
                   (_now(), kind, message, call_id, contact_id))

    def log(self, kind, message, call_id=None, contact_id=None):
        """Messages are supplied by the business operation; never log customer speech or secrets."""
        with self._db(write=True) as db:
            self._log(db,kind,message,call_id,contact_id)

    def today_activity(self, day=None):
        day=day or _today()
        until=(date.fromisoformat(day)+timedelta(days=1)).isoformat()
        with self._db() as db:
            stats=dict(db.execute("""SELECT COUNT(*) AS total,
                COUNT(connected_at) AS connected, COUNT(CASE WHEN outcome='no_answer' THEN 1 END) AS no_answer,
                COUNT(CASE WHEN converted=1 THEN 1 END) AS converted,
                COUNT(CASE WHEN outcome='remote_hangup' THEN 1 END) AS remote_hangup
                FROM calls WHERE dialed_at>=? AND dialed_at<?""",(day,until)).fetchone())
            logs=[dict(r) for r in db.execute("""SELECT id,at,kind,message,call_id,contact_id FROM running_log
                WHERE at>=? AND at<? ORDER BY id DESC LIMIT 240""",(day,until))]
        stats['success_rate']=round(100*stats['connected']/stats['total'],1) if stats['total'] else 0
        return stats,logs

    def set_permission(self, contact_id, permission, evidence=""):
        evidence = str(evidence or "").strip()
        if permission not in ("pending","allowed","blocked"):
            raise ValueError("授权状态无效。")
        if permission == "allowed" and not evidence:
            raise ValueError("请填写同意接收本次产品营销电话的依据及来源。")
        with self._db(write=True) as db:
            self._permission(db, contact_id, permission, evidence, _now())

    @staticmethod
    def _permission(db, contact_id, permission, evidence, at):
        changed = db.execute(
            "UPDATE contacts SET permission=?, evidence=?, permission_updated_at=? WHERE id=?",
            (permission, evidence, at, contact_id)
        ).rowcount
        if not changed:
            raise ValueError("联系人不存在。")
        db.execute("INSERT INTO permissions_history(contact_id,permission,evidence,changed_at) VALUES(?,?,?,?)",
                   (contact_id, permission, evidence, at))
        if permission != "allowed":
            db.execute("DELETE FROM daily_queue WHERE contact_id=? AND status='queued'", (contact_id,))

    def make_queue(self, limit=300):
        limit = min(300, max(0, int(limit)))
        day = _today()
        with self._db(write=True) as db:
            existing = db.execute("SELECT count(DISTINCT contact_id) FROM daily_queue WHERE day=?", (day,)).fetchone()[0]
            eligibility = """c.permission='allowed' AND trim(c.evidence)<>''
                AND NOT EXISTS (SELECT 1 FROM daily_queue q WHERE q.day=:day AND q.contact_id=c.id AND q.purpose='product' AND q.article_id IS NULL)
                AND NOT EXISTS (SELECT 1 FROM calls a JOIN daily_queue old ON old.id=a.queue_id
                    WHERE a.contact_id=c.id AND a.purpose='product' AND old.article_id IS NULL)"""
            same_day = "EXISTS(SELECT 1 FROM daily_queue q WHERE q.day=:day AND q.contact_id=c.id)"
            same = db.execute(f"""INSERT INTO daily_queue(day,contact_id,status)
                SELECT :day,c.id,'queued' FROM contacts c WHERE {eligibility} AND {same_day}""",{'day':day}).rowcount if limit else 0
            result = db.execute(f"""
                INSERT INTO daily_queue(day,contact_id,status)
                SELECT :day,c.id,'queued' FROM contacts c WHERE {eligibility} AND NOT {same_day}
                ORDER BY c.id LIMIT :remaining
            """, {'day':day,'remaining':max(0,limit-existing)})
            return same + result.rowcount

    def queue(self):
        with self._db() as db:
            rows = db.execute("""
                SELECT q.*,c.name,c.phone FROM daily_queue q JOIN contacts c ON c.id=q.contact_id
                WHERE q.day=? ORDER BY q.id
            """, (_today(),))
            return [dict(r) for r in rows]

    def start_call(self, queue_id, *, scope_checked=False, revision=None, voice=(None,None,None),
                   inference_provider='openai', audio_transport='local',expected_number=None,expected_target=None,cancellation=None,article_demo=False):
        with self._db(write=True) as db:
            if db.execute("SELECT 1 FROM calls WHERE outcome='active'").fetchone():
                raise ValueError("已有进行中的通话，请先登记结果。")
            q = db.execute("""
                SELECT q.contact_id,q.purpose,q.article_id,q.article_version,c.phone FROM daily_queue q JOIN contacts c ON c.id=q.contact_id
                WHERE q.id=? AND q.day=? AND q.status='queued' AND c.permission='allowed'
                    AND trim(c.evidence)<>'' AND (q.article_id IS NOT NULL OR q.purpose='notice' OR NOT EXISTS (
                        SELECT 1 FROM calls a JOIN daily_queue old ON old.id=a.queue_id
                        WHERE a.contact_id=c.id AND a.purpose='product' AND old.article_id IS NULL))
            """,(queue_id,_today())).fetchone()
            if not q:
                raise ValueError("该任务已处理、已到期或客户尚未同意营销电话。")
            if expected_number is not None and q['phone']!=expected_number:
                raise ValueError('任务号码已变化，请重新核对。')
            if expected_target and (q['contact_id'],q['phone'],q['purpose'])!=expected_target:
                raise ValueError('本批任务对象发生变化，请重新审阅名单。')
            at=_now()
            article = None
            if q['article_id'] is not None:
                from article_runs import current_task
                if not expected_target or not current_task(db,queue_id,revision):
                    raise ValueError('文章或客户资料已变化，请重新检查文章批次。')
                article=db.execute('SELECT title,source,body FROM article_versions WHERE article_id=? AND version=?',
                                   (q['article_id'],q['article_version'])).fetchone()
            if q['purpose']=='notice':
                if scope_checked is not True:raise ValueError('请先核实现有许可覆盖该通知事项。')
                from notices import task_preview, signature, dump
                if article:
                    notice=dict(code='article-'+str(q['article_id']),version=q['article_version'],name=article['title'],
                                source=article['source'],body=article['body'],faqs={})
                    notice_signature=revision
                else:
                    notice=task_preview(db,queue_id)
                    notice_signature=signature(notice)
                    if revision is not None and notice_signature!=revision:
                        raise ValueError('通知或客户字段已经更新，请重新核对拨前预览。')
            call_id = db.execute('''INSERT INTO calls(queue_id,contact_id,started_at,purpose,voice_id,voice_provider,voice_reference,inference_provider,audio_transport)
                                 VALUES(?,?,?,?,?,?,?,?,?)''',(queue_id,q['contact_id'],at,q['purpose'],*voice,inference_provider,audio_transport)).lastrowid
            if q['purpose']=='notice':
                db.execute('''INSERT INTO notice_receipts(call_id,code,version,name,source,body,faqs,signature,scope_checked_at)
                    VALUES(?,?,?,?,?,?,?,?,?)''',(call_id,notice['code'],notice['version'],notice['name'],notice['source'],
                    notice['body'],dump(notice['faqs']),notice_signature,at))
            db.execute("UPDATE daily_queue SET status='active' WHERE id=?", (queue_id,))
            self._log(db,"call","开始准备本次联系。",call_id,q["contact_id"])
            if expected_target:self._log(db,'call','已准备文章模拟通话。' if article_demo else '按坐席启动的无人值守批次拨打。',call_id,q['contact_id'])
            if cancellation is not None and cancellation.is_set():raise ValueError('无人值守已停止。')
            return call_id

    @classmethod
    def _mark(cls, db, call, connected=False):
        now=_now()
        if not call["dialed_at"]:
            db.execute("UPDATE calls SET dialed_at=? WHERE id=?", (now,call["id"]))
            cls._log(db,"call","已确认拨出。",call["id"],call["contact_id"])
        if connected and not call["connected_at"]:
            db.execute("UPDATE calls SET connected_at=? WHERE id=?", (now,call["id"]))
            cls._log(db,"call","已确认接通。",call["id"],call["contact_id"])

    def mark_call(self, call_id, connected=False):
        with self._db(write=True) as db:
            call=db.execute("SELECT * FROM calls WHERE id=? AND outcome='active'",(call_id,)).fetchone()
            if not call: raise ValueError("当前通话已经结束。")
            self._mark(db,call,connected)
            if connected:
                db.execute('UPDATE calls SET seat_confirmed_connection_at=COALESCE(seat_confirmed_connection_at,?) WHERE id=?',(_now(),call_id))

    def mark_phone(self,call_id,state,cause=''):
        with self._db(write=True) as db:
            call=db.execute("SELECT * FROM calls WHERE id=? AND outcome='active' AND phone_ended_at IS NULL",(call_id,)).fetchone()
            if not call:return
            if state in ('dialing','ringing','active'):
                self._mark(db,call,state=='active')
                if state=='active':
                    db.execute('UPDATE calls SET phone_connected_at=COALESCE(phone_connected_at,?) WHERE id=?',(_now(),call_id))
            elif state=='disconnected':
                db.execute('UPDATE calls SET phone_ended_at=?,phone_disconnect_cause=? WHERE id=?',(_now(),cause,call_id))

    @staticmethod
    def check_result(call, outcome, converted=False, connected=None):
        if outcome not in ("connected","remote_hangup","no_answer","busy","declined","failed","interrupted"):
            raise ValueError("请选择实际通话结果。")
        if type(converted) is not bool or (connected is not None and type(connected) is not bool):
            raise ValueError("请核对接通及成交选项。")
        answered=bool(call["connected_at"] or connected or outcome in ("connected","remote_hangup"))
        if answered and outcome in ("no_answer","busy","failed"):
            raise ValueError("已接通的电话不能登记为未接听、忙线或拨号失败。")
        if answered and connected is False:
            raise ValueError("接通状态与实际结果冲突。")
        if converted and not answered:
            raise ValueError("请先确认客户已接通，再登记成交。")
        if converted and call['purpose']=='notice':
            raise ValueError('通知通话不能登记成交。')
        return answered

    @staticmethod
    def check_notice_result(call,notice_result,answered):
        if notice_result is not None and not isinstance(notice_result,dict):raise ValueError('通知处理结果无效。')
        if call['purpose']!='notice' and notice_result:raise ValueError('只有通知通话可登记收悉。')
        selected=notice_result or {}
        action=selected.get('action','keep'); quote=str(selected.get('quote') or '').strip()
        if action not in ('keep','confirm','follow_up'):raise ValueError('请选择有效的通知结果。')
        if action=='confirm' and (not answered or not quote or len(quote)>500):
            raise ValueError('确认收悉需要真实接通及坐席核实的客户答复。')
        return action,quote

    @staticmethod
    def _record_notice_result(db, call_id, action, quote, follow_up):
        db.execute('''UPDATE notice_receipts SET confirmed_at=?,confirmed_quote=?,follow_up=? WHERE call_id=?''',
                   (_now() if action=='confirm' else None,quote if action=='confirm' else '',int(follow_up),call_id))

    def confirm_sale(self,call_id):
        with self._db(write=True) as db:
            call=db.execute("""SELECT contact_id,converted FROM calls WHERE id=? AND purpose='product'
                               AND connected_at IS NOT NULL AND ended_at IS NOT NULL AND outcome<>'active'""",(call_id,)).fetchone()
            if not call:raise ValueError('请选择已接通且已结束的产品推荐记录。')
            if not call['converted']:
                db.execute('UPDATE calls SET converted=1 WHERE id=?',(call_id,))
                self._log(db,'sale','坐席已在通话记录中核实成交。',call_id,call['contact_id'])

    def review_notice(self,call_id,notice_result):
        with self._db(write=True) as db:
            call=db.execute("SELECT a.* FROM calls a JOIN notice_receipts n ON n.call_id=a.id WHERE a.id=? AND a.outcome<>'active' AND n.body<>''",
                            (call_id,)).fetchone()
            if not call:raise ValueError('请选择已结束且保留通知内容的记录。')
            action,quote=self.check_notice_result(call,notice_result,bool(call['connected_at']))
            if action=='keep':return
            self._record_notice_result(db,call_id,action,quote,action=='follow_up')
            self._log(db,'notice','坐席已核对通知结果。',call_id,call['contact_id'])

    def finish_call(self, call_id, outcome, converted=False, connected=None, notice_result=None):
        with self._db(write=True) as db:
            call = db.execute("SELECT * FROM calls WHERE id=? AND outcome='active'", (call_id,)).fetchone()
            if not call:
                raise ValueError("这次通话已经结束或不存在。")
            answered=self.check_result(call,outcome,converted,connected)
            action,quote=self.check_notice_result(call,notice_result,answered)
            if call['purpose']=='notice':
                self._record_notice_result(db,call_id,action,quote,action=='follow_up' or (action!='confirm' and outcome!='connected'))
            if answered or outcome in ('no_answer','busy'):
                self._mark(db,call,answered)
            at = _now()
            db.execute("UPDATE calls SET ended_at=?,outcome=?,converted=? WHERE id=?", (at,outcome,int(converted),call_id))
            db.execute("UPDATE daily_queue SET status='done' WHERE id=?", (call["queue_id"],))
            if outcome == "declined":
                self._permission(db, call["contact_id"], "blocked", "本次通话明确拒绝营销联系", at)
            labels={'connected':'接通并结束','remote_hangup':'接通后客户提前挂断','no_answer':'未接听','busy':'忙线','declined':'停止后续营销','failed':'拨号失败','interrupted':'中途停止'}
            self._log(db,"call",f"已登记通话结果：{labels[outcome]}。",call_id,call["contact_id"])
            if converted:
                self._log(db,"sale","坐席已确认本次成交。",call_id,call["contact_id"])

    def recover_interrupted(self):
        """An explicit user reconciliation after an unclean shutdown."""
        with self._db(write=True) as db:
            db.execute("UPDATE notice_receipts SET follow_up=1 WHERE call_id IN (SELECT id FROM calls WHERE outcome='active')")
            db.execute("UPDATE daily_queue SET status='done' WHERE id IN "
                       "(SELECT queue_id FROM calls WHERE outcome='active')")
            return db.execute("UPDATE calls SET ended_at=?,outcome='interrupted' WHERE outcome='active'",
                              (_now(),)).rowcount

    @staticmethod
    def _call_row(row):
        if row is None:
            raise ValueError("通话记录不存在。")
        result = dict(row)
        result["analysis"] = json.loads(result["analysis"])
        return result

    def calls(self):
        with self._db() as db:
            rows = db.execute("SELECT a.*,c.name,c.phone FROM calls a JOIN contacts c ON c.id=a.contact_id ORDER BY a.id DESC")
            return [self._call_row(r) for r in rows]

    def get_call(self, call_id):
        with self._db() as db:
            return self._call_row(db.execute("SELECT a.*,c.name,c.phone FROM calls a JOIN contacts c ON c.id=a.contact_id WHERE a.id=?", (call_id,)).fetchone())

    def can_stream(self,call_id,contact_id):
        with self._db() as db:
            return db.execute('''SELECT 1 FROM calls a JOIN contacts c ON c.id=a.contact_id
                WHERE a.id=? AND c.id=? AND a.outcome='active' AND a.phone_ended_at IS NULL AND a.recording_consent=1
                AND c.permission='allowed' AND c.evidence<>'' ''',(call_id,contact_id)).fetchone() is not None

    def may_ask_consent(self,call_id):
        with self._db() as db:
            return bool(db.execute("""SELECT 1 FROM calls a JOIN contacts c ON c.id=a.contact_id
                WHERE a.id=? AND a.outcome='active' AND a.phone_connected_at IS NOT NULL AND a.phone_ended_at IS NULL
                AND c.permission='allowed' AND trim(c.evidence)<>''""",(call_id,)).fetchone())

    def set_recording_consent(self, call_id, *, sdk_authorized=False, fish_authorized=False,
                              sdk_provider='openai', rtc_authorized=False, ark_analysis_authorized=False, verbal=None):
        with self._db(write=True) as db:
            call=db.execute("SELECT * FROM calls WHERE id=? AND outcome='active'",(call_id,)).fetchone()
            if not call or call['phone_ended_at']: raise ValueError("只能为进行中的通话登记录音同意。")
            if verbal:
                if not call['phone_connected_at']:raise ValueError('缺少手机接通事件。')
                if not db.execute("SELECT 1 FROM contacts WHERE id=? AND permission='allowed' AND trim(evidence)<>''",(call['contact_id'],)).fetchone():
                    raise ValueError('本客户的联系许可已经变化。')
                prompt,quote,record,post=verbal
                db.execute('UPDATE calls SET automated_consent_prompt=?,automated_consent_quote=?,automated_record=?,automated_post=? WHERE id=?',
                           (prompt,quote,int(record),int(post),call_id))
            if sdk_authorized and sdk_provider!=call['inference_provider']:
                raise ValueError('模型授权与本通选定的服务商不符。')
            if rtc_authorized and call['audio_transport']!='rtc':
                raise ValueError('本通未选择火山 RTC。')
            if ark_analysis_authorized and call['inference_provider']!='ark':
                raise ValueError('本通未选择方舟文字分析。')
            if (sdk_authorized or fish_authorized or rtc_authorized or ark_analysis_authorized) and not (call['seat_confirmed_connection_at'] or call['phone_connected_at']):
                raise ValueError('请先在手机核对并确认接通，再登记本通单通自动授权。')
            self._mark(db,call,True)
            changed = db.execute("UPDATE calls SET recording_consent=1,recording_consent_at=COALESCE(recording_consent_at,?) "
                                 "WHERE id=? AND outcome='active'", (_now(),call_id)).rowcount
            if not changed:
                raise ValueError("只能为进行中的通话登记录音同意。")
            if sdk_authorized:
                db.execute('UPDATE calls SET sdk_consent_at=COALESCE(sdk_consent_at,?) WHERE id=?',(_now(),call_id))
            if fish_authorized and call['voice_provider']=='fish':
                db.execute('UPDATE calls SET fish_consent_at=COALESCE(fish_consent_at,?) WHERE id=?',(_now(),call_id))
            if rtc_authorized:
                db.execute('UPDATE calls SET rtc_consent_at=COALESCE(rtc_consent_at,?) WHERE id=?',(_now(),call_id))
            if ark_analysis_authorized:
                db.execute('UPDATE calls SET ark_analysis_consent_at=COALESCE(ark_analysis_consent_at,?) WHERE id=?',(_now(),call_id))

    def attach_recording(self, call_id, path):
        path = Path(path).resolve(strict=True)
        if not path.is_file():
            raise ValueError("请选择已保存的录音文件。")
        with self._db(write=True) as db:
            if not db.execute("UPDATE calls SET recording=? WHERE id=? AND recording_consent=1 AND COALESCE(automated_record,1)=1",
                              (str(path), call_id)).rowcount:
                raise ValueError("需要先登记本次通话录音同意。")

    def revoke_recording_consent(self, call_id):
        with self._db(write=True) as db:
            changed = db.execute("UPDATE calls SET recording_consent=0,sdk_consent_at=NULL,fish_consent_at=NULL,rtc_consent_at=NULL,ark_analysis_consent_at=NULL,automated_consent_quote=NULL,automated_consent_prompt=NULL,recording='',transcript='',analysis='{}',analysis_updated_at=NULL WHERE id=? AND outcome='active'", (call_id,)).rowcount
            if not changed:
                raise ValueError('请选择正在处理的通话。')
            db.execute('DELETE FROM call_facts WHERE call_id=?', (call_id,))

    def save_transcript(self, call_id, text):
        if not isinstance(text, str):
            raise ValueError("转写内容应为文字。")
        with self._db(write=True) as db:
            call = db.execute("SELECT transcript FROM calls WHERE id=?", (call_id,)).fetchone()
            if call is None:
                raise ValueError("通话记录不存在。")
            if call["transcript"] != text:
                db.execute("UPDATE calls SET transcript=?,analysis='{}',analysis_updated_at=NULL WHERE id=?", (text,call_id))
                db.execute("DELETE FROM call_facts WHERE call_id=?", (call_id,))

    def save_analysis(self, call_id, data):
        if not isinstance(data, dict):
            raise ValueError("分析结果应为结构化字段。")
        def dumps(value):
            return json.dumps(value, ensure_ascii=False, allow_nan=False)
        with self._db(write=True) as db:
            if not db.execute("UPDATE calls SET analysis=?,analysis_updated_at=? WHERE id=?",
                              (dumps(data),_now(),call_id)).rowcount:
                raise ValueError("通话记录不存在。")
            db.execute("DELETE FROM call_facts WHERE call_id=?", (call_id,))
            db.executemany("INSERT INTO call_facts(call_id,field,value_json) VALUES(?,?,?)",
                           [(call_id,k,dumps(v)) for k,v in data.items()])

    def delete_call_data(self, call_id):
        """Detach media and erase text and extracted fields, preserving the call audit."""
        with self._db(write=True) as db:
            row = db.execute("SELECT recording,outcome FROM calls WHERE id=?", (call_id,)).fetchone()
            if row is None:
                raise ValueError("通话记录不存在。")
            if row["outcome"] == "active":
                raise ValueError("请先结束通话，再清理录音和分析资料。")
            db.execute("UPDATE calls SET recording='',transcript='',analysis='{}',analysis_updated_at=NULL,automated_consent_quote=NULL,automated_consent_prompt=NULL WHERE id=?", (call_id,))
            db.execute("DELETE FROM call_facts WHERE call_id=?", (call_id,))
            return row["recording"] or None
