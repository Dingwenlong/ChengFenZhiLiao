"""The same scoped contact policy applies to imports, preflight and dispatch."""

DEFAULT_EVIDENCE = "导入默认许可"
SCOPES = ("product", "notice", "both")
PERSON = ("SELECT id,name,phone,permission,evidence,permission_updated_at,"
          "contact_scope,permission_revision FROM contacts")


def initialize(db):
    for table in ("contacts", "permissions_history"):
        columns = {r["name"] for r in db.execute(f"PRAGMA table_info({table})")}
        if "contact_scope" not in columns:
            db.execute(f"ALTER TABLE {table} ADD COLUMN contact_scope TEXT NOT NULL DEFAULT ''")
        if table == "contacts" and "permission_revision" not in columns:
            db.execute("ALTER TABLE contacts ADD COLUMN permission_revision INTEGER NOT NULL DEFAULT 0")
    # Old unscoped grants are not proof for either purpose. This migration is
    # not a withdrawal. Keep the original evidence, reminders and audit trail.
    trigger = db.execute("SELECT sql FROM sqlite_master WHERE type='trigger' AND name='crm_cancel_on_stop'").fetchone()
    invalid = """permission='allowed' AND (contact_scope NOT IN ('product','notice','both')
                 OR trim(coalesce(evidence,'')) IN ('',?))"""
    if db.execute("SELECT 1 FROM contacts WHERE "+invalid, (DEFAULT_EVIDENCE,)).fetchone():
        if trigger:
            db.execute("DROP TRIGGER crm_cancel_on_stop")
        db.execute("UPDATE contacts SET permission='pending',contact_scope='',"
                   "permission_revision=permission_revision+1 WHERE "+invalid, (DEFAULT_EVIDENCE,))
        if trigger:
            db.execute(trigger[0])


def import_contact(db, name, phone, source, at):
    return db.execute("""INSERT INTO contacts(name,phone,permission,evidence,source,created_at,permission_updated_at)
                      VALUES(?,?,'pending','',?,?,?) ON CONFLICT(phone) DO NOTHING""",
                      (name, phone, source, at, at)).rowcount


def covers(person, purpose):
    return (person is not None and person["permission"] == "allowed"
            and person["contact_scope"] in (purpose, "both")
            and (person["evidence"] or "").strip() not in ("", DEFAULT_EVIDENCE))


def require_scope(confirmed):
    if confirmed is not True:
        raise ValueError("请逐一确认本次联系许可覆盖任务用途。")


def register(db, contact_id, permission, evidence, at, scope=""):
    if permission not in ("pending","allowed","blocked") or not isinstance(evidence,str):
        raise ValueError("联系许可格式无效。")
    evidence = evidence.strip()
    if len(evidence) > 1000:
        raise ValueError("许可依据最多 1000 字。")
    if permission == "allowed":
        if evidence in ("",DEFAULT_EVIDENCE) or scope not in SCOPES:
            raise ValueError("请选择联系用途，并填写明确的许可依据。")
    else:
        scope = ""
    current = db.execute("SELECT permission FROM contacts WHERE id=?", (contact_id,)).fetchone()
    if current is None:
        raise ValueError("联系人不存在。")
    if current[0] == "blocked" and permission != "blocked":
        raise ValueError("已停联客户不能直接恢复联系。")
    db.execute("""UPDATE contacts SET permission=?,evidence=?,permission_updated_at=?,
               contact_scope=?,permission_revision=permission_revision+1 WHERE id=?""",
               (permission,evidence,at,scope,contact_id))
    db.execute("""INSERT INTO permissions_history(contact_id,permission,evidence,changed_at,contact_scope)
               VALUES(?,?,?,?,?)""", (contact_id,permission,evidence,at,scope))
    if permission != "allowed":
        db.execute("DELETE FROM daily_queue WHERE contact_id=? AND status='queued' AND article_id IS NOT NULL",(contact_id,))


def grant_pending(db, ids, scope, evidence, at, verified):
    require_scope(verified)
    if (not isinstance(ids,list) or not 1 <= len(ids) <= 300
            or any(type(i) is not int or not 0 < i < 2**63 for i in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError("一次请选择 1 至 300 位不同的待核实客户。")
    for cid in ids:
        row = db.execute("SELECT permission FROM contacts WHERE id=?", (cid,)).fetchone()
        if not row or row[0] != "pending":
            raise ValueError("名单已变化。只可批量核实待确认客户，请刷新后重试。")
        register(db,cid,"allowed",evidence,at,scope)
    return len(ids)
