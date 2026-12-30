"""Customer workbench integration checks with synthetic contacts and a temporary SQLite store."""
import os
import tempfile
import unittest
from unittest.mock import patch

from backend.app.service import Service
from tests.test_article_fixtures import article_tasks


class CrmTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(patch.dict(os.environ, {'CALL_DESK_SDK_DEMO': '0', 'CALL_DESK_SEED_DEMO': '0'}))
        self.dial = self.enterContext(patch('backend.integrations.android_phone.dial', side_effect=AssertionError('不可拨号')))
        self.s = Service(folder.name)
        self.addCleanup(self.s.op_shutdown, True)
        self.db = self.s.db
        self.call = self.s.call
        self.db._import_rows([('姓名','手机号'), ('虚构甲','13800000001'), ('虚构乙','13800000002')], '测试')
        self.db.grant_contacts([1,2],'both','虚构联系许可',True)
        self.reminder = dict(contact_id=1, kind='callback', due_at='2027-03-01T10:00', note='核实办理时间', confirmed=True)

    def article_call(self, purpose='product', outcome='connected', contact=1):
        article = self.s.workspace.op_article_publish('预约服务', '请携带预约凭证到东区门店。', purpose)
        (qid, _, phone, _, revision), = article_tasks(self.db, [contact], article=article)
        cid = self.db.start_call(qid, revision=revision, scope_checked=True,
                                 expected_target=(contact,phone,purpose))
        if outcome=='connected':
            self.db.mark_phone(cid, 'active')
            self.db.set_recording_consent(cid, article_authorized=True)
        if outcome!='active':
            self.db.finish_call(cid, outcome)
        return cid

    def context(self, cid):
        return self.call('crm_context', dict(contact_id=1, call_id=cid, include_sources=True))

    def test_profile_is_local_persistent_and_independent_of_permission(self):
        args = dict(contact_id=1, tags=['复购','会员','会员'], intent='high', note='等客户确认具体时间')
        self.call('crm_save_profile', args)
        self.assertEqual(self.call('crm_profiles', {})[0]['tags'], ['复购','会员'])
        self.assertEqual(self.call('crm_context', dict(contact_id=1))['note'], args['note'])
        self.assertEqual(self.call('crm_context', dict(contact_id=2))['note'], '')
        self.assertNotIn(args['note'], str(self.call('snapshot', {})))
        for invalid in (dict(contact_id=True), dict(contact_id=999), dict(tags=['x'*21]),
                        dict(tags='abc'), dict(intent='成交'), dict(note='n'*1001)):
            with self.subTest(field=list(invalid)), self.assertRaises(ValueError):
                self.call('crm_save_profile', {**args, **invalid})
        self.call('permission', dict(contact_id=1,permission='blocked'))
        self.call('crm_save_profile', {**args,'note':''})
        self.assertEqual(self.db.contacts()[0]['permission'], 'blocked')
        self.s.op_shutdown()
        reopened = Service(self.s.folder)
        self.addCleanup(reopened.op_shutdown, True)
        profile = reopened.call('crm_context', {'contact_id':1})
        self.assertEqual((profile['intent'],profile['tags'],profile['note']), ('high',['复购','会员'],''))
        self.assertEqual(profile['history'][0]['permission'],'blocked')

    @patch('backend.customers.crm._minute', return_value='2027-03-01T10:00')
    def test_due_filters_close_and_reopen_without_scheduling_an_outbound_call(self, _clock):
        first = self.call('crm_create', self.reminder)['id']
        second = self.call('crm_create', {**self.reminder, 'contact_id':2, 'kind':'followup','due_at':'2027-03-01T11:00'})['id']
        self.assertEqual(self.call('snapshot', {})['crm'], dict(open=2,due=1,review=0))
        self.assertEqual(self.call('crm_followups', dict(status='today',limit=1,offset=1))['rows'][0]['id'], second)
        self.assertEqual(self.call('crm_followups', dict(status='due',kind='callback'))['total'], 1)
        self.assertEqual(self.call('crm_followups', dict(keyword='虚构乙'))['total'], 1)
        self.assertEqual(self.call('crm_followups', dict(contact_id=1))['rows'][0]['id'], first)
        self.call('crm_close', dict(followup_id=first,status='done',result='已确认'))
        self.call('crm_close', dict(followup_id=second,status='cancelled'))
        with self.assertRaises(ValueError):
            self.call('crm_close', dict(followup_id=first,status='cancelled'))
        self.assertEqual(self.call('snapshot', {})['crm'], dict(open=0,due=0,review=0))
        self.assertFalse(self.db.queue())
        self.assertFalse(self.db.calls())
        self.dial.assert_not_called()
        self.s.op_shutdown()
        reopened = Service(self.s.folder)
        self.addCleanup(reopened.op_shutdown, True)
        self.assertEqual(reopened.call('crm_followups', {'status':'done'})['rows'][0]['result'], '已确认')
        self.assertEqual(reopened.call('crm_followups', {'status':'cancelled'})['total'], 1)

    def test_strict_confirmation_valid_time_and_duplicate_guard(self):
        for invalid in (dict(confirmed=False),dict(confirmed=1),dict(due_at='2027-02-29T15:01'),
                        dict(due_at='2027-03-01'),dict(kind='auto'),dict(note=' '),dict(contact_id=999)):
            with self.subTest(field=list(invalid)), self.assertRaises(ValueError):
                self.call('crm_create', {**self.reminder,**invalid})
        self.assertFalse(self.call('crm_followups', {})['total'])
        self.call('crm_create', self.reminder)
        with self.assertRaises(ValueError):
            self.call('crm_create', self.reminder)
        self.assertEqual(self.call('crm_followups', {})['total'], 1)

    def test_permission_loss_cancels_open_tasks_and_blocks_new_outreach(self):
        for i, permission in enumerate(('blocked','pending'),1):
            args = {**self.reminder,'contact_id':i}
            self.call('crm_create', args)
            self.db.set_permission(i,permission,'本通许可变更')
            with self.assertRaises(ValueError):
                self.call('crm_create', {**args,'kind':'followup'})
        self.assertEqual(self.call('crm_followups', {'status':'cancelled'})['total'], 2)
        self.assertEqual(self.call('crm_followups', {})['total'], 0)
        self.db._import_rows([('姓名','手机号'), ('重新导入','13800000001')], '测试')
        with self.assertRaises(ValueError):
            self.call('permission', dict(contact_id=1,permission='allowed',evidence='错误覆盖'))
        article = self.s.workspace.op_article_publish('测试', '随行杯便于携带。', 'product')
        self.assertFalse(self.s.workspace.op_article_candidates(article['id']))

    def test_customer_quotes_and_suggestions_are_rechecked_before_confirmation(self):
        cid = self.article_call()
        self.db.save_transcript(cid, '[00:00-00:03 坐席] 现在下单\n[00:03-00:09 客户] 明天下午再来电')
        self.db.save_analysis(cid, dict(next_action=dict(value='回拨确认办理时间',evidence='明天下午再来电'),
                                        needs=dict(value='购买',evidence='现在下单'),
                                        customer_intent=dict(value='高',evidence='没有这句')))
        context = self.context(cid)
        self.assertEqual(context['call']['quotes'],['明天下午再来电'])
        self.assertEqual([s['field'] for s in context['call']['suggestions']], ['next_action'])
        self.assertEqual(len(context['sources']),1)
        self.assertEqual(self.s.crm.summary()['open'],0)
        valid = {**self.reminder,'call_id':cid,'basis':context['call']['basis']}
        with self.assertRaises(ValueError):
            self.call('crm_create',{**valid,'contact_id':2})
        self.db.save_transcript(cid,'[00:04-00:07 客户] 请改为后天下午')
        with self.assertRaises(ValueError):
            self.call('crm_create',valid)
        self.call('crm_create',{**valid,'basis':self.context(cid)['call']['basis']})
        self.assertNotIn('后天下午',str(self.call('crm_followups',{})))
        self.assertNotIn('核实办理时间',str(self.call('activity',{})))

    def test_notice_and_product_review_follow_the_archived_result(self):
        notification = self.article_call('notice')
        product = self.article_call()
        self.assertEqual(self.s.crm.summary()['review'], 2)
        self.call('review_notice',dict(call_id=notification, action='follow_up'))
        self.assertEqual(self.call('crm_reviews',{'stage':'notice_followup'})['total'],1)
        follow = self.call('crm_create',{**self.reminder,'call_id':notification,'basis':self.context(notification)['call']['basis']})
        self.assertEqual(self.s.crm.summary()['review'],1)
        self.call('crm_close',dict(followup_id=follow['id'],status='cancelled'))
        self.assertEqual(self.s.crm.summary()['review'],2)
        self.call('review_notice',dict(call_id=notification,action='confirm',quote='我已经收到了',manual_delivery=True))
        self.assertEqual(self.call('crm_reviews',{'stage':'notice_confirmed'})['total'],1)
        self.call('crm_review_product',dict(call_id=product,reviewed=True))
        self.assertEqual(self.s.crm.summary()['review'],0)
        self.call('crm_review_product',dict(call_id=product,reviewed=False))
        self.assertEqual(self.s.crm.summary()['review'],1)
        self.call('confirm_sale',dict(call_id=product))
        self.assertEqual(self.s.crm.summary()['review'],0)
        self.assertEqual(self.call('crm_reviews',{'stage':'product_won'})['total'],1)
        with self.assertRaises(ValueError):
            self.call('crm_review_product',dict(call_id=notification,reviewed=True))

    def test_completed_reminder_without_business_decision_returns_for_review(self):
        for purpose in ('notice','product'):
            cid=self.article_call(purpose)
            follow=self.call('crm_create',{**self.reminder,'call_id':cid,'basis':self.context(cid)['call']['basis']})
            self.assertEqual(self.s.crm.summary()['review'],0)
            self.call('crm_close',dict(followup_id=follow['id'],status='done',result='回拨未接' if purpose=='notice' else ''))
            self.assertEqual(self.s.crm.summary()['review'],1)
            self.assertEqual(self.call('crm_reviews',{})['total'],1)
            if purpose=='notice':
                self.call('review_notice',dict(call_id=cid,action='confirm',quote='我已收悉',manual_delivery=True))
            else:
                self.call('crm_review_product',dict(call_id=cid,reviewed=True))
            self.assertEqual(self.s.crm.summary()['review'],0)

    def test_erase_or_revoke_purges_all_linked_notes_and_invalidates_stale_dialog(self):
        for revoke in (False, True):
            cid = self.article_call()
            linked = {**self.reminder,'call_id':cid,'basis':self.context(cid)['call']['basis']}
            finished = self.call('crm_create',linked)
            self.call('crm_close',dict(followup_id=finished['id'],status='done',result='已核实客户原话'))
            self.call('crm_create',linked)
            self.call('crm_review_product',dict(call_id=cid,reviewed=True))
            if revoke:
                self.db.revoke_recording_consent(cid,include_ended=True)
            else:
                self.call('delete_media',dict(call_id=cid))
            self.assertFalse(self.call('crm_followups',dict(status='all'))['total'])
            self.assertFalse(self.call('crm_reviews',dict(stage='all'))['total'])
            with self.assertRaises(ValueError):
                self.call('crm_create',linked)
            with self.db._db() as db:
                self.assertFalse(db.execute('SELECT 1 FROM crm_product_reviews').fetchone())

    def test_restricted_sources_do_not_offer_followups_or_mutation(self):
        cid = self.article_call(outcome='active')
        with self.assertRaises(ValueError):
            self.context(cid)
        self.db.finish_call(cid,'connected')
        with self.db._db(write=True) as db:
            db.execute('UPDATE calls SET automated_post=-1 WHERE id=?',(cid,))
        with self.assertRaises(ValueError):
            self.context(cid)
        with self.db._db(write=True) as db:
            db.execute('UPDATE calls SET automated_post=NULL WHERE id=?',(cid,))
            db.execute('UPDATE article_workspace SET historical_call_limit=?',(cid,))
        self.assertFalse(self.call('crm_reviews',dict(stage='all'))['total'])
        with self.assertRaises(ValueError):
            self.call('crm_review_product',dict(call_id=cid,reviewed=True))
        with self.assertRaises(ValueError):
            self.context(cid)
