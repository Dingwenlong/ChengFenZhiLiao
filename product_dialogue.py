"""Bind one active call to its customer's profile and the live product catalog."""
from answer_rules import AnswerRules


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
