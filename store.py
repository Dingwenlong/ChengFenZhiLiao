"""Local records and a single-line outbound queue. No outbound network calls."""
from __future__ import annotations

import contact_permissions as permissions
import csv
import io
import json
import os
import re
import sqlite3
import tempfile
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


_QUEUE_COLUMNS = """
    id INTEGER PRIMARY KEY, day TEXT NOT NULL,
    contact_id INTEGER NOT NULL REFERENCES contacts(id),
    status TEXT NOT NULL CHECK(status IN ('queued','active','done')),
    purpose TEXT NOT NULL DEFAULT 'product' CHECK(purpose IN ('product','notice')),
    params_json TEXT NOT NULL DEFAULT '{}',
    article_id INTEGER, article_version INTEGER, article_batch_id INTEGER, article_basis TEXT
"""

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
CREATE TABLE IF NOT EXISTS daily_queue (""" + _QUEUE_COLUMNS + """);
CREATE INDEX IF NOT EXISTS queue_by_contact_day ON daily_queue(contact_id,day);
CREATE TABLE IF NOT EXISTS calls (
    id INTEGER PRIMARY KEY, queue_id INTEGER UNIQUE NOT NULL REFERENCES daily_queue(id),
    contact_id INTEGER NOT NULL REFERENCES contacts(id), started_at TEXT NOT NULL,
    ended_at TEXT, outcome TEXT NOT NULL DEFAULT 'active',
    recording_consent INTEGER NOT NULL DEFAULT 0, recording_consent_at TEXT,
    recording TEXT NOT NULL DEFAULT '', transcript TEXT NOT NULL DEFAULT '',
    analysis TEXT NOT NULL DEFAULT '{}', analysis_updated_at TEXT
);
CREATE INDEX IF NOT EXISTS calls_by_contact ON calls(contact_id);
CREATE TABLE IF NOT EXISTS articles (
           id INTEGER PRIMARY KEY, current_version INTEGER NOT NULL,
           enabled INTEGER NOT NULL CHECK(enabled IN (0,1)), updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS article_versions (
           article_id INTEGER NOT NULL REFERENCES articles(id), version INTEGER NOT NULL,
           title TEXT NOT NULL, body TEXT NOT NULL, purpose TEXT NOT NULL CHECK(purpose IN ('product','notice')),
           source TEXT NOT NULL, fields TEXT NOT NULL, created_at TEXT NOT NULL,
           PRIMARY KEY (article_id,version));
CREATE TABLE IF NOT EXISTS article_receipts (
    call_id INTEGER PRIMARY KEY REFERENCES calls(id), scope_checked_at TEXT NOT NULL,
    suggested_quote TEXT NOT NULL DEFAULT '', confirmed_at TEXT,
    confirmed_quote TEXT NOT NULL DEFAULT '', follow_up INTEGER NOT NULL DEFAULT 0,
    played_at TEXT, manual_delivery_at TEXT, delivery_mode TEXT NOT NULL DEFAULT 'legacy'
);
CREATE TABLE IF NOT EXISTS article_workspace (
    id INTEGER PRIMARY KEY CHECK(id=1), historical_call_limit INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS pending_recording_deletions (
    call_id INTEGER NOT NULL REFERENCES calls(id), path TEXT NOT NULL, PRIMARY KEY(call_id,path)
);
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
CREATE INDEX IF NOT EXISTS running_log_by_call ON running_log(call_id);
CREATE INDEX IF NOT EXISTS permission_history_by_contact ON permissions_history(contact_id);
"""


@contextmanager
def open_db(path, write=False):
    with closing(sqlite3.connect(path, timeout=8, isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA synchronous=NORMAL")
        db.execute("PRAGMA foreign_keys=ON")
        if write:
            db.execute("BEGIN IMMEDIATE")
        with db:
            yield db


class Store:
    """Each action is atomic. Instances can be used from multiple UI threads."""

    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path, self.historical_call_limit = self._open_workspace()
        with self._db(write=True) as db:
            permissions.initialize(db)

    def _open_workspace(self):
        original = self.root / 'calls.sqlite3'
        upgraded = self.root / 'calls-articles.sqlite3'
        # Each filename is published only after its complete database is closed.
        # Other app instances may discover a published workspace at any point.
        path = upgraded if upgraded.exists() else original
        source = None
        if path.exists():
            uri = path.resolve().as_uri() + '?mode=ro'
            source = sqlite3.connect(uri, uri=True, timeout=8)
        try:
            if source is not None:
                has_marker = source.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='article_workspace'").fetchone()
                marker = source.execute('SELECT historical_call_limit FROM article_workspace WHERE id=1').fetchone() if has_marker else None
                if marker:
                    # Only a marked workspace can be updated in place. Recheck under the
                    # write lock in case another instance upgraded the same workspace.
                    has_consent = "SELECT 1 FROM pragma_table_info('calls') WHERE name='gemini_consent_at'"
                    if not source.execute(has_consent).fetchone():
                        with open_db(path, write=True) as db:
                            if not db.execute(has_consent).fetchone():
                                db.execute('ALTER TABLE calls ADD COLUMN gemini_consent_at TEXT')
                    return path, marker[0]
                if path == upgraded:
                    raise ValueError('文章工作库标识无效，请核对数据目录。')
            destination = upgraded if source is not None else original
            # Use SQLite backup so committed pages in the source WAL are included.
            # Never run migrations, recovery, or journal-mode changes on the source.
            with tempfile.TemporaryDirectory(prefix='.article-db-', dir=self.root) as directory:
                staged = Path(directory) / 'workspace.sqlite3'
                with closing(sqlite3.connect(staged, isolation_level=None)) as db:
                    db.row_factory = sqlite3.Row
                    if source is not None:
                        source.backup(db)
                    limit = self._initialize(db, historical=source is not None)
                    # Set WAL once, before concurrent readers and writers can open it.
                    db.execute('PRAGMA journal_mode=WAL')
                try:
                    if os.name == 'nt':
                        staged.rename(destination)  # Windows rename never replaces an existing file.
                    else:
                        os.link(staged, destination)
                except FileExistsError:
                    # A second process finished preparing the same database.
                    return self._open_workspace()
            return destination, limit
        finally:
            if source is not None:
                source.close()

    @staticmethod
    def _initialize(db, historical):
        # This connection only ever addresses a private, unpublished database.
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        limit = db.execute('SELECT coalesce(max(id),0) FROM calls').fetchone()[0] if 'calls' in tables else 0
        if historical and 'daily_queue' in tables:
            db.execute('PRAGMA foreign_keys=OFF')
            # Keep the old queue IDs referenced by calls. New article tasks can
            # share a day and have no dependency on notification-template codes.
            cols = {r['name'] for r in db.execute('PRAGMA table_info(daily_queue)')}
            archive = [col for col in ('case_ref','notice_code') if col in cols]
            extra = ''.join(", " + col + " TEXT NOT NULL DEFAULT ''" for col in archive)
            db.execute('CREATE TABLE article_queue_upgrade (' + _QUEUE_COLUMNS + extra + ')')
            common = [r['name'] for r in db.execute('PRAGMA table_info(article_queue_upgrade)') if r['name'] in cols]
            names = ','.join(common)
            db.execute(f'INSERT INTO article_queue_upgrade ({names}) SELECT {names} FROM daily_queue')
            # These previous triggers write to retired tables on every call update.
            for trigger in ('clear_article_details','clear_notice_details','sdk_turns_wipe',
                            'product_reply_wipe','approved_reply_log_wipe'):
                db.execute('DROP TRIGGER IF EXISTS '+trigger)
            db.execute('DROP TABLE daily_queue')
            db.execute('ALTER TABLE article_queue_upgrade RENAME TO daily_queue')
            db.execute('DROP INDEX IF EXISTS only_one_active')
        db.executescript(_SCHEMA)
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN IMMEDIATE')
        with db:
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
            if 'article_consent_at' not in columns:
                db.execute('ALTER TABLE calls ADD COLUMN article_consent_at TEXT')
                if historical and 'sdk_consent_at' in columns:
                    db.execute('''UPDATE calls SET article_consent_at=sdk_consent_at WHERE sdk_consent_at IS NOT NULL
                                  AND queue_id IN (SELECT id FROM daily_queue WHERE article_id IS NOT NULL)''')
            if 'seat_confirmed_connection_at' not in columns:
                db.execute('ALTER TABLE calls ADD COLUMN seat_confirmed_connection_at TEXT')
            if 'purpose' not in columns:
                db.execute("ALTER TABLE calls ADD COLUMN purpose TEXT NOT NULL DEFAULT 'product'")
            for column in ('automated_record','automated_post'):
                if column not in columns:db.execute(f'ALTER TABLE calls ADD COLUMN {column} INTEGER')
            for column in ('voice_id','voice_provider','voice_reference','fish_consent_at','rtc_consent_at','ark_analysis_consent_at','gemini_consent_at',
                           'phone_connected_at','phone_ended_at','phone_disconnect_cause','automated_consent_quote','automated_consent_prompt'):
                if column not in columns:
                    db.execute(f'ALTER TABLE calls ADD COLUMN {column} TEXT')
            if 'inference_provider' not in columns:
                db.execute("ALTER TABLE calls ADD COLUMN inference_provider TEXT NOT NULL DEFAULT 'ark'")
                if limit:
                    db.execute("UPDATE calls SET inference_provider='openai' WHERE id<=?",(limit,))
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
            db.execute("CREATE INDEX IF NOT EXISTS calls_by_contact_purpose ON calls(contact_id,purpose)")
            db.execute("""CREATE INDEX IF NOT EXISTS queue_by_contact_article
                          ON daily_queue(contact_id,purpose,article_id,day)""")

            db.execute("CREATE INDEX IF NOT EXISTS queue_day ON daily_queue(day,contact_id)")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS queue_article_day ON daily_queue(day,contact_id,article_id)
                          WHERE article_id IS NOT NULL""")
            db.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS only_one_active ON calls(outcome) WHERE outcome='active' AND id>{limit}")
            receipt_columns = {r['name'] for r in db.execute('PRAGMA table_info(article_receipts)')}
            for field, kind in (('played_at','TEXT'), ('manual_delivery_at','TEXT'),
                                ('delivery_mode',"TEXT NOT NULL DEFAULT 'legacy'")):
                if field not in receipt_columns:
                    db.execute(f'ALTER TABLE article_receipts ADD COLUMN {field} {kind}')
            if historical and 'notice_receipts' in tables:
                fields = ('scope_checked_at','suggested_quote','confirmed_at','confirmed_quote','follow_up')
                available = {r['name'] for r in db.execute('PRAGMA table_info(notice_receipts)')}
                defaults = ("c.started_at","''","NULL","''","0")
                if 'call_id' in available:
                    values = ','.join('n.'+field if field in available else default for field,default in zip(fields,defaults))
                    db.execute(f"""INSERT OR IGNORE INTO article_receipts(call_id,{','.join(fields)})
                        SELECT c.id,{values} FROM calls c JOIN daily_queue q ON q.id=c.queue_id
                        JOIN notice_receipts n ON n.call_id=c.id WHERE q.article_id IS NOT NULL AND c.purpose='notice'""")
            # Import defaults apply to new numbers only. Keep existing pending
            # and blocked decisions from the original customer database.
            db.execute('INSERT OR REPLACE INTO article_workspace(id,historical_call_limit) VALUES(1,?)',(limit,))
        return limit

    def _require_editable(self, call_id):
        if call_id <= self.historical_call_limit:
            raise ValueError('历史通话记录仅供查阅。')

    def _db(self, write=False):
        return open_db(self.path, write)

    def import_file(self, path):
        with self.contact_rows(path) as rows:
            return self._import_rows(rows, Path(path).name)

    @staticmethod
    @contextmanager
    def contact_rows(path):
        path = Path(path)
        if path.suffix.lower() == ".xlsx":
            try:
                from openpyxl import load_workbook
            except ImportError as exc:
                raise ValueError("这台电脑暂不支持 XLSX，请另存为 CSV。") from exc
            book = load_workbook(path, read_only=True, data_only=True)
            try:
                yield book.active.values
            finally:
                book.close()
            return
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
        yield csv.reader(io.StringIO(text, newline=""), strict=True)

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
                inserted = permissions.import_contact(db,name,phone,source,at)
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
        """List contacts with their article tasks, including unscheduled contacts."""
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
        params = {"keyword": keyword.strip(), "day": day, "permission": permission, "status": status}
        with self._db() as db:
            rows = db.execute("""
                SELECT c.id, c.name, c.phone, c.permission, c.evidence, c.contact_scope,
                       q.id AS queue_id, q.day AS scheduled_day, q.status AS queue_status,
                       q.purpose,q.article_id,q.article_version,v.title AS article_title
                FROM contacts c LEFT JOIN daily_queue q ON q.contact_id=c.id
                  AND q.article_id IS NOT NULL AND (:day='' OR q.day=:day)
                LEFT JOIN article_versions v ON v.article_id=q.article_id AND v.version=q.article_version
                WHERE (instr(c.name,:keyword)>0 OR instr(c.phone,:keyword)>0)
                  AND (:day='' OR q.id IS NOT NULL)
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

    def set_permission(self, contact_id, permission, evidence="", scope=""):
        with self._db(write=True) as db:
            permissions.register(db,contact_id,permission,evidence,_now(),scope)

    def grant_contacts(self, contact_ids, scope, evidence, verified):
        with self._db(write=True) as db:
            return permissions.grant_pending(db,contact_ids,scope,evidence,_now(),verified)

    def queue(self):
        with self._db() as db:
            rows = db.execute("""
                SELECT q.*,c.name,c.phone FROM daily_queue q JOIN contacts c ON c.id=q.contact_id
                WHERE q.day=? AND q.article_id IS NOT NULL ORDER BY q.id
            """, (_today(),))
            return [dict(r) for r in rows]

    def start_call(self, queue_id, *, scope_checked=False, revision=None, voice=(None,None,None),
                   inference_provider='ark', audio_transport='local',expected_number=None,expected_target=None,cancellation=None,article_demo=False):
        with self._db(write=True) as db:
            if self.dispatch_review(db):
                raise ValueError("上次拨号待核实，请先核对手机记录。")
            if db.execute("SELECT 1 FROM calls WHERE outcome='active' AND id>?", (self.historical_call_limit,)).fetchone():
                raise ValueError("已有进行中的通话，请先登记结果。")
            q = db.execute("""
                SELECT q.contact_id,q.purpose,q.article_id,q.article_version,c.phone FROM daily_queue q JOIN contacts c ON c.id=q.contact_id
                WHERE q.id=? AND q.day=? AND q.status='queued' AND c.permission='allowed'
                    AND q.article_id IS NOT NULL
            """,(queue_id,_today())).fetchone()
            if not q:
                raise ValueError("该任务已处理、已到期或客户尚未同意营销电话。")
            if expected_number is not None and q['phone']!=expected_number:
                raise ValueError('任务号码已变化，请重新核对。')
            if expected_target and (q['contact_id'],q['phone'],q['purpose'])!=expected_target:
                raise ValueError('本批任务对象发生变化，请重新审阅名单。')
            at=_now()
            from article_runs import current_task
            if inference_provider not in ('ark','gemini_live'):
                raise ValueError('不支持该文章对话服务。')
            if inference_provider == 'gemini_live':
                if audio_transport != 'local' or voice[1] != 'gemini_live':
                    raise ValueError('Gemini Live 仅支持本机音频端点和 Gemini 实时语音。')
            elif voice[1] == 'gemini_live':
                raise ValueError('请先选择 Gemini Live 对话服务。')
            if not expected_target or not current_task(db,queue_id,revision):
                raise ValueError('文章或客户资料已变化，请重新检查文章批次。')
            permissions.require_scope(scope_checked)
            call_id = db.execute('''INSERT INTO calls(queue_id,contact_id,started_at,outcome,purpose,voice_id,voice_provider,voice_reference,inference_provider,audio_transport)
                                 VALUES(?,?,?,'active',?,?,?,?,?,?)''',(queue_id,q['contact_id'],at,q['purpose'],*voice,inference_provider,audio_transport)).lastrowid
            if q['purpose']=='notice':
                db.execute('INSERT INTO article_receipts(call_id,scope_checked_at,delivery_mode) VALUES(?,?,?)',
                           (call_id,at,'demo' if article_demo else 'phone'))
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
        self._require_editable(call_id)
        with self._db(write=True) as db:
            call=db.execute("SELECT * FROM calls WHERE id=? AND outcome='active'",(call_id,)).fetchone()
            if not call: raise ValueError("当前通话已经结束。")
            self._mark(db,call,connected)
            if connected:
                db.execute('UPDATE calls SET seat_confirmed_connection_at=COALESCE(seat_confirmed_connection_at,?) WHERE id=?',(_now(),call_id))

    def mark_phone(self,call_id,state,cause=''):
        self._require_editable(call_id)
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
        if outcome not in ("connected","remote_hangup","no_answer","busy","declined","failed","interrupted","unknown_end"):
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

    def check_notice_result(self,call,notice_result,answered,db=None):
        if notice_result is not None and not isinstance(notice_result,dict):raise ValueError('通知处理结果无效。')
        if call['purpose']!='notice' and notice_result:raise ValueError('只有通知通话可登记收悉。')
        selected=notice_result or {}
        action=selected.get('action','keep')
        quote=selected.get('quote') or ''
        manual=selected.get('manual_delivery',False)
        if not isinstance(quote,str) or type(manual) is not bool or (manual and action!='confirm'):
            raise ValueError('请核对客户答复及人工补告选项。')
        quote=quote.strip()
        if action not in ('keep','confirm','follow_up'):raise ValueError('请选择有效的通知结果。')
        if action=='confirm' and (not answered or not quote or len(quote)>500):
            raise ValueError('确认收悉需要真实接通及坐席核实的客户答复。')
        if action=='confirm':
            # Validate before stopping media and again in the write transaction.
            if db is None:
                with self._db() as connection:
                    return self.check_notice_result(call,notice_result,answered,connection)
            receipt=db.execute("""SELECT n.* FROM article_receipts n JOIN calls c ON c.id=n.call_id
                JOIN daily_queue q ON c.queue_id=q.id WHERE n.call_id=? AND q.article_basis IS NOT NULL""",
                (call['id'],)).fetchone()
            if not receipt:
                raise ValueError('通知内容已清除，无法核实收悉。')
            if not receipt['played_at'] and not receipt['manual_delivery_at'] and not manual:
                raise ValueError('没有完整播报记录，请先核实坐席已补告全部必播内容。')
            if manual and receipt['played_at']:
                raise ValueError('本通已有完整播报记录，请刷新后核对收悉。')
        return action,quote,manual

    @staticmethod
    def _record_notice_result(db, call_id, action, quote, follow_up, manual):
        at=_now() if action=='confirm' else None
        db.execute('''UPDATE article_receipts SET confirmed_at=?,confirmed_quote=?,follow_up=?,
                   manual_delivery_at=COALESCE(manual_delivery_at,?) WHERE call_id=?''',
                   (at,quote if at else '',int(follow_up),at if manual else None,call_id))

    def confirm_sale(self,call_id):
        self._require_editable(call_id)
        with self._db(write=True) as db:
            call=db.execute("""SELECT a.contact_id,a.converted FROM calls a JOIN daily_queue q ON q.id=a.queue_id WHERE a.id=? AND a.purpose='product' AND q.article_id IS NOT NULL
                               AND connected_at IS NOT NULL AND ended_at IS NOT NULL AND outcome<>'active'""",(call_id,)).fetchone()
            if not call:raise ValueError('请选择已接通且已结束的产品推荐记录。')
            if not call['converted']:
                db.execute('UPDATE calls SET converted=1 WHERE id=?',(call_id,))
                self._log(db,'sale','坐席已在通话记录中核实成交。',call_id,call['contact_id'])

    def review_notice(self,call_id,notice_result):
        self._require_editable(call_id)
        with self._db(write=True) as db:
            call=db.execute("SELECT a.* FROM calls a JOIN article_receipts n ON n.call_id=a.id JOIN daily_queue q ON q.id=a.queue_id WHERE a.id=? AND a.ended_at IS NOT NULL AND a.outcome<>'active' AND q.article_basis IS NOT NULL",
                            (call_id,)).fetchone()
            if not call:raise ValueError('请选择已结束且保留通知内容的记录。')
            action,quote,manual=self.check_notice_result(call,notice_result,bool(call['connected_at']),db)
            if action=='keep':return
            self._record_notice_result(db,call_id,action,quote,action=='follow_up',manual)
            self._log(db,'notice','坐席已核对通知结果。',call_id,call['contact_id'])

    def finish_call(self, call_id, outcome, converted=False, connected=None, notice_result=None):
        self._require_editable(call_id)
        with self._db(write=True) as db:
            call = db.execute("SELECT * FROM calls WHERE id=? AND outcome='active'", (call_id,)).fetchone()
            if not call:
                raise ValueError("这次通话已经结束或不存在。")
            answered=self.check_result(call,outcome,converted,connected)
            action,quote,manual=self.check_notice_result(call,notice_result,answered,db)
            if call['purpose']=='notice':
                self._record_notice_result(db,call_id,action,quote,action=='follow_up' or (action!='confirm' and outcome!='connected'),manual)
            if answered or outcome in ('no_answer','busy'):
                self._mark(db,call,answered)
            at = _now()
            db.execute("UPDATE calls SET ended_at=?,outcome=?,converted=? WHERE id=?", (at,outcome,int(converted),call_id))
            db.execute("UPDATE daily_queue SET status='done' WHERE id=?", (call["queue_id"],))
            if outcome == "declined":
                permissions.register(db, call["contact_id"], "blocked", "本次通话明确拒绝营销联系", at)
            labels={'connected':'接通并结束','remote_hangup':'接通后客户提前挂断','no_answer':'未接听','busy':'忙线','declined':'停止后续营销','failed':'拨号失败','interrupted':'中途停止','unknown_end':'已断开，结束原因待核实'}
            self._log(db,"call",f"已登记通话结果：{labels[outcome]}。",call_id,call["contact_id"])
            if converted:
                self._log(db,"sale","坐席已确认本次成交。",call_id,call["contact_id"])

    def dispatch_review(self,db):
        row=db.execute("""SELECT a.id AS call_id,a.started_at,p.name,p.phone,
                (a.dialed_at IS NOT NULL OR a.phone_ended_at IS NOT NULL) AS dialed,
                a.connected_at IS NOT NULL AS connected
            FROM calls a JOIN contacts p ON p.id=a.contact_id
            WHERE a.outcome='dispatch_pending' AND a.id>? ORDER BY a.id LIMIT 1""",
            (self.historical_call_limit,)).fetchone()
        return dict(row) if row else None

    def ensure_dispatch_clear(self):
        with self._db() as db:
            if self.dispatch_review(db):
                raise ValueError('上次拨号待核实，请先核对手机记录。')

    def recover_interrupted(self, *, demo=False):
        """A process exit is not proof that a real phone did or did not dial."""
        with self._db(write=True) as db:
            active = "SELECT id FROM calls WHERE outcome='active' AND id>?"
            args = (self.historical_call_limit,)
            held=0
            if not demo:
                held=db.execute("""UPDATE calls SET outcome='dispatch_pending'
                    WHERE outcome='active' AND id>? AND (phone_ended_at IS NULL OR dialed_at IS NULL)""",args).rowcount
            db.execute(f"UPDATE article_receipts SET follow_up=1 WHERE call_id IN ({active})", args)
            db.execute("UPDATE daily_queue SET status='done' WHERE id IN "
                       "(SELECT queue_id FROM calls WHERE outcome='active' AND id>?)",args)
            return held+db.execute("""UPDATE calls SET ended_at=COALESCE(phone_ended_at,?),
                outcome=CASE WHEN phone_ended_at IS NULL THEN 'interrupted' ELSE 'unknown_end' END
                WHERE outcome='active' AND id>?""",(_now(),self.historical_call_limit)).rowcount

    def _call_row(self, row):
        if row is None:
            raise ValueError("通话记录不存在。")
        result = dict(row)
        try:
            analysis = json.loads(result['analysis'] or '{}')
        except (TypeError, ValueError):
            analysis = {}
        result['analysis'] = analysis if isinstance(analysis,dict) else {}
        result['historical'] = result['id'] <= self.historical_call_limit
        return result

    def calls(self):
        with self._db() as db:
            rows = db.execute("SELECT a.*,c.name,c.phone FROM calls a JOIN contacts c ON c.id=a.contact_id ORDER BY a.id DESC")
            return [self._call_row(r) for r in rows]

    def get_call(self, call_id):
        with self._db() as db:
            return self._call_row(db.execute("SELECT a.*,c.name,c.phone FROM calls a JOIN contacts c ON c.id=a.contact_id WHERE a.id=?", (call_id,)).fetchone())

    def can_stream(self,call_id,contact_id):
        if call_id <= self.historical_call_limit:
            return False
        with self._db() as db:
            return db.execute('''SELECT 1 FROM calls a JOIN contacts c ON c.id=a.contact_id
                WHERE a.id=? AND c.id=? AND a.outcome='active' AND a.phone_ended_at IS NULL AND a.recording_consent=1
                AND (a.inference_provider='ark' OR (a.inference_provider='gemini_live'
                  AND a.audio_transport='local' AND a.voice_provider='gemini_live'
                  AND a.gemini_consent_at IS NOT NULL AND a.article_consent_at IS NOT NULL))
                AND c.permission='allowed' AND c.contact_scope IN ('both',a.purpose) AND c.evidence<>'' ''',(call_id,contact_id)).fetchone() is not None

    def may_ask_consent(self,call_id):
        if call_id <= self.historical_call_limit:
            return False
        with self._db() as db:
            return bool(db.execute("""SELECT 1 FROM calls a JOIN contacts c ON c.id=a.contact_id
                WHERE a.id=? AND a.outcome='active' AND a.phone_connected_at IS NOT NULL AND a.phone_ended_at IS NULL
                AND c.permission='allowed' AND c.contact_scope IN ('both',a.purpose) AND trim(c.evidence)<>''""",(call_id,)).fetchone())

    def set_recording_consent(self, call_id, *, article_authorized=False, fish_authorized=False,
                              rtc_authorized=False, ark_analysis_authorized=False, gemini_authorized=False, verbal=None):
        self._require_editable(call_id)
        with self._db(write=True) as db:
            call=db.execute("SELECT * FROM calls WHERE id=? AND outcome='active'",(call_id,)).fetchone()
            if not call or call['phone_ended_at']: raise ValueError("只能为进行中的通话登记录音同意。")
            if verbal:
                if not call['phone_connected_at']:raise ValueError('缺少手机接通事件。')
                if not permissions.covers(db.execute(permissions.PERSON+" WHERE id=?",(call['contact_id'],)).fetchone(),call['purpose']):
                    raise ValueError('本客户的联系许可已经变化。')
                prompt,quote,record,post=verbal
                db.execute('UPDATE calls SET automated_consent_prompt=?,automated_consent_quote=?,automated_record=?,automated_post=? WHERE id=?',
                           (prompt,quote,int(record),int(post),call_id))
            if rtc_authorized and call['audio_transport']!='rtc':
                raise ValueError('本通未选择火山 RTC。')
            if type(gemini_authorized) is not bool:
                raise ValueError('请明确确认本通 Gemini Live 语音授权。')
            if call['inference_provider']=='gemini_live':
                if fish_authorized or call['audio_transport']!='local' or call['voice_provider']!='gemini_live':
                    raise ValueError('Gemini Live 语音设置与本通不符。')
                if not (gemini_authorized or call['gemini_consent_at']) or not (article_authorized is True or call['article_consent_at']):
                    raise ValueError('请先取得本通原始来话语音交由 Google Gemini Live 处理和文章问答的授权。')
            elif gemini_authorized:
                raise ValueError('本通未选择 Gemini Live。')
            if ark_analysis_authorized and call['inference_provider'] not in ('ark','gemini_live'):
                raise ValueError('本通未选择方舟文字分析。')
            if (article_authorized or fish_authorized or rtc_authorized or ark_analysis_authorized or gemini_authorized) and not (call['seat_confirmed_connection_at'] or call['phone_connected_at']):
                raise ValueError('请先在手机核对并确认接通，再登记本通单通自动授权。')
            self._mark(db,call,True)
            changed = db.execute("UPDATE calls SET recording_consent=1,recording_consent_at=COALESCE(recording_consent_at,?) "
                                 "WHERE id=? AND outcome='active'", (_now(),call_id)).rowcount
            if not changed:
                raise ValueError("只能为进行中的通话登记录音同意。")
            if article_authorized:
                db.execute('UPDATE calls SET article_consent_at=COALESCE(article_consent_at,?) WHERE id=?',(_now(),call_id))
            if fish_authorized and call['voice_provider']=='fish':
                db.execute('UPDATE calls SET fish_consent_at=COALESCE(fish_consent_at,?) WHERE id=?',(_now(),call_id))
            if rtc_authorized:
                db.execute('UPDATE calls SET rtc_consent_at=COALESCE(rtc_consent_at,?) WHERE id=?',(_now(),call_id))
            if gemini_authorized:
                db.execute('UPDATE calls SET gemini_consent_at=COALESCE(gemini_consent_at,?) WHERE id=?',(_now(),call_id))
            if ark_analysis_authorized:
                db.execute('UPDATE calls SET ark_analysis_consent_at=COALESCE(ark_analysis_consent_at,?) WHERE id=?',(_now(),call_id))

    def attach_recording(self, call_id, path):
        path = Path(path).resolve(strict=True)
        if not path.is_file():
            raise ValueError("请选择已保存的录音文件。")
        self._require_editable(call_id)
        with self._db(write=True) as db:
            if not db.execute("UPDATE calls SET recording=? WHERE id=? AND recording_consent=1 AND COALESCE(automated_record,1)=1",
                              (str(path), call_id)).rowcount:
                raise ValueError("需要先登记本次通话录音同意。")

    def revoke_recording_consent(self, call_id, *, include_ended=False, queue_unlink=False):
        self._require_editable(call_id)
        with self._db(write=True) as db:
            if queue_unlink:
                db.execute("""INSERT OR IGNORE INTO pending_recording_deletions(call_id,path)
                              SELECT id,recording FROM calls WHERE id=? AND recording<>''""",(call_id,))
            changed = db.execute("""UPDATE calls SET recording_consent=0,article_consent_at=NULL,fish_consent_at=NULL,
                rtc_consent_at=NULL,gemini_consent_at=NULL,ark_analysis_consent_at=NULL,automated_consent_quote=NULL,
                automated_consent_prompt=NULL,recording='',transcript='',analysis='{}',analysis_updated_at=NULL
                WHERE id=? AND (outcome='active' OR ?)""", (call_id,include_ended)).rowcount
            if not changed:
                raise ValueError('请选择正在处理的通话。')
            db.execute('DELETE FROM call_facts WHERE call_id=?', (call_id,))

    def save_transcript(self, call_id, text):
        if not isinstance(text, str):
            raise ValueError("转写内容应为文字。")
        self._require_editable(call_id)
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
        self._require_editable(call_id)
        with self._db(write=True) as db:
            if not db.execute("UPDATE calls SET analysis=?,analysis_updated_at=? WHERE id=?",
                              (dumps(data),_now(),call_id)).rowcount:
                raise ValueError("通话记录不存在。")
            db.execute("DELETE FROM call_facts WHERE call_id=?", (call_id,))
            db.executemany("INSERT INTO call_facts(call_id,field,value_json) VALUES(?,?,?)",
                           [(call_id,k,dumps(v)) for k,v in data.items()])

    def delete_call_data(self, call_id, *, queue_unlink=False):
        """Detach media and erase text and extracted fields, preserving the call audit."""
        self._require_editable(call_id)
        with self._db(write=True) as db:
            row = db.execute("SELECT recording,outcome FROM calls WHERE id=?", (call_id,)).fetchone()
            if row is None:
                raise ValueError("通话记录不存在。")
            if row["outcome"] == "active":
                raise ValueError("请先结束通话，再清理录音和分析资料。")
            if queue_unlink and row["recording"]:
                db.execute("INSERT OR IGNORE INTO pending_recording_deletions(call_id,path) VALUES(?,?)",
                           (call_id,row["recording"]))
            db.execute("UPDATE calls SET recording='',transcript='',analysis='{}',analysis_updated_at=NULL,automated_consent_quote=NULL,automated_consent_prompt=NULL WHERE id=?", (call_id,))
            db.execute("DELETE FROM call_facts WHERE call_id=?", (call_id,))
            return row["recording"] or None
