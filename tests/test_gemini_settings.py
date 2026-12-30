"""Exercise call permissions, mode selection and cancellation without a handset or network."""
import base64
import json
import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from backend.integrations import gemini_live
from backend.storage import portable_config
from tests import test_auto_calls as fixtures
from backend.app.service import Service
from tests.test_article_fixtures import article_tasks, begin_task
from tests.test_gemini_live import ANSWER, QUESTION, VOICE, packets


class GeminiSettingsTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            'GEMINI_API_KEY': '', 'ARK_API_KEY': '', 'DASHSCOPE_API_KEY': '',
            'VOLC_RTC_APP_ID': '', 'VOLC_RTC_APP_KEY': '', 'FISH_API_KEY': '', 'FISH_AUDIO_API_KEY': '',
        }))
        self.connect = self.enterContext(patch.object(gemini_live, 'connect_live',
                                                       side_effect=AssertionError('测试禁止外部连接')))
        self.enterContext(patch('backend.integrations.android_phone._run', side_effect=AssertionError('测试禁止操作真实手机')))
        self.fixture = fixtures.UnattendedCalls()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.s = self.fixture.s

    def answer(self):
        self.fixture.wait(lambda: self.fixture.watches and self.fixture.watches[0].dispatched_once.is_set())
        watch = self.fixture.watches[0]
        watch.report('active')
        return watch

    def enable_live(self):
        self.s.call('settings', dict(dialogue_provider='gemini_live', gemini_key='fixture-live-key',
                                     audio_transport='rtc', ark_key=''))
        return self.enterContext(patch.object(gemini_live, 'preflight'))

    def simulation_article(self, service):
        article = service.workspace.op_article_publish('随行杯', '随行杯轻巧便携。\n' + ANSWER, 'product')
        return {'article_id': article['id'], 'customer_name': '虚构顾客'}

    def assert_no_phone_records(self):
        self.assertFalse(self.fixture.dials)
        self.assertEqual(self.s.db.calls(), [])
        self.assertEqual(self.s.db.queue(), [])
        self.assertEqual(self.s.call('activity', {})['stats']['total'], 0)

    def test_simulation_defaults_to_local_even_when_live_is_selected(self):
        preflight = self.enable_live()
        args = self.simulation_article(self.s)
        for grant in ({}, {'gemini_authorized': False}):
            with self.subTest(grant=grant):
                incoming = self.s.call('sim_incoming', {**args, **grant})
                self.assertFalse(incoming['gemini_live'])
                self.s.call('sim_answer', {})
                reply = self.s.call('sim_utter', {'text': QUESTION})
                self.assertIn('不锈钢', reply['turns'][-1]['text'])
                self.s.call('sim_hangup', {})
        preflight.assert_not_called()
        self.connect.assert_not_called()
        self.assert_no_phone_records()

    def test_simulation_requires_selected_mode_boolean_grant_and_formal_workspace(self):
        args = self.simulation_article(self.s)
        with self.assertRaises(ValueError):
            self.s.call('sim_incoming', {**args, 'gemini_authorized': True})
        preflight = self.enable_live()
        with self.assertRaises(ValueError):
            self.s.call('sim_incoming', {**args, 'gemini_authorized': 1})
        folder = self.fixture.root / 'rehearsal'
        with patch.dict(os.environ, {'CALL_DESK_SDK_DEMO': '1', 'CALL_DESK_DATA': str(folder),
                                     'GEMINI_API_KEY': 'fixture-env-key'}):
            demo = Service(folder)
            self.addCleanup(demo.op_shutdown, True)
            self.assertTrue(demo.demo_model)
            self.assertFalse(demo.config['gemini_key'])
            with self.assertRaises(ValueError):
                demo.call('settings', {'dialogue_provider': 'gemini_live'})
            with self.assertRaises(ValueError):
                demo.call('sim_incoming', {**self.simulation_article(demo), 'gemini_authorized': True})
            self.assertIsNone(demo.call('sim_state', {}))
        preflight.assert_not_called()
        self.connect.assert_not_called()
        self.assert_no_phone_records()

    def start_live_simulation(self):
        preflight = self.enable_live()
        self.connect.side_effect = None
        args = self.simulation_article(self.s)
        incoming = self.s.call('sim_incoming', {**args, 'gemini_authorized': True})
        preflight.assert_called_with('fixture-live-key')
        self.assertTrue(incoming['gemini_live'])
        opening = self.s.call('sim_answer', {})
        self.assertEqual(opening['state'], 'connected')
        self.connect.assert_not_called()
        return self.connect.return_value

    def test_simulation_text_and_audio_share_authorized_connection_without_phone_records(self):
        socket = self.start_live_simulation()
        audio_question = '杯子轻巧便携吗？'
        replies = [{'setupComplete': {}}, *packets(), *packets(audio_question, '随行杯轻巧便携。', [1])]
        socket.recv.side_effect = [json.dumps(reply) for reply in replies]
        text = self.s.call('sim_utter', {'text': QUESTION})
        self.assertEqual(text['turns'][-1]['text'], ANSWER)
        self.assertEqual(base64.b64decode(text['audio']['pcm']), VOICE)
        samples = b'\x10\x02' * 4000
        result = self.s.call('sim_utter_audio', {'pcm': base64.b64encode(samples).decode(), 'rate': 16000})
        self.assertEqual(result['turns'][-1]['heard'], audio_question)
        self.assertEqual(result['turns'][-1]['citations'], [1])
        self.assertEqual(result['audio']['rate'], 24000)
        self.connect.assert_called_once_with('fixture-live-key')
        sent = [json.loads(call.args[0]) for call in socket.send.call_args_list]
        self.assertNotIn('虚构顾客', str(sent))
        inputs = [packet['realtimeInput'] for packet in sent if 'realtimeInput' in packet]
        self.assertIn('材质', inputs[0]['text'])
        self.assertEqual(inputs[1], {'activityStart': {}})
        self.assertEqual(inputs[-1], {'activityEnd': {}})
        self.assertEqual(b''.join(base64.b64decode(i['audio']['data']) for i in inputs[2:-1]), samples)
        ended = self.s.call('sim_hangup', {'side': 'customer'})
        self.assertEqual(ended['ended_reason'], 'customer_hangup')
        socket.close.assert_called_once()
        self.assert_no_phone_records()

    def test_simulation_hangup_interrupts_pending_reply(self):
        socket = self.start_live_simulation()
        waiting, closed = threading.Event(), threading.Event()

        def receive(timeout):
            if socket.recv.call_count == 1:
                return '{"setupComplete":{}}'
            waiting.set()
            closed.wait(4)
            raise OSError('模拟断开')

        socket.recv.side_effect = receive
        socket.close.side_effect = closed.set
        with ThreadPoolExecutor(max_workers=1) as pool:
            reply = pool.submit(self.s.call, 'sim_utter', {'text': QUESTION})
            self.assertTrue(waiting.wait(4))
            state = self.s.call('sim_hangup', {})
            self.assertEqual(state['ended_reason'], 'agent_hangup')
            self.assertTrue(closed.is_set())
            with self.assertRaises(ValueError):
                reply.result(timeout=2)
        self.assertEqual(len(self.s.call('sim_state', {})['turns']), 1)
        self.assert_no_phone_records()

    def test_only_mode_survives_restart_and_environment_key_never_enters_snapshot_or_files(self):
        for portable in (True, False):
            with self.subTest(portable=portable):
                folder = self.fixture.root / ('portable' if portable else 'database')
                folder.mkdir()
                path = folder / portable_config.FILENAME if portable else None
                if path:
                    portable_config.write_template(path)

                def start():
                    svc = Service(folder, portable_path=path)
                    self.addCleanup(lambda: None if svc.closed else svc.call('shutdown', {'force': True}))
                    return svc

                svc = start()
                self.assertEqual(svc.config['dialogue_provider'], 'ark')
                result = svc.call('settings', dict(dialogue_provider='gemini_live', gemini_key='fixture-memory-key'))
                self.assertTrue(result['has_gemini_key'])
                self.assertNotIn('gemini_key', result)
                self.assertNotIn('fixture-memory-key', json.dumps(svc.call('snapshot', {})))
                svc.call('shutdown', {})
                svc = start()
                settings = svc.call('snapshot', {})['settings']
                self.assertEqual(settings['dialogue_provider'], 'gemini_live')
                self.assertFalse(settings['has_gemini_key'])
                svc.call('shutdown', {})
                with patch.dict(os.environ, {'GEMINI_API_KEY': 'fixture-env-key'}):
                    svc = start()
                    self.assertEqual(svc.config['gemini_key'], 'fixture-env-key')
                    svc.call('settings', {'dialogue_provider': 'ark'})
                    self.assertNotIn('fixture-env-key', json.dumps(svc.call('snapshot', {})))
                    svc.call('shutdown', {})
                svc = start()
                self.assertEqual(svc.config['dialogue_provider'], 'ark')
                svc.call('shutdown', {})
                for file in folder.iterdir():
                    if file.is_file():
                        data = file.read_bytes()
                        self.assertNotIn(b'fixture-memory-key', data)
                        self.assertNotIn(b'fixture-env-key', data)
                if path:
                    self.assertNotIn('gemini_key', json.loads(path.read_text(encoding='utf8')))
        self.connect.assert_not_called()

    def test_missing_live_key_prevents_queue_activation_even_with_valid_ark_settings(self):
        self.s.call('settings', {'dialogue_provider': 'gemini_live'})
        with self.assertRaisesRegex(ValueError, '(?i)密钥|key'):
            self.fixture.start((1,))
        self.assertFalse(self.s.db.queue())
        self.assertFalse(self.fixture.dials)
        self.connect.assert_not_called()

    def test_notice_requires_positive_scope_confirmation_before_scheduling(self):
        article = self.s.workspace.op_article_publish('预约提醒', '请携带预约凭证到东区门店。', 'notice')
        check = self.s.workspace.op_article_check(article['id'], [dict(contact_id=1, params={})])
        self.assertTrue(check['token'], check['issues'])
        for args in ({}, {'notice_scope_checked': False}, {'notice_scope_checked': 1}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.s.call('unattended_start', dict(article_token=check['token'], caller_name='模拟门店', **args))
        self.assertFalse(self.s.db.queue())
        self.assertFalse(self.fixture.dials)
        self.fixture.prepare.assert_not_called()

    def test_stop_after_call_commit_before_dispatch_never_dials(self):
        committed = threading.Event()
        current = self.s._current

        def wait_for_stop():
            call = current()
            committed.set()
            if not self.s.batch.cancel.wait(5):
                raise RuntimeError('未收到取消请求')
            return call

        with patch.object(self.s, '_current', side_effect=wait_for_stop):
            self.fixture.start()
            self.assertTrue(committed.wait(5))
            self.s.call('unattended_stop', {})
            self.fixture.wait(lambda: self.s.batch is None)
        self.assertFalse(self.fixture.dials)
        self.assertIsNone(self.s.active)
        call, = self.s.db.calls()
        self.assertEqual(call['outcome'], 'interrupted')
        self.assertIsNone(call['dialed_at'])
        task,=self.s.tasks.list()
        self.assertEqual((task['state'],task['done'],task['pending']),('paused',0,2))
        self.assertEqual(self.s.dispatch.op_task_check(task['id'],task['revision'])['count'],2)

    def test_switch_back_to_ark_and_block_current_contact_ends_verified_call(self):
        preflight = self.enable_live()
        self.s.call('settings', dict(dialogue_provider='ark', audio_transport='local', ark_key='fixture-ark'))
        self.fixture.start((1,))
        watch = self.answer()
        self.fixture.wait(lambda: self.s.voice_phase == 'listening')
        self.assertEqual(self.s._current()['inference_provider'], 'ark')
        self.s.call('permission', dict(contact_id=1, permission='blocked', evidence='操作员登记停止联系'))
        self.fixture.wait(lambda: watch.hangups == 1)
        self.assertIsNone(self.s.bot)
        self.assertIsNotNone(self.s.active)
        watch.report('ended')
        self.fixture.wait(lambda: self.s.batch is None)
        self.assertEqual(self.s.db.calls()[0]['outcome'], 'declined')
        self.assertEqual(self.s.db.contacts()[0]['permission'], 'blocked')
        preflight.assert_not_called()
        self.connect.assert_not_called()

    def test_live_decline_keeps_customer_audio_local_and_never_opens_connection(self):
        preflight = self.enable_live()
        self.fixture.start((1,), purpose='product')
        watch = self.answer()
        self.fixture.wait(lambda: watch.hangups == 1)
        watch.report('ended')
        self.fixture.wait(lambda: self.s.batch is None)
        preflight.assert_called_once_with('fixture-live-key')
        (_, prompt), = self.fixture.prompts
        self.assertIn('Gemini', prompt)
        self.assertIn('原始来话', prompt)
        for name in ('火山', '百炼', 'Fish Audio'):
            self.assertNotIn(name, prompt)
        call, = self.s.db.calls()
        self.assertEqual((call['inference_provider'], call['audio_transport']), ('gemini_live', 'local'))
        self.assertIsNone(call['gemini_consent_at'])
        self.assertFalse(call['recording_consent'])
        self.connect.assert_not_called()

    def test_live_manual_start_requires_both_grants_after_answer(self):
        self.enable_live()
        task, = article_tasks(self.s.db, [1])
        cid = begin_task(self.s, task)
        self.s.call('mark_connected', {'call_id': cid})
        for grant in ('article_authorized', 'gemini_authorized'):
            with self.assertRaises(ValueError):
                self.s.call('consent', {'call_id': cid, grant: True})
            with self.assertRaises(ValueError):
                self.s.call('bot_start', {'call_id': cid})
        self.assertFalse(self.s.db.can_stream(cid, 1))
        self.connect.assert_not_called()

    def test_live_verbal_grant_precedes_connection_and_withdrawal_closes_call(self):
        self.enable_live()
        grants = []

        def open_session(key):
            grants.append(self.s._current())
            return self.connect.return_value

        self.connect.side_effect = open_session
        socket = self.connect.return_value.__enter__.return_value
        socket.recv.return_value = '{"setupComplete":{}}'
        self.enterContext(patch('backend.integrations.guided_voice.load_recognizer', return_value=self.fixture.recognize))
        self.fixture.start((1,))
        watch = self.answer()
        self.fixture.wait(lambda: self.s.voice_phase == 'listening')
        self.connect.assert_called_once_with('fixture-live-key')
        call, = grants
        self.assertTrue(call['gemini_consent_at'])
        self.assertTrue(call['article_consent_at'])
        self.assertIsNone(call['ark_analysis_consent_at'])
        self.assertEqual(call['automated_consent_quote'], '我同意上述安排')
        self.assertTrue(self.s.db.can_stream(call['id'], 1))
        self.s.call('revoke', {'call_id': call['id']})
        self.assertFalse(self.s.db.can_stream(call['id'], 1))
        self.fixture.wait(lambda: watch.hangups == 1)
        watch.report('ended')
        self.fixture.wait(lambda: self.s.batch is None)
        self.assertIsNone(self.s.db.get_call(call['id'])['gemini_consent_at'])
        self.connect.return_value.__exit__.assert_called_once()
