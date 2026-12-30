import io
from importlib.util import find_spec
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from unittest.mock import patch

from backend.integrations import voices
from backend.app.service import Service
from tests.test_article_fixtures import allow_sample_contacts, begin_task


class VoiceTests(unittest.TestCase):
    @unittest.skipUnless(os.name=='nt' and (voices.model_dir()/'model.onnx').is_file(),'需要 Windows 本机音色包')
    def test_sidecar_can_audition_with_unicode_install_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);model=root/'含中文的发行目录'/'音色'
            shutil.copytree(voices.model_dir(),model)
            env=dict(os.environ,CALL_DESK_DATA=str(root/'模拟资料'),CALL_DESK_VOICE_MODEL=str(model))
            process=subprocess.Popen([sys.executable,'-B','-m','backend'],
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,env=env)
            timeout=threading.Timer(25,process.kill);timeout.start()
            try:
                process.stdin.write(b'{"id":1,"op":"voice_sample","args":{"voice_id":"qinghe"}}\n');process.stdin.flush()
                response=json.loads(process.stdout.readline());self.assertTrue(response['ok'],response.get('error'))
                self.assertGreater(len(response['result']['pcm']),16000)
            finally:
                process.stdin.close();process.wait(timeout=28);timeout.cancel();process.stdout.close()

    def test_local_pronunciation_preserves_codes_times_and_amounts(self):
        self.assertEqual(voices._spoken_mandarin('S1，09:30，￥98.50，优惠10%。'),
                         '艾丝1,9点30分,98.50元,优惠百分之10。')

    def test_mixed_text_keeps_letters_and_digits_for_the_melo_frontend(self):
        self.assertEqual(voices._spoken_mixed('S1，09:30，￥98.50，优惠10%。'),
                         'S1,09:30,98.50元,优惠10%。')

    def test_every_profile_has_a_cloud_reference_and_the_offline_map_matches_the_model(self):
        ids={v.id for v in voices.ROSTER}
        self.assertEqual(len({v.fish_id for v in voices.ROSTER}),5)
        self.assertEqual(set(voices.LOCAL_SPEAKERS['aishell3']),ids)
        self.assertEqual(set(voices.LOCAL_SPEAKERS['melo']),{'qinghe'})
        self.assertEqual(voices.DEFAULT,'qinghe')
        self.assertEqual({v['id'] for v in voices.public_roster() if v['local']},voices.local_voices())

    def test_a_profile_the_installed_model_cannot_speak_is_refused_locally(self):
        with patch('backend.integrations.voices.local_engine',return_value='melo'), self.assertRaisesRegex(ValueError,'仅支持 Fish Audio'):
            voices.synthesize('你好。',16000,'linche','local')
        with self.assertRaisesRegex(ValueError,'语速无效'):
            voices.synthesize('你好。',16000,'qinghe','local',speed=9)

    def test_five_distinct_references_use_official_protocol_and_mono_pcm(self):
        ids=set()
        with patch('urllib.request.build_opener') as transport:
            for v in voices.ROSTER:
                pcm=b'\x00\x20'*400
                response=io.BytesIO(pcm);response.headers=Message();response.headers['Content-Type']='audio/pcm'
                transport.return_value.open.return_value=response
                out=voices.synthesize('经核实，标准售价是98元。',24000,v.id,'fish','test-only')
                self.assertEqual(out,pcm)
                request=transport.return_value.open.call_args.args[0]
                self.assertEqual(request.full_url,'https://api.fish.audio/v1/tts')
                self.assertEqual(request.get_header('Authorization'),'Bearer test-only')
                self.assertEqual(request.get_header('Model'),voices.FISH_MODEL)
                body=json.loads(request.data);ids.add(body['reference_id'])
                self.assertEqual(body,dict(text='经核实，标准售价是98元。',reference_id=v.fish_id,format='pcm',sample_rate=24000))
        self.assertEqual(len(ids),5)

    @unittest.skipUnless(find_spec('numpy'), '音频重采样需要 NumPy')
    def test_fish_audio_resamples_pcm_to_device_rate(self):
        pcm = b'\x00\x20' * 400
        with patch('backend.integrations.voices._fish',return_value=(pcm,24000)):
            out = voices.synthesize('测试',48000,'qinghe','fish','test-only')
        self.assertEqual(out,pcm*2)

    def test_fish_rejection_surfaces_without_substituting_a_voice(self):
        with patch('urllib.request.build_opener') as transport,patch('backend.integrations.voices._local') as local:
            transport.return_value.open.side_effect=urllib.error.HTTPError(voices.FISH_URL,401,'secret',{},None)
            with self.assertRaisesRegex(ValueError,'密钥无效'):
                voices.synthesize('你好。',16000,'linlan','fish','test-only')
            local.assert_not_called()

    def test_saved_selection_call_identity_consent_revocation_and_history(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ,{'CALL_DESK_SDK_DEMO':'0','FISH_API_KEY':'','FISH_AUDIO_API_KEY':''}):
            root=Path(folder);svc=Service(root)
            svc.devices.op_settings(audio_transport='local')
            try:
                tasks=allow_sample_contacts(svc);svc.call('select_voice',{'voice_id':'wenchuan'})
                svc.call('settings',dict(voice_provider='fish',fish_key='test-only'))
                self.assertNotIn('test-only',json.dumps(svc.call('snapshot',{})))
                cid=begin_task(svc,tasks[0])
                with self.assertRaisesRegex(ValueError,'固定'):svc.call('select_voice',{'voice_id':'linche'})
                with self.assertRaisesRegex(ValueError,'固定'):svc.call('settings',{'voice_provider':'local'})
                self.assertEqual(svc._current()['voice_reference'],voices.BY_ID['wenchuan'].fish_id)
                with self.assertRaises(ValueError):svc.call('consent',{'fish_authorized':True})
                svc.call('mark_connected',{});svc.call('consent',{'article_authorized':True})
                with self.assertRaisesRegex(ValueError,'Fish Audio'):svc.call('bot_start',{})
                svc.call('consent',{'fish_authorized':True});self.assertTrue(svc._current()['fish_consent_at'])
                svc.call('revoke',{});self.assertIsNone(svc._current()['fish_consent_at'])
                with self.assertRaises(ValueError):svc.call('voice_sample',{'voice_id':'qinghe'})
                svc.call('finish',{'outcome':'connected'});svc.call('select_voice',{'voice_id':'zhiwei'})
                self.assertEqual(svc.call('call_detail',{'call_id':cid})['call']['voice_id'],'wenchuan')
            finally:svc.op_shutdown(True)
            saved=Service(root)
            try:
                self.assertEqual((saved.voice_id,saved.voice_provider),('zhiwei','fish'))
                self.assertFalse(saved.op_snapshot()['settings']['has_fish_key'])
            finally:saved.op_shutdown(True)
