"""Version-pinned assistant profiles and local, evidence-based dialogue policies."""
from dataclasses import replace
import json
import re
import sqlite3

from backend.integrations import voices
from backend.dialogue.answer_rules import _utterance
from backend.dialogue.article_book import TOKEN, inspect_article
from backend.dialogue.article_dialogue import (
    ArticleDialogue, AMOUNT, CONDITION, DURATION_QUESTION, HANDOFF, PLACE_QUESTION,
    PRICE_QUESTION, RESTRICTED_PRICE, SCHEDULE_QUESTION, _LIVE_SUBJECTS, _passages, _scope_name,
)
from backend.storage.store import _now


OPS = ('assistant_save', 'assistant_preview')
# Template purpose is immutable. A new goal cannot turn a notice into a product pitch.
_TEMPLATES = {
    'product': ('产品顾问', 'product', '了解客户对产品的需求', ['投诉', '下单', '议价']),
    'appointment': ('预约专员', 'notice', '确认客户能否按预约时间到店', ['改约', '改期', '取消预约']),
    'follow_up': ('客户回访', 'notice', '了解客户对服务的满意度', ['投诉', '不满意', '要求回电']),
    'notification': ('通知专员', 'notice', '确认客户是否收到本次通知', ['信息有误', '不是本人']),
    'after_sales': ('售后助手', 'notice', '了解客户遇到的使用问题', ['投诉', '退款', '换货', '赔偿']),
}
_PROMPTS = {
    'product': '您最想了解产品的哪一方面？',
    'appointment': '您能按预约时间到店吗？',
    'follow_up': '您对这次服务还满意吗？',
    'notification': '您收到这条通知了吗？',
    'after_sales': '使用时遇到了什么问题？',
    'price': '您想了解哪一种价格？',
    'callback': '您希望工作人员再和您联系吗？',
}
_GREETINGS = {'concise': '您好，', 'warm': '您好，感谢您接听。', 'formal': '您好，打扰您了。'}
_SCHEMA = """CREATE TABLE IF NOT EXISTS assistant_profiles (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    revision INTEGER NOT NULL, settings TEXT NOT NULL, updated_at TEXT NOT NULL
)"""


def _text(value, label, limit):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit or not value.strip().isprintable():
        raise ValueError(f'{label}需填写 1 至 {limit} 个可见字符。')
    return value.strip()


def _id(value):
    if type(value) is not int or not 0 < value < 2**63:
        raise ValueError('助手、文章或版本标识无效。')
    return value


def _settings(template, goal, style, strategy, handoff, articles, dialogue_provider='', voice_id=''):
    if not isinstance(template, str) or template not in _TEMPLATES:
        raise ValueError('请选择助手模板。')
    if not isinstance(style, str) or style not in _GREETINGS or strategy not in ('direct', 'guided'):
        raise ValueError('请选择有效的表达风格和问答策略。')
    if dialogue_provider not in ('', 'ark', 'gemini_live'):
        raise ValueError('请选择有效的首选模型。')
    if not isinstance(voice_id, str) or (voice_id and voice_id not in voices.BY_ID):
        raise ValueError('请选择有效的首选音色。')
    if not isinstance(handoff, list) or len(handoff) > 12:
        raise ValueError('请填写至多 12 个转人工关键词。')
    terms = list(dict.fromkeys(_text(term, '转人工关键词', 24) for term in handoff))
    if any(not _utterance(term) for term in terms):
        raise ValueError('请填写实际的转人工关键词。')
    return dict(template=template, purpose=_TEMPLATES[template][1], goal=_text(goal, '任务目标', 300),
                style=style, strategy=strategy, handoff=terms, articles=articles,
                dialogue_provider=dialogue_provider, voice_id=voice_id)


class AssistantProfiles:
    def __init__(self, store, book):
        self.store, self.book = store, book
        with store._db(write=True) as db:
            db.execute(_SCHEMA)
            if db.execute('SELECT 1 FROM assistant_profiles LIMIT 1').fetchone() is None:
                for key, (name, _, goal, terms) in _TEMPLATES.items():
                    spec = _settings(key, goal, 'concise', 'guided', terms, [])
                    db.execute('INSERT INTO assistant_profiles(name,revision,settings,updated_at) VALUES(?,1,?,?)',
                               (name, json.dumps(spec, ensure_ascii=False), _now()))

    @staticmethod
    def _profile(row, versions):
        if row is None:
            raise ValueError('助手不存在，请刷新后重新选择。')
        spec = json.loads(row['settings'])
        spec.setdefault('dialogue_provider', '')
        spec.setdefault('voice_id', '')
        refs = spec['articles']
        return dict(id=row['id'], name=row['name'], revision=row['revision'], **spec,
                    article_ids=[r['id'] for r in refs],
                    stale=any(versions.get(r['id']) != r['version'] for r in refs))

    def list(self):
        with self.store._db() as db:
            versions = dict(db.execute('SELECT id,current_version FROM articles WHERE enabled=1'))
            return [self._profile(row, versions) for row in db.execute('SELECT * FROM assistant_profiles ORDER BY id')]

    def op_assistant_save(self, *, name, template, goal, style, strategy, handoff, articles,
                          assistant_id=None, expected_revision=None, dialogue_provider='', voice_id=''):
        name = _text(name, '助手名称', 40)
        if not isinstance(articles, list) or len(articles) > 20:
            raise ValueError('每位助手最多关联 20 篇文章。')
        refs = []
        spec = _settings(template, goal, style, strategy, handoff, refs, dialogue_provider, voice_id)
        with self.store._db(write=True) as db:
            seen = set()
            for ref in articles:
                if not isinstance(ref, dict):
                    raise ValueError('请选择文章及版本。')
                aid, version = _id(ref.get('id')), _id(ref.get('version'))
                if aid in seen:
                    raise ValueError('同一篇文章只能关联一次。')
                seen.add(aid)
                article = self.book._get(db, aid, version)
                if not article['enabled'] or article['purpose'] != spec['purpose']:
                    raise ValueError('文章已更新、停用或用途不符，请核对后重新选择。')
                if any(i['severity'] == 'error' for i in inspect_article(article['body'], article['purpose'])):
                    raise ValueError('请先核对关联文章《'+article['title']+'》中的缺项或冲突。')
                refs.append(dict(id=aid, version=version, title=article['title']))
            payload = json.dumps(spec, ensure_ascii=False)
            try:
                if assistant_id is None:
                    if expected_revision is not None:
                        raise ValueError('新助手不能指定旧版本。')
                    assistant_id = db.execute(
                        'INSERT INTO assistant_profiles(name,revision,settings,updated_at) VALUES(?,1,?,?)',
                        (name, payload, _now())).lastrowid
                elif not db.execute(
                    '''UPDATE assistant_profiles SET name=?,revision=revision+1,settings=?,updated_at=?
                       WHERE id=? AND revision=?''',
                    (name, payload, _now(), _id(assistant_id), _id(expected_revision))).rowcount:
                    raise ValueError('助手已更新，请重新打开后编辑。')
            except sqlite3.IntegrityError:
                raise ValueError('已有同名助手，请换个名称。') from None
            row = db.execute('SELECT * FROM assistant_profiles WHERE id=?', (assistant_id,)).fetchone()
            return self._profile(row, {r['id']:r['version'] for r in refs})

    def resolve(self, assistant_id, article_id):
        """Capture only versioned metadata. Neither bodies nor recipient fields enter the task digest."""
        with self.store._db() as db:
            db.execute('BEGIN')
            row = db.execute('SELECT * FROM assistant_profiles WHERE id=?', (_id(assistant_id),)).fetchone()
            if not row:
                raise ValueError('助手不存在，请刷新后重新选择。')
            ids = {_id(article_id), *(r['id'] for r in json.loads(row['settings'])['articles'])}
            current = db.execute(
                """SELECT a.id,a.current_version,v.purpose FROM articles a JOIN article_versions v
                ON v.article_id=a.id AND v.version=a.current_version WHERE a.enabled=1 AND a.id IN ("""
                + ','.join('?' for _ in ids) + ')', tuple(ids)).fetchall()
            versions = {r['id']:r['current_version'] for r in current}
            profile = self._profile(row, versions)
            if profile['stale']:
                raise ValueError('关联文章已更新或停用，请重新核对助手的知识库。')
            if article_id not in versions or any(r['purpose'] != profile['purpose'] for r in current):
                raise ValueError('请选择已启用且与助手用途一致的文章。')
            if profile['article_ids'] and article_id not in profile['article_ids']:
                raise ValueError('请选择已关联到该助手的主文章。')
            return dict(profile, article_id=article_id, article_version=versions[article_id])

    def current(self, profile):
        try:
            return self.resolve(profile['id'], profile['article_id']) == profile
        except (ValueError, KeyError, TypeError):
            return False

    def dialogue(self, article, params, profile, goal='', **kwargs):
        """Use the persisted profile and articles, never caller-supplied rules or bodies."""
        resolved = self.resolve(profile['id'], article['id'])
        if resolved != profile or article['version'] != resolved['article_version']:
            raise ValueError('助手或主文章已更新，请重新检查任务。')
        primary = self.book.get(article['id'], article['version'])
        references = []
        for ref in resolved['articles']:
            if ref['id'] == primary['id']:
                continue
            references.append(self.book.get(ref['id'], ref['version']))
        valid = kwargs.pop('is_current', lambda: True)
        if not isinstance(goal, str) or len(goal)>400 or '\0' in goal:
            raise ValueError('任务目标需在 400 个字符以内。')
        objective = goal.strip() or resolved['goal']
        return _AssistantDialogue(primary, params, resolved, objective, references,
                                  is_current=lambda: valid() and self.current(resolved), **kwargs)

    def op_assistant_preview(self, assistant_id, article_id, question='', params=None, goal='',
                             expected_revision=None, article_version=None, history=None):
        profile = self.resolve(assistant_id, article_id)
        if ((expected_revision is not None and _id(expected_revision) != profile['revision'])
                or (article_version is not None and _id(article_version) != profile['article_version'])):
            raise ValueError('助手或主文章已更新，请核对后重新预演。')
        article = self.book.get(article_id, profile['article_version'])
        params = {} if params is None else params
        if not isinstance(params, dict) or set(params) - set(article['fields']) or any(
                not isinstance(value, str) for value in params.values()):
            raise ValueError('请核对预演客户字段。')
        history = [] if history is None else history
        if not isinstance(history, list) or len(history) > 8:
            raise ValueError('单次预演最多保留 8 轮历史。')
        dialogue = self.dialogue(article, params, profile, goal)
        plan = dialogue.initial()
        for text in [*history, *([] if question == '' else [question])]:
            if plan['end'] or plan['kind'] == 'ack':
                raise ValueError('本次预演已结束，请重新开始。')
            plan = dialogue.reply(_text(text, '预演问题', 500))
        if not dialogue.authorize(plan, 'preview'):
            raise ValueError('助手或文章已更新，请重新预演。')
        return plan


def _source(article):
    return article['id'], article['title'], article['version']


def _objective(template, goal):
    # Operator notes are not instructions for the model or customer-facing text.
    if re.search(r'回电|回拨|再次联系', goal):
        return 'callback'
    if template == 'product':
        return 'price' if re.search(r'价格|报价|价位', goal) else 'product'
    for pattern, key in ((r'到店|赴约|预约时间', 'appointment'), (r'满意|服务体验', 'follow_up'),
                         (r'收悉|收到通知', 'notification'), (r'售后|使用问题', 'after_sales')):
        if re.search(pattern, goal):
            return key
    return template


class _AssistantDialogue(ArticleDialogue):
    def __init__(self, article, params, profile, goal, references, **kwargs):
        super().__init__(article, params, **kwargs)
        self.profile = profile
        self.objective = _objective(profile['template'], goal)
        self.guided = profile['strategy'] == 'guided'
        self.followed_up = False
        self.passages = [replace(p, source=_source(article)) for p in self.passages]
        self.by_number = {p.number:p for p in self.passages}
        # Keep supporting material outside the model's main article and the price index.
        self.references = [replace(p, source=_source(doc)) for doc in references for p in _passages(doc['body'])]

    def _make(self, kind, text, passages=(), question='', quote='', withdraw=False):
        if kind == 'intro':
            text = _GREETINGS[self.profile['style']] + text.removeprefix('您好，')
            if not self.notice_end:
                text = text.removesuffix('您想先了解哪方面？')
            if self.guided:
                text += _PROMPTS[self.objective]
            if len(text) > 2000:
                return super()._make('handoff', HANDOFF)
        return super()._make(kind, text, passages, question, quote, withdraw)

    def _needs_handoff(self, phrase):
        return (super()._needs_handoff(phrase) or any(_utterance(term) in phrase for term in self.profile['handoff'])
                or bool(re.search(r'直接下单|替我下单|办理退款|修改预约|取消预约|马上赔偿|保证效果', phrase)))

    def _respond(self, chosen, question, prefix='', kind='answer', phrasing=None):
        # Even when a model is available, only approved source text can provide factual claims.
        return super()._respond(chosen, question, prefix, kind, phrasing=None)

    def _guided_reply(self, question, phrase):
        if self.guided and not self.followed_up:
            followup = {
                'appointment': (('能到', '能到店', '可以到店', '会准时到'), '谢谢您确认。还需要核对其他信息吗？'),
                'follow_up': (('满意', '很满意', '还可以'), '谢谢您的反馈。有什么希望我们改进的地方吗？'),
                'after_sales': (('不会用', '用不了', '无法使用'), '您能说说是在哪一步遇到问题吗？'),
                'product': (('想了解', '有兴趣', '感兴趣'), '您想先了解使用方法还是价格？'),
                'callback': (('可以回电', '需要回电', '需要'), '您希望在什么时间接听回电？'),
            }.get(self.objective)
            if followup and phrase in followup[0]:
                self.followed_up = True
                return self._make('answer', followup[1], question=question)
        if not self.references:
            return None
        if any(pattern.search(phrase) for pattern in (
                PRICE_QUESTION, RESTRICTED_PRICE, DURATION_QUESTION, SCHEDULE_QUESTION, PLACE_QUESTION, AMOUNT)):
            return None
        subjects = [topic for topic in _LIVE_SUBJECTS if topic.search(phrase)]
        if not subjects:
            return None
        def matches(p):
            return all(topic.search(p.spoken) for topic in subjects)
        candidates = [p for p in self.references if matches(p)]
        if not candidates:
            return None
        # Do not pick between conflicting sources or omit the restrictions on a quote.
        if len(candidates) != 1 or any(matches(p) for p in self.passages):
            return self._make('handoff', HANDOFF, question=question)
        p = candidates[0]
        # Binding several articles authorizes lookup only. Supporting facts
        # must explicitly name the main article in their Markdown heading.
        if not p.section or _scope_name(p.section[1]) != _scope_name(self.article['title']):
            return self._make('handoff', HANDOFF, question=question)
        # The matching sentence can depend on eligibility in a separate line or heading.
        # Never detach that condition or copy fragments into the primary price policy.
        scoped = (other for other in self.references if other.source == p.source
                  and (not other.section or other.section == p.section))
        if (p.is_price() or p.header or p.raw.startswith('#') or TOKEN.search(p.raw)
                or any(CONDITION.search(other.spoken) for other in scoped)
                or PRICE_QUESTION.search(p.spoken) or RESTRICTED_PRICE.search(p.spoken)
                or re.search(r'承诺|保证|赔付|绝对|无条件|验证码|支付密码|折|优惠|退款|赔偿|收费|[¥￥$]', p.spoken)):
            return self._make('handoff', HANDOFF, question=question)
        return self._respond([p], question)
