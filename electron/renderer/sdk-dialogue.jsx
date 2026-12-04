import React,{useEffect,useRef,useState} from 'react';
import NoticeAudition from './notice-audition';
import {Bot,Send} from 'lucide-react';
import {request,readError} from './shared';

const toolLabels={select_faq:'查找审核答复',record_needs:'匹配需求',request_handoff:'转交人工',handoff:'转交人工',ask_clarification:'澄清需求',stop_call:'停止介绍',opt_out:'停止后续联系'};

export function TurnRecords({turns}) {
  if(!turns?.length)return null;
  return <div className="sdk-turns" aria-label="单通自动答复记录">{turns.map(t=><article key={t.id}>
    {t.question&&<p className="sdk-question">模拟客户　{t.question}</p>}
    <div><strong>{t.reply}</strong></div><small>{[t.product_id,t.version&&`v${t.version}`,t.topic,t.source,toolLabels[t.tool]].filter(Boolean).join(' · ')}</small>
  </article>)}</div>;
}

export default function SdkDialogue({s,refresh}) {
  const callId=s.active?.id;
  const [text,setText]=useState(''),[turns,setTurns]=useState([]),[waiting,setWaiting]=useState(false),[err,setErr]=useState('');
  const questions=useRef(new Map());const thread=useRef(null);
  const generation=useRef(0);
  const enabled=s.single_auto?.active&&s.sdk_demo_enabled;
  async function load(id,ticket) {
    const result=await request('call_detail',{call_id:id});
    const list=result.article ? result.article.turns.filter(t=>t.event==='preview').map(t=>({
      id:t.turn_id, reply:t.text, question:t.question, topic:result.article.title, version:result.article.version,
      source:t.citations.map(c=>c.location||'第 '+c.paragraph+' 段').join('、'),
    })) : result.notice?(result.notice_turns||[]).map(r=>({...r,source:result.notice.source,version:result.notice.version})):result.sdk_turns||[];
    if(generation.current===ticket)setTurns(list.map(row=>({...row,question:questions.current.get(row.id)||row.question||''})));return list;
  }
  useEffect(()=>{
    const ticket=++generation.current;questions.current.clear();setTurns([]);setText('');setErr('');
    if(callId)load(callId,ticket).catch(e=>{if(generation.current===ticket)setErr(readError(e))});
    return ()=>{generation.current++};
  },[callId]);
  useEffect(()=>{const panel=thread.current?.querySelector('.sdk-turns');if(panel)panel.scrollTop=panel.scrollHeight;},[turns.length]);
  useEffect(()=>{if(callId)load(callId,generation.current).catch(()=>{});},[callId,enabled,s.logs?.[0]?.id]);
  async function submit(e){
    e.preventDefault();const input=text.trim();if(!input||waiting||!enabled)return;
    setWaiting(true);setErr('');const ticket=generation.current;
    try{const response=await request('sdk_demo_turn',{text:input});const rows=await load(callId,ticket);if(ticket===generation.current){const last=rows.at(-1);if(last){questions.current.set(last.id,input);setTurns(rows.map(r=>({...r,question:questions.current.get(r.id)||''})));}setText('');if(!last&&response.plan?.text)setErr(response.plan.text);}await refresh()}
    catch(ex){if(ticket===generation.current)setErr(readError(ex))}
    finally{setWaiting(false)}
  }
  if(!s.sdk_demo_enabled)return null;
  return <section ref={thread} className="sdk-demo" aria-label="模拟客户工作台"><header><b><Bot size={17}/>模拟客户</b><span>{s.active?.article_id?'文章对话 · 本机模拟':s.active?.purpose==='notice'?'客户通知 · 本机模拟':s.sdk_demo_model==='live'?'在线模型 · 模拟文字':'离线模拟模型 · 真实 SDK 工作流'}</span></header>
    {callId?<><TurnRecords turns={turns}/>{enabled&&!s.active.article_id&&s.active.purpose==='notice'&&<NoticeAudition key={callId} callId={callId}/>}{enabled?<form onSubmit={submit}><input aria-label="模拟客户输入" placeholder="模拟客户发言，例如：多少钱？" maxLength={300} value={text} onChange={e=>setText(e.target.value)}/><button type="submit" disabled={waiting||!text.trim()} aria-label="提交客户发言"><Send size={15}/>{waiting?'处理中':'提交客户发言'}</button></form>:<p>{s.runtime?.phase==='handoff'?'当前通话保持中，坐席可接手继续沟通。':'确认接通并登记授权后，可开始本次通话任务。'}</p>}</>:<p>在「客户资料」点击「今日名单」，选择模拟客户拨打。本窗口使用独立记录。</p>}
    {err&&<p role="alert">{err}</p>}
  </section>
}
