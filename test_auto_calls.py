"""Drive unattended batches through the public service while keeping all calls inside the test."""
import csv
import os
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from datetime import date
from pathlib import Path
from unittest.mock import patch

from catalog import PRODUCT_HEADERS
from electron_service import Service
from phone_watch import Observation
from test_guided_call_flow import SyntheticDevice


class TestHandset:
    def __init__(self, number, initial):
        self.number=number
        self.baseline=initial
        self.observed=Observation('waiting','目标呼叫尚未出现')
        self.hangups=0
        self.hangup_sent=False
        self.dispatched_once=threading.Event()

    def arm(self):
        return self.baseline

    def dispatched(self):
        self.report('dialing')
        self.dispatched_once.set()

    def report(self, state):
        self.observed=Observation(state,state,state in ('active','dialing'),'number')

    def poll(self):
        return self.observed

    def hang_up(self,expected_state=None):
        if expected_state and self.observed.state!=expected_state:return False
        if self.hangup_sent:return True
        self.hangup_sent=True
        self.hangups+=1
        # Only an observation from the handset can release the line.
        return True


class UnattendedCalls(unittest.TestCase):
    def setUp(self):
        self.stack=ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(os.environ,{'CALL_DESK_SDK_DEMO':'0','CALL_DESK_SEED_DEMO':'0'}))
        self.root=Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.s=Service(self.root)
        self.watches=[]
        self.dials=[]
        self.prompts=[]
        self.initial=Observation('ready','手机空闲')
        self.audio=SyntheticDevice()
        self.stack.enter_context(patch('guided_voice._sound',return_value=self.audio))
        self.stack.enter_context(patch('electron_service.TelecomWatch',side_effect=self.watch))
        self.stack.enter_context(patch('android_phone.connected_phone',return_value=('fake-adb','sim-phone')))
        self.stack.enter_context(patch('android_phone.dial',side_effect=self.dial))
        self.worker=self.stack.enter_context(patch('electron_service.AgentWorker',side_effect=AssertionError('不应向云模型发送问题')))
        self.recorder=self.stack.enter_context(patch('electron_service.Recorder',side_effect=AssertionError('未选择录音')))
        self.prepare=self.stack.enter_context(patch('auto_calls.unattended_consent.prepare'))
        self.ask=self.stack.enter_context(patch('auto_calls.unattended_consent.ask_consent',side_effect=self.ask_consent))
        self.stack.enter_context(patch('guided_voice._recognize',return_value='我收到了'))
        self.stack.enter_context(patch('voices.synthesize',return_value=b'\0\x08'*3200))
        self.stack.callback(self.shutdown)
        self.s.op_settings(audio_transport='local',input_id=11,output_id=12,key='test-only',ark_key='test-only')
        self.s.op_import_file('contacts',self.sheet('联系人',[['姓名','手机号'],['甲（模拟）','13800000001'],['乙（模拟）','13800000002']]))
        self.s.op_permission(1,'allowed','合成测试许可')
        self.s.op_import_file('products',self.sheet('产品',[PRODUCT_HEADERS,['P',1,'测试用品','推荐介绍','审核介绍','测试来源','2020-01-01','2099-01-01','发布','耐用']]))
        self.s.op_profile(1,['耐用'],'测试初配');self.s.op_make_queue()
        self.s.op_permission(2,'allowed','合成测试预约许可')
        self.s.op_publish_notice(dict(code='A',version=1,name='到店预约',body='请到{{地点}}报到。',
                                      questions=[],source='测试门店',starts='2020-01-01',ends='',status='发布'))
        self.s.op_schedule_notice(2,'A',date.today().isoformat(),{'地点':'东区'},case_ref='TEST-2')

    def sheet(self,name,rows):
        f=self.root/(name+'.csv')
        with f.open('w',encoding='utf-8-sig',newline='') as stream:csv.writer(stream).writerows(rows)
        return str(f)

    def shutdown(self):
        if self.s.batch:self.s.call('unattended_stop',{})
        self.wait(lambda:self.s.batch is None)
        self.s.op_shutdown(True)

    def dial(self,phone,number):
        self.assertEqual(phone,('fake-adb','sim-phone'))
        self.dials.append(number)
        return phone[1]

    def watch(self,phone,number):
        handset=TestHandset(number,self.initial)
        self.watches.append(handset)
        return handset

    def ask_consent(self,cfg,voice,prompt,allowed,recognize):
        self.assertIs(recognize,self.prepare.return_value)
        c=self.s._current()
        self.assertTrue(allowed())
        self.assertTrue(c['phone_connected_at'])
        self.assertIsNone(c['seat_confirmed_connection_at'])
        self.assertFalse(c['recording_consent'])
        self.prompts.append((c['id'],prompt))
        return ('no','我不接受') if c['purpose']=='product' else ('yes','我同意上述安排')

    def wait(self,condition,timeout=6):
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            if condition():return
            time.sleep(.025)
        self.fail(f'状态未达到；批次状态 {self.s.batch.status if self.s.batch else self.s.batch_status!r}，已拨 {len(self.dials)} 通')

    def start(self,notices=True):
        return self.s.call('unattended_start',{'caller_name':'测试门店','notice_scope_checked':notices})

    def test_local_consent_model_failure_prevents_first_dial(self):
        self.prepare.side_effect=ValueError('本地模型缺失')
        self.start()
        self.wait(lambda:self.s.batch is None)
        self.assertIn('本地模型缺失',self.s.batch_status)
        self.assertFalse(self.dials)

    def test_checked_article_batch_personalizes_two_calls_and_preserves_operator_receipt(self):
        article=self.s.call('article_publish',dict(title='预约提醒',purpose='notice',
            body='您的预约时间是{{预约时间}}，地点是{{地点}}。'))
        people=[dict(contact_id=i,params={'预约时间':hour,'地点':place})
                for i,hour,place in [(1,'周四十点','东区门店'),(2,'周五两点','西区门店')]]
        params=dict(article_id=article['id'],version=1,recipients=people)
        self.assertIsNone(self.s.call('article_check',{**params,'recipients':[dict(contact_id=1,params={})]})['token'])
        checked=self.s.call('article_check',params)
        self.assertTrue(checked['token'],checked['issues'])
        start=dict(caller_name='模拟门店',article_token=checked['token'],notice_scope_checked=True)
        self.assertEqual(self.s.call('unattended_start',start)['count'],2)
        for i,person in enumerate(people):
            self.wait(lambda:len(self.watches)>i and self.watches[i].dispatched_once.is_set())
            watch=self.watches[i];watch.report('active')
            self.wait(lambda:self.s.voice_phase=='listening')
            call=self.s.active
            record=self.s.call('call_detail',{'call_id':call})['article']
            played=[t for t in record['turns'] if t['event']=='played']
            self.assertEqual(record['version'],1)
            self.assertTrue(played)
            self.assertIn(person['params']['地点'],played[0]['text'])
            self.assertIn(person['params']['预约时间'],played[0]['text'])
            self.assertIn('{{地点}}',played[0]['citations'][0]['text'])
            self.audio.remote_utterance()
            self.wait(lambda:watch.hangups==1)
            watch.report('ended')
            self.wait(lambda:self.s.db.get_call(call)['ended_at'])
            info=self.s.op_call_detail(call)['article']
            self.assertEqual(info['suggested_quote'],'我收到了')
            self.assertFalse(info['confirmed_at'])
            self.s.call('review_notice',dict(call_id=call,action='confirm',quote=info['suggested_quote']))
            self.assertTrue(self.s.op_call_detail(call)['article']['confirmed_at'])
        self.wait(lambda:self.s.batch is None)
        self.assertEqual(self.s.op_activity()['stats']['converted'],0)
        self.assertFalse(self.s.op_article_candidates(article['id']))
        self.assertEqual([r['status'] for r in self.s.db.queue() if not r['article_id']],['queued','queued'])
        self.assertTrue(all('文章' in prompt and '火山方舟' in prompt for _,prompt in self.prompts))

    def test_changed_article_or_contact_invalidates_check_before_adb(self):
        article=self.s.op_article_publish('新品','轻量随行杯采用不锈钢。','product')
        people=[dict(contact_id=1,params={})]
        def check():return self.s.op_article_check(article['id'],people)['token']
        def start(token):self.s.call('unattended_start',dict(caller_name='测试',article_token=token))
        token=check()
        self.s.op_permission(1,'allowed','新的模拟许可依据')
        with self.assertRaisesRegex(ValueError,'变化'):start(token)
        token=check()
        self.s.op_article_publish('新品','随行杯有可拆卸杯盖。','product',article_id=article['id'],expected_version=1)
        with self.assertRaisesRegex(ValueError,'变化'):start(token)
        self.assertFalse(self.dials)
        self.assertFalse(any(row['article_id'] for row in self.s.db.queue()))

    def test_replacement_during_output_interrupts_article_and_preserves_old_archive(self):
        article=self.s.op_article_publish('预约提醒','本次预约在东区门店，请携带预约凭证。','notice')
        check=self.s.op_article_check(article['id'],[dict(contact_id=1,params={}),dict(contact_id=2,params={})])
        self.assertIsNotNone(check['token'],check['issues'])
        started=threading.Event()
        release=threading.Event()
        def write(block):
            started.set()
            if not release.wait(5):raise RuntimeError('测试输出超时')
        self.audio.write=write
        self.s.call('unattended_start',dict(caller_name='模拟门店',article_token=check['token'],notice_scope_checked=True))
        self.wait(lambda:self.watches and self.watches[0].dispatched_once.is_set())
        watch=self.watches[0];watch.report('active')
        try:
            self.assertTrue(started.wait(5))
            cid=self.s.active
            self.s.call('article_publish',dict(title='预约变更',purpose='notice',body='请到西区门店。',article_id=article['id'],expected_version=1))
        finally:
            release.set()
        self.wait(lambda:self.s.batch is None)
        self.assertEqual(len(self.dials),1)
        self.assertFalse(watch.hangup_sent)
        old=self.s.op_call_detail(cid)['article']
        self.assertEqual(old['version'],1);self.assertIn('东区',old['body'])
        self.assertEqual([t['event'] for t in old['turns']],['started','interrupted'])
        watch.report('ended');self.wait(lambda:self.s._current()['phone_ended_at'])
        self.s.call('finish',dict(outcome='connected',call_id=cid))
        self.s.call('delete_media',dict(call_id=cid))
        cleared=self.s.op_call_detail(cid)['article']
        self.assertEqual(cleared['turns'],[]);self.assertFalse(cleared['body'])
        self.assertEqual(self.s.op_article_get(article['id'])['version'],2)

    def test_article_product_and_legacy_product_remain_independent(self):
        a=self.s.op_article_publish('随行杯','标准价 199 元，会员价 159 元，仅限注册会员。','product')
        selected=[dict(contact_id=1,params={})]
        check=self.s.op_article_check(a['id'],selected)
        self.s.call('unattended_start',dict(caller_name='模拟门店',article_token=check['token'],notice_scope_checked=True))
        self.wait(lambda:self.watches and self.watches[0].dispatched_once.is_set())
        watch=self.watches[0];watch.report('active')
        self.wait(lambda:watch.hangups==1)
        watch.report('ended');self.wait(lambda:self.s.batch is None)
        legacy=self.s.op_start_call(1,'manual')
        self.assertIsNone(self.s.op_call_detail(legacy['call_id'])['article'])

    def test_checked_personal_fields_become_stale_after_source_appointment_changes(self):
        a=self.s.op_article_publish('到店预约','请到{{地点}}报到。','notice')
        known=next(c for c in self.s.op_article_candidates(a['id']) if c['contact_id']==2)
        self.assertEqual(known['params'],{'地点':'东区'})
        selected=[dict(contact_id=2,params=known['params'])]
        check=self.s.op_article_check(a['id'],selected)
        self.s.op_schedule_notice(2,'A',date.today().isoformat(),{'地点':'南区'},case_ref='TEST-2')
        with self.assertRaisesRegex(ValueError,'变化'):
            self.s.call('unattended_start',dict(caller_name='模拟门店',article_token=check['token'],notice_scope_checked=True))
        self.assertFalse(self.dials)

    def test_two_tasks_wait_for_actual_connection_and_disconnection_and_keep_notice_receipt_for_review(self):
        self.assertEqual(self.start()['count'],2)
        self.wait(lambda:self.watches and self.watches[0].dispatched_once.is_set())
        first=self.watches[0]
        self.wait(lambda:self.s._current()['dialed_at'])
        self.assertEqual(self.prompts,[])
        first.report('active')
        self.wait(lambda:first.hangups==1)
        one=self.s.active
        self.assertFalse(self.s.db.get_call(one)['recording_consent'])
        self.assertEqual(self.dials,['13800000001'])
        self.worker.assert_not_called()
        first.report('ended')
        self.wait(lambda:len(self.watches)==2 and self.watches[1].dispatched_once.is_set())
        self.assertIsNotNone(self.s.db.get_call(one)['ended_at'])
        second=self.watches[1]
        second.report('active')
        self.wait(lambda:self.s.voice_phase=='listening' and self.s._current()['notice']['played_at'])
        two=self.s.active
        current=self.s._current()
        self.assertEqual(current['automated_consent_quote'],'我同意上述安排')
        self.assertIn('测试门店',current['automated_consent_prompt'])
        self.assertIsNone(current['seat_confirmed_connection_at'])
        self.audio.remote_utterance()
        self.wait(lambda:second.hangups==1)
        second.report('ended')
        self.wait(lambda:self.s.batch is None and self.s.active is None)
        receipt=self.s.op_call_detail(two)['notice']
        self.assertEqual(receipt['suggested_quote'],'我收到了')
        self.assertIsNone(receipt['confirmed_at'])
        self.assertEqual([self.s.db.get_call(i)['converted'] for i in (one,two)],[0,0])
        self.assertEqual(self.s.op_activity()['stats']['connected'],2)
        self.assertEqual(self.dials,['13800000001','13800000002'])
        self.assertEqual(len(self.prompts),2)
        self.recorder.assert_not_called()

    def test_opt_out_suppresses_future_contact_and_skips_unchecked_notices(self):
        self.ask.side_effect=lambda *args:('opt_out','请不要再给我打电话')
        self.assertEqual(self.start(notices=False)['count'],1)
        self.wait(lambda:self.watches and self.watches[0].dispatched_once.is_set())
        self.watches[0].report('active')
        self.wait(lambda:self.watches[0].hangups==1)
        self.watches[0].report('ended')
        self.wait(lambda:self.s.batch is None)
        customer=next(row for row in self.s.db.contacts() if row['id']==1)
        self.assertEqual(customer['permission'],'blocked')
        self.assertEqual(self.s.op_snapshot()['calls'][0]['outcome'],'declined')
        self.assertEqual([r['status'] for r in self.s.db.queue()],['done','queued'])
        self.worker.assert_not_called()
        self.recorder.assert_not_called()

    def test_unsupported_baseline_and_ambiguous_live_calls_do_not_advance(self):
        self.initial=Observation('unavailable','本机不支持核实')
        self.start();self.wait(lambda:self.s.batch is None)
        self.assertEqual(self.dials,[]);self.assertEqual(self.s.op_snapshot()['calls'],[])
        self.initial=Observation('ready','手机空闲')
        self.start();self.wait(lambda:len(self.dials)==1)
        self.watches[-1].report('ambiguous')
        self.wait(lambda:self.s.batch is None)
        self.assertEqual(self.dials,['13800000001'])
        self.assertEqual(self.watches[-1].hangups,0)
        self.assertFalse(self.s._current()['phone_hangup_available'])
        self.ask.assert_not_called();self.worker.assert_not_called()

    def test_handoff_pauses_batch_and_keeps_the_verified_customer_line(self):
        self.s.op_permission(1,'pending')
        self.s.op_schedule_notice(2,'A',date.today().isoformat(),{'地点':'西区'},case_ref='TEST-3')
        self.assertEqual(self.start()['count'],2)
        self.wait(lambda:self.watches and self.watches[0].dispatched_once.is_set())
        self.watches[0].report('active')
        self.wait(lambda:self.s.voice_phase=='listening' and self.s._current()['notice']['played_at'])
        current=self.s.active
        self.s.call('handoff',{'call_id':current})
        self.wait(lambda:self.s.batch is None)
        self.assertEqual(self.s.active,current)
        self.assertEqual(self.s._current()['phone_state'],'active')
        self.assertFalse(self.s.bot)
        self.assertFalse(self.watches[0].hangup_sent)
        self.assertEqual(self.dials,['13800000002'])
        self.assertEqual(self.s.db.queue()[-1]['status'],'queued')

    def test_stop_during_consent_rejects_late_yes_and_never_dials_next(self):
        asking=threading.Event();release=threading.Event()
        def late(cfg,voice,prompt,allowed,recognize):
            asking.set()
            if not release.wait(6):raise RuntimeError('测试等待授权返回超时')
            return 'yes','我同意上述安排'
        self.ask.side_effect=late
        self.start()
        self.wait(lambda:self.watches and self.watches[0].dispatched_once.is_set())
        self.watches[0].report('active')
        self.assertTrue(asking.wait(4))
        try:
            old=self.s.active
            self.s.call('unattended_stop',{})
            self.assertEqual(self.watches[0].hangups,1)
        finally:release.set()
        self.wait(lambda:self.s.batch is None)
        self.watches[0].report('ended')
        self.wait(lambda:self.s.db.get_call(old)['phone_ended_at'])
        self.s.call('finish',{'call_id':old,'outcome':'connected'})
        new=self.s.op_start_call(2,'manual',True)['call_id']
        with self.assertRaises(ValueError):self.s.call('hangup_call',{'call_id':old})
        self.assertEqual(self.s.active,new);self.assertEqual(self.watches[0].hangups,1)
        self.assertIsNone(self.s.db.get_call(old)['automated_consent_quote'])
        self.assertFalse(self.s.db.get_call(new)['recording_consent'])
        self.assertEqual(self.dials,['13800000001'])
        self.worker.assert_not_called();self.recorder.assert_not_called()
