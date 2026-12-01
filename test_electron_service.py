import csv
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import android_phone
from catalog import PRODUCT_HEADERS
from electron_service import Service


class ElectronServiceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.s = Service(self.root)
        self.addCleanup(lambda: self.s.op_shutdown(force=True) if not self.s.closed else None)

    def sheet(self, name, rows):
        path=self.root/(name+'.csv')
        with path.open('w',encoding='utf-8-sig',newline='') as out: csv.writer(out).writerows(rows)
        return str(path)

    def populated(self):
        db=self.s
        contacts=self.sheet('contacts',[['姓名','手机号'],['虚构甲','13800000001'],['虚构乙','13800000002']])
        db.call('import_file',{'kind':'contacts','path':contacts})
        self.assertEqual(db.call('make_queue',{}),0)
        for i in (1,2):db.call('permission',{'contact_id':i,'permission':'allowed','evidence':'测试许可'})
        data=[list(PRODUCT_HEADERS)]
        for pid,tag in [('TESTA','便携'),('TESTB','防水')]:
            for topic,text in [('推荐介绍',f'标识{pid}'),('价格',f'{pid}测试定价')]:
                data.append([pid,1,pid,topic,text,'测试目录','2020-01-01','2099-01-01','发布',tag])
        db.call('import_file',{'kind':'products','path':self.sheet('catalog',data)})
        for i,tag in [(1,'便携'),(2,'防水')]:
            db.call('profile',{'contact_id':i,'tags':[tag],'source':'测试记录','preferred':''})
        self.assertEqual(db.call('make_queue',{}),2)

    def test_adb_uses_configured_sdk_and_pins_the_selected_device(self):
        tools_dir=self.root/'sdk'/'platform-tools'
        tools_dir.mkdir(parents=True)
        adb=tools_dir/('adb.exe' if os.name=='nt' else 'adb')
        adb.touch()
        with patch.dict(os.environ,{'ANDROID_HOME':str(tools_dir.parent)}), patch('android_phone.shutil.which',return_value=None):
            self.assertEqual(android_phone.adb_executable(),str(adb))
            with patch('android_phone._run',side_effect=['List of devices attached\npaired-target\tdevice\n','Starting activity']) as run:
                phone=android_phone.connected_phone()
                self.assertEqual(android_phone.dial(phone,'19200000001'),'paired-target')
                self.assertEqual(run.call_args.args,(str(adb),'-s','paired-target','shell','am','start','-a','android.intent.action.CALL','-d','tel:19200000001'))
            with patch('android_phone._run',return_value='List of devices attached\nother-device\tdevice\n') as run:
                with self.assertRaisesRegex(ValueError,'同一部'):android_phone.hang_up('paired-target')
                run.assert_called_once_with(str(adb),'devices')

    def test_adb_before_dispatch_preserves_queue_and_after_dispatch_requires_review(self):
        self.s.op_settings(audio_transport='local')
        self.populated()
        q=self.s.db.queue()[0]['id']
        with patch('android_phone.adb_executable',return_value='adb'),patch('android_phone._run',return_value='List of devices attached\n'):
            with self.assertRaisesRegex(ValueError,'未连接'):self.s.op_start_call(q,'adb')
        self.assertIsNone(self.s.active)
        self.assertEqual(self.s.db.queue()[0]['status'],'queued')
        self.assertEqual(self.s.op_snapshot()['calls'],[])
        with patch('android_phone.connected_phone',return_value=('adb','test-device')),patch('android_phone.dial',side_effect=RuntimeError('操作未获确认')) as dial:
            with self.assertRaisesRegex(RuntimeError,'未获确认'):self.s.op_start_call(q,'adb')
            with self.assertRaisesRegex(ValueError,'进行中'):self.s.op_start_call(q,'adb')
            dial.assert_called_once()
        self.assertIsNotNone(self.s.active)
        self.assertEqual(self.s.op_activity()['stats']['total'],0)

    def test_qualified_previews_and_current_version(self):
        self.populated()
        details=self.s.call('product_detail',{'product_id':'TESTA','version':1})
        self.assertEqual(details['faqs'][0]['topic'],'推荐介绍')
        self.assertEqual(details['faqs'][1]['source'],'测试目录')
        initial=self.s.call('preview',{'contact_id':1})
        self.assertEqual(initial['plan']['row']['product_id'],'TESTA')
        self.assertEqual(self.s.call('preview',{'contact_id':2})['plan']['row']['product_id'],'TESTB')
        ask=self.s.call('preview',{'contact_id':1,'question':'多少钱'})['plan']
        self.assertEqual(ask['text'],'TESTA测试定价')
        q=self.s.call('snapshot',{})['queue'][0]
        with patch('os.startfile') as external:
            result=self.s.call('start_call',{'queue_id':q['id'],'mode':'manual'})
            self.assertEqual(result['phone'],'13800000001'); external.assert_not_called()
        with self.assertRaises(ValueError):self.s.call('bot_start',{})
        with self.assertRaises(ValueError):self.s.call('record_start',{})
        self.s.call('consent',{});self.s.call('revoke',{})
        self.s.call('finish',{'outcome':'declined'})
        state=self.s.call('snapshot',{});self.assertIsNone(state['active']);self.assertEqual(state['contacts'][0]['permission'],'blocked')
        self.assertIsNone(self.s.call('preview',{'contact_id':1})['plan']['row'])

    def test_cloud_queue_and_playback_path(self):
        self.s.op_settings(inference_provider='openai',audio_transport='local')
        self.populated();ident=self.s.call('start_call',{'queue_id':1})['call_id'];self.s.call('consent',{})
        audio=self.s.record_dir/'fixture.wav';audio.write_bytes(b'test');self.s.db.attach_recording(ident,audio)
        self.assertEqual(self.s.call('playback',{'call_id':ident}),str(audio))
        ready=threading.Event();release=threading.Event();done=threading.Event()
        def asr(*args):
            ready.set();release.wait(3);return '测试文字'
        self.s.notify=lambda kind,message:done.set() if kind=='changed' else None
        with patch('electron_service.transcribe',side_effect=asr), patch('electron_service.analyze',return_value={'summary':{'value':'测试','evidence':'测试'}}):
            self.s.call('settings',{'key':'never-leak','auto_analyze':True})
            self.s.call('finish',{'outcome':'connected'})
            self.assertTrue(ready.wait(2));self.assertTrue(self.s.call('snapshot',{})['busy'])
            with self.assertRaises(ValueError):self.s.call('delete_media',{'call_id':ident})
            release.set();self.assertTrue(done.wait(3))
        self.assertNotIn('never-leak',json.dumps(self.s.call('snapshot',{})))
        self.assertEqual(self.s.call('call_detail',{'call_id':ident})['call']['transcript'],'测试文字')
        self.s.call('delete_media',{'call_id':ident});self.assertFalse(audio.exists())

    def test_preparation_and_authorization_do_not_share_clearance(self):
        self.populated()
        self.s.call('permission', {'contact_id': 1, 'permission': 'pending'})
        pending = self.s.call('preview', {'contact_id': 1})['plan']['row']
        self.assertEqual(pending['product_id'], 'TESTA')
        self.assertEqual(self.s.catalog.options(1), [])
        self.assertNotIn(1, {r['contact_id'] for r in self.s.call('snapshot', {})['queue']})
        self.s.call('permission', {'contact_id': 1, 'permission': 'allowed', 'evidence': '测试许可'})
        self.s.call('make_queue', {})
        queue_id = next(r['id'] for r in self.s.db.queue() if r['contact_id'] == 1)
        call_id = self.s.call('start_call', {'queue_id':queue_id,'mode':'manual'})['call_id']
        self.s.call('consent', {})
        from product_dialogue import ProductDialogue
        call = ProductDialogue(self.s.db, self.s.catalog, self.s.profiles, 1, call_id)
        self.assertTrue(call.authorize(call.initial()))
        price = call.reply('多少钱')
        self.assertTrue(call.still_current(price))
        rows = [list(PRODUCT_HEADERS), ['TESTA',2,'TESTA','推荐介绍','新版介绍','新文档','2021-01-01','2099-01-01','发布','便携'],
                ['TESTA',2,'TESTA','价格','新版测试价','新文档','2021-01-01','2099-01-01','发布','便携']]
        self.s.call('import_file',{'kind':'products','path':self.sheet('update',rows)})
        self.assertFalse(call.authorize(price))
        updated = call.reply('多少钱')
        self.assertEqual(updated['text'],'新版测试价')
        self.assertTrue(call.authorize(updated))
        self.assertEqual([x['version'] for x in self.s.catalog.history(call_id)], [1,2])
        self.assertEqual(call.reply('其实我更看重防水')['row']['product_id'],'TESTB')

    def test_stdio_and_shared_instance_lock(self):
        env={**os.environ,'CALL_DESK_DATA':str(self.root/'isolated'),'PYTHONDONTWRITEBYTECODE':'1'}
        cmd=[sys.executable,'-B',str(Path(__file__).with_name('electron_service.py'))]
        with subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf-8',env=env) as first:
            first.stdin.write('{"id":1,"op":"snapshot"}\n');first.stdin.flush()
            self.assertEqual(json.loads(first.stdout.readline())['result']['contacts'],[])
            second=subprocess.run(cmd,input='',capture_output=True,text=True,encoding='utf-8',env=env,timeout=10)
            self.assertNotEqual(second.returncode,0);self.assertEqual(json.loads(second.stdout)['event'],'fatal')
            stdout,_=first.communicate('{"id":2,"op":"shutdown"}\n',timeout=10)
            self.assertTrue(json.loads(stdout)['ok']);self.assertEqual(first.returncode,0)


if __name__=='__main__':unittest.main()
