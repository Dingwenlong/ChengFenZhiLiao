"""Exercise the actual voice worker and database. Replace only the audio peripherals and cloud ASR."""
import csv
import os
import tempfile
import threading
import unittest
from array import array
from pathlib import Path
from unittest.mock import patch

from catalog import PRODUCT_HEADERS
from electron_service import Service
from guided_voice import ASR_RATE, FRAME_MS, synthesize as windows_speech
from voices import model_dir


class SyntheticDevice:
    def __init__(self):
        self.callback = None
        self.released = threading.Event()
        self.playbacks = []
        self.active = False

    def query_devices(self, device):
        return {'default_samplerate': ASR_RATE}

    def check_input_settings(self, **_): pass
    def check_output_settings(self, **_): pass

    def RawInputStream(self, callback, **_):
        self.callback = callback
        return self

    def __enter__(self): return self
    def __exit__(self, *_): self.released.set()
    def RawOutputStream(self, **_): return self
    def start(self):
        self.active = True
        self.playbacks.append(bytearray())
    def write(self, frame): self.playbacks[-1].extend(frame)
    def stop(self): self.active = False
    def abort(self): self.active = False
    def close(self): self.active = False

    def remote_utterance(self):
        samples = ASR_RATE * FRAME_MS // 1000
        for volume in [1500] * 10 + [0] * 15:
            self.callback(array('h', [volume] * samples).tobytes(), samples, None, None)


class GuidedCallFlow(unittest.TestCase):
    synthesis = staticmethod(lambda text, rate: array('h', [500] * (rate // 8)).tobytes())

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.phases = []
        self.listening = threading.Event()
        self.messages = []
        self.texts = []
        self.pcm = []
        self.audio = SyntheticDevice()
        self.service = Service(Path(folder.name), self.notified)
        self.service.op_settings(audio_transport='local')
        self.addCleanup(self.service.op_shutdown, True)
        self.addCleanup(self._stop_worker)
        customer = Path(folder.name) / 'contacts.csv'
        self._csv(customer,[['姓名','手机号'],['虚构客户','13800000001']]); self.service.call('import_file',dict(kind='contacts',path=str(customer)))
        self.service.call('permission',dict(contact_id=1,permission='allowed',evidence='测试用'))
        product=Path(folder.name)/'products.csv'
        base=['S1',2,'轻行 S1']; tail=['演示资料','2020-01-01','2099-12-31','发布','便携']
        self.price='轻行 S1 的标准售价是 98 元一台。'
        self._csv(product,[list(PRODUCT_HEADERS),base+['推荐介绍','轻行 S1 主打便携。']+tail,base+['价格',self.price]+tail]);self.service.call('import_file',dict(kind='products',path=str(product)))
        self.service.call('profile',dict(contact_id=1,tags=['便携'],source='测试需求'));self.service.call('make_queue',{})
        self.call_id=self.service.call('start_call',dict(queue_id=1,mode='manual'))['call_id']
        self.service.call('settings',dict(key='offline-only',input_id=10,output_id=11))

    def _stop_worker(self):
        bot=self.service.bot
        if bot:
            self.service.call('bot_stop',{})
            bot.thread.join(3)

    @staticmethod
    def _csv(path,rows):
        with path.open('w',newline='',encoding='utf-8-sig') as f:csv.writer(f).writerows(rows)

    def notified(self,event,message):
        if event=='activity':
            state=self.service.call('activity',{})
            self.phases.append(state['runtime']['phase'])
            self.messages.append(message)
            if state['runtime']['phase']=='listening':self.listening.set()

    def speak(self,text,rate,*voice):
        self.texts.append(text)
        pcm=self.synthesis(text,rate)
        self.pcm.append(pcm)
        return pcm

    def connected(self):
        for op in ('mark_dialed','mark_connected','consent'): self.service.call(op,{})

    @unittest.skipUnless(os.name=='nt' and (model_dir()/'asr'/'model.int8.onnx').is_file(),
                         '需要随发行包提供的普通话识别模型和 Windows 语音')
    def test_local_phone_audio_question_selects_approved_price(self):
        try:
            customer_audio=windows_speech('这个多少钱？',ASR_RATE)
        except RuntimeError as exc:
            if '没有可用的中文' in str(exc):self.skipTest(str(exc))
            raise
        self.service.call('settings',{'key':'','asr_provider':'local'})
        self.connected()
        with patch('guided_voice._sound',return_value=self.audio),patch('guided_voice._complete') as cloud:
            self.service.call('bot_start',{})
            self.assertTrue(self.listening.wait(10));self.listening.clear()
            samples=ASR_RATE*FRAME_MS//1000
            pcm=bytes(samples*2*6)+customer_audio+bytes(ASR_RATE*2)
            for pos in range(0,len(pcm),samples*2):
                self.audio.callback(pcm[pos:pos+samples*2].ljust(samples*2,b'\0'),samples,None,None)
            self.assertTrue(self.listening.wait(12))
            cloud.assert_not_called()
            self.assertEqual(len(self.audio.playbacks),2)
            self.assertTrue(any(self.audio.playbacks[-1]))
            audit=self.service.op_call_detail(self.call_id)['audit']
            self.assertEqual(audit[-1]['answer'],self.price)
            self.assertEqual(audit[-1]['version'],2)

    def test_audio_question_to_price_to_one_sale(self):
        self.assertEqual(self.service.call('activity',{})['stats']['total'],0)
        self.service.call('mark_dialed',{});self.assertEqual(self.service.call('activity',{})['runtime']['phase'],'dialing')
        self.service.call('mark_connected',{});self.assertEqual(self.service.call('activity',{})['runtime']['phase'],'connected')
        self.service.call('consent',{})
        def recognize(pcm,settings):
            self.assertIn(array('h',[1500]*40).tobytes(),pcm)
            return '多少钱？'
        with patch('guided_voice._sound',return_value=self.audio),patch('guided_voice._recognize',side_effect=recognize),patch('voices.synthesize',side_effect=self.speak):
            self.service.call('bot_start',{})
            self.assertTrue(self.listening.wait(15));self.listening.clear()
            self.audio.remote_utterance();self.assertTrue(self.listening.wait(15))
            worker=self.service.bot.thread
            self.service.call('finish',dict(outcome='connected',converted=True))
            worker.join(3)
            self.assertTrue(self.audio.released.is_set())
        audit=self.service.call('call_detail',dict(call_id=self.call_id))['audit']
        self.assertEqual([r['topic'] for r in audit],['推荐介绍','价格'])
        self.assertEqual(self.texts[1], self.price)
        self.assertEqual(self.audio.playbacks,self.pcm)
        self.assertEqual(audit[1]['answer'], self.price)
        self.assertEqual(audit[1]['version'],2)
        self.assertEqual(self.phases,['thinking','speaking','listening','thinking','thinking','speaking','listening'])
        final=self.service.call('activity',{})
        self.assertEqual(final['runtime']['phase'],'idle')
        self.assertEqual(final['stats'],dict(total=1,connected=1,no_answer=0,converted=1,remote_hangup=0,success_rate=100))
        chronological=[r['message'] for r in reversed(final['logs'])];index=0
        for message in self.messages:
            index=chronological.index(message,index)+1
        approvals = [r['message'] for r in final['logs'] if r['kind'] == 'approved_reply']
        self.assertTrue(any('轻行 S1 · 价格 · 第 2 版' in message for message in approvals))
        self.assertNotIn('多少钱', '\n'.join(chronological))
        self.service.call('delete_media', {'call_id': self.call_id})
        cleaned = self.service.call('activity', {})
        self.assertFalse(any(r['kind'] == 'approved_reply' for r in cleaned['logs']))
        self.assertEqual(cleaned['stats'], final['stats'])

    def test_single_call_sdk_voice_reply_reaches_output_before_manual_handoff(self):
        from sdk_client import AgentWorker

        self.service.call('mark_connected', {})
        self.service.call('consent', {'sdk_authorized': True,'sdk_provider':'ark'})
        turns = iter(('多少钱？', '我要找人工。'))
        def local_model_for_test(mode, _credential,provider):
            self.assertEqual(provider,'ark')
            self.assertEqual(mode, 'live')
            return AgentWorker('fixture')

        with patch('electron_service.AgentWorker', side_effect=local_model_for_test), \
             patch('guided_voice._sound', return_value=self.audio), \
             patch('guided_voice._recognize', side_effect=lambda *_: next(turns)), \
             patch('voices.synthesize', side_effect=self.speak):
            self.service.call('bot_start', {'mode': 'sdk'})
            worker = self.service.bot.thread
            self.assertTrue(self.listening.wait(10)); self.listening.clear()
            self.audio.remote_utterance()
            self.assertTrue(self.listening.wait(15))
            receipt = self.service.call('call_detail', {'call_id': self.call_id})['sdk_turns'][-1]
            self.assertEqual((receipt['reply'], receipt['tool'], receipt['model_calls']),
                             (self.price, 'select_faq', 1))
            self.assertEqual(self.texts[-1], self.price)
            self.assertEqual(bytes(self.audio.playbacks[-1]), self.pcm[-1])
            self.audio.remote_utterance(); worker.join(6)
            self.assertFalse(worker.is_alive()); self.assertTrue(self.audio.released.is_set())
            state = self.service.call('snapshot', {})
            self.assertEqual(state['runtime']['phase'], 'handoff')
            self.assertEqual(state['active']['id'], self.call_id)
            self.assertEqual(state['stats']['converted'], 0)
            self.service.call('finish', {'outcome': 'connected', 'converted': True})
            self.assertEqual(self.service.call('activity', {})['stats']['converted'], 1)

    def test_hang_up_releases_streams_during_unanswered_asr_request(self):
        self.connected();uploading=threading.Event();release=threading.Event()
        def slow_asr(*_):
            uploading.set();release.wait(10);return '多少钱'
        with patch('guided_voice._sound',return_value=self.audio),patch('voices.synthesize',side_effect=self.speak),patch('guided_voice._recognize',side_effect=slow_asr):
            self.service.call('bot_start',{})
            self.assertTrue(self.listening.wait(8));self.audio.remote_utterance();self.assertTrue(uploading.wait(5))
            worker=self.service.bot.thread
            try:
                self.service.call('finish',dict(outcome='connected',converted=False))
                self.assertTrue(self.audio.released.wait(1.2),'Audio device is held by the ended call while waiting for remote recognition')
            finally:
                release.set();worker.join(3)
            self.assertEqual(len(self.audio.playbacks),1)


if __name__=='__main__':unittest.main()
