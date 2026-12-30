import hashlib
import json
from backend.customers.contact_permissions import PERSON, covers


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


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
