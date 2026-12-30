import React, {useEffect, useRef, useState} from 'react';
import {AlertCircle, BookOpen, CalendarDays, Headphones, MessageCircle, PhoneCall, Plus, RotateCcw, Save, Send, ShoppingBag} from 'lucide-react';
import {Btn, Empty, Field, readError, request, SearchBox} from './shared';
import {LiquidOrb} from './liquid-orb';
import './assistants.css';

const templates = {
  product: ['产品顾问','product',ShoppingBag,'了解客户对产品的需求','投诉、下单、议价'],
  appointment: ['预约专员','notice',CalendarDays,'确认客户能否按预约时间到店','改约、改期、取消预约'],
  follow_up: ['客户回访','notice',PhoneCall,'了解客户对服务的满意度','投诉、不满意、要求回电'],
  notification: ['通知专员','notice',MessageCircle,'确认客户是否收到本次通知','信息有误、不是本人'],
  after_sales: ['售后助手','notice',Headphones,'了解客户遇到的使用问题','投诉、退款、换货、赔偿'],
};
const purposeLabel = purpose => purpose === 'product' ? '产品介绍' : '客户通知';
const optionsFor = template => ({template,goal:templates[template][3],handoff:templates[template][4]});
function draftFor(item) {
  if(!item)return {...optionsFor('product'),name:'',style:'concise',strategy:'guided',articles:[],dialogue_provider:'',voice_id:''};
  const {id,revision,name,template,style,strategy,goal,articles,handoff,dialogue_provider='',voice_id=''}=item;
  return {id,revision,name,template,style,strategy,goal,articles,handoff:handoff.join('、'),dialogue_provider,voice_id};
}
function Policy({draft,edit,voices=[]}) {
  return <div className="assistant-fields">
    <Field label="助手名称">
      <input value={draft.name} maxLength={40} placeholder="给助手起个名字" onChange={e=>edit({name:e.target.value})}/>
    </Field>
    <Field label="业务模板">
      <select value={draft.template} onChange={e=>edit(optionsFor(e.target.value))}>
        {Object.entries(templates).map(([id,[label,purpose]])=>
          <option key={id} value={id}>{label} · {purposeLabel(purpose)}</option>)}
      </select>
    </Field>
    <Field label="默认任务目标" note="任务中可以单独调整。助手根据目标选择追问，目标原文不会读给客户。">
      <input value={draft.goal} maxLength={300} onChange={e=>edit({goal:e.target.value})}/>
    </Field>
    <Field label="开场风格">
      <select value={draft.style} onChange={e=>edit({style:e.target.value})}>
        <option value="concise">简洁</option><option value="warm">亲切</option><option value="formal">正式</option>
      </select>
    </Field>
    <Field label="问答策略">
      <select value={draft.strategy} onChange={e=>edit({strategy:e.target.value})}>
        <option value="guided">主动询问，围绕目标追问</option><option value="direct">只介绍事项并回答问题</option>
      </select>
    </Field>
    <Field label="首选模型" note="选择助手时自动填入，可在任务中更改。">
      <select aria-label="首选模型" value={draft.dialogue_provider} onChange={e=>edit({dialogue_provider:e.target.value})}>
        <option value="">跟随任务</option><option value="ark">火山方舟 DeepSeek</option>
        <option value="gemini_live">Google Gemini 4 Live</option>
      </select>
    </Field>
    <Field label="首选音色" note="仅方舟正式通话使用，Gemini 和演练不使用。">
      <select aria-label="首选音色" value={draft.voice_id} onChange={e=>edit({voice_id:e.target.value})}>
        <option value="">跟随设备</option>
        {voices.map(v=><option key={v.id} value={v.id}>{v.name}{v.tone?' · '+v.tone:''}{v.local===false?'（需 Fish Audio）':''}</option>)}
      </select>
    </Field>
    <Field label="转人工关键词" note="用顿号分隔，最多 12 个。客户要求人工或资料不足时，助手也会转人工。">
      <input value={draft.handoff} placeholder="如投诉、改期、退款" onChange={e=>edit({handoff:e.target.value})}/>
    </Field>
  </div>;
}

function Knowledge({articles,refs,invalid,change,go}) {
  const [query,setQuery] = useState('');
  const remove = id => refs.filter(ref=>ref.id!==id);
  const pin = item => change([...remove(item.id), {id:item.id,version:item.version,title:item.title}]);
  const available = articles.filter(a=>!invalid.some(r=>r.id===a.id)&&a.title.toLowerCase().includes(query.trim().toLowerCase()));
  return <div className="assistant-knowledge">
    <p>报价、时间和地点以主文章为准。补充问答请在辅助文章中单独写一行「# 主文章标题」，在下方填写适用内容。例如主文章叫「随行杯」，就写「# 随行杯」。</p>
    <div className="assistant-tools">
      <SearchBox v={query} set={setQuery} placeholder="搜索可关联的文章"/>
      <Btn icon={BookOpen} onClick={go}>管理文章</Btn>
    </div>
    {invalid.map(ref=>{
      const latest = articles.find(a=>a.id===ref.id);
      return <div className="assistant-stale" key={ref.id}>
        <span>{ref.title} · v{ref.version} {latest?'已更新':'已停用或用途不符'}</span>
        {latest&&<Btn onClick={()=>pin(latest)}>确认使用 v{latest.version}</Btn>}
        <Btn onClick={()=>change(remove(ref.id))}>移除</Btn>
      </div>;
    })}
    {available.map(a=>{
      const selected = refs.some(ref=>ref.id===a.id);
      return <label className="assistant-source" key={a.id}>
        <input type="checkbox" checked={selected} disabled={!selected&&refs.length>=20}
          onChange={()=>selected?change(remove(a.id)):pin(a)}/>
        <span>{a.title}</span><small>v{a.version}</small>
      </label>;
    })}
    {!available.length&&!invalid.length&&<p>{query?'未找到匹配的文章。':'还没有可用的同用途文章，请先启用一篇。'}</p>}
    <small>{refs.length?'已关联 '+refs.length+' / 20 篇，文章更新后需重新确认。':'未关联文章时，任务可选任一篇已启用的同用途文章。'}</small>
  </div>;
}

function Preview({profile,articles}) {
  const [id,select] = useState(articles[0]?.id);
  const article = articles.find(a=>a.id===id);
  const [params,setParams] = useState({});
  const [turns,setTurns] = useState([]);
  const [question,setQuestion] = useState('');
  const [error,setError] = useState('');
  const [busy,setBusy] = useState(false);
  const lock = useRef(false), bottom = useRef(null);
  const last = turns.at(-1);
  const ended = last?.end||last?.kind==='ack'||turns.length>=10;
  useEffect(()=>{if(last)bottom.current?.scrollIntoView?.({block:'nearest'})},[last]);
  function clear(){
    setTurns([]);setQuestion('');setError('');
  }
  async function ask(event) {
    event.preventDefault();
    if(!article||lock.current||ended||(last&&!question.trim()))return;
    lock.current=true;setBusy(true);setError('');
    try{
      const plan=await request('assistant_preview',{assistant_id:profile.id,expected_revision:profile.revision,
        article_id:article.id,article_version:article.version,question:question.trim(),params,
        history:turns.slice(1).map(t=>t.question)});
      setTurns(old=>[...old,plan]);setQuestion('');
    }catch(err){setError(readError(err))}
    finally{setBusy(false);lock.current=false}
  }
  return <form className="assistant-preview" onSubmit={ask}>
    <p>仅使用虚构资料在本地预演，不拨号、不请求云服务。</p>
    {!last?<div className="assistant-params">
      <Field label="预演主文章">
        <select value={article?.id||''} disabled={busy} onChange={e=>{select(Number(e.target.value));setParams({});clear()}}>
          {!article&&<option value="">选择已启用的文章</option>}
          {articles.map(a=><option key={a.id} value={a.id}>{a.title} · v{a.version}</option>)}
        </select>
      </Field>
      {article?.fields?.map(f=><Field key={f} label={f}>
        <input required disabled={busy} maxLength={200} value={params[f]||''} onChange={e=>setParams({...params,[f]:e.target.value})}/>
      </Field>)}
      <Btn type="submit" kind="primary" icon={MessageCircle} disabled={busy||!article}>预演开场</Btn>
    </div>:<>
      <div className="assistant-thread" role="log" aria-label="预演对话">
        {turns.map(turn=><article key={turn.turn_id}>
          {turn.question&&<p className="assistant-customer">{turn.question}</p>}
          <p>{turn.text}</p>
          {turn.citations?.map((c,i)=><details key={i}>
            <summary>{c.title||article?.title} · v{c.version||article?.version} · 第 {c.paragraph} 段</summary>
            <p>{c.text}</p>
          </details>)}
        </article>)}
      </div>
      <div className="assistant-tools" ref={bottom}>
        {ended?<p>本次预演已结束。</p>:<>
          <input aria-label="模拟客户发言" placeholder="输入模拟客户的发言" value={question}
            maxLength={500} disabled={busy} onChange={e=>setQuestion(e.target.value)}/>
          <Btn type="submit" kind="primary" icon={Send} disabled={busy||!question.trim()}>发送</Btn>
        </>}
        <Btn type="button" icon={RotateCcw} disabled={busy} onClick={clear}>重新预演</Btn>
      </div>
    </>}
    {error&&<p role="alert">{error}</p>}
  </form>;
}

export default function Assistants({s,go,notify,refresh,dialog,registerLeaveGuard}) {
  const profiles = s.assistants||[];
  const [id,select] = useState(profiles[0]?.id);
  const saved = profiles.find(p=>p.id===id);
  const [draft,setDraft] = useState(()=>draftFor(saved));
  const [tab,setTab] = useState('policy');
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState('');
  const lock = useRef(false);
  const dirty = JSON.stringify(draft)!==JSON.stringify(draftFor(saved));
  const purpose = templates[draft.template][1];
  const articles = (s.articles||[]).filter(a=>a.enabled&&a.purpose===purpose);
  const refs = draft.articles;
  const invalid = refs.filter(ref=>!articles.some(a=>a.id===ref.id&&a.version===ref.version));
  const available = articles.filter(a=>!refs.length||refs.some(ref=>ref.id===a.id));
  function open(profile){
    select(profile?.id);setDraft(draftFor(profile));setTab('policy');setError('');
  }
  function leave(action){
    if(dirty&&dialog)dialog({title:'放弃未保存的修改？',hint:'离开后将恢复上次保存的助手配置。',confirm:'放弃修改',submit:action});
    else action();
  }
  useEffect(()=>{
    if(!registerLeaveGuard)return;
    return registerLeaveGuard(dirty?leave:null);
  },[dirty,registerLeaveGuard,dialog]);
  function edit(values){setDraft(d=>({...d,...values}));setError('')}
  async function save(){
    if(lock.current)return;
    lock.current=true;setBusy(true);setError('');
    try{
      const profile=await request('assistant_save',{
        ...(draft.id?{assistant_id:draft.id,expected_revision:draft.revision}:{}),
        name:draft.name.trim(),template:draft.template,goal:draft.goal.trim(),style:draft.style,strategy:draft.strategy,
        dialogue_provider:draft.dialogue_provider,voice_id:draft.voice_id,
        handoff:draft.handoff.split(/[、，,；;]/).map(w=>w.trim()).filter(Boolean),
        articles:refs.map(({id,version})=>({id,version})),
      });
      await refresh();open(profile);notify('助手已保存。');
    }catch(err){setError(readError(err))}
    finally{lock.current=false;setBusy(false)}
  }
  return <section className="assistant-workspace" aria-label="AI 助手">
    <div className="assistant-tools">
      <h2>AI 助手</h2>
      <Btn kind="primary" icon={Plus} disabled={busy} onClick={()=>leave(()=>open())}>新建助手</Btn>
    </div>
    <div className="assistant-layout">
      <aside className="assistant-list" aria-label="助手列表">
        {profiles.map(p=>{
          const Icon=templates[p.template][2];
          return <button key={p.id} type="button" aria-current={p.id===id?'true':undefined} disabled={busy}
            onClick={()=>p.id!==id&&leave(()=>open(p))}>
            <Icon size={19}/><span><strong>{p.name}</strong>
              <small>{p.stale?'知识库待核对':purposeLabel(p.purpose)+' · '+(p.article_ids.length?p.article_ids.length+' 篇文章':'未限定文章')}</small>
            </span>
          </button>;
        })}
      </aside>
      <section className="assistant-editor">
        <header>
          <LiquidOrb phase="idle"/>
          <div><h3>{draft.name||'新助手'}</h3><small>{purposeLabel(purpose)} · {refs.length?'已关联 '+refs.length+' 篇文章':'未限定文章'}{draft.id?' · v'+draft.revision:''}</small></div>
        </header>
        <div className="assistant-tabs">
          {[['policy','对话设置'],['knowledge','知识库'],['preview','本地预演']].map(([key,label])=>
            <button key={key} type="button" disabled={busy} aria-pressed={tab===key} onClick={()=>setTab(key)}>{label}</button>)}
        </div>
        <div className="assistant-content" key={tab}>
          {tab==='policy'?<Policy draft={draft} edit={edit} voices={s.voices}/>:
            tab==='knowledge'?<Knowledge articles={articles} refs={refs} invalid={invalid}
              change={articles=>edit({articles})} go={()=>leave(()=>go('articles'))}/>:
            !saved||dirty||invalid.length?<Empty title="请先核对并保存助手" description="预演使用最新保存的设置和已确认版本的文章。"/>:
            !available.length?<Empty title="还没有可预演的文章" action={<Btn onClick={()=>go('articles')}>管理文章</Btn>}/>:
            <Preview profile={saved} articles={available}/>}
        </div>
        <footer>
          {error?<p role="alert">{error}</p>:invalid.length?
            <button type="button" className="assistant-review" onClick={()=>setTab('knowledge')}><AlertCircle size={15}/>请核对 {invalid.length} 篇关联文章</button>:
            <small>{dirty?'有未保存的修改':'修改助手后，已有任务需重新核对。'}</small>}
          {saved&&dirty&&<Btn kind="quiet" disabled={busy} onClick={()=>open(saved)}>还原</Btn>}
          <Btn kind="primary" icon={Save} onClick={save}
            disabled={busy||!dirty||!draft.name.trim()||!draft.goal.trim()||!!invalid.length}>{busy?'保存中…':'保存助手'}</Btn>
        </footer>
      </section>
    </div>
  </section>;
}
