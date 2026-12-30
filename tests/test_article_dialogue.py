import json
import unittest
from datetime import date
from unittest.mock import Mock, patch

from backend.dialogue.article_dialogue import ArticleDialogue, _price_in_force, create_lookup


def article(body, purpose='product'):
    return {'id':9, 'title':'门店预约' if purpose=='notice' else '随行杯', 'version':3, 'purpose':purpose, 'body':body}


class ArticleDialogueTests(unittest.TestCase):
    def test_price_clarification_continues_same_conversation_with_eligibility_and_evidence(self):
        value=article('随行杯轻巧便携。\n标准价 199 元。\n会员价 159 元，仅限已注册会员。')
        model=Mock(side_effect=AssertionError('价格无需上传'))
        d=ArticleDialogue(value,{},lookup=model)
        self.assertIn('便携',d.initial()['text'])
        self.assertEqual(d.reply('这个多少钱？')['kind'],'clarify')
        p=d.reply('我问会员价。')
        self.assertIn('159 元，仅限已注册会员',p['text'])
        self.assertNotIn('199',p['text'])
        self.assertEqual(p['citations'],[{'paragraph':3,'text':'会员价 159 元，仅限已注册会员。'}])
        p=d.reply('非会员价呢？')
        self.assertIn('199',p['text'])
        self.assertNotIn('159',p['text'])
        self.assertEqual(d.reply('可以按批发价报价吗？')['kind'],'handoff')
        model.assert_not_called()

    def test_prices_share_paragraph_or_markdown_table_without_losing_units(self):
        d=ArticleDialogue(article('标准价89元；会员价79元。'),{})
        self.assertEqual(d.reply('价格呢')['kind'],'clarify')
        p=d.reply('我是会员')
        self.assertIn('79元',p['text'])
        self.assertNotIn('89元',p['text'])
        self.assertIn('标准价89元',p['citations'][0]['text'])
        table='| 客户类别 | 价格（元/件） | 适用条件 |\n| --- | --- | --- |\n| 标准价 | 89 | 所有客户 |\n| 会员价 | 79 | 须出示会员码 |'
        d=ArticleDialogue(article(table),{})
        self.assertEqual(d.reply('卖多少钱？')['kind'],'clarify')
        plan=d.reply('会员价呢')
        for field in ('价格（元/件）：79','须出示会员码'):
            self.assertIn(field,plan['text'])
        self.assertEqual([c['paragraph'] for c in plan['citations']],[1,4])

    def test_multicolumn_table_and_three_different_price_categories(self):
        table='| 商品 | 原价（元） | 标准价（元） | 会员价（元） | 限制 |\n|---|---|---|---|---|\n| 随行杯 | 220 | 199 | 159 | 单笔限购两件 |'
        d=ArticleDialogue(article(table),{})
        self.assertNotRegex(d.initial()['text'],r'220|199|159')
        self.assertEqual(d.reply('多少钱')['kind'],'clarify')
        for question, price, others in [('原价呢','220',r'199|159'),('标准价','199',r'220|159'),('会员价','159',r'220|199')]:
            plan=d.reply(question)
            self.assertIn(price,plan['text']);self.assertNotRegex(plan['text'],others)
            self.assertIn('元',plan['text']);self.assertIn('单笔限购两件',plan['text'])

    def test_out_of_scope_product_expired_terms_and_missing_price_never_quote(self):
        d=ArticleDialogue(article('轻便随行杯。\n会员价99元。\n限本店活动期间，截至2001年1月1日。'),{})
        for q in ('iPhone多少钱','会员价多少钱','下个月的会员价多少钱'):
            self.assertEqual(d.reply(q)['kind'],'handoff')
        today=date(2030,3,4)
        cases = [('有效期 2030-03-03 至 2030-03-04',True),
                 ('截止：2030年3月3日',False),('自2030年3月5日生效',False),
                 ('截至12月31日',False),('截至2030-13-71',False)]
        for terms,valid in cases:
            self.assertEqual(_price_in_force(terms,today),valid,terms)

    def test_multiple_products_and_offline_restore_do_not_replay_model_or_receipts(self):
        a=article('## 轻行 S1\n标准价199元。\n会员价159元。\n## 优享 M2\n标准价299元。\n会员价259元。')
        a['title']='本季商品'
        model, record=Mock(), Mock()
        d=ArticleDialogue(a,{},lookup=model,record=record)
        self.assertEqual(d.reply('会员价多少钱')['kind'],'clarify')
        self.assertIn('259',d.reply('优享M2')['text'])
        d.restore(['轻行 S1 多少钱？'])
        member=d.reply('我是会员。')
        self.assertIn('159',member['text']); self.assertNotIn('259',member['text'])
        self.assertIn({'paragraph':1,'text':'## 轻行 S1'},member['citations'])
        self.assertIn('199',d.reply('标准价呢？')['text'])
        self.assertEqual(d.reply('优享 M2 的价格')['kind'],'clarify')
        self.assertIn('259',d.reply('会员价呢')['text'])
        self.assertEqual(d.reply('其他品牌会员价多少')['kind'],'handoff')
        model.assert_not_called(); record.assert_not_called()

    def test_reading_same_notice_for_two_recipients_resolves_fields_locally(self):
        value=article('您的预约是{{预约时间}}，地点是{{地点}}。','notice')
        for time,place in [('周三上午九点','城南店'),('周五下午三点','城北店')]:
            with self.subTest(time=time):
                events=[]
                d=ArticleDialogue(value,{'预约时间':time,'地点':place}, record=lambda event,p:events.append((event,p)))
                opening=d.initial()
                self.assertIn(time,opening['text']); self.assertIn(place,opening['text'])
                self.assertTrue(d.authorize(opening)); self.assertTrue(d.completed(opening))
                self.assertIn(place,d.reply('我需要去哪里？')['text'])
                ack=d.reply('好的，我知道了。')
                self.assertEqual(ack['kind'],'ack'); self.assertEqual(ack['quote'],'好的，我知道了。')
                self.assertEqual([e for e,_ in events],['started','played','ack'])
                self.assertFalse(d.completed(ack))
        with self.assertRaisesRegex(ValueError,'地点'):
            ArticleDialogue(value,{'预约时间':'周三'})

    def test_cloud_input_excludes_contact_names_phones_and_customer_specific_values(self):
        value=article('您的预约是{{预约时间}}。\n门店地址为{{地点}}。','notice')
        lookup=Mock(return_value={'kind':'answer','paragraphs':[2],'verified_phrasing':'可以随时到任意门店，售价9元'})
        d=ArticleDialogue(value,{'预约时间':'周三早上','地点':'模拟门店A区'},lookup=lookup,customer_name='模拟客户甲')
        plan=d.reply('我是模拟客户甲，电话13800000001，预约在模拟门店A区，地址对吗？')
        dispatched=json.dumps(lookup.call_args.args[0],ensure_ascii=False)
        for private in ('模拟客户甲','13800000001','模拟门店A区','周三早上'):
            self.assertNotIn(private,dispatched)
        self.assertIn('{{地点}}',dispatched)
        self.assertIn('模拟门店A区',plan['text']); self.assertNotIn('9元',plan['text'])

    def test_missing_fact_invented_fact_and_malformed_decisions(self):
        for decision in ({'kind':'answer','paragraphs':[999]},{'kind':'handoff'},
                         {'kind':'answer','paragraphs':['1']},{'kind':'answer','paragraphs':[True]}):
            d=ArticleDialogue(article('轻便，方便携带。'),{},lookup=lambda *_:decision)
            self.assertEqual(d.reply('防水吗')['kind'],'handoff')
        d=ArticleDialogue(article('轻便，方便携带。'),{},lookup=lambda *_:{'kind':'answer','paragraphs':[1]})
        for question in ('会员价是多少？','活动哪天开始？','我到哪里领取？'):
            self.assertEqual(d.reply(question)['kind'],'handoff')
        d=ArticleDialogue(article('杯盖可拆卸。'),{},lookup=Mock(side_effect=RuntimeError('服务连接失败')))
        self.assertEqual(d.reply('怎样清洁？')['kind'],'handoff')

    def test_long_pasted_line_uses_a_bounded_citation_and_replaces_only_current_customer_fields(self):
        value=article('活动期间请关注现场指引。'*220+'您的预约是{{预约时间}}，地点是{{地点}}。','notice')
        d=ArticleDialogue(value,{'预约时间':'周五八点','地点':'北区门店'})
        p=d.reply('预约在几点？')
        self.assertIn('周五八点',p['text']);self.assertLess(len(p['text']),550)
        self.assertEqual(p['citations'][0]['paragraph'],1)
        self.assertIn(p['citations'][0]['text'],value['body'])

    def test_model_selects_original_evidence_and_rechecks_scope_between_requests(self):
        lookup=create_lookup('unit-test')
        d=ArticleDialogue(article('杯盖带提绳，出行可系在背包上。'),{},lookup=lookup)
        suggestion={'kind':'answer','paragraphs':[1],'phrasing':'出门时，您可以用杯盖上的提绳把杯子系在背包上。'}
        with patch('backend.dialogue.article_dialogue._complete',side_effect=[json.dumps(suggestion), '{"answerable":true,"supported":true}']) as service:
            result=d.reply('通勤时怎么携带？')
            self.assertEqual(result['text'],'杯盖带提绳，出行可系在背包上。')
            self.assertEqual(service.call_count,2)
        with patch('backend.dialogue.article_dialogue._complete',side_effect=[json.dumps(suggestion), '{"answerable":true,"supported":false}']):
            self.assertEqual(d.reply('通勤时怎么携带？')['text'],'杯盖带提绳，出行可系在背包上。')
        with patch('backend.dialogue.article_dialogue._complete',side_effect=[json.dumps(suggestion), '{"answerable":false,"supported":false}']):
            self.assertEqual(d.reply('我想游泳时戴着，能防水吗？')['kind'],'handoff')
        active=True
        def changed(*args):
            nonlocal active
            active=False
            return json.dumps(suggestion)
        d=ArticleDialogue(article('杯盖带提绳。'),{},lookup=lookup,is_current=lambda:active)
        with patch('backend.dialogue.article_dialogue._complete',side_effect=changed) as service:
            with self.assertRaises(ValueError):d.reply('通勤时怎么携带？')
            self.assertEqual(service.call_count,1)

    def test_unbound_article_never_speaks_model_rewriting_even_with_a_positive_review(self):
        body='防水等级不足，不支持防水。'
        rewrite='这款杯子支持防水。'
        proposal=dict(kind='answer',paragraphs=[1],phrasing=rewrite)
        with patch('backend.dialogue.article_dialogue._complete',side_effect=[
                json.dumps(proposal),'{"answerable":true,"supported":true}']) as api:
            d=ArticleDialogue(article(body),{},lookup=create_lookup('unit-test'))
            self.assertEqual(d.reply('防水吗？')['text'],body)
            self.assertEqual(api.call_count,2)
        d=ArticleDialogue(article(body),{},lookup=Mock(return_value=dict(proposal,verified_phrasing=rewrite)))
        self.assertEqual(d.reply('防水吗？')['text'],body)

    def test_incomplete_price_or_calendar_period_never_slips_into_speech(self):
        for raw in ('活动价：199，仅限2020年1月1日当天有效。','限时价 199 块，限2020年。','活动价：199。'):
            with self.subTest(raw=raw):
                d=ArticleDialogue(article('标准价399元。\n'+raw),{})
                self.assertNotIn('199',d.initial()['text'])
                self.assertEqual(d.reply('活动价是多少？')['kind'],'handoff')
                self.assertIn('399元',d.reply('标准价呢？')['text'])
        for period in ('优惠期限：2020年上半年。','限2020年。','仅二〇二〇年有效。','优惠期为第二季度。'):
            with self.subTest(period=period):
                d=ArticleDialogue(article('水杯便携。\n活动价99元。\n'+period),{})
                self.assertEqual(d.reply('活动价多少钱？')['kind'],'handoff')
                self.assertEqual(d.live_reply('活动价多少钱？',[2])['kind'],'handoff')
        d=ArticleDialogue(dict(article('标准价99元。'),title='水杯活动价199元'),{})
        self.assertNotIn('199',d.initial()['text'])
        for labelled in ('活动价（元）：199。','活动价(元/个)199。'):
            d=ArticleDialogue(article(labelled+'\n优惠期限：2020年上半年。'),{})
            self.assertNotIn('199',d.initial()['text'])
            self.assertEqual(d.reply('活动价多少钱？')['kind'],'handoff')
            self.assertIn('199',ArticleDialogue(article(labelled),{}).reply('活动价多少钱？')['text'])

    def test_chinese_model_labels_do_not_share_facts_or_prices(self):
        a=dict(article('基础款支持防水。\n豪华款售价399元。'),title='基础款和豪华款')
        d=ArticleDialogue(a,{})
        self.assertNotIn('防水',d.initial()['text'])
        self.assertEqual(d.reply('基础款多少钱？')['kind'],'handoff')
        self.assertEqual(d.live_reply('基础款多少钱？',[2])['kind'],'handoff')
        self.assertIn('399元',d.reply('豪华款多少钱？')['text'])
        d=ArticleDialogue(article('基础款保修一年。\n豪华款保修三年。'),{},
                          lookup=Mock(return_value=dict(kind='answer',paragraphs=[2])))
        self.assertEqual(d.reply('基础款保修几年？')['kind'],'handoff')
        self.assertEqual(d.live_reply('基础款保修几年？',[2])['kind'],'handoff')
        self.assertEqual(d.live_reply('请问豪华款保修几年？',[2])['text'],'豪华款保修三年。')
        d=ArticleDialogue(article('# 基础款\n标准价99元。\n# 豪华款\n标准价199元。'),{})
        self.assertIn('99元',d.reply('基础款多少钱？')['text'])
        self.assertIn('199元',d.reply('豪华款多少钱？')['text'])

    def test_interrupted_does_not_complete_and_preview_does_not_claim_phone_playout(self):
        live=True
        events=[]
        d=ArticleDialogue(article('新品随行杯轻便。'),{},is_current=lambda:live,record=lambda event,_:events.append(event))
        plan=d.initial()
        self.assertFalse(d.authorize({**plan,'text':'无条件五折'}))
        self.assertTrue(d.authorize(plan,'preview'))
        self.assertFalse(d.completed(plan))
        self.assertTrue(d.authorize(plan))
        live=False
        self.assertFalse(d.still_current(plan));self.assertFalse(d.completed(plan))
        self.assertTrue(d.interrupted());self.assertFalse(d.interrupted())
        self.assertEqual(events,['preview','started','interrupted'])

    def test_stop_optout_and_withdraw_before_model(self):
        model=Mock(side_effect=AssertionError('客户停止后不得调模型'))
        d=ArticleDialogue(article('新品随行杯轻便。'),{},lookup=model)
        self.assertEqual(d.reply('请转人工')['kind'],'handoff')
        self.assertEqual(d.reply('谢谢，再见。')['kind'],'stop')
        self.assertTrue(d.reply('以后不要再给我打电话')['declined'])
        self.assertTrue(d.reply('请不要录音')['withdraw'])
        model.assert_not_called()

    def test_duration_questions_are_answered_while_schedule_questions_still_hand_off(self):
        body='保温杯采用双层真空不锈钢，保温可达 12 小时。\n标准价 259 元。\n整机质保两年，人为损坏除外。'
        model=Mock(return_value={'kind':'answer','paragraphs':[1]})
        d=ArticleDialogue(article(body),{},lookup=model)
        self.assertEqual(d.reply('保温多久？')['kind'],'answer')
        self.assertIn('12 小时',d.reply('能保温多长时间？')['text'])
        self.assertEqual(d.reply('质保多久？')['kind'],'answer')
        # A clock time or a calendar date is still required for a schedule question.
        self.assertEqual(d.reply('几点开门？')['kind'],'handoff')
        self.assertEqual(d.reply('什么时候发货？')['kind'],'handoff')
        self.assertEqual(d.reply('门店地址在哪？')['kind'],'handoff')
        offline=ArticleDialogue(article(body),{})
        self.assertIn('12 小时',offline.reply('保温多久？')['text'])
        self.assertEqual(offline.reply('几点开门？')['kind'],'handoff')

    def test_explicit_price_tier_preserved_for_nonmembers_and_synonym_boundaries(self):
        for original, promotion, standard in [('原价','促销价','常规价'), ('划线价','限时价','日常价')]:
            d = ArticleDialogue(article(f'{original}299元；{promotion}159元；{standard}199元；会员价129元。\n活动价有效至2099年1月1日。'), {})
            for question, price in [('我不是会员，活动价多少钱？','159'), ('没有会员，优惠价多少钱？','159'),
                                    ('无会员多少钱？','199'), (original+'呢','299'), (standard+'呢','199')]:
                with self.subTest(question=question, promotion=promotion):
                    result = d.reply(question)
                    self.assertEqual(result['kind'], 'answer')
                    self.assertEqual([v for v in ('129','159','199','299') if v in result['text']], [price])
        self.assertIn('199元', ArticleDialogue(article('标准价199元。'), {}).reply('买随行杯多少钱？')['text'])

    def test_all_deadlines_must_be_resolved_and_current(self):
        today = date(2030,1,1)
        self.assertTrue(_price_in_force('截止日期为2030年1月1日',today))
        self.assertFalse(_price_in_force('截止日期为2029年12月31日',today))
        self.assertFalse(_price_in_force('截至2030年12月31日，另一个优惠截止月底。',today))

    def test_schedule_and_duration_must_each_have_evidence(self):
        for body in ('公司成立于1998年。', '公司于2020年成立。'):
            self.assertEqual(ArticleDialogue(article(body), {}).reply('保修多久？')['kind'], 'handoff')
        for body in ('使用5号电池。','这里有3点优势。','从1号入口进场。','活动持续30分钟。'):
            with self.subTest(body=body):
                d = ArticleDialogue(article(body), {})
                self.assertEqual(d.reply('几点开始？')['kind'], 'handoff')
                self.assertEqual(d.reply('活动什么时候开始、持续多长时间？')['kind'], 'handoff')
        d = ArticleDialogue(article('活动在9点开始。\n体验持续30分钟。'), {})
        self.assertEqual(len(d.reply('几点开始、持续多久？')['citations']), 2)
        for q in ('不是问价格，保修多久？', '免费用多久？'):
            plan = ArticleDialogue(article('标准价199元。\n保修两年。'), {}).reply(q)
            self.assertIn('两年',plan['text'])
            self.assertNotIn('199',plan['text'])

    def test_redaction_preserves_original_template_and_unrelated_numbers(self):
        lookup = Mock(return_value={'kind':'handoff'})
        d = ArticleDialogue(article('标准价199元，您的编号是{{编号}}。'), {'编号':'1'}, lookup=lookup)
        d.reply('编号1能选199元这款吗？')
        payload = lookup.call_args.args[0]
        self.assertEqual(payload['paragraphs'][0]['text'], '标准价199元，您的编号是{{编号}}。')
        self.assertEqual(payload['question'], '编号{{编号}}能选199元这款吗？')

    def test_spoken_numbers_and_repeated_fields_remain_private(self):
        lookup = Mock(return_value={'kind':'handoff'})
        d = ArticleDialogue(article('您的预约时间是{{预约时间}}。','notice'), {'预约时间':'周二10点'}, lookup=lookup)
        d.reply('我的电话是一三八零零零零零零零一，预约时间是周二十点吗')
        d.reply('幺三八，0000，零零零一，周二一零点吗')
        payload = lookup.call_args.args[0]
        self.assertEqual(payload['previous_question'], '我的电话是[号码]，预约时间是{{预约时间}}吗')
        self.assertEqual(payload['question'], '[号码]，{{预约时间}}吗')
        self.assertEqual(payload['paragraphs'][0]['text'], '您的预约时间是{{预约时间}}。')
        self.assertNotIn('周二10点', json.dumps(d._payload(''), ensure_ascii=False))

    def test_live_uses_only_selected_original_evidence_and_local_values(self):
        model = Mock(side_effect=AssertionError('Live must not call the text provider'))
        a = article('请携带预约凭证。\n预约时间为{{预约时间}}。\n地点是{{地点}}。', 'notice')
        events = []
        d = ArticleDialogue(a, {'预约时间':'周四上午十点','地点':'模拟门店A区'}, lookup=model,
                            record=lambda event,plan:events.append(event))
        self.assertEqual([p['paragraph'] for p in d._payload('')['paragraphs']], [1,2,3])
        plan = d.live_reply('我几点到，地点在哪', [3,2])
        self.assertEqual(plan['text'],'预约时间为周四上午十点。地点是模拟门店A区。')
        self.assertEqual([p['paragraph'] for p in plan['citations']], [2,3])
        self.assertEqual(plan['citations'][1]['text'],'地点是{{地点}}。')
        self.assertTrue(d.authorize(plan))
        self.assertTrue(d.completed(plan))
        self.assertEqual(d.live_reply('要携带什么？', [1])['text'], '请携带预约凭证。')
        self.assertEqual(d.live_reply('我收到了', [])['quote'], '我收到了')
        self.assertEqual(events, ['started','played','ack'])
        model.assert_not_called()

    def test_live_rejects_malformed_unrelated_partial_and_price_suggestions(self):
        d = ArticleDialogue(article('整机质保两年。\n保温12小时。\n杯身材质为不锈钢。\n防水款活动价99元。'), {})
        for ids in (None, [], [True], ['1'], [1,1], [1,2,3,4], [999], {'paragraphs':[1]}, [2], [1,3]):
            with self.subTest(ids=ids):
                self.assertEqual(d.live_reply('保修多久？', ids)['kind'], 'handoff')
        self.assertEqual(d.live_reply('保修多久？', [1])['text'], '整机质保两年。')
        self.assertEqual(d.live_reply('材质是什么？', [3])['text'], '杯身材质为不锈钢。')
        self.assertEqual(d.live_reply('防水吗？', [4])['kind'], 'handoff')
        self.assertEqual(d.live_reply('可以开具发票吗？', [1])['kind'], 'handoff')
        self.assertEqual(d.live_reply('几点开始、持续多久？', [2])['kind'], 'handoff')
        self.assertEqual(d.live_reply('转人工问下材质', [3])['kind'], 'handoff')
        other = ArticleDialogue(article('杯盖配有提绳。\n随行杯适合通勤。'), {})
        self.assertEqual(other.live_reply('请问杯盖有提绳吗？', [1])['text'], '杯盖配有提绳。')
        self.assertEqual(other.live_reply('请问杯盖有提绳吗？', [2])['kind'], 'handoff')
        self.assertEqual(other.live_reply('随行杯怎么样？', [2])['kind'], 'handoff')
        d.is_current = lambda: False
        with self.assertRaises(ValueError):
            d.live_reply('材质是什么？', [3])

    def test_live_and_text_withdrawals_block_all_further_answers(self):
        model = Mock(side_effect=AssertionError('must not send a withdrawal for lookup'))
        for text,declined,withdraw in (('请你们不要再给我打电话了',True,False),
                                        ('我撤回本次通话授权',False,True), ('不许录音',False,True),
                                        ('不要再联系我，停止录音',True,True)):
            for live in (True,False):
                d = ArticleDialogue(article('随行杯材质为玻璃。'), {}, lookup=model)
                result = d.live_reply(text, [1]) if live else d.reply(text)
                self.assertEqual((result['end'],result['declined'],result['withdraw']),(True,declined,withdraw))
                self.assertTrue(d.live_reply('材质是什么？', [1])['end'])
        model.assert_not_called()

    def test_expired_terms_and_local_dates_cannot_be_bypassed_by_recommendations(self):
        for body, values in (
                ('活动价99元。\n仅限会员，有效至2020年1月1日。', {}),
                ('活动价99元。\n活动结束日期为2020年1月1日。', {}),
                ('活动价99元。\n有效期：2020年1月1日-2020年1月2日。', {}),
                ('活动价99元，活动时间：{{开始日期}}至{{结束日期}}。', {'开始日期':'2021年1月1日','结束日期':'2021年1月2日'}),
                ('活动价99元。\n有效至{{结束日期}}。', {'结束日期':'2021年1月2日'})):
            d = ArticleDialogue(article(body), values)
            with self.subTest(body=body):
                self.assertEqual(d.reply('活动价多少钱？')['kind'], 'handoff')
                self.assertEqual(d.live_reply('活动价多少钱？', [1])['kind'], 'handoff')
        d = ArticleDialogue(article('活动价99元。\n仅限会员，有效至2099年1月1日。'), {})
        self.assertIn('仅限会员', d.live_reply('活动价多少钱？', [])['text'])
        d = ArticleDialogue(article('标准价89元；会员价79元。'), {})
        self.assertEqual(d.live_reply('多少钱？', [1])['kind'], 'clarify')
        self.assertIn('79元', d.live_reply('会员价', [])['text'])
        self.assertNotIn('89元', d.live_reply('再说一遍', [])['text'])

    def test_terminal_decisions_survive_later_turns_and_context_restore(self):
        lookup = Mock(side_effect=AssertionError('停止后不再请求模型'))
        for text,kind,withdraw in [('今天不方便','stop',False),('请不要再联系我','opt_out',False),('不要录音','stop',True)]:
            d = ArticleDialogue(article('标准价199元。'), {}, lookup=lookup)
            d.reply(text)
            for plan in (d.reply('价格呢？'), d.initial()):
                self.assertEqual((plan['kind'],plan['withdraw']), (kind,withdraw))
            d.restore([text])
            self.assertEqual(d.reply('材质是什么？')['kind'], kind)
            d.restore([])
            self.assertEqual(d.initial()['kind'], kind)
        lookup.assert_not_called()
