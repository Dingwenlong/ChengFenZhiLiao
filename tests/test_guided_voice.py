import unittest
from array import array
from unittest.mock import Mock, patch

from backend.integrations.guided_voice import GuidedAgent, TurnDetector, _asr_frame, _recognize


class Output:
    def __init__(self, after_write=None):
        self.active = False
        self.parts = []
        self.after_write = after_write
        self.aborted = False

    def start(self): self.active = True
    def stop(self): self.active = False
    def abort(self): self.active = False; self.aborted = True
    def write(self, piece):
        self.parts.append(piece)
        if self.after_write: self.after_write()


def agent(**options):
    args = dict(get_initial=lambda: None, get_reply=lambda _: None,
                authorize=lambda _: True, can_process=lambda: True)
    args.update(options)
    result = GuidedAgent(1, 2, lambda _: None, **args)
    result.output_rate = 16000
    return result


class GuidedSpeechTests(unittest.TestCase):
    def test_individual_audio_frames_resample_and_complete_a_turn(self):
        detector = TurnDetector()
        speech = _asr_frame(array('h', [1300] * 1920).tobytes(), 48000)
        self.assertEqual(len(speech), 1280)
        for frame in [bytes(1280)] * 5 + [speech] * 7 + [bytes(1280)] * 14:
            self.assertIsNone(detector.feed(frame))
        generation, captured = detector.feed(bytes(1280))
        self.assertEqual(generation, 1)
        self.assertIn(speech, captured)
        self.assertIsNone(detector.speech)

    def test_consent_and_fresh_version_precede_playback(self):
        output = Output()
        authorize = Mock(return_value=False)
        controlled = agent(authorize=authorize)
        plan = {'text': '仅限已获批准的标准答案。', 'row': {'version': 2}}
        with patch('backend.integrations.guided_voice.synthesize', return_value=bytes(5000)) as synth:
            with self.assertRaisesRegex(RuntimeError, '复核未通过'):
                controlled._speak(output, plan, 0)
        synth.assert_called_once_with(plan['text'], 16000)
        authorize.assert_called_once_with(plan)
        self.assertEqual([], output.parts)
        denied = agent(can_process=lambda: False)
        with patch('backend.integrations.guided_voice.synthesize') as synth:
            with self.assertRaises(ValueError): denied.start()
            synth.assert_not_called()

    def test_oversized_turn_releases_speech_and_next_turn_can_complete(self):
        detector=TurnDetector()
        voice=array('h',[1000]*640).tobytes()
        with self.assertRaisesRegex(RuntimeError,'35 秒'):
            for _ in range(880):detector.feed(voice)
        self.assertIsNone(detector.speech)
        self.assertEqual((len(detector.history),detector.voiced,detector.quiet),(0,0,0))
        for frame in [voice,voice]+[bytes(1280)]*15:result=detector.feed(frame)
        self.assertEqual(result,(2,voice*2+bytes(1280)*15))

    def test_captured_turn_after_disconnect_only_uses_local_recognition(self):
        check=Mock(return_value=True)
        controlled=agent(on_captured_request=check,disconnected=lambda:True)
        controlled.stop()
        cloud=Mock()
        with patch('backend.integrations.guided_voice.load_recognizer',return_value=lambda pcm:'请停止录音'):
            with self.assertRaisesRegex(RuntimeError,'撤回'):
                controlled._recognize_turn(cloud,b'captured')
        cloud.assert_not_called()
        check.assert_called_once_with('请停止录音')

    def test_price_change_aborts_mid_sentence(self):
        plan = {'text':'经审核文字', 'row':{'version':1}}
        valid = Mock(side_effect=[True, False]); output = Output()
        with patch('backend.integrations.guided_voice.synthesize', return_value=bytes(5000)), patch('backend.integrations.guided_voice.time.monotonic', side_effect=[1,1,2]):
            with self.assertRaisesRegex(RuntimeError, '已更新'):
                agent(still_current=valid)._speak(output, plan, 0)
        self.assertEqual(len(output.parts), 1)
        self.assertTrue(output.aborted)

    def test_barge_in_stops_playback_and_discards_buffer(self):
        controlled = agent()
        output = Output(lambda: setattr(controlled.vad, 'generation',1))
        with patch('backend.integrations.guided_voice.synthesize', return_value=bytes(5000)):
            controlled._speak(output, {'text':'经审核文字'}, 0)
        self.assertEqual(len(output.parts), 1)
        self.assertTrue(output.aborted)

    def test_decline_stops_even_if_a_new_utterance_has_started(self):
        notify = Mock(); controlled = agent(on_decline=notify); controlled.vad.generation=4
        with patch('backend.integrations.guided_voice.synthesize') as synth:
            with self.assertRaisesRegex(RuntimeError, '拒绝'): controlled._speak(Output(), {'declined':True}, 2)
            synth.assert_not_called()
            notify.assert_called_once()

    def test_asr_request_has_audio_only_and_does_not_generate_replies(self):
        with patch('backend.integrations.guided_voice._complete', return_value='怎么购买？') as service:
            self.assertEqual(_recognize(bytes(3200), ('fake','fake')), '怎么购买？')
        payload, _ = service.call_args.args
        self.assertEqual(payload['model'], 'qwen3-asr-flash')
        self.assertTrue(payload['messages'][0]['content'][0]['input_audio']['data'].startswith('data:audio/wav;base64,'))


if __name__ == '__main__': unittest.main()
