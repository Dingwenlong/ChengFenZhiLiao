"""Exercise the physical line safeguards with synthetic handset observations."""
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from backend.calls.auto_calls import Handset
from backend.app.service import Service
from backend.integrations.phone_watch import Observation
from tests.test_article_fixtures import allow_sample_contacts, begin_task


class PhoneMonitorService(unittest.TestCase):
    def setUp(self):
        root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.events=[]
        self.s=Service(root,lambda *event:self.events.append(event))
        self.addCleanup(self.s.op_shutdown,True)
        self.s.devices.op_settings(audio_transport='local')
        task, = allow_sample_contacts(self.s, 1)
        self.cid = begin_task(self.s, task)
        self.h=Handset(Mock(hangup_sent=False));self.s.handset=self.h
        self.s.serial='synthetic-only'

    def report(self,state):
        self.s.line._phone_update(self.cid,self.h,Observation(state,state,state in ('dialing','active'),'number'))

    def test_pending_binding_and_physical_end_are_distinguished_from_voice_activity(self):
        self.assertTrue(self.s._current()['phone_transition'])
        with self.assertRaises(ValueError):self.s.line.op_consent()
        self.report('dialing')
        self.assertTrue(self.s._current()['phone_hangup_available'])
        with self.assertRaises(ValueError):self.s.line.op_mark_connected()
        self.report('active');self.s.voice_phase='speaking'
        self.assertEqual(self.s.op_activity()['runtime']['phase'],'speaking')
        with self.assertRaises(ValueError):self.s.line.op_finish('connected',phone_end_checked=True)
        self.report('disconnecting')
        self.assertTrue(self.s._current()['phone_transition'])
        self.assertEqual(self.s.op_activity()['runtime']['phase'],'processing')
        with self.assertRaises(ValueError):self.s.line.op_finish('connected',phone_end_checked=True)
        self.report('ended')
        self.assertEqual(self.s._current()['phone_state'],'disconnected')
        self.assertEqual(self.s.op_activity()['runtime']['phase'],'processing')
        self.assertTrue(self.s.line.op_finish('connected'))

    def test_unreadable_line_stops_media_and_only_seat_can_reconcile(self):
        self.report('active');self.s.bot=Mock();self.s.rec=Mock()
        broken=self.s.rec;broken.stop.side_effect=RuntimeError('simulated disk failure')
        self.report('held')
        self.assertTrue(self.s._current()['phone_needs_review'])
        self.assertTrue(self.h.automation_interrupted)
        self.assertFalse(self.s._current()['phone_hangup_available'])
        self.assertIsNone(self.s.rec);self.assertIsNone(self.s.bot)
        self.assertEqual(self.s.op_activity()['runtime']['phase'],'handoff')
        self.assertTrue(any('录音停止' in detail for _,detail in self.events))
        with self.assertRaises(ValueError):self.s.line.op_finish('connected')
        with patch('backend.integrations.android_phone.connected_phone',return_value=('fake','synthetic-only')),patch('backend.calls.session.TelecomWatch') as fresh:
            fresh.return_value.arm.return_value=Observation('ambiguous','还有一通电话')
            with self.assertRaises(ValueError):self.s.line.op_finish('connected',phone_end_checked=True)
            fresh.return_value.arm.return_value=Observation('ready','已核实空闲')
            self.assertTrue(self.s.line.op_finish('connected',phone_end_checked=True))
        self.assertIsNone(self.s.db.get_call(self.cid)['phone_ended_at'])

    def test_lost_hangup_ack_never_sends_a_second_key(self):
        self.report('active');self.h.watch.hang_up.return_value=True;self.h.watch.hangup_sent=True
        self.s.line.op_hangup_call(self.cid);self.assertTrue(self.s._current()['phone_hangup_pending'])
        self.h.requested_at-=13;self.report('active')
        current=self.s._current()
        self.assertTrue(current['phone_needs_review']);self.assertFalse(current['phone_hangup_pending'])
        self.assertFalse(current['phone_hangup_available'])
        with self.assertRaises(ValueError):self.s.line.op_hangup_call(self.cid)
        self.h.watch.hang_up.assert_called_once()
        self.report('ended')
        self.assertEqual(self.s._current()['phone_disconnect_cause'],'local_request')

    def test_handoff_hangup_with_no_phone_callbacks_requires_manual_reconciliation(self):
        self.report('active')
        self.h.watch.hang_up.return_value=True
        self.h.watch.hangup_sent=True
        self.h.handoff_deadline=time.monotonic()-1
        self.h.poll_handoff(self.s,self.cid)
        self.assertTrue(self.h.pending and self.h.handoff_releasing)
        with self.assertRaises(ValueError):
            self.s.line.op_finish('connected',phone_end_checked=True)

        # The phone read never returns during the timeout. Only the independent
        # watchdog can expire this wait, not an observation or a renderer poll.
        reading,release=threading.Event(),threading.Event()
        def stalled():
            reading.set()
            release.wait(5)
            return Observation('active','迟到的回报',True,'number')
        self.h.watch.poll.side_effect=stalled
        thread=threading.Thread(target=self.s.line._watch_phone,args=(self.cid,self.h),daemon=True)
        thread.start()
        try:
            self.assertTrue(reading.wait(1))
            with self.s.lock:
                self.h.observed-=12
                self.h.requested_at-=12
            deadline=time.monotonic()+2
            while self.h.pending and time.monotonic()<deadline:time.sleep(.03)
            with self.s.lock:
                current=self.s._current()
                self.assertFalse(current['phone_hangup_pending'])
                self.assertTrue(current['phone_needs_review'])
                self.assertFalse(current['phone_hangup_available'])
                self.assertFalse(self.h.handoff_releasing)
                self.assertIsNone(current['phone_ended_at'])
                self.assertTrue(any('未收到挂机回执' in text for _,text in self.events))
                with self.assertRaises(ValueError):self.s.line.op_hangup_call(self.cid)
                with self.assertRaises(ValueError):self.s.line.op_finish('connected')
                with patch('backend.integrations.android_phone.connected_phone',return_value=('fake','synthetic-only')),\
                     patch('backend.calls.session.TelecomWatch') as fresh:
                    fresh.return_value.arm.return_value=Observation('ambiguous','手机仍有通话')
                    with self.assertRaises(ValueError):self.s.line.op_finish('connected',phone_end_checked=True)
                    fresh.return_value.arm.return_value=Observation('ready','线路空闲')
                    self.assertTrue(self.s.line.op_finish('connected',phone_end_checked=True))
        finally:
            release.set()
            thread.join(2)
        self.h.watch.hang_up.assert_called_once()
        self.assertIsNone(self.s.active)
        self.assertIsNone(self.s.db.get_call(self.cid)['phone_ended_at'])

    def test_stalled_reader_pauses_audio_then_recovers_to_physical_end(self):
        self.report('active');self.h.observed-=6;self.s.bot=Mock()
        bot=self.s.bot;released=threading.Event()
        def later():
            released.wait(4)
            return Observation('ended','已断开',binding='number')
        self.h.watch.poll.side_effect=later
        thread=threading.Thread(target=self.s.line._watch_phone,args=(self.cid,self.h),daemon=True)
        thread.start()
        try:
            deadline=time.monotonic()+2
            while not bot.stop.called and time.monotonic()<deadline:time.sleep(.03)
            self.assertTrue(bot.stop.called)
            self.assertFalse(self.s._current()['phone_fresh'])
            with self.assertRaises(ValueError):self.s.line.op_record_start()
        finally:released.set();thread.join(4)
        self.assertFalse(thread.is_alive())
        self.assertTrue(self.s._current()['phone_ended_at'])

    def test_temporary_database_failure_does_not_end_watcher_or_release_line(self):
        self.report('active');self.h.watch.poll.return_value=Observation('ended','已断开',binding='number')
        real_mark=self.s.db.mark_phone;seen=[]
        def retry(*args):
            seen.append(args)
            if len(seen)==1:raise RuntimeError('simulated transient write failure')
            return real_mark(*args)
        with patch.object(self.s.db,'mark_phone',side_effect=retry):
            self.s.line._watch_phone(self.cid,self.h)
        self.assertEqual(len(seen),2)
        self.assertTrue(self.s._current()['phone_ended_at'])
