"""Release regressions using only synthetic articles and a temporary SQLite store."""
from datetime import date
import tempfile
import unittest
from unittest.mock import Mock, patch

from backend.dialogue.article_book import ArticleBook, inspect_article
from backend.dialogue.article_dialogue import ArticleDialogue, _price_in_force
from backend.tasks.article_runs import ArticleRuns
from backend.dialogue.assistant_profiles import AssistantProfiles
from backend.storage.store import Store


def product(body):
    return dict(id=1, title='水杯', version=1, purpose='product', body=body)


class AnswerSafetyTests(unittest.TestCase):
    def test_expired_single_day_and_unresolved_time_never_quote(self):
        for when in ('仅限2020年1月1日当天有效', '活动时间：2020-01-01', '仅限12月31日',
                     '活动日期：本周末', '有效期：2020年1月1日', '仅限明天',
                     '仅限2020年1月1日12:00至16:00'):
            for joiner in ['，','。\n']:
                with self.subTest(when=when, joiner=joiner):
                    value = product('活动价99元'+joiner+when+'。')
                    d = ArticleDialogue(value,{})
                    self.assertEqual(d.reply('多少钱？')['kind'], 'handoff')
                    self.assertEqual(d.live_reply('多少钱？',[1])['kind'], 'handoff')
        day = date(2030, 5, 21)
        for terms in ('限2030年5月21日当天', '活动日期：2030年5月21日',
                      '活动时间：2030-05-20至2030-05-22', '长期有效'):
            self.assertTrue(_price_in_force(terms,day),terms)
        for terms in ('仅限2030年5月22日当天', '有效期：2030-05-19至2030-05-20',
                      '仅限2030年5月21日 10:00-12:00', '活动日期：2030年2月30日'):
            self.assertFalse(_price_in_force(terms,day),terms)

    def test_model_cannot_choose_a_different_product_for_the_same_topic(self):
        value = product('# A款\n保修期为一年。\n# B款\n保修期为三年。')
        lookup = Mock(return_value=dict(kind='answer',paragraphs=[4]))
        d = ArticleDialogue(value,{},lookup=lookup)
        self.assertNotIn('保修期',d.initial()['text'])
        self.assertEqual(d.live_reply('A款保修几年？',[4])['kind'],'handoff')
        self.assertEqual(d.reply('A款保修几年？')['kind'],'handoff')
        self.assertEqual(d.live_reply('保修几年？',[4])['kind'],'handoff')
        self.assertEqual(d.live_reply('A款保修几年？',[2])['text'],'保修期为一年。')
        d = ArticleDialogue(product('A款支持防水。\nB款不支持防水。'),{})
        self.assertEqual(d.live_reply('A款支持防水吗？',[2])['kind'],'handoff')

    def test_price_scope_follows_named_product_and_never_inherits_an_unrelated_price(self):
        value = product('# S1\n活动价69元。\n有效至2099年1月1日。\n# S10\n活动价99元。\n有效至2020年1月1日。')
        d = ArticleDialogue(value,{})
        self.assertIn('69元',d.reply('S1活动价多少钱？')['text'])
        self.assertEqual(d.reply('S10活动价多少钱？')['kind'],'handoff')
        d = ArticleDialogue(product('# A款\n活动价99元。\n# B款\n保修三年。'),{})
        self.assertEqual(d.live_reply('B款保修几年？',[4])['text'],'保修三年。')
        self.assertNotIn('99元',d.reply('那多少钱？')['text'])
        self.assertNotIn('99元',d.reply('多少钱？')['text'])
        d = ArticleDialogue(product('# S10\n活动价69元。'),{})
        self.assertNotIn('69元',d.reply('S1多少钱？')['text'])
        d = ArticleDialogue(product('A款活动价99元，B款会员价69元。'),{})
        self.assertNotIn('69元',d.reply('A款会员价多少钱？')['text'])
        d = ArticleDialogue(product('# A款\n活动价99元。\n# B款\n活动价199元。'),{})
        self.assertEqual(d.reply('活动价多少钱？')['kind'],'clarify')
        self.assertIn('199元',d.reply('B款')['text'])
        self.assertIn('199元',d.reply('再说一遍')['text'])

    def test_same_day_price_must_still_be_valid_when_audio_is_authorized(self):
        class Today(date):
            current = date(2030, 5, 21)

            @classmethod
            def today(cls):
                return cls.current
        with patch('backend.dialogue.article_dialogue.date', Today):
            d = ArticleDialogue(product('活动价99元，仅限2030年5月21日当天有效。'),{})
            plan = d.reply('多少钱？')
            self.assertEqual(plan['kind'],'answer')
            Today.current = date(2030, 5, 22)
            self.assertFalse(d.authorize(plan))
            self.assertEqual(d.reply('多少钱？')['kind'],'handoff')

    def test_assistant_only_uses_explicitly_scoped_references(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(tmp)
            book = ArticleBook(store)
            profiles = AssistantProfiles(store,book)
            primary = book.publish('A款','A款。\n标准价￥50元。','product')
            for i,body in enumerate(('整机保修三年。\n标准价￥90元。','# A款\n整机保修三年。')):
                extra = book.publish('B款' if i==0 else '保修政策', body,'product')
                profile = profiles.op_assistant_save(name='顾问'+str(i), template='product', goal='介绍产品',
                    style='concise', strategy='direct', handoff=[],
                    articles=[dict(id=a['id'],version=1) for a in [primary,extra]])
                d = profiles.dialogue(primary,{},profiles.resolve(profile['id'],primary['id']))
                for plan in (d.reply('A款保修几年？'),d.live_reply('A款保修几年？',[])):
                    self.assertEqual(plan['kind'],'answer' if i else 'handoff')
                self.assertEqual(d.reply('B款保修几年？')['kind'],'handoff')


NOTICE = '预约时间：{{时间}}。\n地点：{{地点}}。\n入场须携带身份证原件。\n【问答】\n停车场位于东侧。'


class NoticeDeliveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.s = Store(tmp.name)
        self.book = ArticleBook(self.s)
        self.runs = ArticleRuns(self.s,self.book)
        self.article = self.book.publish('预约提醒', NOTICE, 'notice')
        self.s._import_rows(iter([['姓名','手机号'],['测试甲','13800000001'],['测试乙','13800000002']]), '测试名单')
        self.people = []
        for i, (place,time) in enumerate([('东店','周三'), ('西店','周五')],1):
            self.s.set_permission(i,'allowed','测试许可',scope='notice')
            self.people.append(dict(contact_id=i, params={'时间':time,'地点':place}))

    def begin(self,person,*,demo=False):
        token = self.runs.check(self.article['id'],[person])['token']
        (qid,cid,number,purpose,revision), = self.runs.activate(token)
        self.call = self.s.start_call(qid,scope_checked=True,revision=revision,
                                      expected_target=(cid,number,purpose),article_demo=demo)
        self.s.mark_call(self.call,connected=True)
        self.s.set_recording_consent(self.call,article_authorized=True)
        return ArticleDialogue(self.article,person['params'],
                               record=lambda event,plan:self.runs.record(self.call,event,plan))

    def receipt(self):
        with self.s._db() as db:
            return self.runs.detail(db,self.call)

    def test_each_customer_gets_all_required_lines_but_not_the_faq(self):
        for person in self.people:
            d = self.begin(person)
            opening = d.initial()
            for text in [*person['params'].values(),'入场须携带身份证原件']:
                self.assertIn(text,opening['text'])
            self.assertNotIn('停车场',opening['text'])
            self.assertNotIn('问答',opening['text'])
            self.assertTrue(d.authorize(opening))
            self.assertTrue(d.completed(opening))
            self.assertTrue(self.receipt()['played_at'])
            self.assertIn('停车场',d.live_reply('停车场在哪？',[5])['text'])
            d.reply('知道了')
            self.assertFalse(self.receipt()['confirmed_at'])
            self.s.finish_call(self.call,'connected',notice_result=dict(action='confirm',quote='知道了'))
            self.assertTrue(self.receipt()['confirmed_at'])
            self.assertFalse(self.receipt()['manual_delivery_at'])

    def test_preview_interruption_or_faq_is_not_full_delivery(self):
        d = self.begin(self.people[0])
        opening = d.initial()
        self.assertTrue(d.authorize(opening,'preview'))
        self.assertTrue(d.authorize(opening))
        self.assertTrue(d.interrupted(opening))
        self.assertFalse(d.completed(opening))
        answer = d.reply('地点在哪里？')
        self.assertTrue(d.authorize(answer))
        self.assertTrue(d.completed(answer))
        d.reply('知道了')
        self.assertFalse(self.receipt().get('played_at'))
        confirm = dict(action='confirm',quote='知道了')
        with self.assertRaisesRegex(ValueError,'补告'):
            self.s.finish_call(self.call,'connected',notice_result=confirm)
        self.s.finish_call(self.call,'connected')
        for manual in (False,1,'true'):
            with self.assertRaises(ValueError):
                self.s.review_notice(self.call,dict(confirm,manual_delivery=manual))
        self.s.review_notice(self.call,dict(confirm,manual_delivery=True))
        receipt = self.receipt()
        self.assertTrue(receipt['confirmed_at'])
        self.assertTrue(receipt['manual_delivery_at'])
        self.assertFalse(receipt['played_at'])

    def test_complete_replay_of_notice_after_interruption(self):
        d = self.begin(self.people[0])
        opening = d.initial()
        self.assertTrue(d.authorize(opening))
        self.assertTrue(d.interrupted(opening))
        d.reply('地点在哪里？')
        replay = d.reply('请重复通知')
        self.assertIn('入场须携带身份证原件',replay['text'])
        self.assertTrue(d.authorize(replay))
        self.assertTrue(d.completed(replay))
        self.assertTrue(self.receipt()['played_at'])

    def test_demo_only_accepts_explicit_simulated_supplement(self):
        d = self.begin(self.people[0],demo=True)
        self.assertTrue(d.authorize(d.initial(),'preview'))
        result = dict(action='confirm',quote='我收到了')
        with self.assertRaisesRegex(ValueError,'补告'):
            self.s.finish_call(self.call,'connected',notice_result=result)
        self.s.finish_call(self.call,'connected',notice_result=dict(result,manual_delivery=True))
        self.assertTrue(self.receipt()['manual_delivery_at'])
        self.assertFalse(self.receipt()['played_at'])

    def test_invalid_sections_and_oversized_expanded_notice_are_blocked_before_dial(self):
        for body in ['【问答】\n只有问答', '您好。\n【问答】\n【问答】\n答复。','您好。\n【问答】']:
            self.assertTrue(any(i['severity']=='error' for i in inspect_article(body,'notice')))
        long = self.book.publish('长通知','{{地点}}。'*20,'notice')
        result = self.runs.check(long['id'],[dict(contact_id=1,params={'地点':'店'*150})])
        self.assertFalse(result['token'])
        self.assertTrue(any('必播' in i['message'] for i in result['issues']))
