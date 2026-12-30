import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_article_fixtures import allow_sample_contacts, begin_task
from backend.app.service import Service
from backend.calls.authorization import post_consent_error


class PostCallConsentTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        self.service=Service(self.root)
        self.addCleanup(self.service.op_shutdown,True)
        self.db=self.service.db
        self.task, = allow_sample_contacts(self.service, 1)
        self.service.config.update(auto_analyze=True,key='test-only',ark_key='test-only')

    def connected(self,post,ark_grant=False):
        ident=begin_task(self.service,self.task)
        self.db.mark_phone(ident,'active')
        self.db.set_recording_consent(ident,ark_analysis_authorized=ark_grant,
            verbal=('本通授权测试','我同意本次通话',True,post))
        recording=self.service.record_dir/'local-fixture.wav'
        recording.write_bytes(b'fixture')
        self.db.attach_recording(ident,recording)
        return ident

    def test_record_only_never_queues_from_finish_and_denies_manual_requests(self):
        ident=self.connected(False)
        with patch.object(self.service.history,'op_process',wraps=self.service.history.op_process) as process:
            self.service.line.op_finish('connected')
            process.assert_not_called()
        for kind in ('asr','facts','both'):
            with self.subTest(kind=kind):
                with self.assertRaisesRegex(ValueError,'事后'):
                    self.service.history.op_process(ident,kind)

    def test_worker_rechecks_existing_job_before_upload(self):
        ident=self.connected(False)
        self.service.line.op_finish('connected',auto_analyze=False)
        with patch('backend.storage.history.transcribe') as asr, patch('backend.storage.history.analyze') as facts:
            self.service.jobs.put((ident,'both','test-only','',None))
            self.service.jobs.join()
            asr.assert_not_called()
            facts.assert_not_called()

    def test_post_call_analysis_uses_authorized_ark_provider(self):
        ident=self.connected(True,ark_grant=True)
        self.service.line.op_finish('connected',auto_analyze=False)
        with patch('backend.storage.history.transcribe',return_value='已收悉') as asr, \
             patch('backend.storage.history.analyze',return_value={}) as facts:
            self.service.history.op_process(ident,'both')
            self.service.jobs.join()
            asr.assert_called_once()
            facts.assert_called_once_with('已收悉','test-only',purpose='product')

    def test_permission_checked_again_between_transcription_and_analysis(self):
        ident=self.connected(True,ark_grant=True)
        self.service.line.op_finish('connected',auto_analyze=False)
        def transcribe(*args):
            with self.db._db(write=True) as conn:
                conn.execute('UPDATE calls SET ark_analysis_consent_at=NULL WHERE id=?',(ident,))
            return '只转写'
        with patch('backend.storage.history.transcribe',side_effect=transcribe),patch('backend.storage.history.analyze') as facts:
            self.service.history.op_process(ident,'both')
            self.service.jobs.join()
            facts.assert_not_called()
        self.assertEqual(self.db.get_call(ident)['transcript'],'只转写')

    def test_incomplete_or_purged_automated_grant_fails_closed(self):
        ident=self.connected(True)
        self.service.line.op_finish('connected',auto_analyze=False)
        grant=self.db.get_call(ident)
        for key in ('automated_post','automated_consent_quote','automated_consent_prompt'):
            with self.subTest(key=key):
                self.assertTrue(post_consent_error(dict(grant,**{key:None}),'asr'))
        self.db.delete_call_data(ident)
        with self.assertRaisesRegex(ValueError,'事后'):
            self.service.history.op_process(ident,'asr')
