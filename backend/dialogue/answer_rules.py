"""Shared speech normalization, withdrawal and stop-contact rules."""

import re
import unicodedata


_THANKS = ('谢谢', '谢谢您', '谢谢你')
_PERMANENT = frozenset((
    '不要再联系我', '不要再联系', '不要再给我打电话', '不要再打给我', '不要再打我电话', '不要再打电话', '不要再打了',
    '以后不要给我打电话', '以后不要再给我打电话', '以后不要打给我', '以后不要打了',
    '以后别打了', '以后别再打了', '别再给我打电话了', '别再给我打电话', '别再联系我',
    '别再打了', '取消营销电话', '停止营销联系', '不要给我打营销电话', '不要再推销了',
    '取消电话营销授权', '取消我的电话营销授权', '我不同意接收营销电话', '我不想再接营销电话了',
))
_FUTURE_CONTACT = re.compile(
    r'(?:(?:以后|今后|往后|将来|再也)(?:不要|别|不许|不准)再?|不要再|别再|不许再|不准再|禁止再|停止)'
    r'(?:给我打(?:营销)?电话|打电话(?:给我)?|打给我|打我电话|联系我?|打扰我?|推销)(?:了|吧)?')
_STOP_NOW = frozenset(w.casefold() for w in (
    '不用了', '不了', '不需要', '不需要了', '不感兴趣', '我不感兴趣', '拒绝',
    '先这样', '先这样吧', '到这里吧', '先不聊了', '我不想听了', '不考虑', '先不考虑',
    '今天不方便', '现在不方便', '不用介绍了', '我不需要', '我不需要了', '挂了', '再见',
    '不要录音', '不要再录音', '停止录音', '关闭录音', '不接受录音', '别录了',
    '不要让AI听', '不要用AI', '我撤回同意', '我不同意', '不同意',
))
_PAUSE_HINT = re.compile(
    r'(?:但(?:是)?|不过)?(?:麻烦|请)?(?:你们?|您)?(?:我)?(?:今天|现在|暂时|先)?(?:实在)?'
    r'(?:不用了|不想听(?:了)?|不方便(?:接(?:听)?(?:电话)?|说话|聊)?|'
    r'(?:别再|不要再?|停止)(?:联系|打扰|推销|打电话)(?:我)?|'
    r'(?:不要|停止|别|不同意|不接受|关闭)(?:再|继续|本次|通话)?(?:录音|转写|分析|推销|营销|ai)|'
    r'(?:请)?挂断(?:电话)?)(?:了|吧|谢谢)?')
_REPORTED = re.compile(r'假如|假设|如果|假使|不是说|没有说|没说|我说的不是|别人说|有人说|[“”"「」]')
_TAIL = ' \t\r\n。.!！?？'
_PRIVATE_TARGET = (
    r'(?:通话录音|录音(?:和转写)?|录我的声音|录我的音|再录|录了|转写|语音转文字|云端?(?:处理|分析|转写)|'
    r'(?:将|把)?(?:我的)?(?:通话|录音|语音|声音|音频|来话音频)(?:上传|传到云端|(?:发|传|交)给(?:谷歌|google|gemini))|'
    r'上传(?:通话|录音|语音|音频)|ai(?:听|记录|参与|分析|处理)|'
    r'(?:让|使用|用)(?:ai|谷歌|google|(?:谷歌|google)?gemini(?:4(?:live)?)?)(?:听|记录|参与|分析|处理)?)')
_WITHDRAW = re.compile(
    r'^(?:但是|但|不过)?(?:我(?:现在)?|我希望|我要求|请你们|请你|请您|请|麻烦你们|麻烦您|麻烦你|你们|你)?'
    r'(?:(?:请)?(?:不要|不要再|别再|别|不准|不许|不允许|不同意|不接受|拒绝|不愿意|停止|暂停|关闭|取消)'
    r'(?:你们|你|继续|再|对我)?' + _PRIVATE_TARGET + r'|'
    r'(?:撤回|收回|撤销|取消)(?:我(?:之前)?的?)?(?:对)?(?:本次|这次|本通)?(?:通话)?'
    r'(?:(?:录音|云端处理|云处理|转写|ai处理)(?:的)?(?:同意|授权)?|(?:的)?(?:同意|授权))|'
    r'(?:把|请删除|删除)(?:本次|刚才的|我的|这次|这通)?(?:通话)?录音(?:删掉|删除|清除)?)'
    r'(?:了|吧|谢谢|谢谢您|谢谢你)?$'
)


def _clauses(text):
    # Local speech recognition can omit punctuation between two requests.
    compact = re.sub(r'\s+', '', text)
    return [part for part in re.split(
        r'[。.!！？?,，;；]|(?:但是|但|不过)|(?<=录音)(?=不要再|别再)|(?<=联系我)(?=停止录音|不要录音)',
        compact) if part]


def _explicit_withdrawal(text):
    if _REPORTED.search(text):
        return False
    return any(_WITHDRAW.fullmatch(clause) for clause in _clauses(text))


def needs_consent_review(phrase):
    """An imperfect transcript can pause automation, never change permission."""
    if _REPORTED.search(phrase) or _explicit_withdrawal(phrase) or _decline_kind(phrase):
        return False
    return bool(re.search(
        r'(?:撤回|撤销|收回).{0,9}(?:权|同意|录音|语音|处理)|'
        r'(?:不要再|别再|不许再|停止).{0,6}(?:联系|打电话|打扰|录音|转写|上传)',
        re.sub(r'\s+', '', phrase)))


def _norm(value):
    text = unicodedata.normalize('NFKC', str(value)).strip().casefold()
    return re.sub(r'\s+', ' ', text)


def _utterance(value):
    return _norm(value).strip(_TAIL)


def _permanent_request(end):
    for prefix in ('麻烦你们', '麻烦你', '麻烦您', '请你们', '请你', '请您', '请', '你们'):
        if end.startswith(prefix):
            end = end[len(prefix):]
            break
    return end in _PERMANENT or end.removesuffix('了') in _PERMANENT or bool(_FUTURE_CONTACT.fullmatch(end))


def _decline_kind(phrase):
    if _REPORTED.search(phrase):
        return None
    end = re.sub(r'\s+', '', phrase)
    for suffix in _THANKS:
        if end.endswith(suffix):
            end = end[:-len(suffix)].rstrip(' ,，。.!')
            break
    clauses = _clauses(end)
    # Only definite requests count. A temporary pause or a hypothetical
    # mention of an opt-out must not silently block all future contact.
    if any(_permanent_request(c) for c in clauses) and all(
        _permanent_request(c) or c in _STOP_NOW or _WITHDRAW.fullmatch(c) or _PAUSE_HINT.fullmatch(c)
        for c in clauses
    ):
        return 'opt_out'
    for prefix in ('麻烦你们', '麻烦你', '麻烦您', '请你们', '请你', '请您', '请'):
        if end.startswith(prefix):
            end = end[len(prefix):].lstrip()
            break
    if (end in _STOP_NOW or re.fullmatch(r'(?:好的|谢谢(?:您|你)?)[，, ]*再见',end)
            or any(_PAUSE_HINT.fullmatch(clause) for clause in clauses)):
        return 'stop'
    return None
