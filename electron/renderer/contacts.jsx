import React, {Fragment, useEffect, useRef, useState} from 'react';
import {CalendarDays, CalendarPlus, ChevronDown, ChevronLeft, ChevronRight, FileDown, History, Pencil, Search, ShieldCheck, ShieldOff, UserRound, UserRoundPlus} from 'lucide-react';
import {Badge, Btn, Empty, Field, localTime, mask, permissions, readError, request, states} from './shared';
import './contacts.css';

const scopes={product:'产品推荐',notice:'客户通知',both:'产品推荐和客户通知'};
const scopeField={key:'scope',label:'许可用途',type:'select',required:true,
  options:[['','请选择已核实的用途'],...Object.entries(scopes)]};
const evidenceField={key:'evidence',label:'许可依据',type:'area',required:true,note:'注明客户同意的时间、渠道与授权记录编号。'};
const verifyField={key:'verified',type:'checkbox',label:'我已逐一核实客户同意所选用途',required:true};
export const emptyContactSearch = {keyword:'', day:'', status:'', permission:'', intent:''};
const intents = {unknown:'未评估', low:'低意向', medium:'中意向', high:'高意向', customer:'已购客户'};
const pageSize = 25;

function localDay() {
  const now = new Date();
  const pad = n => String(n).padStart(2, '0');
  return [now.getFullYear(), pad(now.getMonth() + 1), pad(now.getDate())].join('-');
}

function ContactFilters({draft, setDraft, search, crm}) {
  function change(key, value) { setDraft({...draft, [key]: value}); }
  return (
    <form className="contact-filters" aria-label="筛选客户"
      onSubmit={event => {event.preventDefault(); search(draft);}}>
      <Field label={crm?'姓名、手机或标签':'姓名或手机号'}>
        <input type="search" placeholder={crm?'姓名、手机或标签':'输入姓名或手机号'} value={draft.keyword}
          onChange={e => change('keyword', e.target.value)}/>
      </Field>
      {crm && <><Field label="客户意向">
        <select value={draft.intent} onChange={e=>change('intent',e.target.value)}>
          <option value="">全部意向</option>
          {Object.entries(intents).map(([key,label])=><option key={key} value={key}>{label}</option>)}
        </select>
      </Field>
      <Field label="许可状态">
        <select value={draft.permission} onChange={e=>change('permission',e.target.value)}>
          <option value="">全部状态</option>
          <option value="allowed">允许联系</option><option value="pending">待确认</option><option value="blocked">已停联</option>
        </select>
      </Field></>}
      <Field label="排期">
        <input type="date" value={draft.day} onChange={e => change('day', e.target.value)}/>
      </Field>
      <Field label="名单状态">
        <select value={draft.status} onChange={e => change('status', e.target.value)}>
          <option value="">全部状态</option>
          {Object.entries(states).map(([key, text]) => <option key={key} value={key}>{text}</option>)}
        </select>
      </Field>
      <div className="filter-actions">
        <Btn type="submit" kind="primary" icon={Search}>搜索</Btn>
        <Btn type="button" icon={CalendarDays} onClick={() => search({...draft, day:localDay()})}>今日名单</Btn>
        <button type="button" className="text-btn" onClick={() => search(emptyContactSearch)}>重置</button>
      </div>
    </form>
  );
}

function ContactDetails({row, s, dialog, showHistory, openFollowup}) {
  const [profile, setProfile] = useState(null);
  const [error, setError] = useState('');
  useEffect(()=>{
    if(!s.crm)return;
    let current=true;
    request('crm_context', {contact_id:row.id}).then(value=>{
      if(current){setProfile(value);setError('');}
    }).catch(reason=>{if(current){setProfile(null);setError(readError(reason));}});
    return ()=>{current=false;};
  },[row.id,s]);
  const edit = () => dialog({
    title:'编辑客户档案',hint:(row.name||'本客户')+'　'+mask(row.phone)+'。仅记录必要的业务信息。请把通话原话留在通话档案中。',
    fields:[
      {key:'intent',label:'客户意向',type:'select',options:Object.entries(intents),initial:profile.intent},
      {key:'tags',label:'标签',initial:profile.tags.join('，'),note:'用逗号分隔，最多 10 个，每个不超过 20 字。'},
      {key:'note',label:'备注',type:'area',initial:profile.note,note:'最多 1000 字，保存在本机。'},
    ],
    submit:v=>request('crm_save_profile',{contact_id:row.id,intent:v.intent,note:v.note,
      tags:v.tags.split(/[,，、\n]/).map(t=>t.trim()).filter(Boolean)}),
  });
  const permission = () => dialog({
    title:'核对联系许可',hint:'按实际授权登记。改为待确认会移除未拨排期并取消未结跟进。',
    fields:[
      {key:'permission',type:'select',label:'许可状态',initial:row.permission,options:[['allowed','已获许可'],['pending','待确认']]},
      ...[scopeField,evidenceField,verifyField].map(field=>({...field,when:v=>v.permission==='allowed'})),
    ],
    submit:v=>{
      if(v.permission==='allowed'&&(!v.verified||!v.evidence.trim()))throw Error('请核实并填写许可依据。');
      return request('permission',{contact_id:row.id,permission:v.permission,scope:v.scope||'',evidence:v.permission==='allowed'?v.evidence.trim():'待人工确认'});
    },
  });
  const block = () => dialog({
    title:'停止后续联系', hint:'将从待拨名单中移除这位客户，取消未结跟进和预约回拨。后续批次不再拨打。', danger:true, confirm:'停止联系',
    submit:() => request('permission', {contact_id:row.id, permission:'blocked', evidence:'操作员登记停止联系'}),
  });
  return (
    <div className="contact-detail" id={'customer-detail-' + (row.queue_id||'c'+row.id)}>
      {row.permission === 'blocked' && <div className="contact-permission-note"><strong>状态说明</strong><span>已停止联系（后续批次不再拨打）</span></div>}
      {error&&<p role="alert" className="error-inline">{error}</p>}
      {profile&&<div className="crm-profile">
        <div><h3>客户档案</h3>
          <p>{intents[profile.intent]}　·　{row.open||0} 项未结跟进</p>
          {profile.tags.length>0&&<div className="chips">{profile.tags.map(tag=><span key={tag}>{tag}</span>)}</div>}
          <p className="preserve">{profile.note||'暂无客户备注'}</p>
        </div>
        <div><h3>联系许可</h3>
          <p>{scopes[row.contact_scope]||permissions[row.permission]}　·　{localTime(profile.contact.permission_updated_at)}</p>
          <p className="preserve">{row.evidence||'尚未登记依据'}</p>
          {profile.history.length>0&&<details><summary>最近许可变更</summary>
            {profile.history.map((h,i)=><p key={i}>{localTime(h.changed_at)} · {scopes[h.contact_scope]||permissions[h.permission]}　{h.evidence}</p>)}
          </details>}
        </div>
      </div>}
      {row.tasks?.length>0&&<details className="contact-schedule"><summary>相关排期 · {row.tasks.length}</summary>
        {row.tasks.map(task=><p key={task.queue_id}>{task.scheduled_day}　{task.article_title} · v{task.article_version}　{states[task.queue_status]}</p>)}
      </details>}
      <div className="contact-detail-actions">
        {s.crm&&<Btn icon={Pencil} disabled={!profile} onClick={edit}>编辑档案</Btn>}
        <Btn icon={History} onClick={()=>showHistory(row)}>查看通话记录</Btn>
        {openFollowup&&<Btn kind="primary" icon={CalendarPlus} disabled={row.permission!=='allowed'}
          onClick={()=>openFollowup({contact_id:row.id})}>安排跟进</Btn>}
        {s.crm&&row.permission!=='blocked'&&<Btn icon={ShieldCheck} disabled={s.active?.contact_id===row.id}
          title={s.active?.contact_id===row.id?'请先结束本通电话，客户要求停联时可直接停止联系':undefined}
          onClick={permission}>核对许可</Btn>}
        <Btn icon={ShieldOff} disabled={row.permission === 'blocked'} onClick={block}>停止联系</Btn>
      </div>
    </div>
  );
}

function directory(rows, profiles, query, s) {
  const byId = new Map(profiles.map(p=>[p.contact_id,p]));
  const customers = new Map();
  const term = query.keyword.trim().toLowerCase();
  for(const row of rows){
    const profile=byId.get(row.id);
    if(query.intent && profile?.intent!==query.intent)continue;
    if(term && ![row.name,row.phone,...(profile?.tags||[])].some(v=>v?.toLowerCase().includes(term)))continue;
    const entry=customers.get(row.id)||{...row,...profile,tasks:[]};
    if(row.article_id){
      entry.tasks.push(row);
      if(row.queue_id===s.active?.queue_id || (entry.queue_id!==s.active?.queue_id &&
        row.scheduled_day===s.date && row.queue_status==='queued'))Object.assign(entry,row);
    }
    customers.set(row.id,entry);
  }
  return [...customers.values()];
}

export default function Contacts({s, dialog, importContacts, saveContactTemplate, showHistory, openFollowup, openTask, go, query, applyQuery}) {
  const [draft, setDraft] = useState(query);
  const [result, setResult] = useState(null);
  const [expanded, setExpanded] = useState(null);
  const [page, setPage] = useState(1);
  const scrollBox = useRef(null);
  useEffect(() => {
    let current = true;
    const {keyword,day,status,permission}=query;
    Promise.all([request('search_contacts',{keyword:s.crm?'':keyword,day,status,permission}),
      s.crm?request('crm_profiles'):[]]).then(([rows,profiles]) => {
      if (current) setResult({query, rows:s.crm?directory(rows,profiles,query,s):rows});
    }).catch(reason => {
      if (current) setResult({query, rows:[], error:readError(reason)});
    });
    return () => {current = false;};
  }, [query, s]);

  const ready = result?.query === query;
  const rows = ready ? result.rows : [];
  const pages = Math.max(1, Math.ceil(rows.length / pageSize));
  const currentPage = Math.min(page, pages);
  const visible = rows.slice((currentPage - 1) * pageSize, currentPage * pageSize);
  const search = filters => {
    setDraft({...filters});
    applyQuery({...filters, keyword:filters.keyword.trim()});
    setExpanded(null); setPage(1);
    if (scrollBox.current) scrollBox.current.scrollTop = 0;
  };
  const pending=visible.filter(row=>row.permission==='pending');
  const verifyPage=()=>dialog({
    title:'核实本页 '+pending.length+' 位客户的联系许可',
    hint:'仅适用于同一份授权依据。请核对以下客户。'+pending.map(r=>(r.name||'未署名')+' · '+r.phone.slice(-4)).join('、'),
    fields:[scopeField,evidenceField,verifyField],confirm:'确认登记',
    submit:v=>request('grant_contacts',{contact_ids:pending.map(r=>r.id),scope:v.scope,evidence:v.evidence.trim(),verified:v.verified}),
  });
  const changePage = n => {
    setPage(n); setExpanded(null);
    if (scrollBox.current) scrollBox.current.scrollTop = 0;
  };
  return (
    <div className="contact-directory">
      <ContactFilters draft={draft} setDraft={setDraft} search={search} crm={s.crm}/>
      <div className="contact-list-tools">
        <span role="status">{ready && !result.error ? '共 ' + rows.length + ' 位客户' : ''}</span>
        <div>
          {s.crm&&pending.length>0&&<Btn icon={ShieldCheck} onClick={verifyPage}>核实本页许可 · {pending.length}</Btn>}
          <Btn icon={FileDown} onClick={saveContactTemplate}>导入模板</Btn>
          <Btn icon={UserRoundPlus} onClick={importContacts}>导入客户</Btn>
        </div>
      </div>
      <div className="contact-table-scroll" ref={scrollBox} tabIndex={0} role="region" aria-label="客户列表">
        <table className="contact-table" aria-label="客户资料" aria-busy={!ready}>
          <thead><tr>{['客户姓名','手机号','用途／事项','排期','名单状态','操作'].map(title => <th key={title} scope="col">{title}</th>)}</tr></thead>
          <tbody>{visible.map(row => {
            const rowKey = s.crm||!row.queue_id ? 'c'+row.id : 'q'+row.queue_id;
            const open = expanded === rowKey;
            const current = s.active?.contact_id === row.id && s.active.queue_id === row.queue_id;
            const callable = row.scheduled_day === s.date && row.queue_status === 'queued' && row.permission === 'allowed' && ['both',row.purpose].includes(row.contact_scope);
            return (
              <Fragment key={rowKey}>
                <tr className={open ? 'contact-row expanded' : 'contact-row'}>
                  <th scope="row">{row.name || '未填写姓名'}
                    {s.crm&&<small className="contact-tags">{[row.intent!=='unknown'&&intents[row.intent],...(row.tags||[]).slice(0,2),row.open>0&&row.open+' 项跟进'].filter(Boolean).join(' · ')}</small>}
                  </th>
                  <td className="contact-digits">{mask(row.phone)}</td>
                  <td>{row.article_id?<><strong>{row.purpose==='notice'?'消息通知':'产品介绍'}</strong><small className="case-label">{row.article_title}{row.tasks?.length>1?' 等 '+row.tasks.length+' 项':''}</small></>:'—'}</td>
                  <td className="contact-digits">{row.scheduled_day || '未安排'}</td>
                  <td>{row.permission!=='allowed'?<Badge value={row.permission} text={row.permission==='blocked'?'已停止联系':'许可待确认'}/>:
                    row.queue_status ? <Badge value={row.queue_status} text={row.queue_status === 'queued' && row.scheduled_day < s.date ? '当日未拨' : states[row.queue_status]}/> : '—'}</td>
                  <td><div className="contact-row-actions">
                    <button className="text-btn" aria-expanded={open} aria-controls={open ? 'customer-detail-' + (row.queue_id||'c'+row.id) : undefined}
                      onClick={() => setExpanded(open ? null : rowKey)}>{open ? '收起' : '详情'}{open ? <ChevronDown/> : <ChevronRight/>}</button>
                    {current ? <Btn kind="quiet" onClick={() => go('live')}>回到现场</Btn> :
                      row.task_id&&openTask?<Btn kind="quiet" onClick={()=>openTask(row.task_id)}>查看任务</Btn>:
                      callable&&row.article_id?<Btn kind="quiet" onClick={()=>go('live')}>批次拨打</Btn>:null}
                  </div></td>
                </tr>
                {open && <tr><td colSpan={6} className="contact-detail-cell"><ContactDetails row={row} s={s} dialog={dialog} showHistory={showHistory} openFollowup={openFollowup}/></td></tr>}
              </Fragment>
            );
          })}</tbody>
        </table>
        {!ready ? <p className="contact-load" role="status">正在搜索…</p> : result.error ?
          <p className="contact-load" role="alert">{result.error}</p> : !rows.length &&
          <Empty icon={UserRound} title={s.contacts.length ? '没有匹配的客户' : '还没有联系人'}
            description={s.contacts.length ? '可以调整筛选条件或重置搜索。' : '导入客户后即可在这里查看名单。'}/>}
      </div>
      {pages > 1 && <nav className="contact-pagination" aria-label="客户列表分页">
        <Btn icon={ChevronLeft} disabled={currentPage === 1} onClick={() => changePage(currentPage - 1)}>上一页</Btn>
        <span>第 {currentPage} / {pages} 页</span>
        <Btn icon={ChevronRight} disabled={currentPage === pages} onClick={() => changePage(currentPage + 1)}>下一页</Btn>
      </nav>}
    </div>
  );
}
