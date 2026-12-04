"""Storage shared by notification templates, scheduled work and delivery receipts."""

QUEUE_COLUMNS = """
    id INTEGER PRIMARY KEY, day TEXT NOT NULL,
    contact_id INTEGER NOT NULL REFERENCES contacts(id),
    status TEXT NOT NULL CHECK(status IN ('queued','active','done')),
    purpose TEXT NOT NULL DEFAULT 'product' CHECK(purpose IN ('product','notice')),
    notice_code TEXT NOT NULL DEFAULT '', case_ref TEXT NOT NULL DEFAULT '',
    params_json TEXT NOT NULL DEFAULT '{}',
    CHECK((purpose='product' AND notice_code='' AND case_ref='') OR
          (purpose='notice' AND notice_code<>'' AND case_ref<>''))
"""

NOTICE_SCHEMA = """
CREATE TABLE IF NOT EXISTS notice_versions(
    code TEXT NOT NULL, version INTEGER NOT NULL, name TEXT NOT NULL,
    body TEXT NOT NULL, faqs TEXT NOT NULL, source TEXT NOT NULL,
    starts TEXT NOT NULL, ends TEXT, status TEXT NOT NULL,
    PRIMARY KEY(code,version)
);
CREATE TABLE IF NOT EXISTS notice_receipts(
    call_id INTEGER PRIMARY KEY REFERENCES calls(id),
    code TEXT NOT NULL, version INTEGER NOT NULL, name TEXT NOT NULL,
    source TEXT NOT NULL, body TEXT NOT NULL, faqs TEXT NOT NULL, signature TEXT NOT NULL,
    scope_checked_at TEXT NOT NULL, played_at TEXT, suggested_quote TEXT NOT NULL DEFAULT '',
    confirmed_at TEXT, confirmed_quote TEXT NOT NULL DEFAULT '', follow_up INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS notice_turns(
    id INTEGER PRIMARY KEY,call_id INTEGER NOT NULL REFERENCES calls(id),at TEXT NOT NULL,
    topic TEXT NOT NULL,reply TEXT NOT NULL,mode TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS notice_turns_by_call ON notice_turns(call_id,id);
CREATE TRIGGER IF NOT EXISTS clear_notice_details AFTER UPDATE OF recording,transcript ON calls
WHEN NEW.recording='' AND NEW.transcript='' AND NEW.analysis='{}'
 AND (NEW.outcome<>'active' OR NEW.recording_consent=0)
BEGIN
    UPDATE notice_receipts SET body='',faqs='{}',suggested_quote='',confirmed_quote='' WHERE call_id=NEW.id;
    DELETE FROM notice_turns WHERE call_id=NEW.id;
END;
"""

def migrate_queue(db):
    # Rebuild the old UNIQUE(day,contact_id) constraint in one transaction.
    # Foreign keys are disabled on this connection only while swapping the parent table.
    db.execute('PRAGMA foreign_keys=OFF')
    try:
        db.execute('BEGIN IMMEDIATE')
        if 'purpose' not in {row[1] for row in db.execute('PRAGMA table_info(daily_queue)')}:
            db.execute(f'CREATE TABLE queue_upgrade ({QUEUE_COLUMNS})')
            db.execute('INSERT INTO queue_upgrade(id,day,contact_id,status) SELECT id,day,contact_id,status FROM daily_queue')
            db.execute('DROP TABLE daily_queue')
            db.execute('ALTER TABLE queue_upgrade RENAME TO daily_queue')
            if db.execute('PRAGMA foreign_key_check').fetchone():
                raise ValueError('任务升级后发现无效关联，数据库已回滚。')
        if 'article_id' not in {row[1] for row in db.execute('PRAGMA table_info(daily_queue)')}:
            for column in ('article_id INTEGER','article_version INTEGER','article_batch_id INTEGER','article_basis TEXT'):
                db.execute('ALTER TABLE daily_queue ADD COLUMN '+column)
            db.execute('DROP INDEX IF EXISTS queue_product_day')
            db.execute('DROP INDEX IF EXISTS queue_notice_case')
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS queue_product_day ON daily_queue(day,contact_id) WHERE purpose='product' AND article_id IS NULL")
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS queue_notice_case ON daily_queue(notice_code,contact_id,case_ref) WHERE purpose='notice' AND article_id IS NULL")
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS queue_article_day ON daily_queue(day,contact_id,article_id) WHERE article_id IS NOT NULL")
        db.execute('CREATE INDEX IF NOT EXISTS queue_by_contact_day ON daily_queue(contact_id,day)')
        db.execute('CREATE INDEX IF NOT EXISTS queue_day ON daily_queue(day,contact_id)')
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.execute('PRAGMA foreign_keys=ON')
