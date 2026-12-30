import base64
import concurrent.futures
import hashlib
import hmac
import json
import os
import struct
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.integrations import volc_rtc
from backend.integrations.ai_service import ARK_CHAT, ARK_MODEL, FIELDS
from backend.app.service import Service
from tests.test_article_fixtures import allow_sample_contacts, begin_task
from backend.storage.store import Store


class VolcAudioTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)

    def test_atomic_two_participant_budget_is_scoped_to_app_month_and_survives_restart(self):
        db=Store(self.root);month=volc_rtc.billing_month()
        def try_start(_):
            try:return volc_rtc.reserve_minute(db,'test',month,4)
            except ValueError:return None
        with concurrent.futures.ThreadPoolExecutor(4) as pool:results=list(pool.map(try_start,range(4)))
        self.assertEqual(sorted(r for r in results if r),[2,4])
        self.assertEqual(volc_rtc.usage(Store(self.root),'test'),4)
        self.assertEqual(volc_rtc.usage(db,'another'),0)
        with self.assertRaises(ValueError):volc_rtc.reserve_minute(db,'test','2001-01',10000)

    def test_room_token_matches_v001_fields_and_signature(self):
        app='a'*24;key='unit-test-only'
        with patch('backend.integrations.volc_rtc.secrets.randbelow',return_value=41):
            token=volc_rtc.room_token(app,key,'testroom','phone',1700000000,1700000600)
        self.assertEqual(token[:27],'001'+app)
        raw=base64.b64decode(token[27:],validate=True);size=struct.unpack_from('<H',raw)[0]
        payload=raw[2:2+size]
        self.assertEqual(raw[2+size:],b'\x20\x00'+hmac.new(key.encode(),payload,hashlib.sha256).digest())
        self.assertEqual(struct.unpack_from('<III',payload),(42,1700000000,1700000600))
        self.assertEqual(payload[12:29],b'\x08\x00testroom\x05\x00phone')
        self.assertEqual(payload[29:31],b'\x02\x00')
        self.assertEqual(list(struct.iter_unpack('<HI',payload[31:])),[(n,1700000600) for n in (1,4)])

    def test_room_token_ttl_and_failed_audio_consumer(self):
        events=[]
        def transmit(msg):
            events.append(msg)
            if msg['type']=='join':media.accept({'type':'ready'})
        def oversized(_):
            raise RuntimeError('单次讲话超过 35 秒')
        media=volc_rtc.RtcMedia(Store(self.root),'c'*24,'test',10000,transmit)
        self.addCleanup(media.close)
        media.open(oversized,lambda:True)
        for token in events[0]['tokens'].values():
            _,issued,expiry=struct.unpack_from('<III',base64.b64decode(token[27:]),2)
            self.assertGreater(expiry,issued)
            self.assertLessEqual(expiry-issued,1800)
        frame={'type':'audio','to':'agent','pcm':base64.b64encode(bytes(1280)).decode()}
        media.accept(frame)
        media.accept(frame)
        with self.assertRaisesRegex(RuntimeError,'35 秒'):media.check()
        self.assertEqual([m['type'] for m in events],['join','stop'])

    def test_free_audio_defaults_and_distinct_consent_no_live_calls(self):
        with patch.dict(os.environ,{'CALL_DESK_SDK_DEMO':'0','ARK_API_KEY':'','VOLC_RTC_APP_ID':'','VOLC_RTC_APP_KEY':''}):
            svc=Service(self.root);self.addCleanup(svc.op_shutdown,True)
            cfg=svc.op_snapshot()['settings'];self.assertEqual((cfg['audio_transport'],cfg['rtc_budget']),('rtc',10000))
            svc.devices.op_settings(rtc_app_id='a'*24,rtc_app_key='rtc-test-secret',ark_key='ark-test-secret',rtc_budget=6)
            tasks=allow_sample_contacts(svc);cid=begin_task(svc,tasks[0]);svc.line.op_mark_connected()
            svc.line.op_consent(article_authorized=True)
            with self.assertRaisesRegex(ValueError,'RTC'):svc.conversation.op_bot_start()
            svc.line.op_consent(rtc_authorized=True);c=svc.db.get_call(cid)
            self.assertTrue(c['rtc_consent_at']);self.assertFalse(c['ark_analysis_consent_at'])
            with self.assertRaisesRegex(ValueError,'固定'):svc.devices.op_settings(audio_transport='local')
            svc.line.op_revoke();c=svc.db.get_call(cid)
            self.assertFalse(c['rtc_consent_at']);self.assertFalse(c['article_consent_at'])
            svc.line.op_finish('connected')
            with self.assertRaises(ValueError):svc.history.op_process(cid,'facts')
            self.assertEqual(volc_rtc.usage(svc.db,'a'*24),0)
            public=json.dumps(svc.op_snapshot())
            for secret in ('rtc-test-secret','ark-test-secret'):
                self.assertNotIn(secret,public);self.assertNotIn(secret.encode(),svc.db.path.read_bytes())

    def test_ark_archive_uses_same_pinned_model_and_separate_transcript_permission(self):
        svc=Service(self.root);self.addCleanup(svc.op_shutdown,True)
        svc.devices.op_settings(audio_transport='local',ark_key='test-only');tasks=allow_sample_contacts(svc)
        cid=begin_task(svc,tasks[0]);svc.line.op_mark_connected()
        svc.line.op_consent(article_authorized=True);svc.line.op_finish('connected')
        svc.db.save_transcript(cid,'客户说请周五联系')
        with self.assertRaisesRegex(ValueError,'方舟处理转写'):svc.history.op_process(cid,'facts')
        cid=begin_task(svc,tasks[1]);svc.line.op_mark_connected();svc.line.op_consent(ark_analysis_authorized=True)
        svc.line.op_finish('connected');svc.db.save_transcript(cid,'客户说请周五联系')
        result={k:{'value':'周五','evidence':'周五'} for k in FIELDS}
        with patch('backend.integrations.ai_service._complete',return_value=json.dumps(result)) as http:
            self.assertTrue(svc.history.op_process(cid,'facts'));svc.jobs.join()
            payload,settings=http.call_args.args;self.assertEqual(settings,('test-only',ARK_CHAT))
            self.assertEqual(payload['model'],ARK_MODEL);self.assertEqual(payload['thinking']['type'],'enabled')
        self.assertEqual(svc.db.get_call(cid)['analysis']['summary']['evidence'],'周五')

    def test_return_leg_checks_decoded_opus_and_rejects_missing_or_different_speech(self):
        try:import numpy as np
        except ImportError:self.skipTest('需要 NumPy 检查音频指纹')
        # Use speech-like harmonic bands with different syllable durations.
        rng=np.random.default_rng(12);parts=[]
        for n in range(16):
            size=2000+n*110;t=np.arange(size)/16000;hz=160+n*15
            signal=(np.sin(2*np.pi*hz*t)+.6*np.sin(2*np.pi*(n%4+2)*hz*t))*.34*np.hanning(size)
            parts.extend([signal,np.zeros(rng.integers(200,750))])
        original=(np.concatenate(parts)*32767).astype('<i2').tobytes()
        cmd=['ffmpeg','-nostdin','-v','error','-f','s16le','-ar','16000','-ac','1','-i','pipe:0','-c:a','libopus','-f','ogg','pipe:1']
        import shutil
        if not shutil.which('ffmpeg'):self.skipTest('需要 FFmpeg Opus')
        encoded=subprocess.check_output(cmd,input=original)
        decoded=subprocess.check_output(['ffmpeg','-nostdin','-v','error','-i','pipe:0','-ar','16000','-ac','1','-f','s16le','pipe:1'],input=encoded)
        ref=volc_rtc._fingerprint(original);actual=volc_rtc._fingerprint(bytes(6400)+decoded+bytes(3200))
        self.assertTrue(volc_rtc.returned_in_full(ref,actual))
        self.assertFalse(volc_rtc.returned_in_full(ref,actual[:len(ref)//2]))
        self.assertFalse(volc_rtc.returned_in_full(ref,np.zeros_like(actual)))
        wrong=actual.copy();wrong[:,1:]=wrong[:,1:][:,::-1]
        self.assertFalse(volc_rtc.returned_in_full(ref,wrong))

    def test_room_lifecycle_requires_return_frames_and_releases_on_stop(self):
        try:import numpy as np
        except ImportError:self.skipTest('需要 NumPy 检查 RTC 音频回传')
        db=Store(self.root);events=[];first_return=threading.Event();stopped=threading.Event()
        def transmit(msg):
            events.append(msg['type'])
            if msg['type']=='join':
                self.assertEqual(set(msg['tokens']),{'agent','phone'})
                self.assertNotIn('secret-test',repr(msg))
                media.accept({'type':'ready'})
            elif msg['type']=='reply':
                # A sender completion is insufficient; only one decoded frame returns.
                media.accept({'type':'sent','turn':msg['turn']})
                media.accept({'type':'audio','to':'phone','turn':msg['turn'],'pcm':base64.b64encode(bytes(1280)).decode()})
                first_return.set()
            elif msg['type']=='stop':stopped.set()
        media=volc_rtc.RtcMedia(db,'f'*24,'secret-test',2,transmit)
        self.addCleanup(media.close);media.open(lambda pcm:None,lambda:True)
        heard=media.reply_blocks(np.full(16000,123,dtype='<i2').tobytes(),16000,lambda:False)
        self.assertEqual(len(next(heard)),1280);self.assertTrue(first_return.is_set())
        media.accept({'type':'error'})
        with self.assertRaisesRegex(RuntimeError,'RTC'):next(heard)
        self.assertTrue(stopped.wait(1));media.close()
        self.assertEqual(events.count('join'),1);self.assertEqual(events.count('stop'),1)
        self.assertEqual(volc_rtc.usage(db,'f'*24),2)

    def test_authorization_loss_closes_room_even_when_nobody_is_talking(self):
        db=Store(self.root);allowed=threading.Event();allowed.set();left=threading.Event()
        def transmit(msg):
            if msg['type']=='join':media.accept({'type':'ready'})
            if msg['type']=='stop':left.set()
        media=volc_rtc.RtcMedia(db,'c'*24,'test-only',10,transmit)
        self.addCleanup(media.close);media.open(lambda pcm:None,allowed.is_set)
        allowed.clear();self.assertTrue(left.wait(2))
        with self.assertRaisesRegex(RuntimeError,'授权'):media.check()
