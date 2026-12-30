from backend.integrations import gemini_live
from backend.simulation import sim_call
from backend.dialogue.article_dialogue import create_lookup
from backend.integrations import voices
from backend.app.validation import positive


class Rehearsal:
    def __init__(self, app):
        self.app = app

    def _sim_guard(self):
        app = self.app
        if app.closed: raise ValueError('工作台已关闭。')
        if app.active is not None or app.batch:
            raise ValueError('请先结束当前通话或停止无人值守，再使用模拟通话。')

    def _sim(self):
        app = self.app
        if app.sim is None:
            raise ValueError('请先发起一通模拟来电。')
        return app.sim

    def _sim_recognizer(self):
        app = self.app
        if app.sim_recognizer is None:
            from backend.integrations import local_asr
            app.sim_recognizer = local_asr.load_recognizer()
        return app.sim_recognizer

    def _sim_recognize(self, pcm):
        return self._sim_recognizer()(pcm)

    def op_sim_incoming(self, article_id, params=None, customer_name='', gemini_authorized=False):
        app = self.app
        self._sim_guard()
        if app.sim and app.sim.state!='ended':raise ValueError('请先结束当前模拟通话。')
        if type(gemini_authorized) is not bool:raise ValueError('请明确选择本次模拟授权。')
        article = app.articles.get(positive(article_id))
        if not article['enabled']:
            raise ValueError('请选择已启用的文章。')
        params = {} if params is None else params
        if not isinstance(params, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in params.items()):
            raise ValueError('模拟客户字段格式无效。')
        name = (customer_name or '').strip()
        if len(name) > 40:
            raise ValueError('模拟客户称呼请控制在 40 字以内。')
        live=app.config['dialogue_provider']=='gemini_live'
        session=None
        if gemini_authorized:
            if not live or app.demo_model:
                raise ValueError('请在正式工作台选择 Gemini 实时语音模式。')
            gemini_live.preflight(app.config['gemini_key'])
            session=gemini_live.SimulationSession(app.config['gemini_key'])
        key = '' if app.demo_model or live else app.config['ark_key']
        app.sim = sim_call.SimCall(
            article, params, customer_name=name, voice_id=voices.DEFAULT if live else app.voice_id,
            voice_provider='local' if live else app.voice_provider,
            voice_key='' if live else app.config['fish_key'], lookup=create_lookup(key) if key else None,
            live_session=session,recognize=self._sim_recognize, is_current=lambda: self._sim_article_current(article),
            log=app.db.log, notify=app.notify)
        app.db.log('call', f'模拟来电已创建：{article["title"]}')
        return app.sim.snapshot()

    def _sim_article_current(self, article):
        app = self.app
        try:
            latest = app.articles.get(article['id'])
        except Exception:
            return False
        return latest['enabled'] and latest['version'] == article['version']

    def op_sim_answer(self):
        self._sim_guard()
        return self._sim().answer()

    def op_sim_utter(self, text):
        self._sim_guard()
        return self._sim().utter(text)

    def op_sim_utter_audio(self, pcm, rate=sim_call.RATE):
        self._sim_guard()
        return self._sim().utter_audio(pcm, rate)

    def op_sim_playback(self, token, event):
        self._sim_guard()
        return self._sim().playback(token, event)

    def op_sim_hangup(self, side='agent'):
        self._sim_guard()
        return self._sim().hangup(side)

    def op_sim_state(self):
        app = self.app
        return app.sim.snapshot() if app.sim else None

    def op_sim_reset(self):
        app = self.app
        self._sim_guard()
        if app.sim and app.sim.state!='ended':app.sim.hangup()
        app.sim = None
        return True
