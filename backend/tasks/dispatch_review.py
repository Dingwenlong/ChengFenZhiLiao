"""Reconcile a single interrupted mobile dispatch without ever initiating a call."""
from backend.storage.store import _now


_RESULTS = {
    'not_dispatched': '确认未拨出，已释放排期',
    'unknown_end': '确认已拨出，结束原因待核实',
    'no_answer': '确认未接听',
    'busy': '确认忙线',
    'connected': '确认接通并结束',
    'remote_hangup': '确认接通后对方挂断',
}


def release_slot(db, call, outcome):
    """Keep the original call ID in an audit-only row; only its empty slot can be retried."""
    audit=db.execute("""INSERT INTO daily_queue(day,contact_id,status,purpose)
        VALUES(?,?,'done',?)""",(call['day'],call['contact_id'],call['purpose'])).lastrowid
    db.execute("""UPDATE calls SET queue_id=?,outcome=?,ended_at=?,
        phone_disconnect_cause='not_dispatched' WHERE id=?""",(audit,outcome,_now(),call['id']))
    db.execute("UPDATE daily_queue SET status='queued' WHERE id=?",(call['queue_id'],))
    # Permission may have changed while the original slot was frozen.
    db.execute("""DELETE FROM daily_queue WHERE id=? AND EXISTS(
        SELECT 1 FROM contacts WHERE id=? AND permission<>'allowed')""",
        (call['queue_id'],call['contact_id']))


def resolve(store, db, call_id, outcome, phone_checked, correct_end):
    if phone_checked is not True or type(correct_end) is not bool:
        raise ValueError('请先核对手机通话记录并确认线路空闲。')
    if not isinstance(outcome,str) or outcome not in _RESULTS:
        raise ValueError('请根据手机记录选择实际结果。')
    expected='unknown_end' if correct_end else 'dispatch_pending'
    call=db.execute("""SELECT a.*,q.day,m.task_id FROM calls a JOIN daily_queue q ON q.id=a.queue_id
        LEFT JOIN task_members m ON m.queue_id=q.id
        WHERE a.id=? AND a.id>? AND a.outcome=? AND q.status=?""",
        (call_id,store.historical_call_limit,expected,'done' if correct_end else 'active')).fetchone()
    if not call or (correct_end and outcome in ('unknown_end','not_dispatched')):
        raise ValueError('该记录已处理或状态已变化，请刷新后核实。')
    if outcome=='not_dispatched':
        if call['dialed_at'] or call['connected_at'] or call['phone_connected_at'] or call['phone_ended_at']:
            raise ValueError('已有拨出或接通证据，不能释放排期。')
        release_slot(db,call,outcome)
    else:
        connected=store.check_result(call,outcome,False,None)
        # Without a handset timestamp, use the attempt's date, never today's review date.
        db.execute("""UPDATE calls SET outcome=?,dialed_at=COALESCE(dialed_at,started_at),
            connected_at=CASE WHEN ? THEN COALESCE(connected_at,dialed_at,started_at) ELSE connected_at END,
            ended_at=COALESCE(ended_at,phone_ended_at,?),phone_disconnect_cause=?
            WHERE id=?""",(outcome,connected,_now(),'operator_'+outcome,call_id))
        db.execute("UPDATE daily_queue SET status='done' WHERE id=?",(call['queue_id'],))
        db.execute("UPDATE article_receipts SET follow_up=1 WHERE call_id=? AND confirmed_at IS NULL",(call_id,))
    store._log(db,'call','坐席核实手机记录：'+_RESULTS[outcome]+'。',call_id,call['contact_id'])
    return call['task_id'] if not correct_end else None
