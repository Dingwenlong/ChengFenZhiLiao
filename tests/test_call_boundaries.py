"""Exercise terminal phone events without calling a real phone, microphone or provider."""
import threading
import time
import unittest
from array import array
from unittest.mock import patch

from tests import test_auto_calls as fixtures
from tests.test_article_fixtures import article_tasks, begin_task
from tests.test_unattended_consent import ConsentDevices
from backend.calls.unattended_consent import ask_consent


class CallBoundaries(unittest.TestCase):
    def setUp(self):
        c=self.case=fixtures.UnattendedCalls()
        c.setUp()
        self.addCleanup(c.doCleanups)
        self.s=c.s
        self.wait=c.wait
        self.audio=c.audio
        self.transcribe=c.stack.enter_context(patch('backend.storage.history.transcribe',return_value='测试转写'))
        self.analyze=c.stack.enter_context(patch('backend.storage.history.analyze',return_value={}))
        c.stack.enter_context(patch('backend.tasks.dispatch._ffmpeg'))
        c.recorder.side_effect=None
        recording=self.s.record_dir/'synthetic.wav'
        recording.write_bytes(b'RIFF')
        c.recorder.return_value.stop.return_value=recording
        self.s.call('settings',dict(caller_device='test-in',agent_device='test-out',auto_analyze=True))

    def start(self):
        c=self.case
        article=self.s.workspace.op_article_publish('到店提醒','请携带预约凭证到东区门店。','notice')
        check=self.s.workspace.op_article_check(article['id'],[dict(contact_id=1,params={})])
        self.s.call('unattended_start',dict(caller_name='测试门店',article_token=check['token'],
                                             record_calls=True,notice_scope_checked=True))
        self.wait(lambda:c.watches and c.watches[0].dispatched_once.is_set())
        self.watch=c.watches[0]
        self.watch.report('active')
        self.wait(lambda:self.s.voice_phase=='listening')
        self.ident=self.s.active

    def delayed(self,words,shutdown=False):
        pending,release=threading.Event(),threading.Event()
        self.addCleanup(release.set)
        def recognize(*args):
            pending.set()
            if not release.wait(10):raise TimeoutError
            return words
        self.case.recognize.side_effect=recognize
        self.start()
        self.audio.remote_utterance()
        self.assertTrue(pending.wait(3))
        if shutdown:self.s.call('shutdown',{'force':True})
        else:self.watch.report('ended')
        if not shutdown:
            self.wait(lambda:self.s.db.get_call(self.ident)['ended_at'])
            self.s.jobs.join()
        self.transcribe.assert_not_called()
        return release

    def test_pending_recognition_blocks_all_post_paths_and_late_withdrawal_erases(self):
        release=self.delayed('请停止录音')
        for kind in ('asr','facts','both'):
            with self.assertRaisesRegex(ValueError,'复核'):
                self.s.call('process',dict(call_id=self.ident,kind=kind))
        self.s.jobs.put((self.ident,'both','fake','','fake'))
        self.s.jobs.join()
        self.transcribe.assert_not_called()
        release.set()
        self.wait(lambda:not self.s.db.get_call(self.ident)['recording_consent'])
        self.assertFalse(self.s.db.get_call(self.ident)['recording'])
        self.analyze.assert_not_called()

    def test_early_opt_out_before_hangup_is_durable_and_stays_local(self):
        c=self.case
        self.s.call('settings',dict(input_id=7,output_id=8))
        device=ConsentDevices([])
        device.during=[1500]*9
        def hang_up():
            c.watches[0].report('ended')
            self.wait(lambda:self.s.handset.state=='disconnected')
        device.on_write=hang_up
        c.stack.enter_context(patch('backend.calls.unattended_consent._sound',return_value=device))
        c.ask.side_effect=ask_consent
        c.prepare.return_value.return_value='以后不要再联系我'
        c.start((1,),purpose='product')
        self.wait(lambda:c.watches and c.watches[0].dispatched_once.is_set())
        c.watches[0].report('active')
        self.wait(lambda:self.s.batch is None)
        with self.s.db._db() as db:
            self.assertEqual(db.execute('SELECT permission FROM contacts WHERE id=1').fetchone()[0],'blocked')
            self.assertEqual(db.execute('SELECT outcome FROM calls').fetchone()[0],'declined')
        c.recorder.assert_not_called()
        c.recognize.assert_not_called()
        self.transcribe.assert_not_called()
        self.analyze.assert_not_called()

    def test_completed_clear_recognition_resumes_once(self):
        self.delayed('收到了').set()
        self.wait(lambda:self.analyze.called)
        self.s.jobs.join()
        self.transcribe.assert_called_once()
        self.analyze.assert_called_once()

    def test_restart_cannot_clear_pending_review(self):
        self.delayed('好的',shutdown=True).set()
        reopened=fixtures.Service(self.s.folder)
        self.addCleanup(reopened.op_shutdown,True)
        self.assertEqual(reopened.db.get_call(self.ident)['outcome'],'dispatch_pending')
        reopened.call('resolve_dispatch',dict(call_id=self.ident,outcome='connected',phone_checked=True))
        with self.assertRaisesRegex(ValueError,'复核'):
            reopened.call('process',dict(call_id=self.ident,kind='asr'))
        self.transcribe.assert_not_called()

    def test_unfinished_speech_checked_locally_without_tail_silence(self):
        local=self.case.stack.enter_context(patch('backend.integrations.guided_voice.load_recognizer'))
        local.return_value.return_value='请停止录音'
        self.start()
        for _ in range(12):self.audio.callback(array('h',[1500]*640).tobytes(),640,None,None)
        self.watch.report('ended')
        self.wait(lambda:self.s.db.get_call(self.ident)['ended_at'])
        self.wait(lambda:not self.s.db.get_call(self.ident)['recording_consent'])
        local.return_value.assert_called_once()
        self.case.recognize.assert_not_called()
        self.transcribe.assert_not_called()

    def test_seat_grant_cannot_override_a_cut_off_last_utterance(self):
        local=self.case.stack.enter_context(patch('backend.integrations.guided_voice.load_recognizer'))
        local.return_value.return_value='我想说'
        task,=article_tasks(self.s.db,[1],book=self.s.articles,runs=self.s.article_runs)
        ident=begin_task(self.s,task)
        def call(op,**values):
            return self.s.call(op,dict(call_id=ident,**values))
        call('mark_connected')
        call('consent',article_authorized=True,ark_analysis_authorized=True)
        call('record_start')
        call('bot_start')
        self.wait(lambda:self.s.voice_phase=='listening')
        for _ in range(8):self.audio.callback(array('h',[1500]*640).tobytes(),640,None,None)
        call('finish',outcome='connected')
        self.wait(lambda:ident not in self.s.post_reviews)
        self.assertEqual(self.s.db.get_call(ident)['automated_post'],-1)
        with self.assertRaisesRegex(ValueError,'复核'):
            call('process',kind='asr')
        local.return_value.assert_called_once()
        self.transcribe.assert_not_called()

    def handoff(self):
        self.case.recognize.side_effect=RuntimeError('测试故障')
        self.start()
        self.audio.remote_utterance()
        self.wait(lambda:self.s.batch is None)
        self.assertGreater(self.s._current()['handoff_remaining'],0)

    @patch('backend.calls.auto_calls.HANDOFF_TIMEOUT',.45,create=True)
    def test_unclaimed_line_requests_one_verified_release_and_waits_for_ack(self):
        self.handoff()
        self.wait(lambda:self.watch.hangup_sent)
        self.assertEqual(self.s.active,self.ident)
        self.assertTrue(self.s._current()['phone_hangup_pending'])
        self.watch.report('ended')
        self.wait(lambda:self.s.active is None)
        self.assertEqual(self.watch.hangups,1)
        self.assertTrue(self.s.db.get_call(self.ident)['ended_at'])
        self.assertEqual(len(self.case.dials),1)

    @patch('backend.calls.auto_calls.HANDOFF_TIMEOUT',.45,create=True)
    def test_explicit_takeover_cancels_deadline(self):
        self.handoff()
        self.s.call('handoff',dict(call_id=self.ident))
        time.sleep(.65)
        self.assertEqual(self.s.active,self.ident)
        self.assertEqual(self.s._current()['handoff_remaining'],0)
        self.assertEqual(self.watch.hangups,0)

    @patch('backend.calls.auto_calls.HANDOFF_TIMEOUT',1.2,create=True)
    def test_untrusted_phone_state_never_uses_global_hangup_key(self):
        self.handoff()
        self.watch.report('ambiguous')
        self.wait(lambda:self.s.handset.review)
        time.sleep(1.35)
        self.assertEqual(self.watch.hangups,0)
        self.assertEqual(self.s.active,self.ident)
        self.assertEqual(len(self.case.dials),1)
