import json
import threading
import time
from backend.integrations import gemini_live
from backend.dialogue.article_dialogue import create_lookup
from backend.tasks.eligibility import current_task
from backend.integrations import volc_rtc
from backend.dialogue.answer_rules import _decline_kind, _explicit_withdrawal, _utterance, needs_consent_review
from backend.integrations.guided_voice import GuidedAgent
from backend.integrations import voices
from backend.app.validation import positive
from backend.calls.authorization import _POST_REVIEW_PENDING


VOICE_EVENTS = {
    'listening':('listening','正在监听本次已授权的客户音轨。'),
    'recognizing':('thinking','收到客户语音，正在识别。'),
    'synthesizing':('thinking','已选定答复，正在合成声音。'),
    'speaking':('speaking','已开始向配置的回话设备播放答复。'),
    'interrupted':('listening','客户插话，本轮答复已中止。'),
}


class Conversation:
    def __init__(self, app):
        self.app = app

    def _rtc_media(self):
        app = self.app
        app_id=app.config['rtc_app_id']
        media=volc_rtc.RtcMedia(app.db,app_id,app.config['rtc_app_key'],app.config['rtc_budget'],
                                lambda msg:app.notify('rtc_media',msg))
        if volc_rtc.usage(app.db,app_id)+2>app.config['rtc_budget']:raise ValueError('本机的 RTC 免费分钟预算不足。')
        return media

    def op_bot_start(self,mode='article'):
        app = self.app
        if app.handset and app.handset.handoff_deadline:
            raise ValueError('请先确认接管通话。')
        if app.stopping_voice_thread and app.stopping_voice_thread.is_alive():
            raise ValueError('上一次 AI 会话正在释放音频设备，请稍后再试。')
        app.stopping_voice_thread=None
        app.line._check_phone_live()
        app.devices.verify_audio_endpoints()
        call=app._current(); cid=call['contact_id']; ident=call['id']
        notice=call['purpose']=='notice'
        if mode!='article' or not call.get('article_id'):
            raise ValueError('请选择文章通话。')
        confirmed=call['seat_confirmed_connection_at'] or call['phone_connected_at']
        if not confirmed or not call['article_authorized']:
            raise ValueError('请先确认接通，并登记本通文章问答授权。')
        if not app.db.can_stream(ident,cid): raise ValueError('请先核对营销许可并登记本次 AI 与云处理同意。')
        live=call['inference_provider']=='gemini_live'
        if call['automated_post']==_POST_REVIEW_PENDING:
            raise ValueError('本通仍需核实客户的处理意愿，请人工接手。')
        if live:
            if app.demo_model or not call['gemini_consent_at'] or call['audio_transport']!='local':
                raise ValueError('请核对本通 Google Gemini 语音授权和本机音频端点。')
            gemini_live.preflight(app.config['gemini_key'])
        rtc=None
        if call['audio_transport']=='rtc':
            if app.demo_model or not call['rtc_consent_at']:
                raise ValueError('请确认电话接通，并取得本通将双方语音交由火山 RTC 实时传输的授权。')
            rtc=self._rtc_media()
        if call['voice_provider']=='fish':
            if not call['fish_consent_at']:raise ValueError('请先登记本通使用 Fish Audio 合成播报文字的授权。')
            if not app.config['fish_key']:raise ValueError('请在设备设置中填写 Fish Audio API Key。')
        if app.dialogue or (app.bot and app.bot.running):raise ValueError('当前 AI 已启动。')
        token=object()
        with app.db._db() as db:
            row=db.execute('SELECT params_json,article_basis FROM daily_queue WHERE id=?',(call['queue_id'],)).fetchone()
        def permitted():
            if app.active!=ident or app.voice_token is not token:return False
            if live and app.batch and app.batch.cancel.is_set():return False
            with app.db._db() as db:
                auth=db.execute("""SELECT inference_provider,gemini_consent_at FROM calls WHERE id=? AND outcome='active' AND phone_ended_at IS NULL
                    AND recording_consent=1 AND article_consent_at IS NOT NULL""",(ident,)).fetchone()
                return bool(auth and auth['inference_provider']==call['inference_provider']
                            and (not live or auth['gemini_consent_at'])
                            and current_task(db,call['queue_id'],row['article_basis']))
        lookup=None if live or app.demo_model=='fixture' else create_lookup(app.config['ark_key'])
        task=app.tasks.for_queue(call['queue_id'])
        dialogue=app.tasks.dialogue(task,app.articles.get(call['article_id'],call['article_version']),json.loads(row['params_json']),
                customer_name=call['name'],is_current=permitted,lookup=lookup,
                record=lambda event,plan:app.article_runs.record(ident,event,plan))
        app.voice_token=token
        app.dialogue=dialogue
        if app.demo_model:
            try:
                plan=dialogue.initial()
                if not dialogue.authorize(plan,'preview'):raise ValueError('文章或授权已变化。')
            except Exception:
                self.op_bot_stop()
                raise
            app.voice_phase='listening'
            return dict(mode='article',phase='listening',plan=plan)
        def phase_change(key):
            with app.lock:
                if app.active!=ident or app.voice_token is not token: return
                if app.batch:app.batch.last_activity=time.monotonic()
                phase, message=VOICE_EVENTS[key]
                app.voice_phase=phase
                app.db.log('voice',message,ident,cid)
                app.notify('activity',message)
        def handoff(reason):
            with app.lock:
                if app.active!=ident or app.voice_token is not token: return
                if app.batch and not app.batch.end_reason:app.batch.keep_line=True
                self._end_dialogue()
                app.voice_phase='handoff'
                app.db.log('handoff','AI 会话已停止，请人工接手。',ident,cid)
                app.notify('handoff',reason)
        def declined():
            with app.lock:
                app.db.set_permission(cid,'blocked','当次通话明确要求停止后续营销')
                if app.active==ident:
                    if app.batch:app.batch.end_reason='客户要求停止后续联系。'
                    app.disposition='declined'
                app.notify('changed','已记录拒绝后续营销。')
        def disconnected():
            if watched:return watched.state=='disconnected' or watched.transition
            with app.lock:
                return app.active!=ident and bool(app.db.get_call(ident)['ended_at'])
        def captured_request(text):
            phrase=_utterance(text)
            opt_out=_decline_kind(phrase)=='opt_out'
            withdraw=_explicit_withdrawal(phrase)
            review=needs_consent_review(phrase)
            if not (opt_out or withdraw or review):return False
            with app.lock:
                if app.closed:return True
                # A stopped worker can still own words captured before the stop.
                # Only its original call is eligible for revocation.
                if not disconnected() and app.active!=ident:return True
                if review:
                    if app.active==ident:
                        app.pending_consent_review=ident
                        if app.batch:
                            app.batch.cancel.set()
                            if watched:watched.offer_handoff(app,ident)
                        app.line._quiesce_phone(ident,True)
                        app.db.log('permission','疑似停联或撤回请求，已暂停自动处理，等待人工核对。',ident,cid)
                        app.notify('handoff','疑似停联或撤回请求。请人工核实意愿，按实际情况登记停联或撤回同意。')
                    return True
                if opt_out:declined()
                if withdraw:
                    app.line._revoke_call(app.db.get_call(ident))
                    app.notify('changed','客户撤回处理同意，已停止采集。')
            return True
        def reply(text,paragraph_ids=None):
            result=dialogue.live_reply(text,paragraph_ids or []) if live else dialogue.reply(text)
            with app.lock:
                if app.batch and app.active==ident and app.voice_token is token:
                    app.batch.last_activity=time.monotonic()
                    kind=result.get('kind')
                    if kind=='handoff':app.batch.keep_line=True
                    if kind in ('ack','stop','opt_out'):
                        result={**result,'end':True}
            if notice and result['kind']=='ack':app.notify('changed','客户给出收悉答复，请坐席核实。')
            if result.get('withdraw'):
                with app.lock:
                    if app.active==ident and app.voice_token is token:
                        app.line.op_revoke();app.notify('changed','客户撤回处理同意，已停止采集。')
                raise RuntimeError('客户撤回处理同意。')
            return result
        def status(message):
            with app.lock:
                if app.active==ident and app.voice_token is token:app.notify('status',message)
        def notice_played(plan):
            with app.lock:
                if app.active!=ident or app.voice_token is not token:return
                if app.batch and plan.get('kind') in ('ack','stop'):
                    app.batch.end_reason='客户已给出收悉原话，待复核。' if plan['kind']=='ack' else '客户要求结束本通。'
                dialogue.completed(plan)
        def render_voice(plan,rate):
            with app.lock:
                if app.active!=ident or app.voice_token is not token or not dialogue.still_current(plan):
                    raise ValueError('通话、授权或审核话术已变化，合成已停止。')
                current=app._current()
                if current['voice_provider']=='fish' and not current['fish_consent_at']:
                    raise ValueError('本通 Fish Audio 授权已撤回。')
                key=app.config['fish_key']
            return voices.synthesize(plan['text'],rate,call['voice_id'],call['voice_provider'],key)

        watched=app.handset
        def can_process():
            if watched and (watched.stop.is_set() or not watched.live or (app.batch and watched.automation_interrupted)):
                return False
            return dialogue.can_process() and (rtc is None or bool(app.db.get_call(ident)['rtc_consent_at']))

        options=(dict(api_key=app.config['gemini_key'],paragraphs=dialogue._payload('')['paragraphs'])
                 if live else dict(key=app.config['key'],workspace_id=app.config['workspace_id'],
                                   render_voice=render_voice,asr_provider=app.config['asr_provider'],rtc=rtc))
        # Both engines may still be recognizing a final request after hangup.
        # NULL is a seat-confirmed grant, 0 already forbids all post-processing.
        review_post=call['automated_post']!=0
        if review_post:
            options['on_review']=lambda clear:app.history._complete_post_review(ident,call['automated_post'],clear)
        agent=gemini_live.GeminiAgent if live else GuidedAgent
        bot=agent(app.config['input_id'],app.config['output_id'],status,**options,
                        get_initial=dialogue.initial,get_reply=reply,
                        can_process=can_process,authorize=dialogue.authorize,still_current=dialogue.still_current,
                        on_decline=declined,on_handoff=handoff,on_phase=phase_change,
                        on_played=notice_played,
                        on_interrupted=dialogue.interrupted,
                        on_captured_request=captured_request,disconnected=disconnected)
        app.voice_token=token;app.rtc_session=rtc
        try:
            if review_post:
                with app.db._db(write=True) as db:
                    db.execute('UPDATE calls SET automated_post=? WHERE id=?',(_POST_REVIEW_PENDING,ident))
                app.post_reviews[ident]=False
            bot.start()
        except Exception:
            if review_post:app.history._complete_post_review(ident,call['automated_post'],True)
            app.voice_token=app.rtc_session=None
            self._end_dialogue()
            app.db.log('error','AI 会话未能启动，请核对设备与配置。',ident,cid)
            raise
        app.bot=bot
        app.voice_phase='thinking'
        app.db.log('voice','AI 会话已启动，正在准备开场。',ident,cid)
        return True

    def _end_dialogue(self):
        app = self.app
        if app.dialogue:
            app.dialogue.interrupted()
            app.dialogue = None

    def op_handoff(self):
        app = self.app
        h=app.handset
        if h and (h.handoff_releasing or h.pending or h.state=='disconnected'):
            raise ValueError('本通正在结束或已经断开，无法接管。')
        if h and h.handoff_deadline:
            if not h.handoff_remaining or not h.live or h.automation_interrupted:
                raise ValueError('接管窗口已结束或线路待核实，请查看手机状态。')
            h.handoff_deadline=0.
        if app.batch:
            app.batch.cancel.set();app.batch.message('坐席接手，本批已暂停')
        call=app._current()
        self.op_bot_stop();app.voice_phase='handoff'
        app.db.log('handoff','已转给本机坐席，原客户通话保持进行中，请人工接管音频。',call['id'],call['contact_id'])
        app.notify('handoff','请接管原通话。独立电话会商需另一路服务。')
        return True

    def op_article_demo_turn(self,call_id,text):
        app = self.app
        with app.lock:
            if app.closed or positive(call_id)!=app.active or not app.demo_model or not app.dialogue or app.demo_pending:raise ValueError('请在模拟工作台先开始文章对话，并等待上一轮完成。')
            if not isinstance(text,str) or not text.strip() or len(text)>500:raise ValueError('请填写简短的虚构客户问题。')
            dialogue=app.dialogue; ident=call_id
            app.demo_pending=True;app.voice_phase='thinking';app.notify('activity','正在核对文章原文。')
        try:
            plan=dialogue.reply(text)
            with app.lock:
                if dialogue is not app.dialogue or not dialogue.still_current(plan):
                    raise ValueError('文章对话已停止或本通依据已变化。')
                contact_id=app._current()['contact_id']
                if not plan.get('withdraw'):
                    if not dialogue.authorize(plan,'preview'):
                        raise ValueError('本通授权已结束。')
                    app.db.log('voice','已记录本轮文本演示结果。',ident,contact_id)
                if plan.get('declined'):
                    app.db.set_permission(contact_id,'blocked','模拟客户要求停止联系')
                    app.disposition='declined'
                if plan.get('withdraw'):
                    app.line.op_revoke()
                    app.voice_phase='handoff'
                elif plan.get('end'):
                    self.op_handoff()
                else:
                    app.voice_phase='listening'
                app.notify('changed','本轮文本演示已结束。')
                return {'mode':'article','phase':app.voice_phase,'plan':plan}
        except Exception:
            with app.lock:
                if app.dialogue is dialogue:self.op_handoff()
            raise
        finally:
            with app.lock:app.demo_pending=False

    def op_bot_stop(self):
        app = self.app
        app.rtc_session=None
        app.voice_token=app.voice_phase=None
        bot,app.bot=app.bot,None
        try:
            if bot:
                worker=bot.thread
                app.stopping_voice_thread=worker
                bot.stop()
                # A callback can stop its own session. Other callbacks can be
                # waiting for the service lock held by this RPC.
                if worker and worker is not threading.current_thread():
                    worker.join(timeout=.25)
        finally:
            self._end_dialogue()
        if bot:
            app.db.log('voice','已停止本通 AI。',app.active)
        return True
