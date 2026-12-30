import React,{useEffect,useMemo,useState} from 'react';
import {ChevronLeft,ChevronRight,FileUp,UserRoundPlus} from 'lucide-react';
import {Btn,Empty,Field,SearchBox,mask,request,readError} from './shared';

export const purposes={product:'产品介绍',notice:'消息通知'};
export const models={ark:'火山方舟 DeepSeek',gemini_live:'Google Gemini 4 Live'};
export const limit=300;
const timingOptions=[
  {key:'ring_timeout',label:'等待接听时长',seconds:[30,45,60]},
  {key:'interval_seconds',label:'确认挂机后最短间隔',seconds:[1,3,5,10,30,60]},
];

export function callTiming(task) {
  return {ring_timeout:task.ring_timeout??45,interval_seconds:task.interval_seconds??3};
}

export function timingLabel(task) {
  const timing=callTiming(task);
  return '等待接听 '+timing.ring_timeout+' 秒，确认挂机后至少间隔 '+timing.interval_seconds+' 秒';
}

export function matchingAssistant(assistant,task) {
  return !assistant.stale&&assistant.purpose===task.purpose&&(!assistant.article_ids?.length||
    !task.article_id||assistant.article_ids.includes(task.article_id));
}

export function selectedArticle(task,articles) {
  return articles.find(a=>a.id===task.article_id&&a.version===task.article_version&&a.enabled&&a.purpose===task.purpose);
}

export function TaskForm({task,s,edit,navigate}) {
  const articles=(s.articles||[]).filter(a=>a.enabled&&a.purpose===task.purpose);
  const article=selectedArticle(task,articles);
  const timing=callTiming(task);
  const assistants=(s.assistants||[]).filter(a=>matchingAssistant(a,task));
  const staleAssistant=task.assistant_id&&!assistants.some(a=>a.id===task.assistant_id&&a.revision===task.assistant_revision);
  function chooseArticle(value) {
    const next=articles.find(a=>a.id===Number(value));
    const fields={article_id:next?.id,article_title:next?.title,article_version:next?.version};
    const assistant=assistants.find(a=>a.id===task.assistant_id);
    if(assistant&&!matchingAssistant(assistant,{...task,...fields}))fields.assistant_id=null;
    edit(fields);
  }
  function chooseAssistant(value) {
    const assistant=assistants.find(a=>a.id===Number(value));
    const previous=assistants.find(a=>a.id===task.assistant_id);
    const keepGoal=task.goal?.trim()&&task.goal!==previous?.goal;
    edit({assistant_id:assistant?.id||null,assistant_revision:assistant?.revision,goal:keepGoal?task.goal:assistant?.goal||'',
      ...(!s.article_demo_enabled&&assistant?.dialogue_provider?{dialogue_provider:assistant.dialogue_provider}:{})});
  }
  return <div className="task-form">
    <Field label="任务名称">
      <input aria-label="任务名称" maxLength={80} placeholder="例如，周五门店预约提醒" value={task.name} onChange={e=>edit({name:e.target.value})}/>
    </Field>
    <Field label="计划日期">
      <input aria-label="计划日期" type="date" value={task.scheduled_day} onChange={e=>edit({scheduled_day:e.target.value})}/>
    </Field>
    <Field label="业务类型">
      <select aria-label="业务类型" value={task.purpose}
        onChange={e=>edit({purpose:e.target.value,article_id:null,article_title:'',article_version:null,assistant_id:null})}>
        {Object.entries(purposes).map(([k,title])=><option value={k} key={k}>{title}</option>)}
      </select>
    </Field>
    <Field label="文章及版本">
      <select aria-label="文章及版本" value={article?.id||''} onChange={e=>chooseArticle(e.target.value)}>
        <option value="">{task.article_id&&!article?'原版本已失效，请重新选择':'选择已启用的文章'}</option>
        {articles.map(a=><option key={a.id} value={a.id}>{a.title} · v{a.version}</option>)}
      </select>
    </Field>
    {!articles.length&&<p className="task-note full">暂无已启用的{purposes[task.purpose]}文章。
      <button className="text-btn" onClick={()=>navigate('articles')}>前往话术手册</button></p>}
    {task.article_id&&!article&&<p className="task-alert full" role="alert">「{task.article_title}」v{task.article_version} 已更新或停用。请重新选择文章并核对客户字段。</p>}
      <Field label="业务助手" note={!s.article_demo_enabled&&task.dialogue_provider==='ark'&&task.assistant_id?
        '播报音色 · '+(s.voices?.find(v=>v.id===assistants.find(a=>a.id===task.assistant_id)?.voice_id)?.name||'跟随设备设置'):''}>
      <select aria-label="业务助手" value={staleAssistant?'stale':task.assistant_id||''} onChange={e=>chooseAssistant(e.target.value)}>
        {staleAssistant&&<option value="stale" disabled>助手已更新，请重新选择</option>}
        <option value="">不指定助手</option>
        {assistants.map(a=><option key={a.id} value={a.id}>{a.name}</option>)}
      </select>
    </Field>
    <Field label="来电单位或服务名称">
      <input aria-label="来电单位或服务名称" maxLength={60} placeholder="接通后向客户说明" value={task.caller_name}
        onChange={e=>edit({caller_name:e.target.value})}/>
    </Field>
    <Field label="业务目标">
      <textarea rows={2} aria-label="业务目标" maxLength={400} placeholder="本次联系要确认什么？" value={task.goal}
        onChange={e=>edit({goal:e.target.value})}/>
    </Field>
    {!s.article_demo_enabled&&<><Field label="对话模型">
      <select aria-label="对话模型" value={task.dialogue_provider} onChange={e=>edit({dialogue_provider:e.target.value})}>
        {Object.entries(models).map(([k,title])=><option key={k} value={k}>{title}</option>)}
      </select>
    </Field>
    {timingOptions.map(({key,label,seconds})=><Field label={label} key={key}>
      <select aria-label={label} value={timing[key]} onChange={e=>edit({[key]:Number(e.target.value)})}>
        {seconds.map(n=><option value={n} key={n}>{n} 秒</option>)}
      </select>
    </Field>)}
    <label className="task-check full">
      <input type="checkbox" checked={!!task.record_calls} onChange={e=>edit({record_calls:e.target.checked})}/>经客户同意后录音
    </label>
    {task.record_calls&&<div className="full"><Field label="录音补充告知（可选）">
      <input aria-label="录音补充告知" maxLength={400} placeholder="例如，说明录音用途和保存期限" value={task.consent_note}
        onChange={e=>edit({consent_note:e.target.value})}/>
    </Field></div>}
    <p className="task-note full">计划日期仅用于排期。到期后仍需人工确认，保存草稿不会自动拨号。</p></>}
    {s.article_demo_enabled&&<p className="task-note">使用本机模拟资料逐通演练，无需录音、云服务或手机。</p>}
  </div>;
}

export function customerLabel(row) {
  return [row.name||'未填写姓名',mask(row.phone)].join(' · ');
}

export function matchesCustomer(row,keyword) {
  const term=keyword.trim().toLowerCase();
  return !term||[row.name,row.phone].some(value=>String(value||'').toLowerCase().includes(term));
}

export function Pager({page,setPage,total,size}) {
  const pages=Math.ceil(total/size);
  if(pages<=1)return null;
  return <nav className="task-pager" aria-label="名单分页">
    <Btn kind="quiet" aria-label="上一页" disabled={page<=1} icon={ChevronLeft} onClick={()=>setPage(page-1)}/>
    <span>{page} / {pages}</span>
    <Btn kind="quiet" aria-label="下一页" disabled={page>=pages} icon={ChevronRight} onClick={()=>setPage(page+1)}/>
  </nav>;
}

export function Recipients({task,article,contacts,edit,importRows,importReport,navigate,showForm,canImport,crm}) {
  const [query,setQuery]=useState('');
  const [profiles,setProfiles]=useState(new Map());
  const [intent,setIntent]=useState('');
  const [error,setError]=useState('');
  useEffect(()=>{
    if(!crm)return;
    let current=true;
    request('crm_profiles').then(data=>{
      if(current)setProfiles(new Map(data.map(p=>[p.contact_id,p])));
    }).catch(e=>{if(current)setError(readError(e));});
    return ()=>{current=false;};
  },[crm]);
  const [onlySelected,filter]=useState(false);
  const [number,setPage]=useState(1);
  const permitted=row=>row.permission==='allowed'&&(!article||!row.contact_scope||['both',article.purpose].includes(row.contact_scope));
  const picked=useMemo(()=>new Map(task.recipients.map(row=>[row.contact_id,row])),[task.recipients]);
  const rows=useMemo(()=>{
    const people=new Map(contacts.map(row=>[row.id,{...row,contact_id:row.id}]));
    for(const row of picked.values())if(!people.has(row.contact_id))people.set(row.contact_id,row);
    const term=query.trim().toLowerCase();
    return Array.from(people.values()).filter(row=>{
      const profile=profiles.get(row.contact_id);
      return (!intent||profile?.intent===intent)&&
        (matchesCustomer(row,query)||profile?.tags?.some(tag=>tag.toLowerCase().includes(term)))&&
        (picked.has(row.contact_id)||(!onlySelected&&permitted(row)));
    });
  },[picked,contacts,onlySelected,query,intent,profiles,article]);
  const size=20;
  const page=Math.min(number,Math.max(1,Math.ceil(rows.length/size)));
  const visible=rows.slice((page-1)*size,page*size);
  const fields=article?.fields||[];
  const checked=visible.length>0&&visible.every(row=>picked.has(row.contact_id));
  function toggle(targets,select) {
    const next=new Map(picked);
    for(const row of targets){
      if(!select)next.delete(row.contact_id);
      else if(!next.has(row.contact_id)&&permitted(row)){
        const params=fields.includes('姓名')&&row.name?{'姓名':row.name}:{};
        next.set(row.contact_id,{...row,status:'pending',params});
      }
    }
    edit({recipients:[...next.values()]});
  }
  function changeField(row,field,value) {
    const person=picked.get(row.contact_id);
    const next=new Map(picked);
    next.set(row.contact_id,{...person,params:{...person.params,[field]:value}});
    edit({recipients:[...next.values()]});
  }
  if(!article)return <Empty title="请先选择文章" description="选择后即可按文章字段准备客户资料。"
    action={<Btn onClick={showForm}>选择文章</Btn>}/>;
  return <div className="task-roster">
    <div className="task-roster-head">
      <strong>已选 {picked.size} / {limit} 人</strong>
      <Btn icon={FileUp} onClick={importRows} disabled={!canImport} title={canImport?'导入 CSV 或 XLSX 名单':'请先结束通话和批次'}>批量导入</Btn>
    </div>
    <p className="task-note">CSV 或 XLSX 表头为 <b>{[...new Set(['姓名','手机号',...fields])].join('、')}</b>。手机号必填，姓名选填。导入将写入客户库，新增号码需在客户资料核实许可后才可拨打。</p>
    {importReport&&<p role="status" className="task-import">{importReport}</p>}
    <div className="task-roster-head">
      <SearchBox v={query} set={text=>{setQuery(text);setPage(1);}} placeholder={crm?'搜索姓名、号码或标签':'搜索姓名或手机号'}/>
      {crm&&<select aria-label="按客户意向选择" value={intent} onChange={e=>{setIntent(e.target.value);setPage(1);}}>
        <option value="">全部意向</option><option value="high">高意向</option><option value="medium">中意向</option>
        <option value="low">低意向</option><option value="customer">已购客户</option><option value="unknown">未评估</option>
      </select>}
      <label className="task-check"><input type="checkbox" checked={onlySelected}
        onChange={e=>{filter(e.target.checked);setPage(1);}}/>只看已选</label>
      <button className="text-btn" disabled={!visible.length} onClick={()=>toggle(visible,!checked)}>{checked?'取消本页全选':'全选本页'}</button>
    </div>
    {error&&<p className="task-alert" role="alert">{error}</p>}
    {visible.map(row=>{
      const selected=picked.get(row.contact_id);
      return <div className="task-person" key={row.contact_id}>
        <label className="task-check"><input type="checkbox" checked={!!selected}
          aria-label={'选择 '+customerLabel(row)} onChange={e=>toggle([row],e.target.checked)}/>
          <b>{row.name||'未填写姓名'}</b><span>{mask(row.phone)}</span>
          {!!profiles.get(row.contact_id)?.tags?.length&&<small>{profiles.get(row.contact_id).tags.slice(0,2).join(' · ')}</small>}
          {row.permission==='pending'&&<strong>待核实许可</strong>}
          {row.permission==='blocked'&&<strong>已停止联系，请移除</strong>}
          {row.permission==='allowed'&&row.contact_scope&&article&&
            ![article.purpose,'both'].includes(row.contact_scope)&&<strong>许可不含本次用途</strong>}
        </label>
        {selected&&!!fields.length&&<div className="task-fields">{fields.map(field=>
          <Field key={field} label={field}>
            <input aria-label={customerLabel(row)+' · '+field} maxLength={200} value={selected.params?.[field]??''}
              onChange={e=>changeField(row,field,e.target.value)}/>
          </Field>)}</div>}
      </div>;
    })}
    {!visible.length&&<Empty icon={UserRoundPlus} title={query?'未找到匹配客户':onlySelected?'尚未选择客户':'暂无可选客户'}
      description="仅显示已获联系许可的客户和本任务已选名单。"
      action={!onlySelected&&!query?<Btn onClick={()=>navigate('contacts')}>前往客户资料</Btn>:null}/>}
    <Pager page={page} setPage={setPage} total={rows.length} size={size}/>
  </div>;
}
