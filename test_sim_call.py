import base64
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from electron_service import Service
from sim_call import SimCall, RATE, PLAYBACK_RATE, MAX_SECONDS


def article(body='随行杯轻巧便携。\n标准价 199 元。\n会员价 159 元，仅限已注册会员。', purpose='product'):
    return {'id': 9, 'title': '随行杯', 'version': 3, 'purpose': purpose, 'body': body}


def fake_synth(text, rate, voice_id, provider, key):
    # Two bytes per sample; the length only has to match the reported duration.
    return b'\x00\x01' * (rate // 10)


class SimCallTests(unittest.TestCase):
    def call(self, **kwargs):
        kwargs.setdefault('synthesize', fake_synth)
        return SimCall(article(), {}, **kwargs)

    def test_incoming_answer_and_multi_turn_conversation(self):
        sim = self.call()
        self.assertEqual(sim.state, 'ringing')
        self.assertTrue(sim.snapshot()['can_answer'])
        with self.assertRaises(ValueError):
            sim.utter('多少钱？')  # A ringing call cannot take customer speech.
        first = sim.answer()
        self.assertEqual(first['state'], 'connected')
        self.assertIn('随行杯', first['turns'][0]['text'])
        self.assertTrue(first['audio']['pcm'])
        self.assertEqual(first['audio']['rate'], PLAYBACK_RATE)
        token = first['audio']['token']
        self.assertTrue(sim.playback(token, 'start'))
        self.assertTrue(sim.playback(token, 'finish'))
        self.assertEqual(sim.phase, 'listening')
        second = sim.utter('这个多少钱？')
        self.assertEqual(second['turns'][-1]['question'], '这个多少钱？')
        self.assertEqual(second['phase'], 'speaking')
        third = sim.utter('我问会员价。')
        self.assertIn('159', third['turns'][-1]['text'])
        self.assertEqual(len(third['turns']), 3)

    def test_speaking_over_a_reply_interrupts_it(self):
        sim = self.call()
        clip = sim.answer()['audio']['token']
        sim.playback(clip, 'start')
        sim.utter('多少钱？')
        self.assertEqual(sim.phase, 'speaking')
        # The interrupted clip can no longer be finished.
        self.assertFalse(sim.playback(clip, 'finish'))
        self.assertEqual(sim.phase, 'speaking')

    def test_hangup_from_either_side_ends_the_call(self):
        for side, reason in (('agent', 'agent_hangup'), ('customer', 'customer_hangup')):
            sim = self.call()
            sim.answer()
            result = sim.hangup(side)
            self.assertEqual(result['state'], 'ended')
            self.assertEqual(result['ended_reason'], reason)
            with self.assertRaises(ValueError):
                sim.utter('还在吗？')
            with self.assertRaises(ValueError):
                sim.hangup('agent')
        sim = self.call()
        with self.assertRaises(ValueError):
            sim.hangup('nobody')

    def test_declined_and_withdrawn_customers_end_the_call(self):
        sim = self.call()
        sim.answer()
        result = sim.utter('不要再联系我')
        self.assertEqual(result['state'], 'ended')
        self.assertEqual(result['ended_reason'], 'declined')
        self.assertFalse(result['turns'][-1]['spoken'])  # Nothing further is played back.

        sim = self.call()
        sim.answer()
        result = sim.utter('我撤回同意')
        self.assertEqual(result['state'], 'ended')
        self.assertEqual(result['ended_reason'], 'withdrawn')

    def test_a_customer_who_stops_listening_ends_after_the_goodbye(self):
        sim = self.call()
        sim.answer()
        result = sim.utter('不用了')
        self.assertEqual(result['turns'][-1]['kind'], 'stop')
        self.assertEqual(result['state'], 'connected')
        token = result['audio']['token']
        sim.playback(token, 'start')
        self.assertTrue(sim.playback(token, 'finish'))
        self.assertEqual(sim.state, 'ended')
        self.assertEqual(sim.ended_reason, 'stopped')

    def test_handoff_ends_after_the_reply_is_played(self):
        sim = self.call()
        sim.answer()
        result = sim.utter('可以按批发价报价吗？')
        self.assertEqual(result['turns'][-1]['kind'], 'handoff')
        token = result['audio']['token']
        sim.playback(token, 'start')
        sim.playback(token, 'finish')
        self.assertEqual(sim.state, 'ended')
        self.assertEqual(sim.ended_reason, 'handoff')

    def test_voice_input_uses_the_recogniser_and_reports_what_was_heard(self):
        seen = {}

        def recognize(pcm):
            seen['pcm'] = pcm
            return '这个多少钱？'

        sim = self.call(recognize=recognize)
        sim.answer()
        pcm = b'\x01\x00' * (RATE // 2)
        result = sim.utter_audio(base64.b64encode(pcm).decode('ascii'), RATE)
        self.assertEqual(seen['pcm'], pcm)
        self.assertEqual(result['turns'][-1]['heard'], '这个多少钱？')
        self.assertEqual(result['turns'][-1]['question'], '这个多少钱？')

    def test_unrecognised_or_broken_audio_keeps_the_call_listening(self):
        sim = self.call(recognize=lambda pcm: '   ')
        sim.answer()
        with self.assertRaises(ValueError) as quiet:
            sim.utter_audio(base64.b64encode(b'\x01\x00' * (RATE // 2)).decode('ascii'), RATE)
        self.assertIn('未识别到语音', str(quiet.exception))
        self.assertEqual(sim.state, 'connected')
        self.assertEqual(sim.phase, 'listening')

        def broken(pcm):
            raise RuntimeError('模型缺失')

        sim = self.call(recognize=broken)
        sim.answer()
        with self.assertRaises(ValueError) as failed:
            sim.utter_audio(base64.b64encode(b'\x01\x00' * (RATE // 2)).decode('ascii'), RATE)
        self.assertIn('语音识别失败', str(failed.exception))
        self.assertEqual(sim.state, 'connected')

    def test_audio_payload_is_validated_and_resampled(self):
        captured = {}
        sim = self.call(recognize=lambda pcm: captured.setdefault('pcm', pcm) and '多少钱')
        sim.answer()
        with self.assertRaises(ValueError):
            sim.utter_audio('not base64!!')
        with self.assertRaises(ValueError):
            sim.utter_audio(base64.b64encode(b'\x01\x00' * 4).decode('ascii'), RATE)  # Too short.
        with self.assertRaises(ValueError):
            sim.utter_audio(base64.b64encode(b'\x01' * (RATE * 2 * 30)).decode('ascii'), RATE)  # Too long.
        sim.utter_audio(base64.b64encode(b'\x01\x00' * 8000).decode('ascii'), 8000)
        self.assertEqual(len(captured['pcm']), RATE * 2)  # One second, resampled to 16 kHz mono int16.

    def test_playback_receipts_reject_stale_or_out_of_order_events(self):
        sim = self.call()
        clip = sim.answer()['audio']['token']
        with self.assertRaises(ValueError):
            sim.playback(clip, 'finish')  # Not started yet.
        self.assertTrue(sim.playback(clip, 'start'))
        with self.assertRaises(ValueError):
            sim.playback(clip, 'start')
        self.assertTrue(sim.playback(clip, 'finish'))
        self.assertFalse(sim.playback(clip, 'check'))
        self.assertFalse(sim.playback('unknown-token', 'cancel'))
        with self.assertRaises(ValueError):
            sim.playback('unknown-token', 'finish')

    def test_missing_recogniser_and_bad_text_are_reported(self):
        sim = self.call()
        sim.answer()
        with self.assertRaises(ValueError):
            sim.utter_audio(base64.b64encode(b'\x01\x00' * (RATE // 2)).decode('ascii'), RATE)
        with self.assertRaises(ValueError):
            sim.utter('   ')
        with self.assertRaises(ValueError):
            sim.utter('话' * 501)

    def test_article_changes_end_the_session_instead_of_answering(self):
        current = {'ok': True}
        sim = SimCall(article(), {}, synthesize=fake_synth, is_current=lambda: current['ok'])
        sim.answer()
        current['ok'] = False
        with self.assertRaises(ValueError):
            sim.utter('多少钱？')
        self.assertEqual(sim.state, 'ended')
        self.assertEqual(sim.ended_reason, 'error')

    def test_failed_synthesis_releases_opening_and_reply_for_next_turn(self):
        for opening in (True, False):
            with self.subTest(opening=opening):
                sim = self.call()
                if not opening:
                    sim.answer()
                with patch.object(sim, '_synthesize', side_effect=RuntimeError('合成失败')):
                    with self.assertRaisesRegex(RuntimeError, '合成失败'):
                        sim.answer() if opening else sim.utter('这个多少钱？')
                self.assertIsNone(sim.snapshot()['clip'])
                self.assertEqual(sim.phase, 'listening')
                self.assertEqual(sim.utter('我问会员价。')['phase'], 'speaking')

    def test_failed_or_empty_recognition_cancels_current_playback(self):
        for result in ('', RuntimeError('识别失败')):
            with self.subTest(result=result):
                sim = self.call()
                token = sim.answer()['clip']['token']
                with patch.object(sim, '_recognize', side_effect=[result]):
                    with self.assertRaises(ValueError):
                        sim.utter_audio(base64.b64encode(bytes(RATE // 5)).decode())
                self.assertFalse(sim.playback(token, 'finish'))
                self.assertIsNone(sim.snapshot()['clip'])
                self.assertEqual(sim.utter('这个多少钱？')['phase'], 'speaking')

    def test_audio_duration_uses_input_rate_at_both_boundaries(self):
        sim = self.call()
        for rate in (8000, 16000, 44100, 48000):
            with self.subTest(rate=rate):
                def decode(samples):
                    return sim._decode(base64.b64encode(bytes(2 * samples)).decode(), rate)
                with self.assertRaises(ValueError):
                    decode(rate // 10 - 1)
                self.assertEqual(len(decode(rate // 10)), RATE // 10 * 2)
                self.assertEqual(len(decode(rate * MAX_SECONDS)), RATE * MAX_SECONDS * 2)
                with self.assertRaises(ValueError):
                    decode(rate * MAX_SECONDS + 1)


class SimCallServiceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch('voices.synthesize',side_effect=fake_synth))
        self.s = Service(Path(tmp.name))
        self.addCleanup(lambda: self.s.op_shutdown(force=True) if not self.s.closed else None)
        created = self.s.call('article_publish', {
            'title': '随行杯', 'body': '随行杯轻巧便携。\n标准价 199 元。\n会员价 159 元，仅限已注册会员。',
            'purpose': 'product', 'source': '测试'})
        self.article_id = created['id']
        self.article_version = created['version']

    def test_simulated_call_runs_through_the_service_without_a_phone(self):
        self.assertIsNone(self.s.call('sim_state', {}))
        with self.assertRaises(ValueError):
            self.s.call('sim_answer', {})  # No incoming call yet.
        created = self.s.call('sim_incoming', {'article_id': self.article_id, 'customer_name': '测试客户'})
        self.assertEqual(created['state'], 'ringing')
        self.assertEqual(self.s.call('snapshot', {})['sim']['session_id'], created['session_id'])
        answered = self.s.call('sim_answer', {})
        self.assertEqual(answered['state'], 'connected')
        self.assertTrue(answered['audio']['pcm'])
        token = answered['audio']['token']
        self.assertTrue(self.s.call('sim_playback', {'token': token, 'event': 'start'}))
        self.assertTrue(self.s.call('sim_playback', {'token': token, 'event': 'finish'}))
        turn = self.s.call('sim_utter', {'text': '这个多少钱？'})
        self.assertEqual(turn['turns'][-1]['question'], '这个多少钱？')
        ended = self.s.call('sim_hangup', {'side': 'customer'})
        self.assertEqual(ended['ended_reason'], 'customer_hangup')
        self.assertTrue(self.s.call('sim_reset', {}))
        self.assertIsNone(self.s.call('sim_state', {}))

    def test_disabled_article_and_bad_parameters_are_refused(self):
        self.s.call('article_disable', {'article_id': self.article_id, 'expected_version': self.article_version})
        with self.assertRaises(ValueError):
            self.s.call('sim_incoming', {'article_id': self.article_id})
        other = self.s.call('article_publish', {'title': '通知', 'body': '请于本周到店。', 'purpose': 'notice'})
        with self.assertRaises(ValueError):
            self.s.call('sim_incoming', {'article_id': other['id'], 'params': {'字段': 5}})
        with self.assertRaises(ValueError):
            self.s.call('sim_incoming', {'article_id': other['id'], 'customer_name': '称' * 41})


class SimCallVoiceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch('voices.synthesize',side_effect=fake_synth))
        self.s = Service(Path(tmp.name))
        self.addCleanup(lambda: self.s.op_shutdown(force=True) if not self.s.closed else None)
        created = self.s.call('article_publish', {
            'title': '随行杯', 'body': '随行杯轻巧便携。\n标准价 199 元。\n会员价 159 元，仅限已注册会员。',
            'purpose': 'product', 'source': '测试'})
        self.article_id = created['id']

    def test_voice_input_reaches_the_recogniser_through_the_service(self):
        with patch('local_asr.load_recognizer', return_value=lambda pcm: '这个多少钱？') as load:
            self.s.call('sim_incoming', {'article_id': self.article_id})
            self.s.call('sim_answer', {})
            pcm = base64.b64encode(b'\x01\x00' * (RATE // 2)).decode('ascii')
            turn = self.s.call('sim_utter_audio', {'pcm': pcm, 'rate': RATE})
            self.assertEqual(turn['turns'][-1]['heard'], '这个多少钱？')
            self.assertEqual(turn['turns'][-1]['question'], '这个多少钱？')
            load.assert_called_once()


if __name__ == '__main__':
    unittest.main()
