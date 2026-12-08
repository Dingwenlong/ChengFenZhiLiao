"""Archive queries, including optional read-only evidence from imported databases."""


def _columns(db, table):
    # Table names in this module are fixed. Older releases can lack whole evidence tables or columns.
    return {row['name'] for row in db.execute(f'PRAGMA table_info({table})')}


def archive_rows(db, historical_limit):
    rows = [dict(row) for row in db.execute("""
        SELECT a.id,a.contact_id,a.started_at,a.ended_at,a.outcome,a.dialed_at,a.connected_at,
               a.converted,a.recording_consent,(a.recording<>'') AS recording,
               (a.transcript<>'') AS has_transcript,(a.analysis<>'{}') AS has_analysis,
               c.name,c.phone,a.purpose,q.article_id,q.article_version,v.title AS article_title
        FROM calls a JOIN contacts c ON a.contact_id=c.id
        LEFT JOIN daily_queue q ON a.queue_id=q.id
        LEFT JOIN article_versions v ON v.article_id=q.article_id AND v.version=q.article_version
        ORDER BY a.id DESC
    """)]
    if historical_limit and {'call_id','name'} <= _columns(db, 'notice_receipts'):
        receipts = {r['call_id']:r['name'] for r in db.execute(
            'SELECT call_id,name FROM notice_receipts WHERE call_id<=?', (historical_limit,))}
    else:
        receipts = {}
    case_refs = {}
    if historical_limit and 'case_ref' in _columns(db, 'daily_queue'):
        case_refs = dict(db.execute("""SELECT c.id,q.case_ref FROM calls c
            JOIN daily_queue q ON q.id=c.queue_id WHERE c.id<=? AND q.case_ref<>''""", (historical_limit,)))
    for row in rows:
        row['historical'] = row['id'] <= historical_limit
        row['notice_name'] = receipts.get(row['id'])
        row['case_ref'] = case_refs.get(row['id'], '')
    return rows


def read_history(db, call_id):
    def evidence(table):
        columns = _columns(db, table)
        if 'call_id' not in columns:
            return []
        order = ' ORDER BY id' if 'id' in columns else ''
        return [dict(r) for r in db.execute(f'SELECT * FROM {table} WHERE call_id=?' + order, (call_id,))]

    receipt = None
    turns = evidence('notice_turns')
    if 'call_id' in _columns(db, 'notice_receipts'):
        row = db.execute('SELECT * FROM notice_receipts WHERE call_id=?', (call_id,)).fetchone()
        if row:
            receipt = dict(row)
            receipt.pop('signature', None)
            if 'case_ref' in _columns(db, 'daily_queue'):
                queue = db.execute('''SELECT q.case_ref FROM daily_queue q JOIN calls c ON c.queue_id=q.id
                    WHERE c.id=?''', (call_id,)).fetchone()
                receipt['case_ref'] = queue['case_ref'] if queue else ''
            receipt['auditioned_at'] = next((t.get('at') for t in reversed(turns) if t.get('mode')=='audition'), None)
            if receipt.get('confirmed_at'):
                receipt['result'] = '已确认'
            elif receipt.get('follow_up'):
                receipt['result'] = '需跟进'
            elif receipt.get('played_at'):
                receipt['result'] = '已播完待确认'
            else:
                receipt['result'] = '未播完'
    return {'notice':receipt, 'notice_turns':turns, 'sdk_turns':evidence('sdk_turns'),
            'audit':evidence('product_reply_audit')}
