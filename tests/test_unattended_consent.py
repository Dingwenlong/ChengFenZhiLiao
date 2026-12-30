import threading
import unittest
from array import array
from unittest.mock import Mock, patch

from backend.calls import unattended_consent as consent


class ConsentDevices:
    def __init__(self, utterances):
        self.utterances=iter(utterances)
        self.events=[]
        self.active=False
        self.on_write=lambda: None
        self.during=[]
        self.monitor=None

    def query_devices(self,device):
        return {'default_samplerate':16000}

    def check_input_settings(self,**kw):pass
    def check_output_settings(self,**kw):pass
    def RawOutputStream(self,**kw):
        assert kw['device']==8
        self.events.append('output')
        return self
    def start(self):
        self.active=True
    def write(self,pcm):
        if self.monitor and self.during:
            frames,self.during=self.during,[]
            for level in frames:
                self.monitor(array('h',[level]*640).tobytes(),640,None,None)
        self.on_write()
        return False
    def stop(self):
        self.events.append('drain')
        self.active=False
    def abort(self):
        self.events.append('abort')
        self.active=False
    def close(self):
        self.events.append('close-output')
    def RawInputStream(self,callback,**kw):
        assert kw['device']==7 and not self.active
        if not self.events or self.events[-1]=='input':
            self.monitor=callback
            self.events.append('monitor')
            class Monitor:
                def __enter__(self):pass
                def __exit__(self,*args):pass
            return Monitor()
        self.events.append('input')
        levels=next(self.utterances)
        class Input:
            def __enter__(self):
                for level in levels:
                    callback(array('h',[level]*640).tobytes(),640,None,None)
            def __exit__(self,*args):pass
        return Input()


class ConsentTests(unittest.TestCase):
    prompt='您好，这里是测试服务台。请说明您是否接受前面说明的安排。'
    speech=[0]*5+[1500]*8+[0]*16
    config={'input_id':7,'output_id':8,'asr_provider':'dashscope','voice_provider':'fish','audio_transport':'rtc'}

    def run_ask(self,transcripts,frames,is_current=lambda:True,device=None):
        dev=device or ConsentDevices(frames)
        asr=Mock(side_effect=transcripts)
        with patch('backend.calls.unattended_consent._sound',return_value=dev),patch('backend.calls.unattended_consent.load_recognizer',return_value=asr),\
             patch('backend.integrations.voices.synthesize',return_value=bytes(6400)) as tts,patch.object(consent,'_RESPONSE_SECONDS',.02):
            result=consent.ask_consent(self.config,'qinghe',self.prompt,is_current)
            self.assertTrue(all(c.args[-1]=='local' for c in tts.call_args_list))
        return result,dev,asr

    def test_refusal_during_synthesis_stops_disclosure(self):
        dev=ConsentDevices([self.speech])
        observed=threading.Event()
        def synthesize(*args):
            if dev.monitor:
                for level in self.speech:
                    dev.monitor(array('h',[level]*640).tobytes(),640,None,None)
                observed.wait(.5)
            return bytes(6400)
        def recognize(_):
            observed.set()
            return '不要再打电话了'
        with patch.object(consent,'_sound',return_value=dev),patch.object(consent.voices,'synthesize',synthesize):
            result=consent.ask_consent(self.config,'qinghe',self.prompt,lambda:True,recognize)
        self.assertEqual(result,('opt_out','不要再打电话了'))
        self.assertEqual(dev.events,['monitor'])

    def test_late_recognition_cannot_allow_the_call(self):
        finish=threading.Event()
        def slow_recognizer(_):
            finish.wait(.5)
            return '我同意'
        try:
            with patch.object(consent,'_LOCAL_TIMEOUT',.05):
                result,_,_=self.run_ask(slow_recognizer,[self.speech])
            self.assertEqual(result,('review',''))
        finally:
            finish.set()

    def test_exact_opt_in_after_prompt_is_drained(self):
        result,dev,asr=self.run_ask(['我同意本次通话。'],[self.speech])
        self.assertEqual(result,('yes','我同意本次通话。'))
        self.assertEqual(dev.events,['monitor','output','drain','close-output','input'])
        asr.assert_called_once()

    def test_first_person_short_answer_must_be_unqualified(self):
        for words in ('我同意。','我接受。'):
            self.assertEqual(consent._decision(words),'yes')
        for words in ('好','我同意吗？','我同意但不接受录音','如果不用录音我同意','我容易'):
            self.assertNotEqual(consent._decision(words),'yes')

    def test_opt_out_and_decline_are_separate_and_take_effect_immediately(self):
        for text,decision in [('请不要再联系我。','opt_out'),('我不同意本次通话。','no'),('请停止录音','no'),
                              ('请你们不要再给我打电话了','opt_out'),('以后不要再联系我','opt_out'),
                              ('不许录音','no'),('我撤回本次通话授权','no')]:
            with self.subTest(text=text):
                result,dev,_=self.run_ask([text],[self.speech])
                self.assertEqual(result,(decision,text))
                self.assertEqual(dev.events.count('output'),1)

    def test_ambiguous_consent_can_only_repeat_once(self):
        for words,decision in [(['嗯','我接受上述安排。'],'yes'),(['好','知道了'],'unclear'),
                               (['我同意本次通话吗？','如果不要录音我就同意本次通话'],'no')]:
            with self.subTest(words=words):
                result,dev,_=self.run_ask(words,[self.speech]*2)
                self.assertEqual(result,(decision,words[-1]))
                self.assertEqual(dev.events.count('input'),2)

    def test_captured_refusals_survive_hangup_but_late_yes_does_not(self):
        for text,expected in [('不要再打了？','opt_out'),('我不同意？','no'),('请停止录音','no'),('我同意','cancelled')]:
            with self.subTest(text=text):
                current=threading.Event();current.set()
                def recognize(_):
                    current.clear()
                    return text
                result,dev,_=self.run_ask(recognize,[self.speech],current.is_set)
                self.assertEqual(result,(expected,'' if expected=='cancelled' else text))
                self.assertEqual(dev.events.count('input'),1)

    def test_silence_and_a_clipped_initial_utterance_never_grant_consent(self):
        for frames in [[0]*24, [1500]*12+[0]*20]:
            result,_,asr=self.run_ask(['同意本次通话'],[frames])
            self.assertEqual(result,('timeout',''))
            if not any(frames):asr.assert_not_called()

    def test_clipped_or_cut_off_post_disclosure_reply_only_allows_rejection(self):
        for frames in ([1500]*12+[0]*20,[0]*5+[1500]*10):
            result,_,_=self.run_ask(['不要再给我打电话'],[frames])
            self.assertEqual(result[0],'opt_out')

    def test_cancellation_stops_disclosure_before_any_listening(self):
        dev=ConsentDevices([]);current=threading.Event();current.set();dev.on_write=current.clear
        result,_,asr=self.run_ask([],[],current.is_set,dev)
        self.assertEqual(result,('cancelled',''));self.assertIn('abort',dev.events)
        self.assertNotIn('input',dev.events);asr.assert_not_called()

    def test_refusal_during_disclosure_survives_immediate_disconnect(self):
        dev=ConsentDevices([]);current=threading.Event();current.set()
        dev.during=[1500]*9
        dev.on_write=current.clear
        result,_,asr=self.run_ask(['以后不要再联系我'],[],current.is_set,dev)
        self.assertEqual(result,('opt_out','以后不要再联系我'))
        self.assertIn('abort',dev.events)
        asr.assert_called_once()

    def test_refusal_during_disclosure_skips_post_prompt_opt_in(self):
        dev=ConsentDevices([self.speech]);dev.during=self.speech
        result,_,asr=self.run_ask(['请不要再打电话了','我同意'],[],device=dev)
        self.assertEqual(result[0],'opt_out')
        self.assertNotIn('input',dev.events)
        asr.assert_called_once()

    def test_disclosure_monitor_never_grants_consent(self):
        dev=ConsentDevices([[0]*24]);dev.during=self.speech
        result,_,_=self.run_ask(['我同意'],[],device=dev)
        self.assertNotEqual(result[0],'yes')

    def test_disclosure_alone_or_qualifications_are_never_affirmative(self):
        for text in ('','是否同意本次通话','我不同意本次通话','不，同意本次通话','我同意本次通话？',
                     '同意本次通话如果不录音','我同意本次通话，但是不同意云处理','他让我说我同意本次通话'):
            with self.subTest(text=text):self.assertNotEqual(consent._decision(text),'yes')
