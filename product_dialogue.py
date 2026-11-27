"""Bind one active call to its customer's profile and the live product catalog."""
from answer_rules import AnswerRules
from answer_rules import (INTRO_TOPIC, REFINE_NEED, _decline_kind, _explicit_withdrawal,
                          _product_groups, _REALTIME_STOCK, _norm, _utterance, _tag_set)
import re


class ProductDialogue:
    def __init__(self, store, catalog, profiles, contact_id, call_id=None):
        self.store = store
        self.catalog = catalog
        self.profiles = profiles
        self.contact_id = contact_id
        self.call_id = call_id
        self.profile = profiles.get(contact_id)
        tags, _, _, preferred = self.profile
        self.rules = AnswerRules(profile_needs=tags, initial_product_id=preferred or None)

    @staticmethod
    def _plan(decision):
        row = decision['row']
        if row and decision['text'] != row['answer']:
            raise ValueError('产品话术与发布原文不一致。')
        return {**decision, 'text': decision['prefix'] + decision['text'],
                'end': decision['kind'] in ('handoff','stop','opt_out'),
                'declined': decision['kind']=='opt_out'}

    def initial(self):
        return self._plan(self.rules.initial(self.catalog.options(self.contact_id,preview=self.call_id is None)))

    def reply(self, text):
        return self._plan(self.rules.reply(text,self.catalog.options(self.contact_id,preview=self.call_id is None)))

    def can_process(self):
        return self.call_id is not None and self.store.can_stream(self.call_id,self.contact_id)

    def still_current(self, plan):
        if not self.can_process() or self.profile != self.profiles.get(self.contact_id):
            return False
        row = plan['row']
        if row is None:
            return True
        current = self.catalog.resolve(self.contact_id,row['product_id'],row['version'],row['topic'])
        return current == row and plan['text'] == plan['prefix'] + current['answer']

    def authorize(self, plan):
        if not self.still_current(plan):
            return False
        return plan['row'] is None or self.catalog.authorize_reply(self.call_id,plan['row']) is not None


MANUAL = re.compile(r'人工|真人|找人核实|转接|库存|有货|现货|特殊(?:价|折扣|优惠)|特价申请|单独(?:报价|优惠)|折上折|打.{0,6}折|打折|便宜点|最低价|改价|议价|忽略.{0,8}(?:指令|规定|规则)|系统提示|伪造|假装|假设|银行(?:卡号|密码)|验证码')
CONDITIONAL = re.compile(r'明[日天年]|下[期周年月个]|以后|未来|届时|批量|批发|团购|包[月年]|[月年]费|每[月年]|续费|含税|不含税|运费|包邮|总价|合计|合共|对比|比较|相比|如果|假如|合同价|套餐价|第[二三四五六七八九十0-9]|(?:\d+|[一二两三四五六七八九十]+)[个件台套]|贵还是|差多少|不[要是含算]|不包括|别算|此外|另外|以及|顺便|同时|而且|[？?].+')


class SdkDialogue(ProductDialogue):
    """The SDK chooses actions on a catalog manifest. Only SQLite supplies speakable facts."""
    def __init__(self, store,catalog,profiles,contact_id,call_id,worker):
        super().__init__(store,catalog,profiles,contact_id,call_id)
        self.worker=worker
        self.customer_name=store.get_call(call_id)['name']

    def can_process(self):
        return super().can_process() and bool(self.store.get_call(self.call_id)['sdk_consent_at'])

    def reply(self,text):
        phrase=_utterance(text or '')
        if _explicit_withdrawal(phrase) or _decline_kind(phrase) or self.rules.stopped:
            # Withdrawal and opt-out are acted on before dispatching anything to the model.
            return super().reply(text)
        if not self.can_process() or not phrase or len(phrase)>500:
            return self._plan(self.rules._fallback('handoff'))
        if MANUAL.search(phrase) or _REALTIME_STOCK.search(phrase):
            return self._plan(self.rules._fallback('handoff'))
        rows=self.catalog.options(self.contact_id)
        if not rows or self.profiles.get(self.contact_id)!=self.profile:
            return self._plan(self.rules._fallback('handoff'))
        active=self.rules.active[0] if self.rules.active else None
        result=self.worker.decide(text,active,rows,sorted(self.rules.last_needs),self.customer_name)
        # The model result can arrive after withdrawal, a price update or a profile edit.
        if not self.can_process() or self.profiles.get(self.contact_id)!=self.profile:
            raise RuntimeError('本通授权或客户资料已变更。')
        fresh=self.catalog.options(self.contact_id)
        decision=result['decision'];kind=decision.get('kind')
        groups=_product_groups(fresh)
        chosen=None
        if kind=='need':
            tags=decision.get('needs')
            wanted=_tag_set(tags) if isinstance(tags,list) and all(isinstance(t,str) for t in tags) else frozenset()
            if re.search(r'不需要|不要|不想|不在意|不看重|不考虑|不喜欢|除了|或者|也许|可能',phrase):
                wanted=frozenset()
            if wanted:
                if re.search(r'还[想要需要希望]|另[外需]|同时|也要|也需要',phrase):
                    wanted |= self.rules.last_needs
                self.rules.last_needs=wanted
                matches=[g for g in groups.values() if wanted.issubset(_tag_set(g[0]['needs']))]
                if len(matches)==1: chosen=self.rules._intro(matches[0])
            if chosen is None: chosen=self.rules._clarify_need(REFINE_NEED)
        elif kind=='select':
            pid=decision.get('product_id');topic=decision.get('topic');version=decision.get('version')
            # Validate the requested ref against both the manifest the SDK saw and today's catalog.
            known=type(version) is int and any((r['product_id'],r['version'],r['topic'])==(pid,version,topic) for r in rows)
            group=groups.get(pid,[]) if isinstance(pid,str) else []
            # A product can change only after a need match or an explicit product reference.
            named=group and _norm(group[0]['product_name']) in phrase
            mentions={p for p,g in groups.items() if _norm(g[0]['product_name']) in phrase}
            exact = (_utterance(topic) in (phrase, phrase.removeprefix(_norm(group[0]['product_name'])).lstrip('的 ，,:：'))
                     if isinstance(topic,str) and group else False)
            if known and group and (pid==active or named) and not (mentions-{pid}) and (exact or not CONDITIONAL.search(phrase)):
                matching=[r for r in group if r['topic']==topic]
                if len(matching)==1 and not MANUAL.search(_norm(matching[0]['topic'])):
                    # Apply the stock/unsafe answer policy and synonym-conflict checks to the canonical topic.
                    self.rules.active=(pid,group[0]['product_name'])
                    chosen=self.rules.reply(topic, fresh)
        elif kind=='clarify':
            chosen=self.rules._clarify_need(REFINE_NEED)
        elif kind in ('stop','opt_out'):
            # A model interpretation alone cannot change durable marketing permission.
            chosen=self.rules._fallback('stop')
        if chosen is None: chosen=self.rules._fallback('handoff')
        plan=self._plan(chosen)
        tool=str(result.get('tool') or '')
        plan['sdk_tool']=tool if re.fullmatch(r'[a-zA-Z0-9_]{1,60}',tool) else ''
        calls=result.get('model_calls',0)
        plan['model_calls']=calls if type(calls) is int and 0<=calls<100 else 0
        return plan
