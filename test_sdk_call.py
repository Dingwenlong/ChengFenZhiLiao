import csv
import os
from pathlib import Path
import shutil
import tempfile
import threading
import unittest
from unittest.mock import patch

from catalog import PRODUCT_HEADERS
from electron_service import Service
from sdk_client import _question_for_model
from sdk_client import AgentWorker


class SdkCallTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/'synthetic'
        self.env=patch.dict(os.environ,{'CALL_DESK_DATA':str(self.path),'CALL_DESK_SDK_DEMO':'1',
            'CALL_DESK_DEMO_MODEL':'fixture','CALL_DESK_SEED_DEMO':'1','OPENAI_API_KEY':''})
        self.env.start();self.addCleanup(self.env.stop)
        self.s=Service(self.path);self.addCleanup(self.s.op_shutdown,True)
        self.call=self.s.call

    def connect(self):
        cid=self.call('start_call',{'queue_id':1,'mode':'manual'})['call_id']
        self.call('mark_connected',{});self.call('consent',{'sdk_authorized':True});return cid

    def test_consent_and_demo_boundaries(self):
        with self.assertRaises(ValueError):self.call('start_call',{'mode':'tel','queue_id':1})
        self.call('start_call',{'mode':'manual','queue_id':1})
        with self.assertRaises(ValueError):self.call('consent',{'sdk_authorized':True})
        self.call('mark_connected',{});self.call('consent',{})
        with self.assertRaises(ValueError):self.call('bot_start',{'mode':'sdk'})
        self.call('settings',{'openai_key':'test-configuration-only'})
        self.assertNotIn('test-configuration-only',str(self.call('snapshot',{})))
        self.assertTrue(self.call('snapshot',{})['settings']['has_openai_key'])
        self.assertNotIn('13800000001',_question_for_model('林之夏的手机是13800000001','林之夏'))

    @unittest.skipUnless(shutil.which('node') and (Path(__file__).parent/'electron/node_modules/@openai/agents').is_dir(),'Install Electron dependencies for SDK integration')
    def test_real_sdk_fixture_change_price_handoff_and_manual_sale(self):
        cid=self.connect(); start=self.call('bot_start',{'mode':'sdk'})
        self.assertEqual(start['plan']['row']['product_id'],'S1')
        turn=lambda question:self.call('sdk_demo_turn',{'text':question})['plan']
        result=turn('我经常出差，更看重续航');self.assertEqual(result['row']['product_id'],'PRO');self.assertEqual(result['sdk_tool'],'record_needs')
        result=turn('多少钱？');self.assertEqual(result['text'],'远航 Pro 的最新审核售价是 128 元一台。');self.assertEqual(result['sdk_tool'],'select_faq')
        path=self.path/'new.csv'
        with path.open('w',encoding='utf-8-sig',newline='') as out:
            data=csv.writer(out);data.writerow(PRODUCT_HEADERS)
            for topic,txt in [('推荐介绍','远航 Pro 适合长续航场景。'),('价格','新版审核售价为 118 元。')]:
                data.writerow(['PRO',3,'远航 Pro',topic,txt,'模拟公告 v3','2020-01-01','2099-12-31','发布','长续航'])
        self.call('import_file',{'kind':'products','path':str(path)})
        self.assertEqual(turn('多少钱？')['text'],'新版审核售价为 118 元。')
        self.assertEqual(turn('能给我打个八折吗？')['kind'],'handoff')
        s=self.call('snapshot',{});self.assertEqual(s['active']['id'],cid);self.assertFalse(s['single_auto']['active']);self.assertEqual(s['stats']['converted'],0)
        with self.assertRaises(ValueError):turn('多少钱？')
        self.assertEqual(self.call('call_detail',{'call_id':cid})['sdk_turns'][-2]['source'],'模拟公告 v3')
        self.call('finish',{'outcome':'connected','converted':True});self.assertEqual(self.call('activity',{})['stats']['converted'],1)
        self.call('delete_media',{'call_id':cid});self.assertEqual(self.call('call_detail',{'call_id':cid})['sdk_turns'],[])

    def test_untrusted_select_cannot_flatten_terms_or_mix_products(self):
        self.connect()
        from product_dialogue import SdkDialogue
        class Wrong:
            def decide(self,*args):return {'decision':{'kind':'select','product_id':'S1','version':2,'topic':'价格'}}
        dialogue=SdkDialogue(self.s.db,self.s.catalog,self.s.profiles,1,self.s.active,Wrong())
        for question in ['明天多少钱？','批量采购要多少钱','包月多少钱','价格含税和运费吗','远航 Pro 多少钱','买两台要多少钱','价格和其他产品对比如何？']:
            dialogue.initial();self.assertEqual(dialogue.reply(question)['kind'],'handoff',question)

    @unittest.skipUnless(shutil.which('node') and (Path(__file__).parent/'electron/node_modules/@openai/agents').is_dir(),'Install Electron dependencies for SDK integration')
    def test_voice_path_runs_sdk_then_speaks_and_records_local_price(self):
        # Use an independent test call with real agents/tools and real voice callbacks;
        # replace only the model, ASR, TTS and Windows peripherals.
        from test_guided_call_flow import SyntheticDevice
        from array import array
        from sdk_sessions import seed_demo
        with tempfile.TemporaryDirectory() as tmp:
            awake=threading.Event();voice=SyntheticDevice(); spoken=[]
            svc=Service(Path(tmp));self.assertIsNone(svc.demo_model)
            svc.op_settings(audio_transport='local',inference_provider='openai')
            def seen(event,msg):
                if event=='activity' and svc.call('activity',{})['runtime']['phase']=='listening':awake.set()
            svc.notify=seen
            def speak(text,rate,voice_id,provider,key):
                self.assertEqual((voice_id,provider),('linche','local'))
                spoken.append(text);return array('h',[400]*(rate//20)).tobytes()
            try:
                seed_demo(svc);svc.call('select_voice',{'voice_id':'linche'});cid=svc.call('start_call',{'queue_id':1})['call_id']
                svc.call('mark_connected',{});svc.call('consent',{'sdk_authorized':True})
                svc.call('settings',{'input_id':1,'output_id':2,'key':'offline-asr'})
                with patch('electron_service.AgentWorker',side_effect=lambda *_: AgentWorker('fixture')), patch('guided_voice._sound',return_value=voice), patch('guided_voice._recognize',return_value='多少钱？'), patch('voices.synthesize',side_effect=speak):
                    svc.call('bot_start',{'mode':'sdk'})
                    self.assertTrue(awake.wait(8));awake.clear();voice.remote_utterance()
                    self.assertTrue(awake.wait(12));self.assertIn('98 元',spoken[-1])
                    self.assertEqual(len(voice.playbacks),2)
                    receipt=svc.call('call_detail',{'call_id':cid})['sdk_turns'][-1]
                    self.assertEqual(receipt['reply'],spoken[-1]);self.assertEqual(receipt['tool'],'select_faq')
                    worker=svc.bot;svc.call('handoff',{});worker.thread.join(2)
                    self.assertEqual(svc.call('snapshot',{})['active']['id'],cid)
                    svc.call('finish',{'outcome':'connected','converted':True})
            finally:svc.call('shutdown',{'force':True})


if __name__=='__main__':unittest.main()
