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

export default function CallControls({ s, act, dialog, showContact = false }) {
  const call = s.active;
  if (!call) return null;
  const notice=call.purpose==='notice';
  const article=Boolean(call.article_id);
  const modelName=s.sdk_demo_model==='fixture'?'离线模拟模型':article||call.inference_provider==='ark'?'火山方舟 DeepSeek-V4.1-Flash':'OpenAI';
  const rtc=call.audio_transport==='rtc';
  const audioReady=!rtc||Boolean(call.rtc_consent_at);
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
        { key:'consent',type:'checkbox',label:'客户同意本通 AI 参与、录音及百炼语音和摘要处理',required:true },
        ...(call.voice_provider==='fish'?[{key:'fish',type:'checkbox',label:'允许 Fish Audio 合成本通语音',note:'告知客户，实际播报的文字（含本次通知的专属字段）会发送至 Fish Audio。'}]:[]),
        ...(call.inference_provider==='ark'?[{key:'arkAnalysis',type:'checkbox',label:'允许通话结束后由方舟 DeepSeek 分析本通转写文字',initial:!!call.ark_analysis_consent_at}]:[]),
        ...(rtc?[{key:'rtc',type:'checkbox',label:'允许火山 RTC 实时传输本通双方语音',initial:!!call.rtc_consent_at}]:[]),
        ...((article||!notice)?[{key:'sdk',type:'checkbox',label:'允许使用'+modelName+'判断客户问题',initial:!!call.sdk_authorized,note:article?'本通必要问句和文章标准段落将交给火山方舟，专属字段在本机替换。':'本通必要的问题文字和对应产品目录将交给选定服务商。'}]:[]),
      ],
      confirm: '登记同意',submit:v=>currentCall('consent',{sdk_authorized:!!v.sdk,sdk_provider:article?'ark':call.inference_provider,rtc_authorized:!!v.rtc,ark_analysis_authorized:!!v.arkAnalysis,fish_authorized:!!v.fish}),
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
          {key:'receipt',type:'select',label:'通知处理',initial:'keep',options:[['keep','保留播报状态'],['follow_up','仍需跟进'],['confirm','坐席确认客户已收悉']]},
          {key:'quote',type:'area',label:'坐席核实的客户答复',initial:call.article?.suggested_quote||call.notice?.suggested_quote||'',required:true,when:v=>v.receipt==='confirm'},
        ] : [{ key:'converted', type:'checkbox', label:'已成交（已核实本通成交）', when:answered }]),
        ...(!disconnected?[{ key:'ended', type:'checkbox', label:'已确认本次通话结束或未接通', required:true }]:[]),
      ],
      confirm:s.sdk_demo_enabled?'保存并结束':'保存结果',
      submit:value => currentCall('finish', { outcome:value.outcome, phone_end_checked:Boolean(value.ended), connected:answered(value), converted:Boolean(!notice && answered(value) && value.converted),
        ...(notice?{notice_result:{action:value.receipt,quote:value.quote||''}}:{}) }),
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
      <span>{s.sdk_demo_enabled?(notice?'本机模拟':'文字演示'):s.recording ? '正在录音' : '未录音'}</span><span>{s.single_auto?.active?'单通自动运行中':s.bot?'AI 对话中':'AI 已停止'}</span>
    </div>
    {article && <div className="notice-outcome"><b>{call.article_title} · v{call.article_version}</b>
      {call.notice?.suggested_quote&&<p>待坐席核对　“{call.notice.suggested_quote}”</p>}</div>}
    {notice&&!article&&<div className="notice-outcome"><b>客户通知 · {call.notice?.name}</b>　{call.notice?.played_at?'已播完':call.notice?.auditioned_at?'本机试听已播完':'未播完'}
      {call.notice?.suggested_quote&&<p>待坐席核对　“{call.notice.suggested_quote}”</p>}</div>}
    <div className="flow-actions">
      {live&&!batch&&manualCheck&&!call.dialed_at && <Btn icon={PhoneCall} onClick={() => markCall(false)}>确认已拨出</Btn>}
      {live&&!batch&&manualCheck&&!call.connected_at && <Btn icon={Phone} kind="primary" onClick={() => markCall(true)}>确认已接通</Btn>}
      {live&&!batch&&(call.recording_consent ? <>
        {!s.sdk_demo_enabled&&<Btn icon={Mic} disabled={!s.recording && Boolean(call.recording)} onClick={() => act(() => currentCall(s.recording ? 'record_stop' : 'record_start'))}>{s.recording ? '停止录音' : '开始录音'}</Btn>}
        {s.single_auto?.active||s.bot?<Btn icon={Phone} kind="primary" onClick={()=>act(()=>currentCall('handoff'),'AI 已停止，请坐席在当前通话中接手。')}>人工接手</Btn>:article?<>
          <Btn icon={AudioLines} kind="primary" disabled={!call.connected_at||!call.sdk_authorized||!audioReady} onClick={()=>act(()=>currentCall('bot_start',{mode:'article'}))}>开始文章对话</Btn>
          {!call.sdk_authorized&&<Btn kind="quiet" onClick={confirmConsent}>补充文字模型授权</Btn>}
        </>:notice?
          <Btn icon={AudioLines} kind="primary" disabled={!call.connected_at||!audioReady} onClick={()=>act(()=>currentCall('bot_start',{mode:'notice'}),'本通通知已开启。')}>开始通知</Btn>:<>
          <Btn icon={AudioLines} kind="primary" disabled={!call.connected_at||!call.sdk_authorized||!audioReady} onClick={()=>act(()=>currentCall('bot_start',{mode:'sdk'}),'单通自动已启动。')}>开启单通自动</Btn>
          {!call.sdk_authorized&&<Btn kind="quiet" onClick={confirmConsent}>补充文字模型授权</Btn>}
          {!s.sdk_demo_enabled&&<Btn kind="quiet" disabled={!audioReady} onClick={()=>act(()=>currentCall('bot_start'))}>使用本地规则对话</Btn>}
        </>}
        {rtc&&!audioReady&&<Btn kind="quiet" onClick={confirmConsent}>补充 RTC 语音授权</Btn>}
        {call.voice_provider==='fish'&&!call.fish_consent_at&&<Btn kind="quiet" onClick={confirmConsent}>补充 Fish Audio 授权</Btn>}
      </> : <Btn icon={ShieldCheck} disabled={!call.connected_at} kind="primary" onClick={confirmConsent}>登记本次同意</Btn>)}
      {live&&batch&&(s.single_auto?.active||s.bot)&&<Btn icon={Phone} kind="primary" onClick={()=>act(()=>currentCall('handoff'))}>人工接手</Btn>}
      {call.recording_consent&&<Btn kind="quiet" onClick={() => act(() => currentCall('revoke'), '已撤回本次同意并停止采集。')}>客户撤回同意</Btn>}
      {call.phone_monitored&&!disconnected&&<Btn icon={PhoneOff} disabled={!live||!call.phone_hangup_available} title={call.phone_hangup_available?'结束手机上已核实的这通电话':'手机通话身份待核实，可直接在手机上挂断'} onClick={()=>act(()=>currentCall('hangup_call'))}>{ending?'等待挂机确认':call.phone_needs_review?'请在手机上挂机':'挂断手机通话'}</Btn>}
      {!batch&&<Btn onClick={finish}>登记通话结果</Btn>}
    </div>
  </section>;
}
