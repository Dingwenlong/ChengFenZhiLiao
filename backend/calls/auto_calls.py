"""One explicitly started, finite batch of today's already authorized phone tasks."""
import threading
import time
from math import ceil
from datetime import date

from backend.calls import unattended_consent
from backend.integrations import voices


HANDOFF_TIMEOUT=20


class Handset:
    def __init__(self,watch):
        self.watch=watch
        self.stop=threading.Event()
        self.state='unknown'
        self.unsafe=False
        self.transition=False
        self.detail=''
        self.can_end=False
        self.pending=False
        self.requested_at=0.
        self.release_on_bind=False
        self.changed=time.monotonic()
        self.observed=self.changed
        self.bound=False
        self.release_uncertain=False
        self.automation_interrupted=False
        self.handoff_deadline=0.
        self.handoff_releasing=False

    @property
    def handoff_remaining(self):
        return max(0,ceil(self.handoff_deadline-time.monotonic()))

    def offer_handoff(self,service,cid):
        if (self.handoff_deadline or self.handoff_releasing or self.automation_interrupted
                or not self.live or service.active!=cid or service.handset is not self):
            return
        self.handoff_deadline=time.monotonic()+HANDOFF_TIMEOUT
        text=f'等待坐席接管，{self.handoff_remaining} 秒内无人接管将结束本通，任务已暂停。'
        service.db.log('handoff',text,cid)
        service.notify('handoff',text)

    def poll_handoff(self,service,cid):
        """Called by the phone watchdog under the service lock, independent of Batch."""
        if not self.handoff_deadline:return
        if self.handoff_remaining and not self.automation_interrupted:return
        self.handoff_deadline=0.
        if (service.active!=cid or service.handset is not self or self.stop.is_set() or service.closed):
            return
        if self.live and self.hangup_available and not self.automation_interrupted:
            # _hangup checks the selected phone and polls the original binding again.
            try:
                self.handoff_releasing=True
                if service.line._hangup(cid):
                    service.db.log('handoff','无人接管，已请求挂机，等待手机回报。',cid)
                    return
            except (OSError,RuntimeError,ValueError):
                pass
            self.handoff_releasing=self.pending
        service.notify('handoff','无法核实当前线路，请在手机上核对并结束本通。任务保持暂停。')

    def finish_handoff(self,service,cid):
        if not (self.handoff_deadline or self.handoff_releasing):return
        requested=self.handoff_releasing
        self.handoff_deadline=0.
        self.handoff_releasing=False
        if self.automation_interrupted or service.active!=cid or service.handset is not self:return
        call=service.db.get_call(cid)
        follow_up={'action':'follow_up'} if call['purpose']=='notice' else None
        service.line.op_finish('connected' if requested else 'unknown_end',notice_result=follow_up)
        service.db.log('handoff','转接未完成，手机已断开，请跟进本通。',cid)

    @property
    def fresh(self):
        return time.monotonic()-self.observed<=5

    @property
    def live(self):
        return self.state=='active' and not self.review and not self.transition and not self.pending

    @property
    def review(self):
        return self.state!='disconnected' and (self.unsafe or not self.fresh or self.release_uncertain)

    @property
    def ending_or_waiting(self):
        return not self.review and (self.transition or self.state=='unknown')

    @property
    def hangup_available(self):
        return self.can_end and self.state in ('dialing','active') and not (self.pending or self.transition or self.review)


class Batch:
    ring_timeout=45
    interval_seconds=1
    release_timeout=12
    silence_timeout=45
    call_timeout=600

    def __init__(self,service,tasks,phone,caller,record,note,notice_scope_checked=False):
        self.s,self.tasks,self.phone=service,tasks,phone
        self.caller,self.record,self.note=caller,record,note
        self.notice_scope_checked=notice_scope_checked
        self.voice_id=service.voice_id
        self.template=None
        self.prompt_voice=(voices.DEFAULT if service.config['dialogue_provider']=='gemini_live'
                           or service.voice_provider=='fish' else service.voice_id)
        self.day=date.today()
        self.cancel=threading.Event()
        self.call_id=None
        self.end_reason=''
        self.keep_line=False
        self.last_activity=0.
        self.status='准备拨号'
        self.task_id=None
        self.task_revision=None

    def message(self,text):
        if self.status!=text:
            self.status=text
            self.s.notify('phone_state',text)

    def current(self,cid):
        return not self.cancel.is_set() and self.s.active==cid and self.s.batch is self

    def run(self):
        s=self.s
        try:
            recognize=unattended_consent.prepare(self.prompt_voice)
            for index,(qid,contact,number,purpose,revision) in enumerate(self.tasks,1):
                with s.lock:
                    if self.cancel.is_set() or s.closed:return
                    if self.day!=date.today():raise ValueError('排期日期已变更，批次结束。')
                    if self.task_id is not None:
                        s.tasks.ensure_current(self.task_id,self.task_revision)
                    s.devices.verify_audio_endpoints()
                    self.message(f'第 {index}/{len(self.tasks)} 项 · 核对手机和任务')
                    rows=[r for r in s.db.queue() if r['id']==qid and r['status']=='queued']
                    if not rows:
                        raise ValueError('文章名单已变化，请重新检查。')
                    row=rows[0]
                    if (row['contact_id'],row['phone'],row['purpose'])!=(contact,number,purpose):
                        raise ValueError('文章名单的客户、号码或用途已变化，请重新检查。')
                    self.end_reason=''
                    self.keep_line=False
                    self.call_id=s.line._start_call(qid,'adb',self.notice_scope_checked,revision,self.phone[1],
                                               expected_target=(contact,number,purpose))['call_id']
                    self.message(f'第 {index}/{len(self.tasks)} 项 · 等待手机接通')
                self.one_call(self.call_id,recognize,revision)
                if index<len(self.tasks):
                    self.message(f'本通已结束 · 等待 {self.interval_seconds} 秒后核对下一项')
                    if self.cancel.wait(self.interval_seconds):return
            with s.lock:self.message('本批名单已处理完毕')
        except Exception as exc:
            with s.lock:
                if self.cancel.is_set():return
                s.conversation.op_bot_stop()
                if s.active and self.keep_line:
                    s.voice_phase='handoff'
                    if s.handset:s.handset.offer_handoff(s,self.call_id)
                try:s.line.op_record_stop()
                except Exception:pass
                # Never advance after an uncertain dispatch or radio state.
                if self.call_id and s.active==self.call_id and not self.keep_line and s.handset and s.handset.hangup_available:
                    try:s.line._hangup(self.call_id)
                    except (ValueError,RuntimeError):pass
                self.message('批次已暂停：'+(str(exc) if isinstance(exc,(ValueError,RuntimeError)) else '设备或任务处理失败，请核对当前电话。'))
        finally:
            with s.lock:
                if s.batch is self:
                    s.batch_status=self.status;s.batch=None
                    if self.task_id is not None:
                        s.tasks.settle(self.task_id, self.status)
                    s.notify('phone_state',self.status)

    def one_call(self,cid,recognize,revision):
        s=self.s;started=time.monotonic();phase='dial';deadline=started+self.ring_timeout
        result=None
        while not self.cancel.wait(.2):
            with s.lock:
                if not self.current(cid):return
                h=s.handset
                if not h:raise ValueError('手机观察已失效，请核对当前通话。')
                if h.state=='disconnected':
                    c=s._current()
                    outcome=result or 'unknown_end'
                    if outcome=='no_answer' and c['connected_at']:outcome='connected'
                    s.line.op_finish(outcome,converted=False)
                    self.call_id=None
                    return
                if h.review or h.automation_interrupted:
                    self.keep_line=True
                    raise ValueError('手机状态监测已中断，请在手机上核对当前通话。')
                now=time.monotonic()
                if h.transition:
                    if now-h.changed>8:raise ValueError('手机释放状态未确认。')
                    continue
                if phase=='release':
                    if now>=deadline:raise ValueError('手机未确认断开，已停止拨打后续任务。')
                    continue
                if phase=='dial':
                    if h.live:
                        phase='consent'
                    elif now>=deadline:
                        if not h.hangup_available:raise ValueError('未取得可核对的手机呼叫状态。')
                        if not s.line._hangup(cid,expected_state='dialing'):continue
                        result='no_answer';phase='release';deadline=now+self.release_timeout
                        self.message('等待手机确认未接听呼叫已断开')
                    continue
                if phase=='talk':
                    if s.voice_phase=='handoff' and not self.end_reason:
                        raise ValueError('AI 已请求人工接手，线路已保留。' if self.keep_line else 'AI 会话异常，请核对本通记录。')
                    if s.voice_phase=='handoff' or self.end_reason=='客户撤回本通同意。' or now-started>=self.call_timeout or (
                            s.voice_phase=='listening' and now-self.last_activity>=self.silence_timeout):
                        result=s.disposition or 'connected'
                        s.db.log('call',self.end_reason or '无人值守：到达静默或单通时限。',cid)
                        s.line._hangup(cid);phase='release';deadline=now+self.release_timeout
                        self.message('已请求挂断，等待手机释放线路')
                    continue
                c=s._current()
                if not h.live:raise ValueError('本通已不处于可交流状态。')
                s.devices.verify_audio_endpoints()
                cfg=dict(s.config);voice=self.prompt_voice
                external=[]
                live=c['inference_provider']=='gemini_live'
                if live:
                    external.append('您的原始来话音频和文章标准段落将交由谷歌 Gemini 4 Live 处理，用于实时语音问答')
                else:
                    if c['audio_transport']=='rtc':external.append('双方语音通过火山实时音频传输')
                    external.append('必要的问题文字和本次文章资料由火山方舟处理')
                    if c['voice_provider']=='fish':external.append('需要播报的文字由 Fish Audio 合成')
                    if cfg['asr_provider']=='dashscope':external.append('您的来话由北京百炼识别')
                if self.record:external.append('本次通话会录音')
                if self.record and cfg['auto_analyze']:
                    external.append('录音由北京百炼转写，转写文字由火山方舟分析')
                purpose='向您介绍产品' if c['purpose']=='product' else '向您传达您已同意接收的通知'
                purpose={'appointment':'向您核对预约信息','after_sales':'了解您的售后服务需求',
                         'follow_up':'了解您的服务体验'}.get(self.template,purpose)
                disclosure='。'.join(external)
                prompt=f'您好，我是{self.caller}的人工智能语音助手，本次来电是为了{purpose}。{disclosure}。{self.note}请完整说出您是否接受上述安排。'
                self.message('已接通 · 正在本机征询本次通话同意')
            def allowed():
                with s.lock:
                    return (self.current(cid) and s.handset is h and h.live and not h.automation_interrupted
                            and not h.pending and s.db.may_ask_consent(cid)
                            and s.dispatch._article_task_current(c['queue_id'],revision))
            decision,quote=unattended_consent.ask_consent(cfg,voice,prompt,allowed,recognize)
            with s.lock:
                if decision=='opt_out':
                    s.db.set_permission(c['contact_id'],'blocked','本通客户明确要求停止联系')
                    if s.active==cid:
                        s.disposition=result='declined'
                if not self.current(cid):return
                if decision=='review':
                    raise ValueError('授权未能核实或疑似停联，已暂停批次。请核对客户意愿并登记结果。')
                if h.state=='disconnected' or h.transition:continue
                if decision!='opt_out' and not allowed():raise ValueError('授权询问期间，通话状态或联系许可发生变化。')
                if decision!='yes':
                    result=s.disposition or 'connected'
                    s.db.log('permission','本通未获明确授权，结束呼叫。',cid)
                    s.line._hangup(cid);phase='release';deadline=time.monotonic()+self.release_timeout
                    continue
                s.line._grant_consent(article_authorized=True,fish_authorized=c['voice_provider']=='fish',
                    rtc_authorized=c['audio_transport']=='rtc',
                    gemini_authorized=live,ark_analysis_authorized=self.record and cfg['auto_analyze'],
                    verbal=(prompt,quote,self.record,self.record and cfg['auto_analyze']))
                if self.record:s.line.op_record_start()
                s.conversation.op_bot_start('article')
                self.last_activity=time.monotonic()
                phase='talk';self.message('已获口头同意 · AI 正在通话')
