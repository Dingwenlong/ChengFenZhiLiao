import React,{useEffect,useState} from 'react';
import {Btn,Field,readError,request} from './shared';

export function NoticePreview({row,refreshToken}) {
  const [view,setView]=useState(null),[question,setQuestion]=useState(''),[response,setResponse]=useState(''),[error,setError]=useState('');
  useEffect(()=>{
    let current=true;setView(null);setResponse('');setError('');
    request('preview_notice',{queue_id:row.queue_id}).then(r=>{if(current)setView(r)}).catch(e=>{if(current)setError(readError(e))});
    return ()=>{current=false};
  },[row.queue_id,refreshToken]);
  async function ask(event){
    event.preventDefault();
    try{const v=await request('preview_notice',{queue_id:row.queue_id,question:question.trim()});setResponse(v.text);setError('')}
    catch(e){setError(readError(e))}
  }
  return <div className="notice-preview"><strong>{row.notice_name||row.notice_code} · {row.case_ref}</strong>
    {error&&<p role="alert">{error}</p>}{view&&<><p className="quote">{view.body}</p>
      <small>v{view.version}　{view.source}</small><form onSubmit={ask}>
        <input aria-label="模拟通知问题" value={question} onChange={e=>setQuestion(e.target.value)} placeholder="输入客户对本事项的问题"/>
        <Btn type="submit" disabled={!question.trim()}>预演通知问答</Btn></form>
      {response&&<p aria-live="polite">{response}</p>}</>}
  </div>;
}

export function ScheduleNotice({row,s,refresh,notify}){
  const [editing,setEditing]=useState(null),[code,choose]=useState(''),[day,setDay]=useState(''),[ref,setRef]=useState('');
  const [params,setParams]=useState({}),[error,setError]=useState(''),[busy,setBusy]=useState(false);
  const all=s.notices||[];
  const codes=[...new Set(all.map(r=>r.code))];
  const instant=Math.max(Date.now(),Date.parse(day+'T00:00:00+08:00')||0);
  const applicable=all.filter(r=>r.code===code&&Date.parse(r.starts)<=instant).sort((a,b)=>b.version-a.version)[0];
  const v=applicable?.status==='发布'&&(!applicable.ends||Date.parse(applicable.ends)>instant)?applicable:null;
  function open(edit){
    setEditing(edit?'edit':'new');choose(edit?row.notice_code:codes[0]||'');setDay(edit?row.scheduled_day:s.date);
    setRef(edit?row.case_ref:crypto.randomUUID());setParams(edit?JSON.parse(row.params_json):{});setError('');
  }
  async function save(event){
    event.preventDefault();if(busy)return;setBusy(true);
    try{await request('schedule_notice',{contact_id:row.id,queue_id:editing==='edit'?row.queue_id:null,
      code,day,case_ref:ref,params:Object.fromEntries((v?.fields||[]).map(k=>[k,params[k]||'']))});
      setEditing(null);await refresh();notify('通知排期已保存。')}
    catch(e){setError(readError(e))}finally{setBusy(false)}
  }
  return <section>
    {!editing?<div className="contact-detail-actions"><Btn onClick={()=>open(false)} disabled={!codes.length||row.permission!=='allowed'}>添加通知</Btn>
      {row.purpose==='notice'&&row.queue_status==='queued'&&<Btn onClick={()=>open(true)}>修改通知排期</Btn>}
      {!codes.length&&<small>先在话术手册发布通知。</small>}</div>:<form onSubmit={save}>
      <div className="notice-fields"><Field label="通知事项"><select value={code} disabled={editing==='edit'} onChange={e=>{choose(e.target.value);setParams({})}}>
        {codes.map(id=><option key={id} value={id}>{all.find(x=>x.code===id).name} · {id}</option>)}</select></Field>
        <Field label="通知排期"><input type="date" required min={s.date} value={day} onChange={e=>setDay(e.target.value)}/></Field>
        <Field label="业务事项号"><input readOnly={editing==='edit'} placeholder="留空自动生成" value={ref} onChange={e=>setRef(e.target.value)}/></Field>
        {v?.fields.map(name=><Field key={name} label={name}><input required maxLength={500} value={params[name]||''} onChange={e=>setParams({...params,[name]:e.target.value})}/></Field>)}
      </div>
      {v?<p className="quote">{v.body.replace(/\{\{([^{}]+)\}\}/g,(_,key)=>params[key]||'〔'+key+'〕')}</p>:<p>所选排期暂无有效版本。</p>}
      {error&&<p role="alert">{error}</p>}<div className="contact-detail-actions"><Btn type="submit" kind="primary" disabled={busy||!v}>保存通知排期</Btn>
      <Btn type="button" onClick={()=>setEditing(null)}>取消</Btn></div>
    </form>}
  </section>;
}
