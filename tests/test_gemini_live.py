"""Synthetic cellular calls. No phone, credentials, online model or audio device required."""
import base64
import importlib.util
import json
import queue
import threading
import unittest
from unittest.mock import patch

from backend.integrations import gemini_live as live
from tests import test_auto_calls

VOICE = b'\x10\x03' * 2400
QUESTION = '杯子的材质是什么？'
ANSWER = '杯子的材质是不锈钢。'


def packets(question=QUESTION, text=ANSWER, ids=None):
    return [
        {'serverContent': {'inputTranscription': {'text': question}}},
        {'toolCall': {'functionCalls': [{'id': 'turn-one', 'name': 'select_passages',
                                      'args': {'paragraph_ids': [2] if ids is None else ids}}]}},
        {'serverContent': {'modelTurn': {'parts': [{'inlineData': {'mimeType': 'audio/pcm;rate=24000',
                            'data': base64.b64encode(VOICE).decode()}}]}}},
        {'serverContent': {'outputTranscription': {'text': text}, 'turnComplete': True}},
    ]


class FakePeer:
    def __init__(self):
        self.received = []
        self.response = packets()
        self.inbox = queue.Queue()
        self.closed = threading.Event()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.closed.set()

    def recv(self, timeout):
        try:
            message = self.inbox.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError from None
        if isinstance(message, Exception):
            raise message
        return json.dumps(message, ensure_ascii=False).encode()

    def send(self, raw):
        message = json.loads(raw)
        self.received.append(message)
        if 'setup' in message:
            self.inbox.put({'setupComplete': {}})
        if 'activityEnd' in message.get('realtimeInput', {}):
            for event in self.response:
                self.inbox.put(event)


class LiveCallTests(unittest.TestCase):
    def setUp(self):
        self.case = c = test_auto_calls.UnattendedCalls()
        c.setUp()
        self.addCleanup(c.doCleanups)
        self.s, self.audio = c.s, c.audio
        self.peer = FakePeer()
        self.connect = c.stack.enter_context(patch('backend.integrations.gemini_live.connect_live', return_value=self.peer))
        c.stack.enter_context(patch('backend.integrations.gemini_live.preflight'))
        c.stack.enter_context(patch('backend.integrations.guided_voice.load_recognizer', return_value=lambda pcm: self.local))
        c.stack.enter_context(patch('backend.calls.conversation.create_lookup', side_effect=AssertionError('Ark')))
        c.stack.enter_context(patch('backend.calls.conversation.volc_rtc.RtcMedia', side_effect=AssertionError('RTC')))
        self.local = QUESTION
        self.s.call('settings', dict(dialogue_provider='gemini_live', gemini_key='fixture-key',
                                     audio_transport='rtc', ark_key='', key='', asr_provider='local'))
        self.events = []
        self.s.notify = lambda event, message: self.events.append((event, message))

    def start(self, *, yes=True, record=False):
        c = self.case
        article = self.s.workspace.op_article_publish('随行杯', '这是{{姓名}}的随行杯。\n'+ANSWER+'\n标准价为98元。', 'product')
        result = self.s.workspace.op_article_check(article['id'], [dict(contact_id=1, params={'姓名':'虚构姓名'})])
        self.assertTrue(result['token'], result['issues'])
        c.ask.side_effect = lambda *args: ('yes','我同意本次通话') if yes else ('no','我拒绝')
        self.s.call('unattended_start', dict(article_token=result['token'], caller_name='测试门店', notice_scope_checked=True, record_calls=record))
        c.wait(lambda: c.watches and c.watches[0].dispatched_once.is_set())
        self.connect.assert_not_called()
        self.watch = c.watches[0]
        self.watch.report('active')
        if yes:
            c.wait(lambda: self.s.voice_phase == 'listening')
            self.ident = self.s.active
        else:
            c.wait(lambda: self.watch.hangup_sent)

    def turns(self):
        return self.s.history.op_call_detail(self.ident)['article']['turns']

    def recorded_call(self, last_words, *, interrupt=False):
        c = self.case
        c.stack.enter_context(patch('backend.tasks.dispatch._ffmpeg'))
        c.recorder.side_effect = None
        recording = self.s.record_dir / 'synthetic.wav'
        recording.write_bytes(b'RIFF')
        c.recorder.return_value.stop.return_value = recording
        self.transcribe = c.stack.enter_context(patch('backend.storage.history.transcribe', return_value='模拟转写'))
        self.analyze = c.stack.enter_context(patch('backend.storage.history.analyze', return_value={}))
        self.s.call('settings', dict(caller_device='test-in', agent_device='test-out', auto_analyze=True,
                                     key='test-asr', ark_key='test-analysis'))
        pending, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def local_review(pcm):
            pending.set()
            if not release.wait(8):
                raise TimeoutError
            return last_words

        c.stack.enter_context(patch('backend.integrations.guided_voice.load_recognizer', return_value=local_review))
        self.start(record=True)
        self.peer.response = []
        self.audio.remote_utterance()
        self.assertTrue(pending.wait(3))
        if interrupt:
            self.s.call('shutdown', {'force': True})
        else:
            self.watch.report('ended')
        if not interrupt:c.wait(lambda: self.s.db.get_call(self.ident)['ended_at'])
        return release

    def test_late_withdrawal_blocks_automatic_manual_and_queued_uploads(self):
        release = self.recorded_call('我撤回本次通话授权')
        for kind in ('asr', 'facts', 'both'):
            with self.assertRaisesRegex(ValueError, '复核'):
                self.s.call('process', dict(call_id=self.ident, kind=kind))
        self.s.jobs.put((self.ident, 'both', 'fake', '', 'fake'))
        self.s.jobs.join()
        self.transcribe.assert_not_called()
        self.analyze.assert_not_called()
        release.set()
        self.case.wait(lambda: not self.s.db.get_call(self.ident)['recording_consent'])
        self.assertFalse(self.s.db.get_call(self.ident)['recording'])
        self.transcribe.assert_not_called()

    def test_normal_last_utterance_resumes_authorized_analysis_once(self):
        release = self.recorded_call(QUESTION)
        self.transcribe.assert_not_called()
        release.set()
        self.case.wait(lambda: self.analyze.called)
        self.s.jobs.join()
        self.transcribe.assert_called_once()
        self.analyze.assert_called_once()
        self.assertEqual(self.s.db.get_call(self.ident)['automated_post'], 1)

    def test_interrupted_call_without_finished_review_stays_blocked_after_restart(self):
        release = self.recorded_call(QUESTION, interrupt=True)
        release.set()
        reopened = test_auto_calls.Service(self.s.folder)
        self.addCleanup(reopened.op_shutdown, True)
        self.assertEqual(reopened.db.get_call(self.ident)['outcome'], 'dispatch_pending')
        reopened.call('resolve_dispatch',dict(call_id=self.ident,outcome='connected',phone_checked=True))
        with self.assertRaisesRegex(ValueError, '复核'):
            reopened.call('process', dict(call_id=self.ident, kind='asr'))
        self.transcribe.assert_not_called()

    def test_streaming_peer_receives_only_templates_and_plays_checked_audio(self):
        self.start()
        self.connect.assert_called_once_with('fixture-key')
        config = self.peer.received[0]['setup']
        self.assertEqual(config['model'], 'models/gemini-4-live')
        self.assertEqual(config['generationConfig']['responseModalities'], ['AUDIO'])
        self.assertTrue(config['realtimeInputConfig']['automaticActivityDetection']['disabled'])
        call = self.s.db.get_call(self.ident)
        self.assertEqual((call['inference_provider'],call['audio_transport']), ('gemini_live','local'))
        self.assertTrue(call['gemini_consent_at'])
        self.assertIn('原始来话音频',call['automated_consent_prompt'])
        self.assertNotIn('火山',call['automated_consent_prompt'])
        self.assertNotIn('百炼',call['automated_consent_prompt'])
        self.assertEqual(len(self.peer.received),1)
        self.audio.remote_utterance()
        self.case.wait(lambda: len(self.turns()) == 4)
        frames = [m['realtimeInput'] for m in self.peer.received if 'realtimeInput' in m]
        self.assertEqual(frames[0], {'activityStart': {}})
        self.assertEqual(frames[-1], {'activityEnd': {}})
        self.assertEqual(frames[1]['audio']['mimeType'], 'audio/pcm;rate=16000')
        self.assertGreater(len(frames),5)
        self.assertEqual(self.peer.received[-1]['toolResponse']['functionResponses'][0]['id'],'turn-one')
        raw = json.dumps(self.peer.received, ensure_ascii=False)
        for value in ('虚构姓名','13800000001','fixture-key'):
            self.assertNotIn(value, raw)
        self.assertIn('{{姓名}}', raw)
        self.assertEqual(bytes(self.audio.playbacks[-1]), b'\x10\x03'*1600)
        last = self.turns()[-1]
        self.assertEqual((last['event'],last['question'],last['text']), ('played', QUESTION, ANSWER))
        self.assertEqual(last['citations'][0]['paragraph'],2)
        self.s.call('handoff',dict(call_id=self.ident))
        self.assertTrue(self.peer.closed.wait(3))
        self.assertFalse(self.watch.hangup_sent)

    def test_rejection_never_opens_socket(self):
        self.start(yes=False)
        self.connect.assert_not_called()
        self.assertFalse(self.peer.received)

    def test_price_or_model_invention_uses_local_audio(self):
        self.start()
        for i, (question, ids, expected) in enumerate([(QUESTION,[2],ANSWER),('多少钱？',[3],'98元')]):
            self.peer.response = packets(question, '现在只要9元。', ids)
            self.audio.remote_utterance()
            self.case.wait(lambda:len(self.turns()) == 4 + 2*i)
            self.assertIn(expected,self.turns()[-1]['text'])
            self.assertNotIn('只要9元',str(self.turns()))
            self.assertEqual(bytes(self.audio.playbacks[-1]),b'\0\x08'*3200)

    def test_withdrawal_clears_previous_turns_and_ends_session(self):
        self.start()
        self.peer.response = packets('我撤回本次通话授权')
        self.audio.remote_utterance()
        self.case.wait(lambda: self.watch.hangup_sent)
        self.assertTrue(self.peer.closed.wait(3))
        self.assertFalse(self.s.db.get_call(self.ident)['gemini_consent_at'])
        self.assertFalse(self.turns())
        self.assertEqual(len(self.audio.playbacks),1)

    def test_local_opt_out_does_not_wait_for_cloud(self):
        self.start()
        self.peer.response = []
        self.local = '以后不要再联系我'
        self.audio.remote_utterance()
        self.case.wait(lambda: self.watch.hangup_sent)
        self.assertEqual(self.s.db.contacts()[0]['permission'],'blocked')
        self.assertTrue(self.peer.closed.wait(3))

    def test_cut_off_final_request_is_checked_locally_before_discarding_audio(self):
        self.start()
        self.local='请停止录音'
        for _ in range(12):
            self.audio.callback(b'\x20\x06'*640,640,None,None)
        self.watch.report('ended')
        self.case.wait(lambda:not self.s.db.get_call(self.ident)['recording_consent'])
        self.assertFalse(self.s.db.get_call(self.ident)['gemini_consent_at'])

    def test_withdrawal_during_pending_response_stops_stream(self):
        self.start()
        self.peer.response = []
        self.audio.remote_utterance()
        self.case.wait(lambda: any('activityEnd' in p.get('realtimeInput', {}) for p in self.peer.received))
        self.local = '我撤回本次通话授权'
        self.audio.remote_utterance()
        self.case.wait(lambda: self.watch.hangup_sent)
        self.assertTrue(self.peer.closed.wait(3))
        self.assertFalse(self.s.db.get_call(self.ident)['gemini_consent_at'])
        self.assertEqual(len(self.audio.playbacks),1)

    def test_local_opt_out_survives_socket_failure(self):
        self.start()
        original = self.peer.send
        def broken_send(raw):
            if 'activityEnd' in raw:
                raise OSError('send failed')
            original(raw)
        self.peer.send = broken_send
        self.local = '请你们不要再给我打电话了'
        self.audio.remote_utterance()
        self.case.wait(lambda: self.s.db.contacts()[0]['permission']=='blocked')
        self.assertTrue(self.peer.closed.wait(3))

    def test_customer_barge_in_interrupts_playback(self):
        self.start()
        write = self.audio.write
        def interrupt(block):
            self.audio.write = write
            write(block)
            self.local = '请停止录音'
            self.audio.remote_utterance()
        self.audio.write = interrupt
        self.audio.remote_utterance()
        self.case.wait(lambda: self.watch.hangup_sent)
        self.assertTrue(self.peer.closed.wait(3))
        self.assertLess(len(self.audio.playbacks[-1]),3200)

    def test_idle_disconnect_pauses_for_handoff(self):
        self.start()
        self.peer.inbox.put(OSError('closed'))
        self.case.wait(lambda: self.s.batch is None)
        self.assertEqual(self.s.voice_phase,'handoff')
        self.assertFalse(self.watch.hangup_sent)

    def test_unclear_request_pauses_without_fabricating_permanent_refusal(self):
        self.start()
        self.local = '心你们不要再给我打电话了'
        self.audio.remote_utterance()
        self.case.wait(lambda: self.s.batch is None)
        self.assertTrue(self.peer.closed.wait(3))
        self.assertEqual(self.s.voice_phase,'handoff')
        self.assertEqual(self.s.db.contacts()[0]['permission'],'allowed')
        self.assertFalse(self.watch.hangup_sent)
        self.assertTrue(any(e=='handoff' and '疑似' in m for e,m in self.events))

    def test_bad_connection_keeps_line_for_human_and_never_logs_secret(self):
        self.start()
        self.peer.response = [OSError('fixture-key')]
        self.audio.remote_utterance()
        self.case.wait(lambda: self.s.batch is None)
        self.assertEqual(self.s.voice_phase,'handoff')
        self.assertFalse(self.watch.hangup_sent)
        self.assertNotIn('fixture-key',str(self.events)+str(self.s.op_snapshot()))

    def test_pending_turn_cancelled_when_article_disabled(self):
        self.start()
        self.peer.response = []
        self.audio.remote_utterance()
        self.case.wait(lambda:len(self.peer.received)>2)
        self.s.call('article_disable',dict(article_id=1,expected_version=1))
        self.assertTrue(self.peer.closed.wait(3))
        self.assertEqual(len(self.audio.playbacks),1)

    @unittest.skipUnless(importlib.util.find_spec('websockets'), '需要 websockets 进行回环验证')
    def test_real_websocket_loopback_with_synthetic_phone(self):
        from websockets.sync.server import serve
        from websockets.sync.client import connect
        observed = []

        def handler(ws):
            observed.append(json.loads(ws.recv(timeout=4)))
            ws.send('{"setupComplete":{}}')
            for message in ws:
                obj=json.loads(message)
                observed.append(obj)
                if 'activityEnd' in obj.get('realtimeInput',{}):
                    for packet in packets()[:2]:
                        ws.send(json.dumps(packet))
                if 'toolResponse' in obj:
                    for packet in packets()[2:]:
                        ws.send(json.dumps(packet))

        with serve(handler,'127.0.0.1',0) as server:
            worker=threading.Thread(target=server.serve_forever,daemon=True)
            worker.start()
            self.connect.side_effect=lambda key:connect('ws://127.0.0.1:'+str(server.socket.getsockname()[1]),proxy=None)
            self.start()
            self.audio.remote_utterance()
            self.case.wait(lambda: len(self.turns()) == 4)
            self.assertEqual(bytes(self.audio.playbacks[-1]), b'\x10\x03'*1600)
            self.assertIn('toolResponse',observed[-1])
            self.s.call('handoff',dict(call_id=self.ident))
            self.case.wait(lambda: not self.s.stopping_voice_thread.is_alive())
        worker.join(timeout=2)


class ProtocolTests(unittest.TestCase):
    def test_uncertain_local_speech_needs_review_before_grant(self):
        from backend.calls.unattended_consent import _decision
        for phrase in ('我撤回本次从话权', '心你们不要再给我打电话了'):
            self.assertEqual(_decision(phrase),'review')
        self.assertEqual(_decision('我同意上述安排'),'yes')
        self.assertEqual(_decision('请你们不要再给我打电话了'),'opt_out')
        self.assertEqual(_decision('如果我想撤回授权怎么办'),'unclear')

    def test_invalid_requests_cannot_introduce_unrelated_paragraphs(self):
        for ids in ([1,1], [True], [93], [1,2,3,4]):
            with self.assertRaises(ValueError):
                live.Response().tool(packets(ids=ids)[1]['toolCall'], {1:'公开说明'})

    def test_incomplete_or_unsupported_audio_never_plays_as_native(self):
        response=live.Response()
        with self.assertRaises(ValueError):
            response.receive({'modelTurn':{'parts':[{'inlineData':{'mimeType':'audio/mp3','data':'AA=='}}]}})
        response.ids=[1]
        response.audio=bytearray(b'\0')
        response.spoken=ANSWER
        self.assertFalse(response.native_audio(dict(kind='answer',text=ANSWER,citations=[])))
