"""Exercise both real dispatch entry points with an isolated database and a fake phone."""
import unittest
from unittest.mock import patch
from tests import test_auto_calls as fixtures
from backend.storage.store import Store



class ContactPolicyTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("backend.integrations.android_phone._run",side_effect=AssertionError("No hardware")))
        self.c=fixtures.UnattendedCalls()
        self.c.setUp()
        self.addCleanup(self.c.doCleanups)
        self.s=self.c.s
        self.db=self.s.db
        self.a=self.s.workspace.op_article_publish('随行杯','随行杯便于携带。','product')
        self.n=self.s.workspace.op_article_publish('预约','明天请到南门。','notice')

    def check(self,article,cid=1):
        return self.s.workspace.op_article_check(article['id'],[dict(contact_id=cid,params={})])['token']

    def test_import_never_grants_or_unblocks(self):
        path=self.c.sheet('新名单',[['手机号','同意'],['13800000003','是'],['13800000004','是']])
        self.s.workspace.op_import_file('contacts',path)
        self.assertEqual(self.db.contacts()[2]['permission'],'pending')
        self.assertFalse(self.check(self.a,3))
        self.assertFalse(self.check(self.n,3))
        self.s.workspace.op_permission(4,'blocked','请勿来电')
        result=self.s.dispatch.op_task_import(self.a['id'],path)
        self.assertEqual((result['blocked'],result['pending']),(1,1))
        self.assertEqual(self.db.contacts()[3]['permission'],'blocked')
        with self.assertRaises(ValueError):
            self.s.workspace.op_grant_contacts([3,4],'product','测试单据',True)
        self.assertFalse(self.check(self.a,3))
        self.s.workspace.op_grant_contacts([3],'notice','测试单据',True)
        self.assertTrue(self.check(self.n,3))
        self.assertFalse(self.check(self.a,3))
        self.assertFalse(self.c.dials)

    def test_product_requires_positive_confirmation_on_both_routes(self):
        token=self.check(self.a)
        self.assertTrue(token)
        for value in (None,False,1,'true'):
            with self.subTest(value=value),self.assertRaises(ValueError):
                self.s.dispatch.op_unattended_start(token,'测试单位',value)
        t=self.s.dispatch.op_task_save(name='商品',article_id=self.a['id'],article_version=1,
            recipients=[dict(contact_id=1,params={})],caller_name='测试单位')
        checked=self.s.dispatch.op_task_check(t['id'],t['revision'])
        self.assertTrue(checked['token'])
        with self.assertRaises(ValueError):
            self.s.dispatch.op_task_start(t['id'],t['revision'],checked['token'],False)
        self.assertFalse(self.c.dials)
        self.assertFalse(self.db.queue())

    def test_narrowing_grant_invalidates_checks_and_queued_call(self):
        token=self.check(self.a)
        (qid,cid,num,purpose,rev),=self.s.article_runs.activate(token)
        with self.assertRaises(ValueError):
            self.db.start_call(qid,scope_checked=False,revision=rev,expected_target=(cid,num,purpose))
        token=self.check(self.a)
        self.s.workspace.op_permission(1,'allowed','预约时同意提醒',scope='notice')
        with self.assertRaises(ValueError):
            self.s.dispatch.op_unattended_start(token,'测试单位',True)
        self.assertFalse(self.check(self.a))
        with self.assertRaises(ValueError):
            self.db.start_call(qid,scope_checked=True,revision=rev,expected_target=(cid,num,purpose))
        self.assertNotIn(1,[p['contact_id'] for p in self.s.workspace.op_article_candidates(self.a['id'])])
        self.assertTrue(self.check(self.n))
        self.assertFalse(self.c.dials)

    def test_grant_needs_evidence_and_scope(self):
        for data in ({'evidence':'已有证据'},{'scope':'product','evidence':' '},
                     {'scope':'both','evidence':'导入默认许可'},{'scope':'other','evidence':'旧资料'}):
            with self.assertRaises(ValueError):
                self.s.workspace.op_permission(1,'allowed',**data)

    def test_reconfirmation_or_settings_change_expires_quick_check(self):
        for change in (lambda:self.s.workspace.op_permission(1,'allowed','合成测试许可',scope='both'),
                       lambda:self.s.devices.op_settings(auto_analyze=True)):
            token=self.check(self.a)
            change()
            with self.assertRaises(ValueError):
                self.s.dispatch.op_unattended_start(token,'测试单位',True)
        self.assertFalse(self.c.dials)

    def test_old_unscoped_record_requires_review_preserving_evidence(self):
        with self.db._db(write=True) as d:
            d.execute("UPDATE contacts SET contact_scope='', evidence='原始登记' WHERE id=1")
            d.execute("UPDATE contacts SET permission='blocked' WHERE id=2")
        other=Store(self.db.root)
        first,second=other.contacts()
        self.assertEqual((first['permission'],first['evidence']),('pending','原始登记'))
        self.assertEqual(second['permission'],'blocked')
        self.assertFalse(self.check(self.a))
