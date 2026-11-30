import React from 'react';
import { AudioLines, Copy, Mic, Phone, PhoneCall, PhoneOff, ShieldCheck } from 'lucide-react';
import { Btn, mask, outcome, request } from './shared';

const results = Object.entries(outcome).filter(([key]) => key !== 'active');
const disconnectedOutcomes = new Set(['no_answer', 'busy', 'failed']);

export default function CallControls({ s, act, dialog, showContact = false }) {
  const call = s.active;
  if (!call) return null;
  const notice=call.purpose==='notice';

  function markCall(connected) {
    dialog({
      title: connected ? '确认本通已接通' : '确认本通已拨出',
      hint: connected ? '请以电话接通或对方应答为准。' : '请以手机已经发起本次呼叫为准。',
      confirm: connected ? '已确认接通' : '已确认拨出',
      submit: () => request(connected ? 'mark_connected' : 'mark_dialed', {}),
    });
  }

  function confirmConsent() {
    dialog({
      title: '登记本次通话同意',
      hint: '先告知本通目的、服务提供方、处理范围和保存期限，按客户实际答复登记。',
      fields: [
        { key:'consent',type:'checkbox',label:'客户同意本通 AI 参与、录音及百炼语音和摘要处理',required:true },
        ...(call.voice_provider==='fish'?[{key:'fish',type:'checkbox',label:'允许 Fish Audio 合成本通语音',note:'告知客户，实际播报的文字（含本次通知的专属字段）会发送至 Fish Audio。'}]:[]),
        ...(!notice?[{ key:'sdk',type:'checkbox',label:'允许使用 OpenAI 单通自动',note:'另行确认客户同意将必要的问题文字和候选产品资料交给 OpenAI 判断需求。' }]:[]),
      ],
      confirm: '登记同意',submit:v=>request('consent',{sdk_authorized:!!v.sdk,fish_authorized:!!v.fish}),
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
      title: '保存本次通话结果', hint: notice?'按实际答复核对客户是否收悉。':'请按实际通话状态登记。成交须由坐席确认。',
      fields: [
        { key:'outcome', label:'通话结果', type:'select', required:true, initial:s.disposition || '',
          options:s.disposition ? options.filter(([key]) => key === s.disposition) : [['','选择处理结果'], ...options] },
        { key:'connected', type:'checkbox', label:'本通实际已接通', when:canConfirm },
        ...(notice ? [
          {key:'receipt',type:'select',label:'通知处理',initial:'keep',options:[['keep','保留播报状态'],['follow_up','仍需跟进'],['confirm','坐席确认客户已收悉']]},
          {key:'quote',type:'area',label:'坐席核实的客户答复',initial:call.notice?.suggested_quote||'',required:true,when:v=>v.receipt==='confirm'},
        ] : [{ key:'converted', type:'checkbox', label:'已成交（已核实本通成交）', when:answered }]),
        { key:'ended', type:'checkbox', label:'已确认本次通话结束或未接通', required:true },
      ],
      confirm:'保存并结束',
      submit:value => request('finish', { outcome:value.outcome, connected:answered(value), converted:Boolean(!notice && answered(value) && value.converted),
        ...(notice?{notice_result:{action:value.receipt,quote:value.quote||''}}:{}) }),
    });
  }

  return <section className="live-strip" aria-label="本通操作">
    {showContact && <div className="active-customer">
      <strong>{call.name || '本次联系人'}</strong><span>{mask(call.phone)}</span>
      <Btn kind="quiet" icon={Copy} onClick={() => act(() => window.desk.copyActiveNumber(), '当前号码已复制。')}>复制号码</Btn>
    </div>}
    <div className="live-meta">
      <span><i className={'small-dot '+(call.recording_consent ? 'allowed' : 'pending')}/>{call.recording_consent ? '本通已获同意' : '等待登记本次同意'}</span>
      <span>{call.connected_at ? '已接通' : call.dialed_at ? '已拨出 · 待接通' : '准备拨号'}</span>
      <span>{s.sdk_demo_enabled?(notice?'本机模拟':'文字演示'):s.recording ? '正在录音' : '未录音'}</span><span>{s.single_auto?.active?'单通自动运行中':s.bot?'AI 对话中':'AI 已停止'}</span>
    </div>
    {notice&&<div className="notice-outcome"><b>客户通知 · {call.notice?.name}</b>　{call.notice?.played_at?'已播完':call.notice?.auditioned_at?'本机试听已播完':'未播完'}
      {call.notice?.suggested_quote&&<p>待坐席核对　“{call.notice.suggested_quote}”</p>}</div>}
    <div className="flow-actions">
      {!call.dialed_at && <Btn icon={PhoneCall} onClick={() => markCall(false)}>确认已拨出</Btn>}
      {!call.connected_at && <Btn icon={Phone} kind="primary" onClick={() => markCall(true)}>确认已接通</Btn>}
      {call.recording_consent ? <>
        {!s.sdk_demo_enabled&&<Btn icon={Mic} disabled={!s.recording && Boolean(call.recording)} onClick={() => act(() => request(s.recording ? 'record_stop' : 'record_start'))}>{s.recording ? '停止录音' : '开始录音'}</Btn>}
        {s.single_auto?.active||s.bot?<Btn icon={Phone} kind="primary" onClick={()=>act(()=>request('handoff'),'AI 已停止，请坐席在当前通话中接手。')}>人工接手</Btn>:notice?
          <Btn icon={AudioLines} kind="primary" disabled={!call.connected_at} onClick={()=>act(()=>request('bot_start',{mode:'notice'}),'本通通知已开启。')}>开始通知</Btn>:<>
          <Btn icon={AudioLines} kind="primary" disabled={!call.connected_at||!call.sdk_authorized} onClick={()=>act(()=>request('bot_start',{mode:'sdk'}),'单通自动已启动。')}>开启单通自动</Btn>
          {!call.sdk_authorized&&<Btn kind="quiet" onClick={confirmConsent}>补充 OpenAI 授权</Btn>}
          {!s.sdk_demo_enabled&&<Btn kind="quiet" onClick={()=>act(()=>request('bot_start'))}>使用本地规则对话</Btn>}
        </>}
        {call.voice_provider==='fish'&&!call.fish_consent_at&&<Btn kind="quiet" onClick={confirmConsent}>补充 Fish Audio 授权</Btn>}
        <Btn kind="quiet" onClick={() => act(() => request('revoke'), '已撤回本次同意并停止采集。')}>客户撤回同意</Btn>
      </> : <Btn icon={ShieldCheck} disabled={!call.connected_at} kind="primary" onClick={confirmConsent}>登记本次同意</Btn>}
      <Btn icon={PhoneOff} onClick={finish}>登记通话结果</Btn>
    </div>
  </section>;
}
