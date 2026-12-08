import React, {useEffect, useRef, useState} from 'react';
import {Bot, Send} from 'lucide-react';
import {readError, request} from './shared';

export default function ArticleDemo({s, refresh}) {
  const callId=s.active?.id;
  const enabled=Boolean(callId && s.single_auto?.active);
  const [text,setText]=useState(''), [turns,setTurns]=useState([]), [busy,setBusy]=useState(false), [error,setError]=useState('');
  const thread=useRef(null), pending=useRef(false);
  const [revision, reload]=useState(0);
  useEffect(()=>{
    if(!callId)return;
    let current=true;
    request('call_detail',{call_id:callId}).then(detail=>{
      if(current)setTurns((detail.article?.turns||[]).filter(turn=>turn.event==='preview'));
    }).catch(e=>{if(current)setError(readError(e));});
    return ()=>{current=false;};
  },[callId,enabled,s.logs?.[0]?.id,revision]);
  useEffect(()=>{
    if(thread.current)thread.current.scrollTop=thread.current.scrollHeight;
  },[turns.length]);
  async function submit(event) {
    event.preventDefault();
    const question=text.trim();
    if(!enabled||!question||pending.current)return;
    pending.current=true;setBusy(true);setError('');
    try {
      await request('article_demo_turn',{call_id:callId,text:question});
      setText('');reload(n=>n+1);await refresh();
    } catch(e){setError(readError(e));}
    finally{pending.current=false;setBusy(false);}
  }
  return <section className="sdk-demo" aria-label="模拟文章演练">
    <header><b><Bot size={17}/>模拟客户</b><span>文章对话 · 本机模拟</span></header>
    {callId ? <>
      {!!turns.length&&<div className="sdk-turns" ref={thread} aria-label="文章对话记录">{turns.map(turn=><article key={turn.turn_id}>
        {turn.question&&<p>模拟客户　{turn.question}</p>}<strong>{turn.text}</strong>
        <small>{(turn.citations||[]).map(c=>c.location||'第 '+c.paragraph+' 段').join('、')}</small>
      </article>)}</div>}
      {enabled ? <form onSubmit={submit}>
        <input aria-label="模拟客户输入" placeholder="模拟客户发言" maxLength={500} value={text} disabled={busy} onChange={e=>setText(e.target.value)}/>
        <button type="submit" disabled={busy||!text.trim()}><Send size={15}/>{busy?'处理中':'提交客户发言'}</button>
      </form> : <p>{s.runtime?.phase==='handoff'?'坐席可接手继续沟通。':'确认接通并登记授权后，可开始文章对话。'}</p>}
    </> : <p>在「模拟拨前检查」选择文章和模拟客户，开始文字演练。</p>}
    {error&&<p role="alert">{error}</p>}
  </section>;
}
