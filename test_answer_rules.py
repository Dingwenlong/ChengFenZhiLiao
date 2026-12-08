import unittest

from answer_rules import _decline_kind, _explicit_withdrawal, _utterance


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

    def test_questions_hypotheticals_and_call_only_stop(self):
        for text in ('携带方不方便？', '我不是说不要录音', '如果我说不要录音会怎样',
                     '以后不用了能退吗', '支持关闭AI降噪吗', '手机会自动挂断吗'):
            with self.subTest(text=text):
                phrase = _utterance(text)
                self.assertFalse(_decline_kind(phrase))
                self.assertFalse(_explicit_withdrawal(phrase))
        self.assertEqual(_decline_kind(_utterance('今天不方便')), 'stop')
        self.assertFalse(_explicit_withdrawal(_utterance('今天不方便')))
