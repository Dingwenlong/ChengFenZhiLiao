"""Open, migrate and publish the local SQLite workspace."""
import os
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path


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


def upgrade_marked_workspace(db):
    """Also runs for existing 3.0 workspaces, which skip first-time database creation."""
    if not db.execute("SELECT 1 FROM pragma_table_info('calls') WHERE name='gemini_consent_at'").fetchone():
        db.execute('ALTER TABLE calls ADD COLUMN gemini_consent_at TEXT')
    upgrade_receipts(db)


def upgrade_receipts(db):
    receipt_columns = {r['name'] for r in db.execute('PRAGMA table_info(article_receipts)')}
    for field, kind in (('played_at','TEXT'), ('manual_delivery_at','TEXT'),
                        ('delivery_mode',"TEXT NOT NULL DEFAULT 'legacy'")):
        if field not in receipt_columns:
            db.execute(f'ALTER TABLE article_receipts ADD COLUMN {field} {kind}')


def open_workspace(root):
    original = root / 'calls.sqlite3'
    upgraded = root / 'calls-articles.sqlite3'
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
                # All in-place upgrades run together under the writer lock.
                return path, marker[0]
            if path == upgraded:
                raise ValueError('文章工作库标识无效，请核对数据目录。')
        destination = upgraded if source is not None else original
        # Use SQLite backup so committed pages in the source WAL are included.
        # Never run migrations, recovery, or journal-mode changes on the source.
        with tempfile.TemporaryDirectory(prefix='.article-db-', dir=root) as directory:
            staged = Path(directory) / 'workspace.sqlite3'
            with closing(sqlite3.connect(staged, isolation_level=None)) as db:
                db.row_factory = sqlite3.Row
                if source is not None:
                    source.backup(db)
                limit = _initialize(db, historical=source is not None)
                # Set WAL once, before concurrent readers and writers can open it.
                db.execute('PRAGMA journal_mode=WAL')
            try:
                if os.name == 'nt':
                    staged.rename(destination)  # Windows rename never replaces an existing file.
                else:
                    os.link(staged, destination)
            except FileExistsError:
                # A second process finished preparing the same database.
                return open_workspace(root)
        return destination, limit
    finally:
        if source is not None:
            source.close()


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
        upgrade_receipts(db)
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
