import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from backend.integrations import android_phone
from backend.integrations.media import RecordingPublishError
from backend.integrations.phone_watch import Observation
from tests.test_article_fixtures import allow_sample_contacts, begin_task
from backend.app.service import Service


class ElectronServiceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.s = Service(self.root)
        self.addCleanup(lambda: self.s.op_shutdown(force=True) if not self.s.closed else None)

    def populated(self):
        self.tasks = allow_sample_contacts(self.s)

    def test_import_rpcs_reject_unc_paths_before_file_access(self):
        for path in (r'\\server\share\document.csv','//server/share/document.csv'):
            for op,args in [('import_file',{'kind':'contacts'}),('article_file',{})]:
                with self.subTest(path=path,op=op),patch.object(Path,'is_file') as probe:
                    with self.assertRaisesRegex(ValueError,'本机'):self.s.call(op,{**args,'path':path})
                    probe.assert_not_called()

    def test_finish_commits_call_even_when_recording_fails(self):
        self.populated()
        ident=begin_task(self.s,self.tasks[0])
        self.s.rec=Mock()
        self.s.rec.stop.side_effect=RuntimeError('录音设备不可用')
        self.s.notify=Mock()
        self.assertTrue(self.s.call('finish',{'outcome':'no_answer'}))
        self.assertIsNone(self.s.active)
        self.assertEqual(self.s.db.get_call(ident)['outcome'],'no_answer')
        self.s.notify.assert_any_call('error','通话已保存，录音保存失败。录音设备不可用')

    def test_shutdown_completes_other_cleanup_after_recording_failure(self):
        self.populated()
        ident=begin_task(self.s,self.tasks[0])
        self.s.rec=Mock()
        self.s.rec.stop.side_effect=RuntimeError('录音设备不可用')
        with self.assertRaisesRegex(RuntimeError,'录音设备不可用'):
            self.s.call('shutdown',{'force':True})
        self.assertTrue(self.s.closed)
        self.assertIsNone(self.s.active)
        self.assertEqual(self.s.db.get_call(ident)['outcome'],'interrupted')

    def test_stop_waits_for_worker_and_blocks_reusing_its_device(self):
        worker=Mock()
        bot=self.s.bot=Mock(thread=worker)
        self.s.call('bot_stop',{})
        bot.stop.assert_called_once()
        timeout=worker.join.call_args.kwargs['timeout']
        self.assertTrue(0<timeout<=2)
        worker.is_alive.return_value=True
        with self.assertRaisesRegex(ValueError,'释放音频设备'):self.s.call('bot_start',{})
        worker.is_alive.return_value=False
        with self.assertRaisesRegex(ValueError,'先开始'):self.s.call('bot_start',{})
        current=threading.current_thread()
        self.s.bot=Mock(thread=current)
        with patch.object(current,'join') as join:
            self.s.call('bot_stop',{})
            join.assert_not_called()

    def test_media_delete_survives_database_and_filesystem_failures(self):
        self.populated()
        ident=begin_task(self.s,self.tasks[0])
        self.s.call('consent',{})
        path=self.s.record_dir/'recording.wav'
        path.write_bytes(b'fixture')
        self.s.db.attach_recording(ident,path)
        self.s.call('finish',{'outcome':'connected'})
        with patch.object(self.s.db,'delete_call_data',side_effect=RuntimeError('DB unavailable')):
            with self.assertRaises(RuntimeError):self.s.call('delete_media',{'call_id':ident})
        self.assertTrue(path.exists())
        self.assertEqual(self.s.db.get_call(ident)['recording'],str(path))
        with patch.object(Path,'unlink',side_effect=PermissionError):
            with self.assertRaises(PermissionError):self.s.call('delete_media',{'call_id':ident})
        self.assertEqual(self.s.db.get_call(ident)['recording'],'')
        self.assertTrue(path.exists())
        self.assertTrue(self.s.history.op_call_detail(ident)['pending_media_delete'])
        self.assertTrue(self.s.call('delete_media',{'call_id':ident}))
        self.assertFalse(path.exists())
        self.assertFalse(self.s.history.op_call_detail(ident)['pending_media_delete'])

    def test_late_withdrawal_cleans_staged_recording_on_ended_call(self):
        self.populated()
        ident=begin_task(self.s,self.tasks[0])
        self.s.call('consent',{})
        staged=self.s.record_dir/'.recording-fixture.wav'
        staged.write_bytes(b'fixture')
        self.s.rec=Mock()
        self.s.rec.stop.side_effect=RecordingPublishError(staged)
        self.s.call('finish',{'outcome':'connected'})
        self.assertEqual(self.s.db.get_call(ident)['recording'],str(staged))
        with patch.object(Path,'unlink',side_effect=PermissionError),self.assertRaises(PermissionError):
            self.s.line._revoke_call(self.s.db.get_call(ident))
        self.assertFalse(self.s.db.get_call(ident)['recording_consent'])
        self.assertTrue(self.s.history.op_call_detail(ident)['pending_media_delete'])
        self.s.call('delete_media',{'call_id':ident})
        self.assertFalse(staged.exists())

    def test_post_call_results_are_discarded_after_consent_is_withdrawn(self):
        self.s.devices.op_settings(audio_transport='local',key='fixture',ark_key='fixture')
        self.populated()
        for qid,kind in [(1,'asr'),(2,'facts')]:
            with self.subTest(kind=kind):
                ident=begin_task(self.s,self.tasks[qid-1])
                self.s.line.op_mark_connected()
                self.s.call('consent',{'ark_analysis_authorized':True})
                path=self.s.record_dir/f'{qid}.wav'
                path.write_bytes(b'fixture')
                self.s.db.attach_recording(ident,path)
                self.s.call('finish',{'outcome':'connected'})
                self.s.db.save_transcript(ident,'原始转写')
                started=threading.Event();release=threading.Event();finished=threading.Event()
                def delayed(*args,**kwargs):
                    started.set()
                    if not release.wait(5):raise RuntimeError('测试等待授权撤回超时')
                    return '迟到的转写' if kind=='asr' else {'summary':'迟到的分析'}
                self.s.notify=lambda event,msg:finished.set() if event=='changed' else None
                operation='transcribe' if kind=='asr' else 'analyze'
                with patch('backend.storage.history.'+operation,side_effect=delayed):
                    self.s.call('process',{'call_id':ident,'kind':kind})
                    try:
                        self.assertTrue(started.wait(3))
                        with self.s.lock:self.s.line._revoke_call(self.s.db.get_call(ident))
                    finally:release.set()
                    self.assertTrue(finished.wait(3))
                saved=self.s.db.get_call(ident)
                self.assertEqual((saved['recording_consent'],saved['transcript'],saved['analysis']),(0,'',{}))

    def test_adb_uses_configured_sdk_and_pins_the_selected_device(self):
        tools_dir=self.root/'sdk'/'platform-tools'
        tools_dir.mkdir(parents=True)
        adb=tools_dir/('adb.exe' if os.name=='nt' else 'adb')
        adb.touch()
        with patch.dict(os.environ,{'ANDROID_HOME':str(tools_dir.parent)}), patch('backend.integrations.android_phone.shutil.which',return_value=None):
            self.assertEqual(android_phone.adb_executable(),str(adb))
            with patch('backend.integrations.android_phone._run',side_effect=['List of devices attached\npaired-target\tdevice\n','Starting activity']) as run:
                phone=android_phone.connected_phone()
                self.assertEqual(android_phone.dial(phone,'19200000001'),'paired-target')
                self.assertEqual(run.call_args.args,(str(adb),'-s','paired-target','shell','am','start','-a','android.intent.action.CALL','-d','tel:19200000001'))
            with patch('backend.integrations.android_phone._run',return_value='List of devices attached\nother-device\tdevice\n') as run:
                with self.assertRaisesRegex(ValueError,'同一部'):android_phone.hang_up('paired-target')
                run.assert_called_once_with(str(adb),'devices')

    def test_adb_before_dispatch_preserves_queue_and_after_dispatch_requires_review(self):
        self.s.devices.op_settings(audio_transport='local')
        self.populated()
        task=self.tasks[0]
        with patch('backend.integrations.android_phone.adb_executable',return_value='adb'),patch('backend.integrations.android_phone._run',return_value='List of devices attached\n'):
            with self.assertRaisesRegex(ValueError,'未连接'):begin_task(self.s,task,'adb')
        self.assertIsNone(self.s.active)
        self.assertEqual(self.s.db.queue()[0]['status'],'queued')
        self.assertEqual(self.s.op_snapshot()['calls'],[])
        with patch('backend.integrations.android_phone.connected_phone',return_value=('adb','test-device')), \
             patch('backend.calls.session.TelecomWatch') as watch, \
             patch('backend.integrations.android_phone.dial',side_effect=RuntimeError('操作未获确认')) as dial:
            watch.return_value.arm.return_value = Observation('ready','手机空闲')
            with self.assertRaisesRegex(RuntimeError,'未获确认'):begin_task(self.s,task,'adb')
            with self.assertRaisesRegex(ValueError,'进行中'):begin_task(self.s,task,'adb')
            dial.assert_called_once()
        self.assertIsNotNone(self.s.active)
        self.assertEqual(self.s.op_activity()['stats']['total'],0)

    def test_cloud_queue_and_playback_path(self):
        self.s.devices.op_settings(audio_transport='local',ark_key='fixture')
        self.populated();ident=begin_task(self.s,self.tasks[0]);self.s.line.op_mark_connected();self.s.call('consent',{'ark_analysis_authorized':True})
        audio=self.s.record_dir/'fixture.wav';audio.write_bytes(b'test');self.s.db.attach_recording(ident,audio)
        self.assertEqual(self.s.call('playback',{'call_id':ident}),str(audio))
        ready=threading.Event();release=threading.Event();done=threading.Event()
        def asr(*args):
            ready.set();release.wait(3);return '测试文字'
        self.s.notify=lambda kind,message:done.set() if kind=='changed' else None
        with patch('backend.storage.history.transcribe',side_effect=asr), patch('backend.storage.history.analyze',return_value={'summary':{'value':'测试','evidence':'测试'}}):
            self.s.call('settings',{'key':'never-leak','auto_analyze':True})
            self.s.call('finish',{'outcome':'connected'})
            self.assertTrue(ready.wait(2));self.assertTrue(self.s.call('snapshot',{})['busy'])
            with self.assertRaises(ValueError):self.s.call('delete_media',{'call_id':ident})
            release.set();self.assertTrue(done.wait(3))
        self.assertNotIn('never-leak',json.dumps(self.s.call('snapshot',{})))
        self.assertEqual(self.s.call('call_detail',{'call_id':ident})['call']['transcript'],'测试文字')
        self.s.call('delete_media',{'call_id':ident});self.assertFalse(audio.exists())

    def test_seeded_article_demo_uses_checked_version_and_only_text_receipts(self):
        folder = self.root/'demo'
        env = dict(CALL_DESK_SDK_DEMO='1',CALL_DESK_DATA=str(folder),CALL_DESK_SEED_DEMO='1')
        with patch.dict(os.environ, env), patch('backend.integrations.android_phone.dial') as dial, patch('backend.dialogue.article_dialogue._complete') as cloud:
            demo = Service(folder)
            self.addCleanup(demo.op_shutdown,True)
            state = demo.call('snapshot',{})
            self.assertTrue(state['article_demo_enabled'])
            product = next(row for row in state['articles'] if row['purpose']=='product')
            checked = demo.call('article_check',dict(article_id=product['id'],recipients=[
                dict(contact_id=r['id'],params={}) for r in state['contacts']]))
            self.assertTrue(checked['token'],checked['issues'])
            first = demo.call('article_demo_start',dict(article_token=checked['token']))['call_id']
            demo.call('mark_connected',{})
            demo.call('consent',dict(article_authorized=True))
            demo.call('bot_start',{})
            reply = demo.call('article_demo_turn',dict(call_id=first,text='标准价是多少？'))['plan']
            self.assertIn('98',reply['text'])
            self.assertTrue(reply['citations'])
            demo.call('finish',dict(outcome='connected'))
            detail = demo.call('call_detail',dict(call_id=first))
            self.assertEqual(detail['article']['version'],product['version'])
            self.assertEqual([row['event'] for row in detail['article']['turns']],['preview','preview'])
            self.assertFalse(detail['call']['recording'])
            self.assertNotEqual(demo.call('article_demo_next',{})['call_id'],first)
            cloud.assert_not_called()
            dial.assert_not_called()

    def test_stdio_and_shared_instance_lock(self):
        env={**os.environ,'CALL_DESK_DATA':str(self.root/'isolated'),'PYTHONDONTWRITEBYTECODE':'1'}
        cmd=[sys.executable,'-B','-m','backend']
        with subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf-8',env=env) as first:
            first.stdin.write('{"id":1,"op":"snapshot"}\n');first.stdin.flush()
            self.assertEqual(json.loads(first.stdout.readline())['result']['contacts'],[])
            second=subprocess.run(cmd,input='',capture_output=True,text=True,encoding='utf-8',env=env,timeout=10)
            self.assertNotEqual(second.returncode,0);self.assertEqual(json.loads(second.stdout)['event'],'fatal')
            stdout,stderr=first.communicate('{"id":2,"op":"unsupported"}\n{"id":3,"op":"shutdown"}\n',timeout=10)
            error,shutdown=map(json.loads,stdout.splitlines())
            self.assertFalse(error['ok'])
            self.assertIn('Traceback',stderr)
            self.assertIn('ValueError',stderr)
            self.assertTrue(shutdown['ok']);self.assertEqual(first.returncode,0)


if __name__=='__main__':unittest.main()
