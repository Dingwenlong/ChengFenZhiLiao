import React, {useState} from 'react';
import {Products} from './library';
import Articles from './articles';
import {Btn, Field, localTime, readError, request} from './shared';
import './notices.css';

const emptyDraft = () => ({
  code:'', name:'', version:1, status:'发布', starts:'', ends:'', source:'', body:'', questions:[],
});

function TemplateEditor({initial,onDone,onCancel,dialog}) {
  const [draft,setDraft]=useState(initial);
  const [samples,setSamples]=useState({});
  const set=(key,value)=>setDraft(prev=>({...prev,[key]:value}));
  const changeQuestion=(index,key,value)=>set('questions',draft.questions.map((q,i)=>i===index?{...q,[key]:value}:q));
  const fields=[...new Set([draft.body,...draft.questions.map(q=>q.a)].flatMap(s=>[...s.matchAll(/\{\{([^{}]+)\}\}/g)].map(m=>m[1])))];
  const render=text=>text.replace(/\{\{([^{}]+)\}\}/g,(_,name)=>samples[name]||'〔'+name+'〕');
  function publish(e){
    e.preventDefault();
    dialog({title:'发布通知版本',hint:draft.name+' · v'+draft.version+' 将按填写的生效时间用于通知任务。',
      fields:[{key:'reviewed',type:'checkbox',required:true,label:'正文、问答、来源及有效期已审核'}],confirm:'确认发布',
      submit:async()=>{await request('publish_notice',{record:{...draft,...(draft.status==='停用'?{body:'',questions:[],ends:''}:{})}});onDone(draft.code);}
    });
  }
  return <form className="notice-editor" onSubmit={publish}>
    <div className="notice-bar"><strong>编辑通知</strong><div><Btn type="button" onClick={onCancel}>取消</Btn><Btn type="submit" kind="primary">发布此版本</Btn></div></div>
    <div className="notice-fields">{[['code','通知编号'],['name','名称'],['version','版本'],['source','来源'],['starts','有效起始'],['ends','有效截止（可选）']].map(([k,label])=>
      <Field key={k} label={label}><input required={k!=='ends'} readOnly={k==='code'&&!!initial.code} type={k==='version'?'number':'text'} min={k==='version'?1:undefined}
        placeholder={['starts','ends'].includes(k)?'YYYY-MM-DD 或 YYYY-MM-DD HH:mm':''} value={draft[k]} onChange={e=>set(k,e.target.value)}/></Field>)}
      <Field label="状态"><select value={draft.status} onChange={e=>set('status',e.target.value)}><option>发布</option><option>停用</option></select></Field>
    </div>
    {draft.status==='发布'&&<>
      <Field label="通知正文" note="使用 {{预约时间}}、{{地点}} 等变量，每位客户单独填写。"><textarea rows={4} required value={draft.body} onChange={e=>set('body',e.target.value)}/></Field>
      <div className="notice-bar"><strong>常见问答</strong><Btn type="button" onClick={()=>set('questions',[...draft.questions,{q:'',a:''}])}>添加问答</Btn></div>
      {draft.questions.map((qa,i)=><div className="notice-question" key={i}>
        <Field label="问题"><input required value={qa.q} onChange={e=>changeQuestion(i,'q',e.target.value)}/></Field>
        <Field label="审核答复"><textarea required rows={2} value={qa.a} onChange={e=>changeQuestion(i,'a',e.target.value)}/></Field>
        <Btn type="button" onClick={()=>set('questions',draft.questions.filter((_,n)=>i!==n))}>移除</Btn>
      </div>)}
      <div className="notice-bar"><strong>文案预览</strong></div>
      {fields.length>0&&<div className="notice-fields">{fields.map(k=><Field key={k} label={k+'（预览值）'}><input value={samples[k]||''} onChange={e=>setSamples({...samples,[k]:e.target.value})}/></Field>)}</div>}
      <p className="quote">{render(draft.body)||'填写正文后可预览。'}</p>
      {draft.questions.map((q,i)=><p key={i}>{q.q}　{render(q.a)}</p>)}
    </>}
  </form>;
}

function Notices({s,dialog,refresh,notify}) {
  const [selection,select]=useState('');
  const [draft,edit]=useState(null);
  const [review,showReview]=useState(null);
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState('');
  const entries=s.notices||[];
  const selected=entries.find(e=>e.code+'@'+e.version===selection)||entries[0];
  const context=selected?{code:selected.code,version:selected.version}:{};
  async function operation(action){
    if(busy)return;
    setBusy(true);setError('');
    try{await action()}catch(e){setError(readError(e))}finally{setBusy(false)}
  }
  function importPreview(kind){operation(async()=>{
    const result=await window.desk.importFile(kind,context);
    if(result)showReview(result);
  })}
  function nextVersion(){
    const r=selected;
    edit({...emptyDraft(),code:r.code,name:r.name,source:r.source,body:r.body,questions:Object.entries(r.faqs).map(([q,a])=>({q,a})),
      version:Math.max(...entries.filter(e=>e.code===r.code).map(e=>e.version))+1,starts:s.date});
  }
  return <div className="notice-workspace">
    {error&&<p role="alert" className="error-inline">{error}</p>}
    {review?<><div className="notice-bar"><strong>导入预览 · {review.rows.length} 行</strong><div>
      <Btn disabled={busy} onClick={()=>{showReview(null);setError('')}}>取消导入</Btn>
      <Btn kind="primary" disabled={!review.valid||busy} onClick={()=>operation(async()=>{
        await request('notice_commit',{token:review.token});showReview(null);await refresh();notify('通知资料已保存。');
      })}>确认导入</Btn></div></div>
      <table className="notice-review"><thead><tr>{['行','事项','排期','正文预览','检查结果'].map(t=><th key={t}>{t}</th>)}</tr></thead><tbody>
        {review.rows.map(r=><tr key={r.line}><td>{r.line}</td><td>{r.label}{r.version&&' · v'+r.version}</td><td>{r.day||'—'}</td><td>{r.body||'—'}</td><td>{r.error||r.detail||'通过'}</td></tr>)}
      </tbody></table></>:draft?<TemplateEditor initial={draft} dialog={dialog} onCancel={()=>edit(null)} onDone={code=>{edit(null);select(code+'@'+draft.version);notify('通知版本已发布。')}}/>:<>
      <div className="notice-bar"><span>{entries.length} 个通知版本</span><div>
        <Btn disabled={busy} onClick={()=>operation(()=>window.desk.saveTemplate('notices'))}>话术模板</Btn>
        <Btn disabled={busy} onClick={()=>importPreview('notices')}>导入通知话术</Btn>
        <Btn kind="primary" onClick={()=>edit({...emptyDraft(),starts:s.date})}>新建通知</Btn>
      </div></div>
      {selected?<><Field label="通知版本"><select value={selected.code+'@'+selected.version} onChange={e=>select(e.target.value)}>
        {entries.map(e=><option key={JSON.stringify([e.code,e.version])} value={e.code+'@'+e.version}>{e.name} · {e.code} · v{e.version} · {e.effective_status}</option>)}
      </select></Field>
      <div className="notice-bar"><strong>{selected.name}</strong><div><Btn onClick={nextVersion}>编辑新版本</Btn>
        {['有效','待生效'].includes(selected.effective_status)&&<><Btn disabled={busy} onClick={()=>operation(()=>window.desk.saveTemplate('notice_cases',context))}>下载专用名单模板</Btn>
        <Btn disabled={busy} onClick={()=>importPreview('notice_cases')}>导入通知名单</Btn></>}</div></div>
      <p className="source">来源　{selected.source}　·　{localTime(selected.starts)} 至 {selected.ends?localTime(selected.ends):'长期'}</p>
      <p className="quote">{selected.body||'本版停用通知'}</p>
      {Object.entries(selected.faqs).map(([q,a])=><div className="faq" key={q}><strong>{q}</strong><p>{a}</p></div>)}
      </>:<p className="contact-load">新建或导入一条通知后，即可准备专属名单。</p>}
    </>}
  </div>;
}

export default function Handbook(props){
  const [section,setSection]=useState(props.previewId?'products':'articles');
  if(section==='articles')return <Articles {...props} openLegacy={()=>setSection('products')}/>;
  return <><div className="under-tabs handbook-types" aria-label="旧版话术资料">
    <button onClick={()=>{props.setPreviewId(null);setSection('articles');}}>返回文章</button>
    <button className={section==='products'?'on':''} aria-pressed={section==='products'} onClick={()=>setSection('products')}>产品推荐</button>
    <button className={section==='notices'?'on':''} aria-pressed={section==='notices'} onClick={()=>setSection('notices')}>客户通知</button>
  </div>{section==='products'?<Products {...props}/>:<Notices {...props}/>}</>;
}
