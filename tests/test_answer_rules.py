import unittest

from backend.dialogue.answer_rules import _decline_kind, _explicit_withdrawal, _utterance


class ConsentPhrases(unittest.TestCase):
    def test_normalization_and_opt_out(self):
        self.assertEqual(_utterance('  ＡＩ  录音？ '), 'ai 录音')
        for text in ('不要再给我打电话了。', '请不要再联系我了，谢谢。'):
            with self.subTest(text=text):
                self.assertEqual(_decline_kind(_utterance(text)), 'opt_out')

    def test_direct_withdrawal(self):
        for text in ('我撤回录音同意', '不允许录音', '请不要让AI听。', '我不同意转写',
                     '请停止云端处理', '把这次录音删除', '今天可以聊，但请不要录音，谢谢'):
            with self.subTest(text=text):
                self.assertTrue(_explicit_withdrawal(_utterance(text)))

    def test_polite_plural_and_explicit_future_requests(self):
        for text in ('请你们不要再给我打电话了', '以后不要再联系我', '麻烦你们以后别再打给我了，谢谢',
                     '你们不要再给我打电话了', '我不同意，请不要再联系我'):
            with self.subTest(text=text):
                self.assertEqual(_decline_kind(_utterance(text)), 'opt_out')
        for text in ('今天不要联系我', '暂时别再打电话', '如果我说不要再联系我，会怎样', '不是说以后不要再联系我'):
            self.assertNotEqual(_decline_kind(_utterance(text)), 'opt_out')

    def test_withdrawal_can_coexist_with_permanent_opt_out(self):
        for text in ('我撤回本次通话授权', '我撤回授权', '不许录音', '今天可以聊但请不要录音',
                     '我撤回对本次通话的授权', '请不要用 Gemini', '不要把我的音频发给谷歌', '停止云处理'):
            with self.subTest(text=text):
                self.assertTrue(_explicit_withdrawal(_utterance(text)))
        for text in ('请停止录音，不要再联系我', '不要再联系我，停止录音', '不要录音不要再打电话'):
            phrase = _utterance(text)
            self.assertEqual(_decline_kind(phrase), 'opt_out')
            self.assertTrue(_explicit_withdrawal(phrase))
        for text in ('我没说我撤回授权', '如果我撤回本次通话授权会怎样', '我没有说不许录音'):
            self.assertFalse(_explicit_withdrawal(_utterance(text)))

    def test_questions_hypotheticals_and_call_only_stop(self):
        for text in ('携带方不方便？', '我不是说不要录音', '如果我说不要录音会怎样',
                     '以后不用了能退吗', '支持关闭AI降噪吗', '手机会自动挂断吗'):
            with self.subTest(text=text):
                phrase = _utterance(text)
                self.assertFalse(_decline_kind(phrase))
                self.assertFalse(_explicit_withdrawal(phrase))
        self.assertEqual(_decline_kind(_utterance('今天不方便')), 'stop')
        self.assertFalse(_explicit_withdrawal(_utterance('今天不方便')))
