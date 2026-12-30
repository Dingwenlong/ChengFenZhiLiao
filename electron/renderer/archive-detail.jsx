import React from 'react';
import {CalendarPlus, Trash2, Volume2} from 'lucide-react';
import {Badge, Btn, localTime, mask, names, outcome, request} from './shared';
import {Citations} from './articles';
import {dispatchDialog} from './dispatch-review';

const events={started:'开始播报',played:'播报完成',interrupted:'播报中断',ack:'客户答复',preview:'文字预演'};

function ArticleTurns({turns, active}) {
  const completed=new Set(turns.filter(t=>t.event==='played'||t.event==='interrupted').map(t=>t.turn_id));
  return turns.filter(t=>t.event!=='started'||!completed.has(t.turn_id)).map((t,i)=><div className="article-turn" key={i}>
    <b>{t.event==='started'&&!active?'播报未确认完成':events[t.event]||t.event}</b>
    {t.event!=='ack'&&t.question&&<p>客户　{t.question}</p>}
    <p>{t.event==='ack'?t.quote:t.text}</p><Citations items={t.citations}/>
  </div>);
}

export default function ArchiveDetail({detail, s, act, dialog, openFollowup}) {
  const {call:c, article, notice:receipt, notice_turns, sdk_turns, audit} = detail;
  const busy = s.processing?.includes(c.id);
  const active = c.outcome === 'active' || c.outcome === 'dispatch_pending';
  const gemini = c.inference_provider === 'gemini_live';
  const editable = Boolean(article) && !c.historical;
  const contact = s.contacts?.find(person=>person.id===c.contact_id);
  const postPaused = c.automated_post === -1;
  const facts = Object.keys(c.analysis || {}).length > 0;
  const canClear = detail.pending_media_delete || c.recording || c.transcript || facts || article?.body || article?.turns?.length;

  function process(kind) {
    const asr = kind === 'asr';
    const provider = gemini || c.inference_provider === 'ark' ? '火山方舟 DeepSeek-V4.1-Flash' : '百炼';
    dialog({title:asr ? '转写本通录音' : '提取通话要点',
      hint:asr ? '将本通录音提交给已配置的百炼语音识别服务。' : '将本通转写提交给' + provider + '，提取有原话依据的业务字段。',
      confirm:'开始处理', submit:() => request('process', {call_id:c.id, kind})});
  }
  function review() {
    const options = [['follow_up','需跟进']];
    const needsSupplement=!article.played_at&&!article.manual_delivery_at;
    if (c.connected_at) options.push(['confirm','坐席确认客户已收悉']);
    dialog({title:'核对通知结果', fields:[
      {key:'action', label:'处理结果', type:'select', initial:'follow_up', options},
      {key:'manual_delivery',type:'checkbox',required:true,
        label:article.delivery_mode==='demo'?'已模拟人工补告全部必播内容':'坐席已向客户补告全部必播内容',
        when:v=>v.action==='confirm'&&needsSupplement},
      {key:'quote', label:'核实的客户答复', type:'area', required:true,
        initial:needsSupplement?'':article.confirmed_quote || article.suggested_quote || '', when:v => v.action === 'confirm'}],
      submit:v => request('review_notice', {call_id:c.id, action:v.action, quote:v.quote || '',
        manual_delivery:v.action==='confirm'&&needsSupplement&&!!v.manual_delivery})});
  }
  function confirmSale() {
    dialog({title:'确认本通已成交', hint:'核对客户和订单后，成交将计入此次拨打的统计。',
      confirm:'已核实成交', submit:() => request('confirm_sale', {call_id:c.id})});
  }
  function clear() {
    dialog({title:'清除此通私密内容', hint:'本通录音、转写、分析、自动答复记录以及关联的跟进待办和备注将被删除。拨号结果和停止联系状态保留。',
      danger:true, confirm:'清除', submit:() => request('delete_media', {call_id:c.id})});
  }

  return <>
    <div className="reader-title">
      <div><span className="section-kicker">{localTime(c.dialed_at || c.started_at)}</span>
        <h2>{c.name || '未填写姓名'}</h2><p>{mask(c.phone)}</p></div>
      <div className="call-outcomes"><Badge value={c.outcome} text={outcome[c.outcome]}/>
        {c.converted === 1 && <Badge value="done" text="已成交"/>}</div>
    </div>
    <div className="flow-actions">
      {!c.historical && c.outcome==='unknown_end' && <Btn disabled={!!s.active||!!s.unattended?.enabled}
        onClick={()=>dispatchDialog(dialog,{call_id:c.id,name:c.name,phone:c.phone,started_at:c.started_at,
          dialed:!!c.dialed_at,connected:!!c.connected_at},true)}>核实结束原因</Btn>}
      {editable && !active && c.dialed_at && article.body && openFollowup &&
        <Btn kind="primary" icon={CalendarPlus} disabled={postPaused||contact?.permission!=='allowed'}
          title={postPaused?'授权待复核':contact?.permission!=='allowed'?'客户已停联或许可待确认':'查看原话与跟进建议'}
          onClick={()=>openFollowup({contact_id:c.contact_id,call_id:c.id})}>安排跟进</Btn>}
      {editable && c.purpose === 'product' && c.connected_at && c.ended_at && !c.converted && <Btn onClick={confirmSale}>核实成交</Btn>}
      <Btn icon={Volume2} disabled={!c.recording} onClick={() => act(() => window.desk.playRecording(c.id))}>播放录音</Btn>
      {editable&&<><Btn disabled={!c.recording || busy || active || postPaused} onClick={() => process('asr')}>{busy ? '正在处理…' : '转写录音'}</Btn>
      <Btn disabled={!c.transcript || busy || active || postPaused} onClick={() => process('facts')}>提取要点</Btn>
      <Btn icon={Trash2} kind="quiet" disabled={busy || active || !canClear} onClick={clear}>清除内容</Btn></>}
    </div>
    {postPaused&&!active&&<p className="source">末轮来话授权待复核，本通已暂停事后云处理和跟进安排。</p>}
    {gemini?<p className="muted">Google Gemini 4 Live · 原生语音 · 本机直连　·　{c.gemini_consent_at?'已登记语音授权':'无有效语音授权'}</p>:
      c.voice_id && <p className="muted">播报音色　{s.voices?.find(v => v.id === c.voice_id)?.name || c.voice_id} · {c.voice_provider === 'fish' ? 'Fish Audio' : '本机音色'}　·　{c.audio_transport === 'rtc' ? '火山 RTC' : '本机直连'}{c.inference_provider === 'ark' && '　·　方舟 DeepSeek-V4.1-Flash'}</p>}
    {article && <section className="data-section article-history">
      <h3>{article.title} · v{article.version}</h3>
      <p className="source">{article.purpose==='notice'?'消息通知':'产品介绍'}{article.source && '　·　'+article.source}</p>
      <details><summary>本通使用的原文</summary><p className="article-prose">{article.body||'原文已清除'}</p></details>
      <ArticleTurns turns={article.turns||[]} active={active}/>
      {article.purpose==='notice'&&<div className="article-review">
        <p>{article.played_at?'必播内容已播完　'+localTime(article.played_at):
          article.delivery_mode==='legacy'?'历史记录 · 未核实完整播报':article.delivery_mode==='demo'?'文字预演 · 未向电话播报':'必播内容未播完'}</p>
        {article.manual_delivery_at&&<p>{article.delivery_mode==='demo'?'模拟人工补告':'坐席已补告'}　{localTime(article.manual_delivery_at)}</p>}
        <p>{article.confirmed_at?'已确认收悉':article.follow_up?'需跟进':article.suggested_quote?'待坐席核实收悉':'尚未确认收悉'}</p>
        {article.suggested_quote&&<p>客户答复　{article.suggested_quote}</p>}
        {article.confirmed_at&&<p>坐席确认　{localTime(article.confirmed_at)}　{article.confirmed_quote}</p>}
        {editable&&!active&&article.body&&<Btn onClick={review}>核对通知结果</Btn>}
      </div>}
    </section>}
    {receipt && !article && <section className="data-section">
      <h3>通知记录 · {receipt.name}</h3>
      <p>{receipt.case_ref}　·　v{receipt.version}　{receipt.source}</p>
      <p>播报：{receipt.played_at ? '已播完' : receipt.auditioned_at ? '本机试听已播完' : '未播完'}　结果：{receipt.result}</p>
      <p className="quote">{receipt.body || '正文记录已清除'}</p>
      {receipt.suggested_quote && <p>识别到的答复　{receipt.suggested_quote}</p>}
      {receipt.confirmed_at && <p>坐席确认　{localTime(receipt.confirmed_at)}　{receipt.confirmed_quote}</p>}
      {notice_turns?.map(turn => <p key={turn.id}><small>{turn.mode === 'preview' ? '文字演示' : turn.mode === 'audition' ? '本机播放' : '播前核验'} · {turn.topic}</small>　{turn.reply}</p>)}
    </section>}
    <section className="data-section"><h3>通话要点</h3>
      {facts ? Object.entries(names).map(([key, label]) => <div className="fact" key={key}>
        <span>{label}</span><div>{c.analysis[key]?.value || '未提及'}{c.analysis[key]?.evidence && <small>“{c.analysis[key].evidence}”</small>}</div>
      </div>) : <p className="muted">尚未生成分析结果</p>}
    </section>
    <section className="data-section"><h3>通话转写</h3><p className="preserve">{c.transcript || '尚无转写'}</p></section>
    {!!sdk_turns?.length && <section className="data-section"><h3>单通自动记录</h3><div className="sdk-turns">{sdk_turns.map(turn=>
      <article key={turn.id}>{turn.question&&<p>客户　{turn.question}</p>}<strong>{turn.reply}</strong>
        <small>{[turn.product_id,turn.version&&'v'+turn.version,turn.topic,turn.source].filter(Boolean).join(' · ')}</small>
      </article>)}</div></section>}
    {!!audit?.length && <section className="data-section"><h3>播报前核验</h3>{audit.map((item, i) =>
      <div className="faq" key={i}><strong>{item.product_name} · v{item.version} · {item.topic}</strong>
        <p>{item.answer}</p><small>{localTime(item.checked_at)}　{item.source}</small></div>)}</section>}
  </>;
}
