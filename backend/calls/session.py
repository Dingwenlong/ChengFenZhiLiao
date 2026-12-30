import threading
import time
import uuid
from backend.integrations import android_phone
from backend.integrations import gemini_live
from backend.calls import auto_calls
from backend.integrations.phone_watch import TelecomWatch
from backend.integrations import voices
from backend.integrations.media import Recorder, RecordingPublishError
from backend.app.validation import positive, safe_error
from backend.calls.authorization import post_consent_error


class CallSession:
    def __init__(self, app):
        self.app = app

    def _start_call(self,queue_id,mode,scope_checked,revision,expected_serial=None,expected_target=None,article_demo=False):
        app = self.app
        if app.demo_model and not article_demo: raise ValueError('模拟工作台仅接受本地手动模拟，已禁止真实拨号。')
        if mode not in ('manual','adb'): raise ValueError('请选择拨号方式。')
        queue_id=positive(queue_id)
        if app.active is not None: raise ValueError('已有进行中的通话，请先登记结果。')
        phone=android_phone.connected_phone(expected_serial) if mode=='adb' else None
        provider=app.config['dialogue_provider']
        transport='local' if provider=='gemini_live' else app.config['audio_transport']
        if mode!='manual' and transport=='rtc':
            app.conversation._rtc_media()  # validate credentials and budget before transmitting a dial request
        voice=voices.BY_ID[app.batch.voice_id if app.batch else app.voice_id]
        handset=None
        if phone:
            with app.db._db() as db:
                target=db.execute('SELECT c.phone FROM daily_queue q JOIN contacts c ON c.id=q.contact_id WHERE q.id=?',(queue_id,)).fetchone()
            if not target:raise ValueError('无有效的排期任务。')
            handset=auto_calls.Handset(TelecomWatch(phone,target['phone']))
            initial=handset.watch.arm()
            if initial.state=='ambiguous' or (expected_target and initial.state!='ready'):raise ValueError(initial.detail)
            if initial.state!='ready':handset=None
        cancellation = app.batch.cancel if app.batch else None
        if cancellation is not None and cancellation.is_set():raise ValueError('无人值守已停止。')
        identity=(('gemini_live','gemini_live',gemini_live.MODEL) if provider=='gemini_live' else
                  (voice.id,app.voice_provider,voices.reference(voice,app.voice_provider)))
        app.active = app.db.start_call(queue_id,scope_checked=scope_checked,revision=revision,
                    voice=identity, inference_provider=provider, audio_transport=transport,
                    expected_number=target['phone'] if phone else None,expected_target=expected_target,
                    cancellation=cancellation,article_demo=article_demo)
        app.serial = app.disposition = app.voice_phase = None
        call = app._current()
        if cancellation is not None and cancellation.is_set():
            app.tasks.abort_before_dispatch(app.active)
            app.active=None
            raise ValueError('批次已停止，未发送拨号请求。')
        try:
            if phone:
                app.serial=phone[1]  # The OS may accept a call before ADB reports failure.
                app.serial=android_phone.dial(phone,call['phone'])
                if handset:
                    handset.watch.dispatched()
                    app.handset=handset
                    threading.Thread(target=self._watch_phone,args=(app.active,handset),daemon=True).start()
            if mode!='manual':
                app.db.log('call','已提交系统拨号请求，请核实手机是否已拨出。',app.active,call['contact_id'])
        except Exception:
            # The OS might have accepted the call before reporting an error. Keep active for reconciliation.
            app.notify('changed','请核对手机通话状态，再登记实际拨号结果。')
            app.db.log('error','拨号请求未获确认，请检查手机状态。',app.active,call['contact_id'])
            raise
        return {'call_id':app.active,'phone':call['phone']}

    def _watch_phone(self,cid,h):
        app = self.app
        threading.Thread(target=self._watch_freshness,args=(cid,h),daemon=True).start()
        while not h.stop.is_set():
            try:
                observation=h.watch.poll()
            except Exception:
                from backend.integrations.phone_watch import Observation
                observation=Observation('unavailable','读取手机通话状态失败。')
            received=time.monotonic()
            with app.lock:
                if app.handset is not h or app.active!=cid or app.closed:return
                try:self._phone_update(cid,h,observation,received)
                except Exception:
                    h.state='unknown';h.unsafe=True;h.can_end=False;h.automation_interrupted=True
                    h.detail='手机状态登记失败，等待重新核对。'
                    self._quiesce_phone(cid,True)
                if h.state=='disconnected':return
            h.stop.wait(.65)

    def _watch_freshness(self,cid,h):
        app = self.app
        paused=False
        while not h.stop.wait(.25):
            with app.lock:
                if app.handset is not h or app.active!=cid or app.closed or h.state=='disconnected':return
                if h.fresh:paused=False
                elif not paused:
                    paused=True
                    h.automation_interrupted=True
                    self._quiesce_phone(cid,True)
                    app.notify('phone_state','手机状态未及时返回，已暂停本通音频。')
                self._check_release_timeout(h)
                h.poll_handoff(app,cid)

    def _check_release_timeout(self,h):
        # The ADB reader can stall after accepting the key. Expire the wait
        # independently, never infer disconnection or authorize a second key.
        if h.state=='disconnected':return
        expired=h.pending and time.monotonic()-h.requested_at>=auto_calls.Batch.release_timeout
        if expired:
            h.pending=False
            h.release_uncertain=True
            h.automation_interrupted=True
            h.handoff_deadline=0.
            h.handoff_releasing=False
        if h.release_uncertain:
            h.detail='手机尚未确认上次挂机，请在手机上核对。'
            h.can_end=False
        if expired:
            self.app.notify('handoff','未收到挂机回执，请在手机上核实本通并手动登记结果。')

    def _quiesce_phone(self,cid,handoff):
        app = self.app
        try:app.conversation.op_bot_stop()
        except Exception:app.notify('status','AI 会话停止时发生错误，请核对音频设备。')
        try:self.op_record_stop()
        except Exception:app.notify('status','本通录音停止时发生错误，请核对录音档案。')
        if handoff:app.voice_phase='handoff'

    def _phone_update(self,cid,h,observation,received=None):
        app = self.app
        previous=(h.state,h.unsafe,h.can_end,h.detail,h.pending,h.transition)
        state=observation.state
        h.state={'ended':'disconnected','waiting':'unknown','dialing':'dialing','active':'active'}.get(state,'unknown')
        h.transition=state=='disconnecting' or (state=='waiting' and bool(observation.binding))
        h.unsafe=state not in ('ended','waiting','dialing','active','disconnecting')
        if previous[0]!=h.state or previous[-1]!=h.transition:h.changed=time.monotonic()
        h.detail=observation.detail;h.can_end=observation.can_hang_up
        h.observed=time.monotonic() if received is None else received
        h.bound|=bool(observation.binding)
        if h.unsafe or not h.fresh:h.automation_interrupted=True
        if h.state!='disconnected' and not h.fresh:
            h.state='unknown';h.unsafe=True;h.can_end=False;h.detail='手机状态已过时，等待重新核对。'
        self._check_release_timeout(h)
        if previous[0]!=h.state:
            app.db.mark_phone(cid,h.state,'local_request' if h.requested_at else 'unknown')
        if h.state=='disconnected':
            h.pending=False;h.can_end=False
            self._quiesce_phone(cid,False)
            app.db.log('call','手机已确认本通断开。',cid)
            h.finish_handoff(app,cid)
        elif not h.live and (app.bot or app.rec):
            self._quiesce_phone(cid,True)
        if h.release_on_bind and h.hangup_available:
            h.release_on_bind=False
            try:self._hangup(cid)
            except (RuntimeError,ValueError):app.notify('status','无法确认挂机，请在手机上核对。')
        if previous!=(h.state,h.unsafe,h.can_end,h.detail,h.pending,h.transition):
            app.notify('phone_state',h.detail)

    def _check_phone_live(self):
        app = self.app
        h=app.handset
        if h and not h.live:
            raise ValueError('手机已断开、正在挂机或本通状态待核实。')

    def _hangup(self,cid,expected_state=None):
        app = self.app
        if positive(cid)!=app.active or not app.handset:raise ValueError('请在绑定本通的安卓手机上核对并挂机。')
        h=app.handset
        if h.pending:return True
        if not h.hangup_available:raise ValueError('无法核实唯一的目标通话，请在手机上结束。')
        try:
            if h.watch.hang_up(expected_state) is False:return False
        finally:
            if h.watch.hangup_sent:
                h.pending=True;h.requested_at=time.monotonic()
                self._quiesce_phone(cid,False)
        app.notify('phone_state','已向手机请求挂机，等待断开回报。')
        return True

    def op_hangup_call(self,call_id):
        app = self.app
        if positive(call_id)!=app.active:raise ValueError('当前通话已切换。')
        if app.batch:app.batch.cancel.set();app.batch.message('坐席已停止批次，正在结束当前电话')
        if app.handset:app.handset.handoff_deadline=0.
        return self._hangup(call_id)

    def op_mark_dialed(self):
        app = self.app
        self._check_phone_live()
        app.db.mark_call(app._current()['id'])
        return True

    def op_mark_connected(self):
        app = self.app
        self._check_phone_live()
        if app.handset and app.handset.state=='dialing':raise ValueError('手机仍在拨号，请等待状态更新。')
        app.db.mark_call(app._current()['id'],connected=True)
        return True

    def op_consent(self,article_authorized=False,fish_authorized=False,rtc_authorized=False,ark_analysis_authorized=False,gemini_authorized=False):
        return self._grant_consent(article_authorized,fish_authorized,rtc_authorized,ark_analysis_authorized,gemini_authorized=gemini_authorized)

    def _grant_consent(self,article_authorized,fish_authorized,rtc_authorized,ark_analysis_authorized,verbal=None,gemini_authorized=False):
        app = self.app
        self._check_phone_live()
        if app.handset and app.handset.state=='dialing':raise ValueError('请等待手机接通。')
        call=app._current()
        if not all(type(v) is bool for v in (article_authorized,fish_authorized,rtc_authorized,ark_analysis_authorized,gemini_authorized)):raise ValueError('请明确确认本次授权。')
        app.db.set_recording_consent(call['id'],article_authorized=article_authorized,fish_authorized=fish_authorized,
                                      rtc_authorized=rtc_authorized,ark_analysis_authorized=ark_analysis_authorized,
                                      gemini_authorized=gemini_authorized,verbal=verbal)
        if verbal:
            app.db.log('permission','本机已取得本通明确口头同意。',call['id'],call['contact_id'])
            return True
        if ark_analysis_authorized and not call['ark_analysis_consent_at']:
            app.db.log('permission','坐席已登记本通转写文字由火山方舟提取要点的授权。',call['id'],call['contact_id'])
        if rtc_authorized and not call['rtc_consent_at']:
            app.db.log('permission','坐席已登记本通使用火山 RTC 传输双方语音的授权。',call['id'],call['contact_id'])
        if fish_authorized and call['voice_provider']=='fish' and not call['fish_consent_at']:
            app.db.log('permission','坐席已登记本通播报文字交由 Fish Audio 合成的授权。',call['id'],call['contact_id'])
        if article_authorized and not call['article_authorized']:
            name='火山方舟 DeepSeek-V4.1-Flash'
            if gemini_authorized:name='Google Gemini 4 Live（含原始来话音频）'
            if app.demo_model=='fixture':name='离线模拟模型'
            app.db.log('permission',f'坐席已登记本通必要问句与文章段落交由 {name} 处理的授权。',call['id'],call['contact_id'])
        if not call['recording_consent']:
            message='已登记本机模拟通话同意。' if app.demo_model else '坐席已登记本通 AI、录音及云处理同意。'
            app.db.log('permission',message,call['id'],call['contact_id'])
        return True

    def op_revoke(self):
        app = self.app
        return self._revoke_call(app._current())

    def _revoke_call(self,call):
        app = self.app
        active=app.active==call['id']
        try:
            if active:
                if app.batch:app.batch.end_reason='客户撤回本通同意。'
                try:app.conversation.op_bot_stop()
                finally:self.op_record_stop()
        finally:
            app.db.revoke_recording_consent(call['id'],include_ended=not active,queue_unlink=True)
            app.db.log('permission','本次处理授权已撤回。',call['id'],call['contact_id'])
            app.history._unlink_pending(call['id'])
        return True

    def op_record_start(self):
        app = self.app
        self._check_phone_live()
        if app.demo_model: raise ValueError('演示库使用模拟文本，录音保持关闭。')
        call=app._current()
        if call['automated_record']==0:raise ValueError('本通口头授权范围未包括录音。')
        if not app.db.can_stream(call['id'],call['contact_id']): raise ValueError('请先核对营销许可并登记本次录音及云处理同意。')
        if app.rec or call['recording']: raise ValueError('本通正在录音或已保存录音。')
        a,b=app.config['caller_device'],app.config['agent_device']
        if not a or not b or a==b: raise ValueError('请选择两条不同的来话与答复录音端点。')
        rec=Recorder(app.record_dir/f"{call['id']}-{uuid.uuid4().hex}.wav",a,b);rec.start();app.rec=rec
        app.db.log('recording','已启动双轨录音。',call['id'],call['contact_id'])
        return True

    def op_record_stop(self):
        app = self.app
        if not app.rec: return None
        rec,app.rec=app.rec,None
        try:path=rec.stop()
        except RecordingPublishError as exc:
            # The WAV has passed validation. Keep it reachable for playback,
            # explicit deletion and any subsequent withdrawal of consent.
            path=exc.path
        app.db.attach_recording(app.active,path)
        app.db.log('recording','录音已结束并保存。',app.active,app._current()['contact_id'])
        return str(path)

    def op_finish(self,outcome,auto_analyze=None,hangup_adb=False,converted=False,connected=None,notice_result=None,phone_end_checked=False):
        app = self.app
        call=app._current();ident=call['id']
        h=app.handset
        if type(phone_end_checked) is not bool:raise ValueError('请核对本次手机通话是否结束。')
        if hangup_adb and app.serial and call['phone_ended_at'] is None:
            self._hangup(ident)
            raise ValueError('已请求挂断，请在手机回报断开后登记结果。')
        if app.serial and not call['phone_ended_at']:
            if app.batch or not phone_end_checked or (h and (h.pending or not h.review)):
                raise ValueError('请先挂断当前手机通话，等待手机确认断开后保存。')
            # A held or substituted call can be hidden by an unsupported watcher.
            # A valid current roster always takes precedence over the seat's check.
            try:phone=android_phone.connected_phone(app.serial)
            except (ValueError,RuntimeError,OSError):phone=None
            if phone and TelecomWatch(phone,call['phone']).arm().state=='ambiguous':
                raise ValueError('手机仍有通话或待处理呼叫，请结束后再登记。')
        outcome=app.disposition or outcome
        answered=app.db.check_result(call,outcome,converted,connected)
        app.db.check_notice_result(call,notice_result,answered)
        app.conversation.op_bot_stop()
        recording_error=None
        try:
            self.op_record_stop()
        except Exception as exc:
            recording_error=safe_error(exc)
        app.db.finish_call(ident,outcome,converted,connected,notice_result)
        if h:h.stop.set()
        app.handset=None
        app.active=app.serial=app.disposition=None
        if not app.batch:
            task=app.tasks.for_queue(call['queue_id'])
            if task:
                app.tasks.settle(task['id'],'已登记当前通话，剩余名单请重新检查。')
        if recording_error:
            app.db.log('error','通话已保存，录音保存失败。',ident,call['contact_id'])
            app.notify('error','通话已保存，录音保存失败。'+recording_error)
        call=app.db.get_call(ident)
        if app.pending_consent_review==ident:
            app.pending_consent_review=None
            return True
        if (app.config['auto_analyze'] if auto_analyze is None else auto_analyze) and call['recording']:
            if ident in app.post_reviews:
                app.post_reviews[ident]=True
            elif not post_consent_error(call,'both'):
                app.history._auto_post(ident)
        return True
