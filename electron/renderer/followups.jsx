import React, {useEffect, useRef, useState} from 'react';
import {ArrowLeft, CalendarClock, ChevronLeft, ChevronRight, CircleCheck, Clock3, FileText, Plus} from 'lucide-react';
import {Badge, Btn, Empty, Field, SearchBox, localTime, mask, names, outcome, readError, request} from './shared';
import './followups.css';

const kinds = {followup:'人工跟进', callback:'预约回拨'};
const states = {open:'待处理', due:'已到期', today:'今日待办', done:'已完成', cancelled:'已取消', all:'全部状态'};
const stages = {
  pending:'待复盘', notice_pending:'通知待核实', notice_followup:'通知需跟进', notice_confirmed:'已确认收悉',
  product_pending:'产品待复盘', product_won:'已成交', product_lost:'未成交', product_other:'产品未接通', all:'全部结果',
};
const pageSize = 30;
const options = labels=>Object.entries(labels).map(([key,title])=><option key={key} value={key}>{title}</option>);
const person = row=>(row.name||'未填写姓名')+'　'+mask(row.phone);

function Source({context, changeCall, useSuggestion}) {
  const call=context?.call;
  return <aside className="crm-evidence" aria-label="跟进依据">
    <h3><FileText size={17}/>跟进依据</h3>
    {!context?<p className="muted">选择客户后，可查看该客户的通话记录。</p>:<>
      <Field label="关联通话">
        <select value={call?.call_id||''} onChange={e=>changeCall(Number(e.target.value)||null)}>
          <option value="">不关联通话，手动填写</option>
          {context.sources.map(c=><option key={c.call_id} value={c.call_id}>{localTime(c.started_at)} · {c.article_title} · {outcome[c.outcome]}</option>)}
        </select>
      </Field>
      {!call?<p className="muted">{context.sources.length?'选择通话可查看客户原话和 AI 提取的建议。':'暂无可以关联的通话。'}</p>:<>
        <p className="source">清除本通私密内容或撤回授权时，会一并清除关联的待办和记录。</p>
        {call.suggestions.length>0&&<section><h4>AI 提取 · 待人工确认</h4>
          {call.suggestions.map(item=><div className="crm-suggestion" key={item.field}>
            <strong>{names[item.field]}</strong>
            {item.field==='next_action'&&<button type="button" className="text-btn" onClick={()=>useSuggestion(item.value)}>采用建议</button>}
            <p>{item.value}</p><small>“{item.evidence}”</small>
          </div>)}
        </section>}
        <section><h4>客户原话</h4>
          {call.quotes.length?call.quotes.map((q,i)=><p key={i} className="crm-quote">{q}</p>):
            <p className="muted">本通没有可核对的客户原话。</p>}
        </section>
      </>}
    </>}
  </aside>;
}

function CreateFollowup({s, initial, close, refresh, notify}) {
  const [contact,setContact]=useState(initial.contact_id||null);
  const [call,setCall]=useState(initial.call_id||null);
  const [query,setQuery]=useState('');
  const [context,setContext]=useState(null), [sourceError,setSourceError]=useState('');
  const [kind,setKind]=useState('followup'), [date,setDate]=useState(''), [note,setNote]=useState('');
  const [verified,setVerified]=useState(false), [error,setError]=useState(''), [saving,setSaving]=useState(false);
  const lock=useRef(false);
  const term=query.trim().toLowerCase();
  const people=s.contacts.filter(p=>p.id===contact||p.permission==='allowed'&&[p.name,p.phone].some(v=>v?.toLowerCase().includes(term)));
  const selected=people.find(p=>p.id===contact);
  const allowed=selected?.permission==='allowed'&&context?.contact?.permission==='allowed';
  useEffect(()=>{
    if(!contact)return;
    let current=true;
    request('crm_context',{contact_id:contact,call_id:call,include_sources:true}).then(value=>{
      if(current){setContext(value);setSourceError('');}
    }).catch(reason=>{
      if(current){setContext(null);setSourceError(readError(reason));setNote('');setVerified(false);}
    });
    return ()=>{current=false;};
  },[contact,call,s]);
  useEffect(()=>{setVerified(false);},[context?.call?.basis]);
  function resetSource(id,callId) {
    setContact(id);setCall(callId);setContext(null);setSourceError('');setError('');
    setVerified(false);setNote('');setDate('');
  }
  function change(setter,value) {setter(value);setVerified(false);setError('');}
  async function create(e) {
    e.preventDefault();
    if(lock.current||!allowed||!verified||!date||!note.trim())return;
    lock.current=true;setSaving(true);setError('');
    try {
      await request('crm_create',{contact_id:contact,call_id:call,basis:context.call?.basis??null,
        kind,due_at:date,note:note.trim(),confirmed:true});
    } catch(reason){
      lock.current=false;setSaving(false);setError(readError(reason));return;
    }
    close(true);
    notify('已加入跟进待办。到期后请人工处理。');
    await refresh().catch(reason=>notify(readError(reason),true));
  }
  return <div className="crm-editor">
    <div className="crm-head"><button type="button" disabled={saving} className="text-btn" onClick={()=>close(false)}>
      <ArrowLeft size={16}/>返回列表</button><span>仅添加本机提醒，不会自动拨号</span></div>
    <form className="crm-create" onSubmit={create}>
      <fieldset disabled={saving} className="crm-form">
        <h2>安排跟进</h2>
        {initial.contact_id?<p className="crm-name">{selected?person(selected):'客户不可用'}</p>:<>
          <SearchBox v={query} set={setQuery} placeholder="筛选姓名或手机号"/>
          <Field label="选择客户">
            <select required value={contact||''} onChange={e=>resetSource(Number(e.target.value)||null,null)}>
              <option value="">选择允许联系的客户</option>
              {people.map(p=><option key={p.id} value={p.id}>{person(p)}</option>)}
            </select>
          </Field>
        </>}
        <div className="crm-field-pair">
          <Field label="跟进方式"><select value={kind} onChange={e=>change(setKind,e.target.value)}>{options(kinds)}</select></Field>
          <Field label={kind==='callback'?'预约回拨时间':'到期时间'}>
            <input type="datetime-local" required value={date} onChange={e=>change(setDate,e.target.value)}/>
          </Field>
        </div>
        {date&&new Date(date)<=new Date()&&<p className="crm-warning">这个时间已到，保存后会立即标为到期。</p>}
        <Field label="跟进事项">
          <textarea required rows={3} maxLength={500} value={note} placeholder="写下要核实的事项或已约定的下一步"
            onChange={e=>change(setNote,e.target.value)}/>
        </Field>
        <label className="check-row crm-check"><input type="checkbox" required checked={verified}
          onChange={e=>setVerified(e.target.checked)}/>我已核实客户、联系范围和{kind==='callback'?'约定的回拨时间':'跟进时间'}</label>
        {sourceError&&<p role="alert" className="error-inline">{sourceError}</p>}
        {context&&!allowed&&<p role="alert" className="error-inline">客户已停联或许可待确认，无法安排跟进。</p>}
        {error&&<p role="alert" className="error-inline">{error}</p>}
        <div className="crm-actions">
          <Btn type="button" onClick={()=>close(false)}>取消</Btn>
          <Btn type="submit" kind="primary" disabled={!allowed||!verified||!date||!note.trim()}>{saving?'正在保存…':'确认安排'}</Btn>
        </div>
      </fieldset>
      <Source context={context} changeCall={id=>resetSource(contact,id)} useSuggestion={value=>change(setNote,value)}/>
    </form>
  </div>;
}

function TaskRow({row, dialog, openCall}) {
  const active=row.status==='open';
  function finish(status) {
    const done=status==='done';
    dialog({title:done?'完成跟进':'取消跟进',confirm:done?'确认完成':'确认取消',danger:!done,
      hint:person(row)+'　'+localTime(row.due_at)+' · '+kinds[row.kind]+(done&&row.call_id?'。业务结果未确认的通话将回到待复盘列表。':''),
      fields:[{key:'result',label:done?'跟进结果（可选）':'取消原因（可选）',type:'area',note:'最多 500 字'}],
      submit:v=>request('crm_close',{followup_id:row.id,status,result:v.result})});
  }
  return <li className="crm-item">
    <div className="crm-person"><strong>{row.name||'未填写姓名'}</strong>
      {active&&row.permission==='allowed'?<details><summary title="展开完整号码">{mask(row.phone)}</summary><span>{row.phone}</span></details>:<small>{mask(row.phone)}</small>}
    </div>
    <div className="crm-due"><time dateTime={row.due_at} className={row.due?'crm-warning':''}>{localTime(row.due_at)}</time>
      <small>{kinds[row.kind]}</small></div>
    <div className="crm-task-text"><p>{row.note}</p>{row.result&&<small>{row.status==='done'?'结果':'取消原因'}　{row.result}</small>}
      {row.call_id&&<button className="text-btn" onClick={()=>openCall(row.call_id)}>查看来源通话</button>}</div>
    <Badge value={row.due?'pending':active?'active':row.status} text={row.due?'已到期':states[row.status]}/>
    <div className="crm-actions">{active?<><Btn icon={CircleCheck} onClick={()=>finish('done')}>完成</Btn>
      <Btn kind="quiet" onClick={()=>finish('cancelled')}>取消</Btn></>:<small>{localTime(row.closed_at)}</small>}</div>
  </li>;
}

function ReviewRow({row, openCall, arrange, dialog}) {
  const notice=row.purpose==='notice';
  const lost=row.stage==='product_lost';
  const eligible=row.permission==='allowed'&&row.followup_status!=='open';
  function reviewProduct(){
    dialog({title:lost?'重新复盘产品结果':'确认本通未成交',hint:person(row)+'　'+row.article_title,
      confirm:lost?'重新复盘':'确认未成交',submit:()=>request('crm_review_product',{call_id:row.call_id,reviewed:!lost})});
  }
  return <li className="crm-item crm-review">
    <div className="crm-person"><strong>{row.name||'未填写姓名'}</strong><small>{mask(row.phone)}</small></div>
    <div className="crm-task-text"><p>{row.article_title}</p><small>{localTime(row.started_at)} · {outcome[row.outcome]}</small></div>
    <div><Badge value={row.needs_review?'pending':row.stage==='product_won'||row.stage==='notice_confirmed'?'done':'neutral'} text={stages[row.stage]}/>
      {row.permission!=='allowed'?<small>不可联系</small>:row.followup_status&&<small>{row.followup_status==='open'?'已安排跟进':'跟进已完成'}</small>}
    </div>
    <div className="crm-actions">
      <Btn onClick={()=>openCall(row.call_id)}>{notice&&row.stage!=='notice_confirmed'?'核对通知':'查看通话'}</Btn>
      {(row.stage==='product_pending'||lost)&&<Btn kind="quiet" onClick={reviewProduct}>{lost?'重开复盘':'未成交'}</Btn>}
      {eligible&&<Btn kind="quiet" onClick={()=>arrange({contact_id:row.contact_id,call_id:row.call_id})}>安排跟进</Btn>}
    </div>
  </li>;
}

export default function Followups({s,notify,dialog,refresh,initial,initialTab,openCall}) {
  const [editor,setEditor]=useState(initial);
  const [review,setReview]=useState(initialTab==='review');
  const [status,setStatus]=useState(initialTab==='review'?'pending':initialTab==='due'?'due':'open');
  const [kind,setKind]=useState('');
  const [keyword,setKeyword]=useState(''), [page,setPage]=useState(0);
  const [data,setResult]=useState(null), [error,setError]=useState(''), [retry,setRetry]=useState(0);
  const listKey=JSON.stringify([review,status,kind,keyword,page]);
  const result=data?.key===listKey?data:null;
  const scroller=useRef(null);
  useEffect(()=>{if(initial)setEditor(initial);},[initial]);
  useEffect(()=>{
    if(editor)return;
    let current=true;
    const timer=setTimeout(()=>{
      const params={keyword:keyword.trim(),offset:page*pageSize,limit:pageSize};
      request(review?'crm_reviews':'crm_followups',review?{...params,stage:status}:{...params,status,kind})
        .then(data=>{
          if(!current)return;
          if(page>0&&page*pageSize>=data.total){setPage(Math.max(0,Math.ceil(data.total/pageSize)-1));return;}
          setResult({...data,key:listKey});setError('');
        }).catch(reason=>{if(current){setResult(null);setError(readError(reason));}});
    },keyword?180:0);
    return ()=>{current=false;clearTimeout(timer);};
  },[s,editor,review,status,kind,keyword,page,retry,listKey]);
  function filter(setter,value){
    setter(value);setPage(0);
    if(scroller.current)scroller.current.scrollTop=0;
  }
  function switchList(isReview,next){
    setReview(isReview);setKind('');setKeyword('');filter(setStatus,next);
  }
  function close(created){if(created)switchList(false,'open');setEditor(null);}
  if(editor)return <CreateFollowup key={editor.contact_id+':'+editor.call_id} s={s} initial={editor}
    close={close} refresh={refresh} notify={notify}/>;
  const pages=Math.max(1,Math.ceil((result?.total||0)/pageSize));
  return <div className="crm-desk">
    <div className="crm-head">
      <div className="crm-tabs" role="group" aria-label="跟进与复盘">
        <button type="button" aria-pressed={!review&&status!=='due'} onClick={()=>switchList(false,'open')}>
          <CalendarClock size={16}/>跟进待办 <b>{s.crm.open}</b></button>
        <button type="button" aria-pressed={!review&&status==='due'} onClick={()=>switchList(false,'due')}>
          <Clock3 size={16}/>已到期 <b className={s.crm.due?'crm-warning':''}>{s.crm.due}</b></button>
        <button type="button" aria-pressed={review} onClick={()=>switchList(true,'pending')}>
          <FileText size={16}/>通话复盘 <b>{s.crm.review}</b></button>
      </div>
      <Btn kind="primary" icon={Plus} onClick={()=>setEditor({})}>新建跟进</Btn>
    </div>
    <div className="crm-filter">
      <SearchBox v={keyword} set={value=>filter(setKeyword,value)} placeholder={review?'搜索客户、号码或文章':'搜索客户、号码或事项'}/>
      <select aria-label={review?'复盘结果':'待办状态'} value={status} onChange={e=>filter(setStatus,e.target.value)}>{options(review?stages:states)}</select>
      {!review&&<select value={kind} aria-label="跟进方式" onChange={e=>filter(setKind,e.target.value)}><option value="">全部方式</option>{options(kinds)}</select>}
      <small>{review?'成交和收悉须在通话详情核实。':'本机提醒，回拨由人工完成。'}</small>
    </div>
    <div className="crm-list" ref={scroller}>
      {error?<p className="error-inline" role="alert">{error}<Btn onClick={()=>setRetry(n=>n+1)}>重试</Btn></p>:
        !result?<p role="status">正在读取…</p>:
        result.rows.length?<ul>{result.rows.map(row=>review?
          <ReviewRow key={row.call_id} row={row} openCall={openCall} arrange={setEditor} dialog={dialog}/>:
          <TaskRow key={row.id} row={row} openCall={openCall} dialog={dialog}/>)}</ul>:
        <Empty icon={review?FileText:CalendarClock} title={keyword?'没有符合条件的记录':review?'暂无相应复盘记录':status==='due'?'暂无到期待办':'暂无相应待办'}
          description={review?'客户通话结束后，可在这里核对通知与产品结果。':'可从客户档案或通话记录安排跟进。'}/>}
    </div>
    <footer className="crm-footer">
      <span aria-live="polite">共 {result?.total||0} 条记录</span>
      {pages>1&&<div className="crm-actions">
        <Btn aria-label="上一页" icon={ChevronLeft} disabled={!page} onClick={()=>{setPage(page-1);scroller.current.scrollTop=0;}}/>
        {page+1} / {pages}
        <Btn aria-label="下一页" icon={ChevronRight} disabled={page+1>=pages} onClick={()=>{setPage(page+1);scroller.current.scrollTop=0;}}/>
      </div>}
    </footer>
  </div>;
}
