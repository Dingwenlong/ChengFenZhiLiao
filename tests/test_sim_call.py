import base64
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch
from pathlib import Path

from backend.app.service import Service
from backend.simulation.sim_call import SimCall, RATE, PLAYBACK_RATE, MAX_SECONDS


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
        self.assertFalse(sim.snapshot()['gemini_live'])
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


class SimCallLiveTests(unittest.TestCase):
    def setUp(self):
        self.session = Mock()
        self.synth = Mock(side_effect=fake_synth)
        self.recognize = Mock(side_effect=AssertionError('Live audio must not use the offline recognizer'))
        self.current = True
        self.sim = SimCall(article(), {}, live_session=self.session, synthesize=self.synth,
                           recognize=self.recognize, is_current=lambda: self.current,
                           voice_provider='fish', voice_key='unused')
        self.addCleanup(lambda: self.sim.hangup() if self.sim.state != 'ended' else None)
        self.first = self.sim.answer()

    def test_greeting_local_text_native_audio_and_local_fallback(self):
        self.assertTrue(self.first['gemini_live'])
        self.assertEqual(self.synth.call_args.args[-2:], ('local', ''))
        self.session.turn.assert_not_called()
        native = b'\x24\x01' * PLAYBACK_RATE
        def turn(dialogue, *, text):
            if text == '便携吗':
                return dialogue.live_reply('便携吗？', [1]), native
            return dialogue.live_reply(text, []), None
        self.session.turn.side_effect = turn
        reply = self.sim.utter(' 便携吗 ')
        self.session.turn.assert_called_once_with(self.sim.dialogue, text='便携吗')
        self.assertFalse(self.sim.playback(self.first['clip']['token'], 'finish'))
        self.assertEqual(self.synth.call_count, 1)
        self.assertEqual(reply['turns'][-1]['question'], '便携吗？')
        self.assertEqual(reply['turns'][-1]['heard'], '便携吗？')
        self.assertEqual(reply['turns'][-1]['citations'], [1])
        self.assertEqual(base64.b64decode(reply['audio']['pcm']), native)
        self.assertEqual(reply['audio']['rate'], 24000)
        self.assertEqual(reply['audio']['duration'], 1)
        token = reply['audio']['token']
        self.assertTrue(self.sim.playback(token, 'start'))
        self.assertTrue(self.sim.playback(token, 'finish'))
        fallback = self.sim.utter('会员价多少钱')
        self.assertEqual(self.synth.call_count, 2)
        self.assertEqual(self.synth.call_args.args[-2:], ('local', ''))
        self.assertIn('159', fallback['turns'][-1]['text'])

    def test_live_audio_validates_and_resamples_before_dispatch(self):
        with self.assertRaises(ValueError):
            self.sim.utter_audio('not base64')
        with self.assertRaises(ValueError):
            self.sim.utter(' ')
        self.session.turn.assert_not_called()
        self.session.turn.side_effect = lambda d, pcm: (d.live_reply('这个多少钱？', []), None)
        encoded = base64.b64encode(b'\x03\x00' * 8000).decode()
        reply = self.sim.utter_audio(encoded, 8000)
        self.session.turn.assert_called_once_with(self.sim.dialogue, pcm=b'\x03\x00' * RATE)
        self.recognize.assert_not_called()
        self.assertEqual(reply['turns'][-1]['heard'], '这个多少钱？')
        self.assertEqual(reply['turns'][-1]['question'], '这个多少钱？')

    def test_opt_out_ends_live_without_playback(self):
        self.session.turn.side_effect = lambda d, text: (d.live_reply(text, []), bytes(20))
        result = self.sim.utter('请你们不要再给我打电话了')
        self.assertEqual(result['ended_reason'], 'declined')
        self.assertFalse(result['turns'][-1]['spoken'])
        self.assertNotIn('audio', result)
        self.session.close.assert_called_once()
        self.assertEqual(self.synth.call_count, 1)

    def test_live_failures_are_safe_even_when_close_fails(self):
        self.session.turn.side_effect = RuntimeError('private handshake URL')
        self.session.close.side_effect = ValueError('private response')
        with self.assertRaisesRegex(ValueError, 'Gemini') as raised:
            self.sim.utter('随行杯便携吗？')
        self.assertNotIn('private', str(raised.exception))
        self.assertEqual(self.sim.snapshot()['ended_reason'], 'error')
        self.assertIsNone(self.sim.snapshot()['clip'])
        self.session.close.assert_called_once()

    def test_hangup_closes_inflight_turn_and_discards_its_late_response(self):
        entered = threading.Event()
        closed = threading.Event()
        def wait_for_close(dialogue, *, text):
            plan = dialogue.live_reply(text, [1])
            entered.set()
            if not closed.wait(3):
                raise TimeoutError
            return plan, bytes(20)
        self.session.turn.side_effect = wait_for_close
        self.session.close.side_effect = closed.set
        with ThreadPoolExecutor(max_workers=2) as workers:
            turn = workers.submit(self.sim.utter, '便携吗')
            self.assertTrue(entered.wait(1))
            pending = self.sim.snapshot()
            self.assertEqual(pending['phase'], 'thinking')
            self.assertFalse(pending['can_speak'])
            with self.assertRaisesRegex(ValueError, '上一轮'):
                self.sim.utter('多少钱')
            ended = workers.submit(self.sim.hangup, 'customer').result(timeout=1)
            self.assertEqual(ended['ended_reason'], 'customer_hangup')
            with self.assertRaisesRegex(ValueError, '已结束'):
                turn.result(timeout=1)
        self.assertIsNone(self.sim.snapshot()['clip'])
        self.assertEqual(len(self.sim.turns), 1)
        self.assertEqual(self.sim.snapshot()['ended_reason'], 'customer_hangup')
        self.session.turn.assert_called_once()
        self.session.close.assert_called_once()

    def test_stale_article_does_not_enter_live(self):
        self.current = False
        with self.assertRaisesRegex(ValueError, '文章'):
            self.sim.utter('便携吗')
        self.session.turn.assert_not_called()
        self.session.close.assert_called_once()

    def test_article_change_during_turn_discards_verified_audio(self):
        def turn(dialogue, *, text):
            plan = dialogue.live_reply(text, [1])
            self.current = False
            return plan, bytes(20)
        self.session.turn.side_effect = turn
        with self.assertRaisesRegex(ValueError, '文章'):
            self.sim.utter('便携吗')
        self.assertEqual(self.sim.snapshot()['ended_reason'], 'error')
        self.assertIsNone(self.sim.snapshot()['clip'])
        self.session.close.assert_called_once()


class SimCallServiceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch('backend.integrations.voices.synthesize',side_effect=fake_synth))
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

    def test_live_reset_during_network_wait_cannot_publish_into_the_next_simulation(self):
        self.s.config.update(dialogue_provider='gemini_live', gemini_key='test-only')
        args = {'article_id': self.article_id}
        socket = Mock()
        pending, closed, release = threading.Event(), threading.Event(), threading.Event()
        def receive(timeout):
            if socket.recv.call_count == 1:
                return '{"setupComplete":{}}'
            pending.set()
            release.wait(3)
            return '{"serverContent":{"turnComplete":true}}'
        socket.recv.side_effect = receive
        socket.close.side_effect = closed.set
        with patch('backend.integrations.gemini_live.preflight'), patch('backend.integrations.gemini_live.connect_live', return_value=socket) as connect:
            first = self.s.call('sim_incoming', {**args, 'gemini_authorized': True})
            self.s.call('sim_answer', {})
            self.assertTrue(first['gemini_live'])
            connect.assert_not_called()
            with ThreadPoolExecutor(max_workers=2) as workers:
                turn = workers.submit(self.s.call, 'sim_utter', {'text':'便携吗？'})
                try:
                    self.assertTrue(pending.wait(1))
                    self.assertTrue(workers.submit(self.s.call, 'sim_reset', {}).result(timeout=1))
                    self.assertTrue(closed.is_set())
                    new = self.s.call('sim_incoming', args)
                    self.assertFalse(new['gemini_live'])
                    self.assertNotEqual(new['session_id'], first['session_id'])
                finally:
                    release.set()
                with self.assertRaises(ValueError):
                    turn.result(timeout=1)
            self.assertEqual(self.s.call('sim_state', {}), new)
            connect.assert_called_once()
            socket.close.assert_called_once()


class SimCallVoiceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch('backend.integrations.voices.synthesize',side_effect=fake_synth))
        self.s = Service(Path(tmp.name))
        self.addCleanup(lambda: self.s.op_shutdown(force=True) if not self.s.closed else None)
        created = self.s.call('article_publish', {
            'title': '随行杯', 'body': '随行杯轻巧便携。\n标准价 199 元。\n会员价 159 元，仅限已注册会员。',
            'purpose': 'product', 'source': '测试'})
        self.article_id = created['id']

    def test_voice_input_reaches_the_recogniser_through_the_service(self):
        with patch('backend.integrations.local_asr.load_recognizer', return_value=lambda pcm: '这个多少钱？') as load:
            self.s.call('sim_incoming', {'article_id': self.article_id})
            self.s.call('sim_answer', {})
            pcm = base64.b64encode(b'\x01\x00' * (RATE // 2)).decode('ascii')
            turn = self.s.call('sim_utter_audio', {'pcm': pcm, 'rate': RATE})
            self.assertEqual(turn['turns'][-1]['heard'], '这个多少钱？')
            self.assertEqual(turn['turns'][-1]['question'], '这个多少钱？')
            load.assert_called_once()


if __name__ == '__main__':
    unittest.main()
