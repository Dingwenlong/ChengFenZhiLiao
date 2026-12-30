import unittest
from unittest.mock import patch

from backend.integrations import android_phone
from backend.integrations.phone_watch import TelecomWatch


DEVICE=('platform-tools/adb','test-serial')
NUMBER='13800000001'
ACCOUNT='ComponentInfo{com.android.phone/com.android.services.telephony.TelephonyConnectionService}, [masked], UserHandle{0}'


def row(state, ident=4, handle='tel:*********01', account=ACCOUNT, children=0, parent=False):
    return (f'[Call id=TC@{ident}, state={state}, tpac={account}, cmgr=null, handle={handle}, '
            f'vidst=A, childs({children}), has_parent({str(parent).lower()}), cap=[Capabilities:], prop=[Properties:]], voip=false')


def snapshot(*calls,pending=False):
    lines=['CallsManager:','  mCalls:',*('    '+c for c in calls)]
    if pending:lines.append('  mPendingCall:TC@9')
    return '\n'.join([*lines,'  mCallAudioManager:'])


class TelecomTests(unittest.TestCase):
    def watcher(self,*returns):
        p=patch('backend.integrations.android_phone.current_telecom_calls',side_effect=returns)
        self.addCleanup(p.stop);self.read=p.start()
        self.w=TelecomWatch(DEVICE,NUMBER)
        return self.w

    def started(self,*returns):
        w=self.watcher(snapshot(),*returns)
        self.assertEqual(w.arm().state,'ready');w.dispatched()
        return w

    def test_private_snapshot_command_targets_only_selected_phone_and_static_roster(self):
        with patch('backend.integrations.android_phone._run',return_value=snapshot()) as run:
            self.assertEqual(android_phone.current_telecom_calls(DEVICE),snapshot())
            self.assertEqual(run.call_args.args[:4],(DEVICE[0],'-s',DEVICE[1],'shell'))
            command=run.call_args.args[4]
            self.assertIn('dumpsys -t 3 telecom',command)
            self.assertIn('mCallAudioManager:',command)
            self.assertNotIn(NUMBER,command)

    def test_busy_baseline_or_missing_permission_never_arms(self):
        for sample,state in [(snapshot(row('ACTIVE')),'ambiguous'),(snapshot(pending=True),'ambiguous'),
                             ('Permission Denial','unavailable'),('mCallState=2','unavailable')]:
            with self.subTest(sample=state):
                w=self.watcher(sample)
                self.assertEqual(w.arm().state,state)
                w.dispatched();self.assertEqual(w.poll().state,'unavailable')
                self.assertFalse(w.poll().can_hang_up)

    def test_observed_new_masked_cellular_dial_is_pinned_and_remote_disappearance_debounced(self):
        w=self.started(snapshot(row('SELECT_PHONE_ACCOUNT',handle='null',account='null')),
                       snapshot(row('DIALING')),snapshot(row('ACTIVE')),snapshot(row('ON_HOLD')),snapshot(),snapshot())
        self.assertEqual(w.poll().state,'waiting')
        dial=w.poll();self.assertEqual((dial.state,dial.binding),('dialing','fresh_outgoing'))
        self.assertTrue(w.poll().can_hang_up)
        hold=w.poll();self.assertEqual(hold.state,'held');self.assertFalse(hold.can_hang_up)
        self.assertEqual(w.poll().state,'waiting');self.assertEqual(w.poll().state,'ended')
        self.assertFalse(w.poll().can_hang_up)

    def test_target_normalization_and_recheck_before_each_hangup(self):
        dial=snapshot(row('DIALING',handle='tel:+8613800000001'))
        w=self.started(dial,snapshot(row('ACTIVE')),snapshot(row('ACTIVE')),snapshot(row('DISCONNECTING')),snapshot(row('DISCONNECTED',handle='null')))
        self.assertEqual(w.poll().binding,'number');self.assertEqual(w.poll().state,'active')
        with patch('backend.integrations.android_phone.connected_phone',return_value=DEVICE) as serial,patch('backend.integrations.android_phone.end_current_call') as end:
            w.hang_up()
            with self.assertRaisesRegex(ValueError,'已提交'):w.hang_up()
            end.assert_called_once_with(DEVICE);serial.assert_called_once_with(DEVICE[1])
        self.assertEqual(w.poll().state,'disconnecting');self.assertEqual(w.poll().state,'ended')

    def test_wrong_number_incoming_competing_and_conference_never_allow_hangup(self):
        for other in [snapshot(row('ACTIVE',handle='tel:13800000003')),snapshot(row('ACTIVE',handle='tel:*********02')),
                      snapshot(row('ACTIVE',children=1)),snapshot(row('ACTIVE',parent=True)),snapshot(row('RINGING')),
                      snapshot(row('ACTIVE'),row('ON_HOLD',ident=8)),snapshot(row('ACTIVE',ident=5)),snapshot(row('ACTIVE'),pending=True)]:
            with self.subTest(other=other):
                w=self.started(snapshot(row('DIALING')),other)
                self.assertTrue(w.poll().can_hang_up)
                with patch('backend.integrations.android_phone.connected_phone',return_value=DEVICE),patch('backend.integrations.android_phone.end_current_call') as end:
                    with self.assertRaises(ValueError):w.hang_up()
                    end.assert_not_called()
                self.assertEqual(w.poll().state,'ambiguous')

    def test_active_first_foreign_account_unknown_state_and_history_are_not_evidence(self):
        for sample in [snapshot(row('ACTIVE')),snapshot(row('DIALING',account='ComponentInfo{com.example.voip/.ConnectionService}')),
                       snapshot(row('OFFHOOK')),snapshot(row('DIALING',handle='null'))]:
            w=self.started(sample);self.assertEqual(w.poll().state,'unavailable')
        w=self.started(snapshot()+'\nHistorical Call Events:\n  mCalls:\n    '+row('ACTIVE'))
        self.assertEqual(w.poll().state,'waiting')

    def test_unreadable_and_partial_dumps_do_not_prove_hangup(self):
        w=self.started(snapshot(row('DIALING')),snapshot(row('ACTIVE')),snapshot(),
                       RuntimeError('test unavailable'),'CallsManager:\n  mCalls:\n',snapshot(),snapshot())
        self.assertEqual(w.poll().state,'dialing');self.assertEqual(w.poll().state,'active')
        self.assertEqual(w.poll().state,'waiting')
        self.assertEqual(w.poll().state,'unavailable');self.assertEqual(w.poll().state,'unavailable')
        self.assertEqual(w.poll().state,'waiting');self.assertEqual(w.poll().state,'ended')

    def test_terminal_id_not_adopted_after_gap_or_competing_call(self):
        w=self.started(snapshot(row('DIALING')),snapshot(),snapshot(row('ACTIVE')))
        self.assertEqual(w.poll().state,'dialing');self.assertEqual(w.poll().state,'waiting')
        self.assertEqual(w.poll().state,'ambiguous')
        with patch('backend.integrations.phone_watch.time.monotonic',return_value=100) as clock:
            w=self.started(snapshot(row('DIALING')),snapshot(row('ACTIVE')))
            self.assertEqual(w.poll().state,'dialing')
            clock.return_value=116
            self.assertEqual(w.poll().state,'unavailable')

    def test_late_or_unconfirmed_dispatch_does_not_bind(self):
        with patch('backend.integrations.phone_watch.time.monotonic',return_value=100) as clock:
            w=self.watcher(snapshot(),snapshot(row('DIALING')))
            self.assertEqual(w.arm().state,'ready')
            self.assertEqual(w.poll().state,'unavailable');w.dispatched()
            clock.return_value=117
            self.assertEqual(w.poll().state,'unavailable')

    def test_ambiguous_key_delivery_is_not_retried_or_reported_as_disconnected(self):
        w=self.started(snapshot(row('DIALING')),snapshot(row('ACTIVE')),snapshot(row('ACTIVE')))
        w.poll()
        with patch('backend.integrations.android_phone.connected_phone',return_value=DEVICE),patch('backend.integrations.android_phone.end_current_call',side_effect=RuntimeError('adb timeout')) as end:
            with self.assertRaises(RuntimeError):w.hang_up()
            with self.assertRaises(ValueError):w.hang_up()
            self.assertEqual(end.call_count,1)
        self.assertEqual(w.poll().state,'active')

    def test_ring_timeout_does_not_hang_up_a_just_answered_call(self):
        w=self.started(snapshot(row('DIALING')),snapshot(row('ACTIVE')),snapshot(row('ACTIVE')))
        self.assertEqual(w.poll().state,'dialing')
        with patch('backend.integrations.android_phone.connected_phone',return_value=DEVICE),patch('backend.integrations.android_phone.end_current_call') as end:
            self.assertFalse(w.hang_up(expected_state='dialing'))
            end.assert_not_called()
            self.assertTrue(w.hang_up())
            end.assert_called_once_with(DEVICE)

    def test_ring_timeout_sends_end_key_only_while_dialing(self):
        w=self.started(snapshot(row('DIALING')),snapshot(row('DIALING')))
        w.poll()
        with patch('backend.integrations.android_phone.connected_phone',return_value=DEVICE),patch('backend.integrations.android_phone.end_current_call') as end:
            self.assertTrue(w.hang_up(expected_state='dialing'))
            end.assert_called_once_with(DEVICE)

    def test_delayed_active_snapshot_cannot_authorize_end_key(self):
        w=self.started(snapshot(row('DIALING')),snapshot(row('ACTIVE')))
        w.poll()
        now=w.last_seen
        with patch('backend.integrations.android_phone.connected_phone',return_value=DEVICE),patch('backend.integrations.android_phone.end_current_call') as end:
            with patch('backend.integrations.phone_watch.time.monotonic',side_effect=[now,now,now+8]):
                with self.assertRaises(ValueError):w.hang_up()
            end.assert_not_called()
