"""Task lifecycle across the real service boundary, using only synthetic telephony."""
from datetime import date, timedelta, datetime
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

from tests import test_auto_calls as fixtures
from backend.app.service import Service


def key(task):
    return dict(task_id=task['id'],revision=task['revision'])


class OutreachTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('backend.integrations.android_phone._run',side_effect=AssertionError('禁止操作真机')))
        self.enterContext(patch('backend.dialogue.article_dialogue._complete',side_effect=AssertionError('禁止联网')))
        self.case = fixtures.UnattendedCalls()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.s = self.case.s
        self.rpc = self.s.call
        self.article = self.s.workspace.op_article_publish('到店提醒','您的预约时间是{{预约时间}}，地点是{{地点}}。','notice')
        self.fields = {'预约时间':'明天下午三点','地点':'西区门店'}

    def params(self, *customers):
        return dict(name='预约回访',article_id=self.article['id'],article_version=1,assistant_id=2,
                    caller_name='预约中心',recipients=[dict(contact_id=c,params=self.fields) for c in customers])

    def draft(self,*customers):
        return self.rpc('task_save',self.params(*customers))

    def detail(self,t):
        return self.rpc('task_get',{'task_id':t['id']})

    def check(self,t):
        result=self.rpc('task_check',key(t))
        self.assertTrue(result['token'],result['issues'])
        return dict(**key(t),token=result['token'],scope_checked=True)

    def test_draft_has_no_side_effects_and_roundtrips(self):
        t=self.draft()
        self.assertEqual(t['state'],'draft')
        self.assertFalse(self.rpc('task_check',key(t))['token'])
        update={**self.params(1,2),**key(t)}
        changed=self.rpc('task_save',update)
        with self.assertRaises(ValueError):
            self.rpc('task_save',update)
        reopened=Service(self.s.folder)
        try:
            self.assertEqual(reopened.call('task_get',dict(task_id=t['id'])),changed)
        finally:
            reopened.op_shutdown(True)
        self.assertFalse(self.s.db.queue())
        self.assertFalse(self.s.db.calls())
        self.assertFalse(self.case.dials)

    def test_preview_uses_selected_profile_and_has_no_call_record(self):
        t=self.draft(1)
        plan=self.rpc('task_preview',dict(task_id=t['id'],contact_id=1))
        self.assertIn('按预约时间到店',plan['text'])
        self.assertIn('西区门店',plan['text'])
        reply=self.rpc('task_preview',dict(task_id=t['id'],contact_id=1,question='请问预约地点在哪里？'))
        self.assertIn('西区门店',reply['text'])
        self.assertEqual(reply['citations'][0]['article_id'],self.article['id'])
        self.assertFalse(self.s.db.calls())
        self.assertFalse(self.case.dials)

    def test_fingerprint_binds_task_settings_scope_and_profile(self):
        first,second=self.draft(1),self.draft(2)
        args=self.check(first)
        for invalid in (dict(scope_checked=False),dict(scope_checked=1),dict(task_id=second['id'])):
            with self.assertRaises(ValueError):
                self.rpc('task_start',{**args,**invalid})
        with self.assertRaises(ValueError):
            self.rpc('unattended_start',dict(article_token=args['token'],caller_name='误操作',notice_scope_checked=True))
        self.s.devices.op_settings(auto_analyze=True)
        with self.assertRaises(ValueError):
            self.rpc('task_start',args)
        args=self.check(first)
        profile=self.s.assistants.list()[1]
        values={k:profile[k] for k in ('name','template','goal','strategy','handoff','articles')}
        self.rpc('assistant_save',dict(**values,style='warm',assistant_id=2,expected_revision=profile['revision']))
        with self.assertRaises(ValueError):
            self.rpc('task_start',args)
        self.assertFalse(self.rpc('task_check',key(first))['token'])
        self.assertFalse(self.case.dials)

    def test_remapped_audio_device_invalidates_checked_task_before_scheduling(self):
        task=self.draft(1)
        args=self.check(task)
        def rebind():
            self.s.config['output_id']=99
        with patch.object(self.s.devices,'_refresh_portable_devices',side_effect=rebind):
            with self.assertRaisesRegex(ValueError,'重新检查'):
                self.rpc('task_start',args)
        self.assertEqual(self.detail(task)['state'],'draft')
        self.assertFalse(self.case.dials)
        self.assertFalse(self.s.db.queue())

    def test_version_day_permission_and_duplicates_fail_closed(self):
        t=self.draft(1,2)
        with self.assertRaises(ValueError):
            self.draft(1,1)
        with self.assertRaises(ValueError):
            self.rpc('task_save',dict(**self.params(1),**key(t),record_calls=1))
        scheduled=self.rpc('task_save',dict(**self.params(1),scheduled_day=(date.today()+timedelta(days=1)).isoformat()))
        self.assertFalse(self.rpc('task_check',key(scheduled))['token'])
        args=self.check(t)
        self.s.workspace.op_permission(1,'blocked')
        with self.assertRaises(ValueError):
            self.rpc('task_start',args)
        details=self.detail(t)
        self.assertEqual((details['pending'],details['blocked']),(1,1))
        self.assertEqual(self.rpc('task_check',key(t))['count'],1)
        self.s.workspace.op_article_disable(self.article['id'],1)
        self.assertFalse(self.rpc('task_check',key(t))['token'])
        self.assertFalse(self.case.dials)

    def test_policy_is_fixed_at_dispatch_and_controls_wait_times(self):
        for override in [dict(ring_timeout=3),dict(interval_seconds=-1),dict(interval_seconds=True)]:
            with self.assertRaises(ValueError):
                self.rpc('task_save',{**self.params(1),**override})
        t=self.rpc('task_save',{**self.params(1),'interval_seconds':30,'ring_timeout':60})
        self.rpc('task_start',self.check(t))
        self.case.wait(lambda:len(self.case.dials)>0)
        self.assertEqual((self.s.batch.interval_seconds,self.s.batch.ring_timeout),(30,60))
        self.rpc('task_pause',key(self.detail(t)))
        self.case.wait(lambda:self.s.batch is None)
        self.assertEqual(len(self.case.dials),1)

    def test_profile_voice_respects_service_and_does_not_change_device_defaults(self):
        profile=self.s.assistants.list()[1]
        values={k:profile[k] for k in ('name','template','goal','style','strategy','handoff','articles')}
        self.rpc('assistant_save',dict(**values,voice_id='linlan',dialogue_provider='ark',
                                      assistant_id=2,expected_revision=profile['revision']))
        task=self.draft(1)
        with patch('backend.integrations.voices.local_voices',return_value={'qinghe'}),self.assertRaisesRegex(ValueError,'音色'):
            self.rpc('task_start',self.check(task))
        self.assertFalse(self.case.dials)
        self.s.devices.op_settings(voice_provider='fish',fish_key='test-only')
        self.rpc('task_start',self.check(task))
        self.case.wait(lambda:self.case.watches and self.case.watches[0].dispatched_once.is_set())
        self.assertEqual(self.s._current()['voice_id'],'linlan')
        self.assertEqual(self.s.voice_id,'qinghe')
        self.assertEqual(self.s.batch.prompt_voice,'qinghe')
        self.case.watches[0].report('active')
        self.case.wait(lambda:bool(self.case.prompts))
        self.assertIn('核对预约信息',self.case.prompts[0][1])
        self.assertIn('Fish Audio',self.case.prompts[0][1])
        self.case.watches[0].report('ended')
        self.case.wait(lambda:self.s.batch is None)

    def test_next_day_resumes_only_remaining_people_with_their_own_fields(self):
        first=self.draft(1,2)
        token=self.check(first)['token']
        rows,_=self.s.tasks.schedule(self.s.tasks.runs,token,'ark','预约中心',False,'',True,first)
        qid,cid,phone,purpose,revision=rows[0]
        call=self.s.db.start_call(qid,scope_checked=True,revision=revision,expected_target=(cid,phone,purpose))
        self.s.db.finish_call(call,'no_answer')
        self.s.tasks.settle(first['id'],'已暂停。')
        with self.s.db._db(write=True) as db:
            db.execute("UPDATE daily_queue SET day='2020-01-01'")
            db.execute("UPDATE outreach_tasks SET scheduled_day='2020-01-01'")
        task=self.detail(first)
        args=self.check(task)
        resumed,_=self.s.tasks.schedule(self.s.tasks.runs,args['token'],'ark','预约中心',False,'',True,task)
        self.assertEqual([r[1] for r in resumed],[2])
        final=self.detail(task)
        self.assertEqual(final['recipients'][0]['call_id'],call)
        self.assertEqual(final['recipients'][1]['params'],self.fields)
        self.assertFalse(self.case.dials)

    def test_import_and_a_fifty_person_campaign(self):
        self.s.workspace.op_permission(2,'blocked')
        people=[[f'模拟{i}',f'1380000{i:04}',f'周末第{i}场','西区门店'] for i in range(1,51)]
        path=self.case.sheet('预约名单',[['姓名','手机号','预约时间','地点'],*people,people[0],['坏号码','123']])
        result=self.rpc('task_import',dict(article_id=self.article['id'],path=path))
        self.assertEqual([result[k] for k in ('added','duplicate','invalid','blocked')],[48,1,1,1])
        self.assertEqual(len(result['recipients']),49)
        self.assertEqual(result['recipients'][1]['params']['预约时间'],'周末第3场')
        t=self.rpc('task_save',{**self.params(),'recipients':result['recipients']})
        self.assertEqual(result['pending'],48)
        self.assertEqual(self.rpc('task_check',key(t))['count'],1)
        self.s.workspace.op_grant_contacts([r['contact_id'] for r in result['recipients'] if r['permission']=='pending'],
                                 'notice','模拟回访许可记录',True)
        self.assertEqual(self.rpc('task_check',key(t))['count'],49)
        self.assertFalse(self.s.db.calls())
        self.assertFalse(self.case.dials)
        source=self.case.sheet('不完整',[['手机号','预约时间'],['13800000010','周二']])
        missing=self.rpc('task_import',dict(article_id=self.article['id'],path=source))
        self.assertEqual(missing['missing'],['地点'])
        t=self.rpc('task_save',{**self.params(),'recipients':missing['recipients']})
        self.assertFalse(self.rpc('task_check',key(t))['token'])

    def test_import_rolls_back_oversized_sheet_and_normalizes_excel(self):
        conflict=self.case.sheet('冲突',[['手机号','预约时间'],['13900000200','周六'],['13900000200','周一']])
        with self.assertRaisesRegex(ValueError,'同一号码'):
            self.rpc('task_import',dict(article_id=1,path=conflict))
        path=self.case.sheet('超限',[['手机号']]+[[f'1390000{i:04}'] for i in range(301)])
        with self.assertRaises(ValueError):
            self.rpc('task_import',dict(article_id=1,path=path))
        self.assertEqual(len(self.s.db.contacts()),2)
        from openpyxl import Workbook
        book=Workbook()
        book.active.append(['地点','预约时间','手机号'])
        book.active.append(['南门',datetime(2030,1,3,16,15),13900000050])
        path=Path(self.case.root)/'预约.xlsx'
        book.save(path)
        book.close()
        row,=self.rpc('task_import',dict(article_id=1,path=str(path)))['recipients']
        self.assertEqual(row['params'],{'地点':'南门','预约时间':'2030-01-03 16:15'})

    def test_real_batch_pause_resume_and_close_without_repeating_first_contact(self):
        c=self.case
        t=self.draft(1,2)
        args=self.check(t)
        self.rpc('task_start',args)
        c.wait(lambda:c.watches and c.watches[0].dispatched_once.is_set())
        first=self.detail(t)
        self.assertEqual((first['state'],first['active'],first['pending']),('running',1,1))
        with self.assertRaises(ValueError):
            self.rpc('task_pause',key(t))
        self.rpc('task_pause',key(first))
        c.wait(lambda:self.s.batch is None)
        self.assertEqual(self.detail(t)['state'],'paused')
        self.assertTrue(c.watches[0].hangup_sent)
        with self.assertRaises(ValueError):
            self.rpc('task_check',key(self.detail(t)))
        c.watches[0].report('ended')
        c.wait(lambda:self.s._current()['phone_ended_at'])
        self.rpc('finish',dict(call_id=self.s.active,outcome='no_answer'))
        paused=self.detail(t)
        self.assertEqual((paused['done'],paused['pending']),(1,1))
        self.assertEqual(self.s.workspace.op_search_contacts(status='queued')[0]['task_id'],t['id'])
        with self.assertRaises(ValueError):
            self.rpc('task_start',args)
        self.assertFalse(self.rpc('task_check',key(self.draft(2)))['token'])
        self.assertEqual(self.s.workspace.op_article_candidates(self.article['id']),[])
        self.rpc('task_start',self.check(paused))
        c.wait(lambda:len(c.watches)==2 and c.watches[-1].dispatched_once.is_set())
        c.watches[-1].report('active')
        c.wait(lambda:self.s.voice_phase=='listening')
        self.assertIn('按预约时间到店',self.s.op_activity()['recent_turns'][0]['text'])
        c.watches[-1].report('ended')
        c.wait(lambda:self.s.batch is None)
        final=self.detail(t)
        self.assertEqual((final['state'],final['done'],final['pending'],final['connected']),('completed',2,0,1))
        self.assertEqual(c.dials,['13800000001','13800000002'])
        cid=final['recipients'][-1]['call_id']
        self.assertEqual(self.s.history.op_call_detail(cid)['task']['id'],t['id'])
        self.s.workspace.op_review_notice(cid,'confirm','收到了')
        self.assertEqual(self.detail(t)['confirmed'],1)
        self.s.history.op_delete_media(cid)
        self.assertEqual(self.detail(t)['recipients'][-1]['params'],{})

    def test_crash_recovery_keeps_interrupted_attempt_out_of_resume_and_cancel_frees_rest(self):
        t=self.draft(1,2)
        args=self.check(t)
        rows,_=self.s.tasks.schedule(self.s.tasks.runs,args['token'],'ark','预约中心',False,'',True,t)
        qid,cid,phone,purpose,signature=rows[0]
        call_id=self.s.db.start_call(qid,scope_checked=True,revision=signature,expected_target=(cid,phone,purpose))
        reopened=Service(self.s.folder)
        try:
            paused=reopened.dispatch.op_task_get(t['id'])
            self.assertEqual(paused['state'],'paused')
            self.assertEqual(paused['recipients'][0]['outcome'],'dispatch_pending')
            self.assertEqual(paused['recipients'][0]['call_id'],call_id)
            other,person,number,kind,stamp=rows[1]
            with self.assertRaisesRegex(ValueError,'核实'):
                reopened.db.start_call(other,scope_checked=True,revision=stamp,expected_target=(person,number,kind))
            with self.assertRaisesRegex(ValueError,'核实'):
                reopened.call('unattended_start',dict(article_token='old',caller_name='预约中心',notice_scope_checked=True))
            with self.assertRaisesRegex(ValueError,'核实'):
                reopened.dispatch.op_task_check(**key(paused))
            with self.assertRaisesRegex(ValueError,'核实'):
                reopened.dispatch.op_task_cancel(**key(paused))
            reopened.call('resolve_dispatch',dict(call_id=call_id,outcome='no_answer',phone_checked=True))
            paused=reopened.dispatch.op_task_get(t['id'])
            self.assertEqual(reopened.dispatch.op_task_check(**key(paused))['count'],1)
            reopened.dispatch.op_task_cancel(**key(paused))
            self.assertEqual(reopened.dispatch.op_task_get(t['id'])['state'],'cancelled')
            self.assertEqual([r['contact_id'] for r in reopened.workspace.op_article_candidates(1)],[2])
            self.assertEqual(len(reopened.db.calls()),1)
        finally:
            reopened.op_shutdown(True)
        self.assertFalse(self.case.dials)

    def test_cancel_and_explicit_demo_do_not_dial(self):
        t=self.draft(1)
        with self.assertRaises(ValueError):
            self.rpc('task_demo_start',self.check(t))
        self.rpc('task_cancel',key(t))
        with self.assertRaises(ValueError):
            self.rpc('task_check',key(t))
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ,dict(
                CALL_DESK_SDK_DEMO='1',CALL_DESK_DATA=folder,CALL_DESK_SEED_DEMO='1')):
            demo=Service(folder)
            try:
                task=demo.call('task_save',dict(name='演练',article_id=1,article_version=1,
                               recipients=[dict(contact_id=1,params={})],caller_name='虚构'))
                checked=demo.call('task_check',key(task))
                self.assertTrue(checked['token'])
                with self.assertRaises(ValueError):
                    demo.call('task_start',dict(**key(task),token=checked['token'],scope_checked=True))
                self.assertFalse(demo.db.queue())
                cid=demo.call('task_demo_start',dict(**key(task),token=checked['token'],scope_checked=True))['call_id']
                demo.call('mark_connected',dict(call_id=cid))
                demo.call('consent',dict(call_id=cid,article_authorized=True))
                demo.call('bot_start',dict(call_id=cid))
                plan=demo.call('article_demo_turn',dict(call_id=cid,text='标准价多少钱'))['plan']
                self.assertIn('98',plan['text'])
                demo.call('finish',dict(call_id=cid,outcome='connected'))
                self.assertEqual(demo.dispatch.op_task_get(task['id'])['state'],'completed')
                self.assertEqual(demo.crm.summary()['review'],1)
                demo.call('confirm_sale',dict(call_id=cid))
                self.assertEqual(demo.dispatch.op_task_get(task['id'])['converted'],1)
            finally:
                demo.op_shutdown(True)
        self.assertFalse(self.case.dials)

    def test_temporary_permission_hold_keeps_only_undialed_fields(self):
        task=self.draft(1,2)
        self.s.tasks.schedule(self.s.tasks.runs,self.check(task)['token'],'ark','预约中心',False,'',True,task)
        self.s.tasks.settle(task['id'],'暂停')
        self.s.workspace.op_permission(1,'pending','重新确认')
        self.s.workspace.op_permission(2,'blocked','客户停联')
        held=self.detail(task)
        self.assertEqual(held['recipients'][1]['params'],{})
        self.assertEqual(held['blocked'],2)
        self.s.workspace.op_permission(1,'allowed','已重新确认', 'both')
        self.assertEqual(self.detail(task)['recipients'][0]['params'],self.fields)
        self.assertEqual(self.rpc('task_check',key(held))['count'],1)

    def test_crash_after_pause_reconciles_last_attempt_without_auto_retry(self):
        task=self.draft(1)
        rows,_=self.s.tasks.schedule(self.s.tasks.runs,self.check(task)['token'],'ark','预约中心',False,'',True,task)
        qid,cid,phone,purpose,signature=rows[0]
        call_id=self.s.db.start_call(qid,scope_checked=True,revision=signature,expected_target=(cid,phone,purpose))
        self.s.tasks.settle(task['id'],'人工接管')
        self.assertEqual(self.detail(task)['state'],'paused')
        reopened=Service(self.s.folder)
        try:
            closed=reopened.dispatch.op_task_get(task['id'])
            self.assertEqual((closed['state'],closed['done'],closed['unresolved']),('paused',0,1))
            self.assertIn('待核实',closed['message'])
            self.assertEqual(reopened.op_snapshot()['dispatch_review']['call_id'],call_id)
            args=dict(call_id=call_id,outcome='not_dispatched',phone_checked=True)
            with self.assertRaises(ValueError):
                reopened.call('resolve_dispatch',{**args,'phone_checked':False})
            with self.assertRaises(ValueError):
                reopened.call('resolve_dispatch',{**args,'call_id':True})
            reopened.call('resolve_dispatch',args)
            with self.assertRaises(ValueError):
                reopened.call('resolve_dispatch',args)
            fresh=reopened.dispatch.op_task_get(task['id'])
            self.assertEqual((fresh['state'],fresh['done'],fresh['pending']),('paused',0,1))
            self.assertEqual(fresh['recipients'][0]['params'],self.fields)
            self.assertTrue(reopened.dispatch.op_task_check(**key(fresh))['token'])
            self.assertEqual(reopened.op_activity()['stats']['total'],0)
            self.assertIsNone(reopened.op_snapshot()['dispatch_review'])
            self.assertEqual(reopened.db.get_call(call_id)['phone_disconnect_cause'],'not_dispatched')
        finally:
            reopened.op_shutdown(True)
        self.assertFalse(self.case.dials)

    def test_dispatch_review_survives_restart_and_does_not_release_a_known_dial(self):
        task=self.draft(1)
        rows,_=self.s.tasks.schedule(self.s.tasks.runs,self.check(task)['token'],'ark','预约中心',False,'',True,task)
        qid,cid,phone,purpose,signature=rows[0]
        ident=self.s.db.start_call(qid,scope_checked=True,revision=signature,expected_target=(cid,phone,purpose))
        self.s.db.mark_phone(ident,'active')
        for _ in range(2):
            reopened=Service(self.s.folder)
            self.addCleanup(reopened.op_shutdown,True)
            self.assertTrue(reopened.op_snapshot()['dispatch_review']['connected'])
        for outcome in ('not_dispatched','no_answer','busy','invented'):
            with self.assertRaises(ValueError):
                reopened.call('resolve_dispatch',dict(call_id=ident,outcome=outcome,phone_checked=True))
        reopened.call('resolve_dispatch',dict(call_id=ident,outcome='remote_hangup',phone_checked=True))
        self.assertEqual(reopened.op_activity()['stats']['remote_hangup'],1)
        self.assertEqual(reopened.dispatch.op_task_get(task['id'])['state'],'completed')
        self.assertFalse(self.case.dials)

    def test_recovered_dial_preserves_original_day_without_inventing_an_answer(self):
        task=self.draft(1)
        rows,_=self.s.tasks.schedule(self.s.tasks.runs,self.check(task)['token'],'ark','预约中心',False,'',True,task)
        qid,cid,phone,purpose,signature=rows[0]
        ident=self.s.db.start_call(qid,scope_checked=True,revision=signature,expected_target=(cid,phone,purpose))
        with self.s.db._db(write=True) as db:
            db.execute("UPDATE calls SET started_at='2020-01-02T23:59:57+08:00' WHERE id=?",(ident,))
        reopened=Service(self.s.folder)
        self.addCleanup(reopened.op_shutdown,True)
        reopened.call('resolve_dispatch',dict(call_id=ident,outcome='unknown_end',phone_checked=True))
        self.assertEqual(reopened.op_activity()['stats']['total'],0)
        stats,_=reopened.db.today_activity('2020-01-02')
        self.assertEqual((stats['total'],stats['connected'],stats['no_answer'],stats['remote_hangup']),(1,0,0,0))
        self.assertEqual(reopened.dispatch.op_task_get(task['id'])['state'],'completed')
        for invalid in ('not_dispatched','unknown_end'):
            with self.assertRaises(ValueError):
                reopened.call('resolve_dispatch',dict(call_id=ident,outcome=invalid,phone_checked=True,correct_end=True))
        reviewed=dict(call_id=ident,outcome='remote_hangup',phone_checked=True,correct_end=True)
        reopened.call('resolve_dispatch',reviewed)
        stats,_=reopened.db.today_activity('2020-01-02')
        self.assertEqual((stats['total'],stats['connected'],stats['remote_hangup']),(1,1,1))
        with self.assertRaises(ValueError):
            reopened.call('resolve_dispatch',reviewed)
        self.assertFalse(self.case.dials)

    def test_release_does_not_restore_a_blocked_recipient(self):
        task=self.draft(1)
        rows,_=self.s.tasks.schedule(self.s.tasks.runs,self.check(task)['token'],'ark','预约中心',False,'',True,task)
        qid,cid,phone,purpose,signature=rows[0]
        ident=self.s.db.start_call(qid,scope_checked=True,revision=signature,expected_target=(cid,phone,purpose))
        reopened=Service(self.s.folder)
        self.addCleanup(reopened.op_shutdown,True)
        reopened.workspace.op_permission(1,'blocked','客户停联')
        reopened.call('resolve_dispatch',dict(call_id=ident,outcome='not_dispatched',phone_checked=True))
        closed=reopened.dispatch.op_task_get(task['id'])
        self.assertEqual((closed['pending'],closed['blocked'],closed['done']),(0,1,0))
        self.assertFalse(reopened.db.queue())
        self.assertFalse(self.case.dials)
