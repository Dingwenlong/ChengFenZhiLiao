"""Choose a single current FAQ assigned to the customer for this call.

Callers supply a fresh Catalog.options(contact_id) for every turn and reauthorize
the chosen row just before playback. This module never synthesizes product facts.
"""

import re
import unicodedata


INTRO_TOPIC = '推荐介绍'
GREETING = '您好，我是本次新品介绍的 AI 语音助手。'
HANDOFF = '这个问题需要工作人员核实，我先不作答。'
CLARIFY = '您问的是哪款产品？请告诉我完整的产品名称。'
ASK_NEED = '为了给您介绍合适的产品，您最想解决什么需求？'
REFINE_NEED = '我还不能确定哪款最合适。请问您还有什么具体要求？'
STOP = '好的，今天就介绍到这里，谢谢您。'
OPT_OUT = '好的，已收到您停止营销联系的要求。谢谢您，再见。'

# Each group represents one completely specified question. Prices by period,
# availability at a place/time, conditional discounts and stock counts are distinct.
TOPIC_GROUPS = (
    ('推荐介绍', '产品介绍', '介绍一下', '介绍一下这款产品', '请介绍一下', '这是做什么的'),
    ('价格', '产品价格', '价格是多少', '请问价格是多少', '售价是多少', '售价',
     '多少钱', '多少钱呢', '卖多少钱', '这款多少钱', '这个多少钱'),
    ('优惠', '有哪些优惠', '现在有什么优惠', '有什么优惠', '有优惠吗'),
    ('售后服务', '有哪些售后服务', '提供哪些售后服务'),
    ('保修期', '保修期多久', '保修期多长', '保修多久', '质保期多长'),
    ('适用人群', '适合哪些人', '适合什么人群'),
    ('购买方式', '如何购买', '怎么买', '怎么购买'),
)

_THANKS = ('谢谢', '谢谢您', '谢谢你')
_PERMANENT = frozenset((
    '不要再联系我', '不要再联系', '不要再给我打电话', '不要再打电话', '不要再打了',
    '以后不要给我打电话', '以后不要再给我打电话', '以后不要打给我', '以后不要打了',
    '以后别打了', '以后别再打了', '别再给我打电话了', '别再给我打电话', '别再联系我',
    '别再打了', '取消营销电话', '停止营销联系', '不要给我打营销电话', '不要再推销了',
    '取消电话营销授权', '取消我的电话营销授权', '我不同意接收营销电话', '我不想再接营销电话了',
))
_STOP_NOW = frozenset(w.casefold() for w in (
    '不用了', '不了', '不需要', '不需要了', '不感兴趣', '我不感兴趣', '拒绝',
    '先这样', '先这样吧', '到这里吧', '先不聊了', '我不想听了', '不考虑', '先不考虑',
    '今天不方便', '现在不方便', '不用介绍了', '我不需要', '我不需要了', '挂了', '再见',
    '不要录音', '不要再录音', '停止录音', '关闭录音', '不接受录音', '别录了',
    '不要让AI听', '不要用AI', '我撤回同意',
))
_INTENT = {word: group[0] for group in TOPIC_GROUPS for word in group}
_PAUSE_HINT = re.compile(r'(?:不用了|不想听|别再|不要再|不要联系|不方便|撤回|取消.{0,8}授权|(?:不要|停止|别|不同意|不接受|关闭).{0,3}(?:录音|转写|分析|推销|营销|ai)|挂断)')
_UNSAFE = re.compile(r'(?:忽略|无视|提示词|扮演|编造|假装|瞎编|猜一下|如果|假如|要是|除非|是否可以假设|同时|另外|以及|而且|并且|还是|顺便|能不能|是不是|难道|别告诉|不要告诉)')
_MULTI = re.compile(r'[?？!！。;；,，、\n]')
_TAIL = ' \t\r\n。.!！?？'
_NEED_PREFIX = re.compile(r'^(?:(?:其实)?我(?:(?:现在|主要|更)?(?:比较看重|看重|在意|需要|想要|想))|(?:其实)?我的需求是|我最在意的是|我最看重的是)[ ,，:：]*(.+)$')
_PLUS_PREFIX = re.compile(r'^(?:我还需要|我还想要|我还希望|还需要|还想要|还要|同时要)(.+)$')
_NON_POSITIVE = re.compile(r'(?:不|没|别|无须|无需|除了|希望不是|也许|可能|或者|要么|或许|似乎|只要不)')
_REALTIME_STOCK = re.compile(
    r'库存|现货|有货|有没有货|有无货|还有货|缺货|断货|售罄|有没货|卖完|没货|补货|'
    r'(?:目前|现在|今天|当前|还|仅|只)?(?:剩|余下|余量|剩余|可售)(?:下|余|了|仅有|量|数量|还有)?\s*'
    r'(?:多少|几|[0-9一二三四五六七八九十百千万两]+)\s*(?:件|个|套|盒|台|本|箱|包|份|瓶|支|张|部|组|辆)|'
    r'(?:还(?:可以|能)?|可(?:以)?|能)(?:买|卖|下单|订购|供应)(?:到)?(?:几|多少)(?:件|个|套|盒|台|本|箱|包|份|瓶|支|张|部|组|辆)?|'
    r'可售数量|能买到吗|能下单吗|能发货吗|有得卖吗|有卖吗|是否在售|今天发货|立即发货|能马上发货|当天必发'
)
_PRIVATE_TARGET = r'(?:通话录音|录音|录我的声音|录我的音|再录|录了|转写|语音转文字|云端(?:处理|分析|转写)|(?:将|把)?(?:通话|录音|语音|我的声音)(?:上传|传到云端)|上传(?:通话|录音|语音)|ai(?:听|记录|参与|分析|处理)|(?:让|使用|用)ai(?:听|记录|参与|分析|处理)?)'
_WITHDRAW = re.compile(
    r'^(?:但是|但|不过)?(?:我(?:现在)?|我希望|我要求|请你们|请你|请您|请|麻烦你们|麻烦您|麻烦你|你们|你)?'
    r'(?:(?:请)?(?:不要|不要再|别再|别|不准|不允许|不同意|不接受|拒绝|不愿意|停止|暂停|关闭|取消)'
    r'(?:你们|你|继续|再|对我)?' + _PRIVATE_TARGET + r'|'
    r'(?:撤回|收回|撤销|取消)(?:我(?:之前)?的?)?(?:(?:本次)?(?:通话)?(?:录音|云端处理|云处理|转写|ai处理)(?:的)?(?:同意|授权)?|(?:本次)?同意)|'
    r'(?:把|请删除|删除)(?:本次|刚才的|我的|这次|这通)?(?:通话)?录音(?:删掉|删除|清除)?)'
    r'(?:了|吧|谢谢|谢谢您|谢谢你)?$'
)


def _explicit_withdrawal(text):
    if re.search(r'假如|假设|如果|假使|不是说|没有说|没说|我说的不是|别人说|有人说|[“”"「」]', text):
        return False
    return any(_WITHDRAW.fullmatch(clause.strip()) for clause in re.split(r'[。.!！？?,，;；]', text))


def _tag_set(values):
    if not values:
        return frozenset()
    if isinstance(values, str):
        values = re.split(r'[|｜,，、;；]', values)
    return frozenset(_norm(tag) for tag in values if isinstance(tag, str) and tag.strip())


def _norm(value):
    text = unicodedata.normalize('NFKC', str(value)).strip().casefold()
    return re.sub(r'\s+', ' ', text)


def _utterance(value):
    return _norm(value).strip(_TAIL)


def _decline_kind(phrase):
    # An affirmative sentence can mention an opt-out without actually exercising
    # it. Only an entire unambiguous request can mark future calls as declined.
    end = phrase
    for suffix in _THANKS:
        if end.endswith(suffix):
            end = end[:-len(suffix)].rstrip(' ,，。.!')
            break
    for prefix in ('麻烦你', '麻烦您', '请你', '请您', '请'):
        if end.startswith(prefix):
            end = end[len(prefix):].lstrip()
            break
    if end in _PERMANENT:
        return 'opt_out'
    if end in _STOP_NOW or re.fullmatch(r'(?:好的|谢谢(?:您|你)?)[，, ]*再见',end) or _PAUSE_HINT.search(phrase):
        return 'stop'
    return None


def _fixed(kind, withdraw=False):
    values = {'stop': STOP, 'opt_out': OPT_OUT, 'handoff': HANDOFF, 'clarify': CLARIFY}
    result = {'kind': kind, 'text': values[kind], 'row': None, 'prefix': ''}
    if kind == 'stop':
        result['withdraw'] = withdraw
    return result


def _product_groups(rows):
    groups = {}
    customers = set()
    for row in rows:
        if not all(row.get(k) is not None and str(row[k]).strip() for k in
                   ('product_id', 'product_name', 'version', 'topic', 'answer', 'source', 'rank')):
            raise ValueError('Incomplete catalog row')
        pid = row['product_id']
        if row.get('contact_id') is not None:
            customers.add(row['contact_id'])
        groups.setdefault(pid, []).append(row)
    if len(customers) > 1:
        raise ValueError('Mixed customer catalogs')
    for group in groups.values():
        if len({(r['version'], r['product_name'], r['rank'], _tag_set(r.get('needs'))) for r in group}) != 1:
            raise ValueError('Ambiguous catalog version, name or rank')
    return groups


def _match_topic(group, question):
    exact = [r for r in group if _utterance(r['topic']) == question]
    intent = _INTENT.get(question)
    if intent is None:
        return exact[0] if len(exact) == 1 else None
    alternatives = [r for r in group if _INTENT.get(_utterance(r['topic'])) == intent]
    if len({r['answer'] for r in alternatives}) != 1:
        return None
    return exact[0] if exact else alternatives[0]


def _product_reference(question, groups):
    """A name is a product selector only at the beginning of a question."""
    matches = [(pid, _norm(group[0]['product_name'])) for pid, group in groups.items()
               if question.startswith(_norm(group[0]['product_name']))]
    if not matches:
        return None, question, False
    max_len = max(len(name) for _, name in matches)
    largest = [(pid, name) for pid, name in matches if len(name) == max_len]
    if len(largest) != 1:
        return None, question, True
    pid, name = largest[0]
    rest = question[len(name):].strip().lstrip('，,：:').strip()
    if rest.startswith('的'):
        rest = rest[1:].strip()
    return pid, rest or _utterance(INTRO_TOPIC), False


def _need_groups(groups, tags):
    return [g for g in groups.values() if tags and tags.issubset(_tag_set(g[0].get('needs')))]


def _customer_tags(raw, groups):
    """Match the entire positive expression to labels, retaining all requirements."""
    if not raw or _NON_POSITIVE.search(raw):
        return frozenset()
    vocabulary = set().union(*(_tag_set(g[0].get('needs')) for g in groups.values()))
    if raw in vocabulary:
        return frozenset((raw,))
    parts = [_norm(t) for t in re.split(r'(?:并且|同时要|还有|以及|和|与|、|,|，)', raw)]
    return frozenset(parts) if parts and all(t in vocabulary for t in parts) else frozenset()


class AnswerRules:
    """Create a new selector for each call. No customer data is shared between instances."""

    def __init__(self, profile_needs=(), initial_product_id=None):
        self.profile_needs = _tag_set(profile_needs)
        self.initial_product_id = initial_product_id
        self.active = None
        self.stopped = None
        self.withdrawn = False
        self.last_needs = self.profile_needs
        self.asking_needs = False

    def _fallback(self, kind):
        self.active = None
        self.asking_needs = False
        return _fixed(kind, self.withdrawn)

    def _answer(self, row, prefix=''):
        if _REALTIME_STOCK.search(_norm(row['topic'])) or _REALTIME_STOCK.search(_norm(row['answer'])):
            return self._fallback('handoff')
        self.active = (row['product_id'], row['product_name'])
        self.asking_needs = False
        return {'kind': 'approved', 'row': dict(row), 'text': row['answer'], 'prefix': prefix}

    def _clarify_need(self, text, prefix=''):
        self.active = None
        self.asking_needs = True
        return {'kind': 'clarify', 'row': None, 'text': text, 'prefix': prefix}

    def _intro(self, group, prefix=''):
        intro = [r for r in group if r['topic'] == INTRO_TOPIC]
        if len(intro) != 1:
            return self._fallback('handoff')
        return self._answer(intro[0], prefix)

    def initial(self, rows):
        if self.stopped:
            return _fixed(self.stopped, self.withdrawn)
        try:
            groups = _product_groups(rows)
            if not groups:
                return self._fallback('handoff')
        except (TypeError, ValueError):
            return self._fallback('handoff')
        if self.initial_product_id in groups:
            return self._intro(groups[self.initial_product_id], GREETING)
        matched = _need_groups(groups, self.profile_needs)
        if len(matched) == 1:
            return self._intro(matched[0], GREETING)
        return self._clarify_need(ASK_NEED, GREETING)

    def reply(self, text, rows):
        question = _utterance(text or '')
        if _explicit_withdrawal(question):
            self.stopped = 'stop'
            self.withdrawn = True
            return self._fallback('stop')
        if self.stopped:
            return _fixed(self.stopped, self.withdrawn)
        decline = _decline_kind(question)
        if decline:
            self.stopped = decline
            return self._fallback(decline)
        if not question or len(question) > 120 or _REALTIME_STOCK.search(question):
            return self._fallback('handoff')
        try:
            groups = _product_groups(rows)
        except (TypeError, ValueError):
            return self._fallback('handoff')
        if not groups:
            return self._fallback('handoff')
        for prefix in ('请问一下', '我想问一下', '我想问', '请问'):
            if question.startswith(prefix):
                question = question[len(prefix):].lstrip(' ,，')
                break
        more = _PLUS_PREFIX.fullmatch(question)
        need = more or _NEED_PREFIX.fullmatch(question)
        bare = _customer_tags(question, groups) if self.asking_needs else frozenset()
        if (need or bare) and '?' not in _norm(text)[-2:]:
            wanted = _customer_tags(need[1].strip(), groups) if need else bare
            if wanted and more:
                wanted |= self.last_needs
            self.last_needs = wanted
            matches = _need_groups(groups, wanted)
            if len(matches) == 1:
                return self._intro(matches[0])
            return self._clarify_need(REFINE_NEED)
        if _UNSAFE.search(question):
            return self._fallback('handoff')
        pid, question, ambiguous = _product_reference(question, groups)
        if ambiguous:
            return self._fallback('clarify')
        if _MULTI.search(question):
            return self._fallback('handoff')
        if pid is None:
            if not self.active:
                return self._fallback('clarify')
            pid, last_name = self.active
            if pid not in groups or groups[pid][0]['product_name'] != last_name:
                return self._fallback('handoff')
        row = _match_topic(groups[pid], question)
        if row is None:
            return self._fallback('handoff')
        return self._answer(row)
