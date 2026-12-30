import React from 'react';
import { AudioLines, Copy, Mic, Phone, PhoneCall, PhoneOff, ShieldCheck } from 'lucide-react';
import { Btn, mask, outcome, request } from './shared';

const results = Object.entries(outcome).filter(([key]) => key !== 'active');
const disconnectedOutcomes = new Set(['no_answer', 'busy', 'failed']);
const phoneStates = {dialing:'手机拨号中',ringing:'等待对方接听',active:'手机已确认接通',disconnected:'手机已断开'};
const disconnectCauses = {local:'本端挂断',remote:'对方挂断',busy:'占线',rejected:'被拒接',missed:'未接通',no_answer:'无人接听'};

export function phoneAttention(call) {
  if (!call) return null;
  if (call.phone_state==='disconnected') return {phase:'processing',label:'本通已断开'};
  if (call.phone_hangup_pending) return {phase:'processing',label:'等待手机确认挂机'};
  if (call.phone_transition) return {phase:'processing',label:'等待手机回报线路状态'};
  if (call.phone_needs_review) return {phase:'handoff',label:'请在手机上核对通话'};
  return null;
}

export function TakeoverBanner({call,act}) {
  const [remaining,setRemaining]=React.useState(call.handoff_remaining);
  React.useEffect(()=>{
    const until=performance.now()+call.handoff_remaining*1000;
    const tick=()=>setRemaining(Math.max(0,Math.ceil((until-performance.now())/1000)));
    tick();
    const timer=setInterval(tick,250);
    return ()=>clearInterval(timer);
  },[call.id,call.handoff_remaining]);
  return <div className="handoff" role="alert">
    <Phone size={16}/>
    <span>{remaining?'任务已暂停，'+remaining+' 秒内无人接管将结束本通。':'正在核对手机状态…'}</span>
    <button className="back-to-call accept-line" disabled={!remaining}
      onClick={()=>act(()=>request('handoff',{call_id:call.id}),'已接管，请使用当前通话音频设备。')}>确认接管</button>
  </div>;
}

export default function CallControls({ s, act, dialog, showContact = false }) {
  const call = s.active;
  if (!call) return null;
  const notice=call.purpose==='notice';
  const needsSupplement=notice&&!call.article?.played_at&&!call.article?.manual_delivery_at;
  const demoNotice=call.article?.delivery_mode==='demo'||s.article_demo_enabled;
  const gemini=call.inference_provider==='gemini_live';
  const modelName=s.article_demo_enabled?'本地规则':'火山方舟 DeepSeek-V4.1-Flash';
  const rtc=!gemini&&call.audio_transport==='rtc';
  const audioReady=gemini?Boolean(call.gemini_consent_at):!rtc||Boolean(call.rtc_consent_at);
  const disconnected=call.phone_state==='disconnected';
  const ending=Boolean(call.phone_hangup_pending);
  const attention=phoneAttention(call);
  const live=!attention;
  const batch=Boolean(s.unattended?.enabled);
  const manualCheck=!call.phone_monitored||!phoneStates[call.phone_state];
  const cause=disconnectCauses[String(call.phone_disconnect_cause||'').toLowerCase()];
  const phoneLabel=disconnected?'手机已断开':attention?attention.label:
    call.phone_monitored?(phoneStates[call.phone_state]||(call.connected_at?'已登记接通 · 请在手机核实当前状态':'等待手机回报 · 可在手机上核实接通')):
    call.connected_at?'已接通':call.dialed_at?'已拨出 · 待接通':'准备拨号';
  const currentCall=(op,args={})=>request(op,{...args,call_id:call.id});

  function markCall(connected) {
    dialog({
      callId:call.id,requiresLive:true,
      title: connected ? '确认本通已接通' : '确认本通已拨出',
      hint: connected ? '请以电话接通或对方应答为准。' : '请以手机已经发起本次呼叫为准。',
      confirm: connected ? '已确认接通' : '已确认拨出',
      submit: () => currentCall(connected ? 'mark_connected' : 'mark_dialed'),
    });
  }

  function confirmConsent() {
    dialog({
      callId:call.id,requiresLive:true,
      title: '登记本次通话同意',
      hint: '先告知本通目的、服务提供方、处理范围和保存期限，按客户实际答复登记。',
      fields: [
        { key:'consent',type:'checkbox',label:s.article_demo_enabled?'客户同意参与本通演练':'客户同意本通 AI 参与、录音及百炼语音转写',required:true },
        ...(call.voice_provider==='fish'?[{key:'fish',type:'checkbox',label:'允许 Fish Audio 合成本通语音',note:'告知客户，实际播报的文字（含本次通知的专属字段）会发送至 Fish Audio。'}]:[]),
        ...(!s.article_demo_enabled?[{key:'arkAnalysis',type:'checkbox',label:'允许通话结束后由方舟 DeepSeek 分析本通转写文字',initial:!!call.ark_analysis_consent_at}]:[]),
        ...(rtc?[{key:'rtc',type:'checkbox',label:'允许火山 RTC 实时传输本通双方语音',initial:!!call.rtc_consent_at}]:[]),
        gemini?{key:'gemini',type:'checkbox',label:'允许 Google Gemini 4 Live 处理本通原始来话音频和文章标准段落并实时回答',
          note:'客户专属字段由本机填入并播报。',required:true,initial:!!call.gemini_consent_at&&!!call.article_authorized}:
        {key:'article',type:'checkbox',label:'允许使用'+modelName+'回答文章问题',initial:!!call.article_authorized,
          note:s.article_demo_enabled?'本次文章演练在本机完成。':'必要问句和文章标准段落将交给火山方舟，专属字段在本机替换。'},
      ],
      confirm: '登记同意',submit:v=>currentCall('consent',{
        ...(gemini?{article_authorized:!!v.gemini,gemini_authorized:!!v.gemini}:{article_authorized:!!v.article}),
        rtc_authorized:!!v.rtc,ark_analysis_authorized:!!v.arkAnalysis,fish_authorized:!!v.fish}),
    });
  }

  function finish() {
    const connected = Boolean(call.connected_at);
    const impliesAnswer = value => ['connected','remote_hangup'].includes(value.outcome);
    const canConfirm = value => value.outcome && !disconnectedOutcomes.has(value.outcome) && !impliesAnswer(value) && !connected;
    const answered = value => Boolean(value.outcome && !disconnectedOutcomes.has(value.outcome) &&
      (connected || impliesAnswer(value) || (canConfirm(value) && value.connected)));
    const options = results.filter(([key]) => !connected || !disconnectedOutcomes.has(key));
    dialog({
      callId:call.id,
      title: '保存本次通话结果', hint: notice?'按实际答复核对客户是否收悉。':'请按实际通话状态登记。成交须由坐席确认。',
      fields: [
        { key:'outcome', label:'通话结果', type:'select', required:true, initial:s.disposition || '',
          options:s.disposition ? options.filter(([key]) => key === s.disposition) : [['','选择处理结果'], ...options] },
        { key:'connected', type:'checkbox', label:'本通实际已接通', when:canConfirm },
        ...(notice ? [
          {key:'receipt',type:'select',label:'通知处理',initial:'keep',options:[['keep','保留播报状态'],['follow_up','仍需跟进'],['confirm','坐席确认客户已收悉']],when:answered},
          {key:'manual_delivery',type:'checkbox',required:true,label:demoNotice?'已模拟人工补告全部必播内容':'坐席已向客户补告全部必播内容',
            when:v=>answered(v)&&v.receipt==='confirm'&&needsSupplement},
          {key:'quote',type:'area',label:'坐席核实的客户答复',initial:needsSupplement?'':call.article?.suggested_quote||'',required:true,when:v=>answered(v)&&v.receipt==='confirm'},
        ] : [{ key:'converted', type:'checkbox', label:'已成交（已核实本通成交）', when:answered }]),
        ...(!disconnected?[{ key:'ended', type:'checkbox', label:'已确认本次通话结束或未接通', required:true }]:[]),
      ],
      confirm:s.article_demo_enabled?'保存并结束':'保存结果',
      submit:value => currentCall('finish', { outcome:value.outcome, phone_end_checked:Boolean(value.ended), connected:answered(value), converted:Boolean(!notice && answered(value) && value.converted),
        ...(notice&&answered(value)?{notice_result:{action:value.receipt,quote:value.quote||'',
          manual_delivery:value.receipt==='confirm'&&needsSupplement&&!!value.manual_delivery}}:{}) }),
    });
  }

  return <section className="live-strip" aria-label="本通操作">
    {showContact && <div className="active-customer">
      <strong>{call.name || '本次联系人'}</strong><span>{mask(call.phone)}</span>
      <Btn kind="quiet" icon={Copy} onClick={() => act(() => window.desk.copyActiveNumber(), '当前号码已复制。')}>复制号码</Btn>
    </div>}
    <div className="live-meta">
      <span aria-live="polite">{phoneLabel}{disconnected&&cause?' · '+cause:''}</span>
      {live&&<span><i className={'small-dot '+(call.recording_consent ? 'allowed' : 'pending')}/>{call.recording_consent ? '本通已获同意' : '等待登记本次同意'}</span>}
      <span>{s.article_demo_enabled?'文字对话':s.recording ? '正在录音' : '未录音'}</span><span>{s.single_auto?.active?'文章对话中':s.bot?'AI 对话中':'AI 已停止'}</span>
    </div>
    <div className="article-outcome"><b>{call.article_title} · v{call.article_version}</b>
      {notice&&<p>{demoNotice?'文字预演 · 未向电话播报':call.article?.played_at?'必播内容已播完':'必播内容未播完'}</p>}
      {call.article?.suggested_quote&&<p>待坐席核对　“{call.article.suggested_quote}”</p>}</div>
    <div className="flow-actions">
      {live&&!batch&&manualCheck&&!call.dialed_at && <Btn icon={PhoneCall} onClick={() => markCall(false)}>确认已拨出</Btn>}
      {live&&!batch&&manualCheck&&!call.connected_at && <Btn icon={Phone} kind="primary" onClick={() => markCall(true)}>确认已接通</Btn>}
      {live&&!batch&&!call.handoff_remaining&&(call.recording_consent ? <>
        {!s.article_demo_enabled&&<Btn icon={Mic} disabled={!s.recording && Boolean(call.recording)} onClick={() => act(() => currentCall(s.recording ? 'record_stop' : 'record_start'))}>{s.recording ? '停止录音' : '开始录音'}</Btn>}
        {s.single_auto?.active||s.bot?<Btn icon={Phone} kind="primary" onClick={()=>act(()=>currentCall('handoff'),'AI 已停止，请坐席在当前通话中接手。')}>人工接手</Btn>:<>
          <Btn icon={AudioLines} kind="primary" disabled={!call.connected_at||!call.article_authorized||!audioReady} onClick={()=>act(()=>currentCall('bot_start'))}>开始文章对话</Btn>
          {gemini&&(!audioReady||!call.article_authorized)&&<Btn kind="quiet" onClick={confirmConsent}>补充 Gemini 语音授权</Btn>}
          {!gemini&&!call.article_authorized&&<Btn kind="quiet" onClick={confirmConsent}>补充文字模型授权</Btn>}
        </>}
        {rtc&&!audioReady&&<Btn kind="quiet" onClick={confirmConsent}>补充 RTC 语音授权</Btn>}
        {call.voice_provider==='fish'&&!call.fish_consent_at&&<Btn kind="quiet" onClick={confirmConsent}>补充 Fish Audio 授权</Btn>}
      </> : <Btn icon={ShieldCheck} disabled={!call.connected_at} kind="primary" onClick={confirmConsent}>登记本次同意</Btn>)}
      {live&&batch&&(s.single_auto?.active||s.bot)&&<Btn icon={Phone} kind="primary" onClick={()=>act(()=>currentCall('handoff'))}>人工接手</Btn>}
      {call.recording_consent&&<Btn kind="quiet" onClick={() => act(() => currentCall('revoke'), '已撤回本次同意并停止采集。')}>客户撤回同意</Btn>}
      {call.phone_monitored&&!disconnected&&<Btn icon={PhoneOff} disabled={!live||!call.phone_hangup_available} title={call.phone_hangup_available?'结束手机上已核实的这通电话':'手机通话身份待核实，可直接在手机上挂断'} onClick={()=>act(()=>currentCall('hangup_call'))}>{ending?'等待挂机确认':call.phone_needs_review?'请在手机上挂机':'挂断手机通话'}</Btn>}
      {!batch&&!call.handoff_remaining&&!ending&&<Btn onClick={finish}>登记通话结果</Btn>}
    </div>
  </section>;
}
