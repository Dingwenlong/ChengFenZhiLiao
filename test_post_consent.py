import queue
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from desktop import App
from electron_service import Service, post_consent_error


class PostCallConsentTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        self.service=Service(self.root)
        self.addCleanup(self.service.op_shutdown,True)
        self.db=self.service.db
        contacts=self.root/'sample.csv'
        contacts.write_text('姓名,手机号\n测试客户,13800000001\n',encoding='utf-8-sig')
        self.db.import_file(contacts)
        self.db.set_permission(1,'allowed','本地测试')
        self.db.make_queue()
        self.service.config.update(auto_analyze=True,key='test-only',ark_key='test-only')

    def connected(self,post,provider='openai',ark_grant=False):
        ident=self.db.start_call(self.db.queue()[0]['id'],inference_provider=provider)
        self.service.active=ident
        self.db.mark_phone(ident,'active')
        self.db.set_recording_consent(ident,ark_analysis_authorized=ark_grant,
            verbal=('本通授权测试','我同意本次通话',True,post))
        recording=self.service.record_dir/'local-fixture.wav'
        recording.write_bytes(b'fixture')
        self.db.attach_recording(ident,recording)
        return ident

    def legacy_client(self,ident):
        app=App.__new__(App)
        app.db=self.db
        app.history_call=lambda:self.db.get_call(ident)
        app.jobs=queue.Queue()
        app.events=queue.Queue()
        app.cloud_busy=False
        app.status=Mock()
        app.key=Mock()
        app.key.get.return_value='test-only'
        return app

    def test_record_only_never_queues_from_finish_and_denies_manual_requests(self):
        ident=self.connected(False)
        with patch.object(self.service,'op_process',wraps=self.service.op_process) as process:
            self.service.op_finish('connected')
            process.assert_not_called()
        legacy=self.legacy_client(ident)
        for kind in ('asr','facts','both'):
            with self.subTest(kind=kind):
                with self.assertRaisesRegex(ValueError,'事后'):
                    self.service.op_process(ident,kind)
                with self.assertRaisesRegex(ValueError,'事后'):
                    legacy.run_ai(kind)

    def test_both_workers_recheck_existing_job_before_upload(self):
        ident=self.connected(False)
        self.service.op_finish('connected',auto_analyze=False)
        legacy=self.legacy_client(ident)
        with patch('electron_service.transcribe') as e_asr,patch('electron_service.analyze') as e_facts, \
             patch('desktop.transcribe') as tk_asr,patch('desktop.analyze') as tk_facts:
            self.service.jobs.put((ident,'both','test-only','',None))
            self.service.jobs.join()
            legacy.jobs.put(('both',ident,'test-only',''))
            legacy.next_job()
            self.assertEqual(legacy.events.get(timeout=3)[0],'error')
            for remote in (e_asr,e_facts,tk_asr,tk_facts):remote.assert_not_called()

    def test_ark_approval_cannot_be_sent_to_a_different_provider(self):
        ident=self.connected(True,'ark',True)
        self.service.op_finish('connected',auto_analyze=False)
        legacy=self.legacy_client(ident)
        with self.assertRaisesRegex(ValueError,'方舟'):
            legacy.run_ai('facts')
        with patch('electron_service.transcribe',return_value='已收悉') as asr, \
             patch('electron_service.analyze',return_value={}) as facts:
            self.service.op_process(ident,'both')
            self.service.jobs.join()
            asr.assert_called_once()
            facts.assert_called_once_with('已收悉','test-only',purpose='product',provider='ark')

    def test_permission_checked_again_between_transcription_and_analysis(self):
        ident=self.connected(True,'ark',True)
        self.service.op_finish('connected',auto_analyze=False)
        def transcribe(*args):
            with self.db._db(write=True) as conn:
                conn.execute('UPDATE calls SET ark_analysis_consent_at=NULL WHERE id=?',(ident,))
            return '只转写'
        with patch('electron_service.transcribe',side_effect=transcribe),patch('electron_service.analyze') as facts:
            self.service.op_process(ident,'both')
            self.service.jobs.join()
            facts.assert_not_called()
        self.assertEqual(self.db.get_call(ident)['transcript'],'只转写')

    def test_incomplete_or_purged_automated_grant_fails_closed(self):
        ident=self.connected(True)
        self.service.op_finish('connected',auto_analyze=False)
        grant=self.db.get_call(ident)
        for key in ('automated_post','automated_consent_quote','automated_consent_prompt'):
            with self.subTest(key=key):
                self.assertTrue(post_consent_error(dict(grant,**{key:None}),'asr'))
        self.db.delete_call_data(ident)
        with self.assertRaisesRegex(ValueError,'事后'):
            self.service.op_process(ident,'asr')
