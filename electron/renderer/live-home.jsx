import React, {useEffect, useRef, useState} from 'react';
import {Check, ChevronDown, Circle, FileText, Hand, Headphones, Inbox, MessageCircle, Phone, PhoneOutgoing, Play, Square, Volume2, X} from 'lucide-react';
import {Btn,mask,request,readError} from './shared';
import VoicePicker,{portrait} from './voice-picker';
import './live-home.css';
import SdkDialogue from './sdk-dialogue';
import {phoneAttention} from './call-controls';
import ArticleBatch from './article-batch';

const poses = {
  idle:      {label:'待机', image:'idle', icon:Circle, motion:'breathe'},
  preparing: {label:'拨前准备', image:'thinking', icon:FileText, motion:'consider'},
  dialing:   {label:'拨号中', image:'dialing', icon:PhoneOutgoing, motion:'dial'},
  connected: {label:'已接通', image:'idle', icon:Phone, motion:'greet'},
  listening: {label:'正在聆听', image:'listening', icon:Headphones, motion:'listen'},
  thinking:  {label:'正在核对答复', image:'thinking', icon:MessageCircle, motion:'consider'},
  speaking:  {label:'正在回答', image:'speaking', icon:Volume2, motion:'speak'},
  handoff:   {label:'等待人工接手', image:'handoff', icon:Hand, motion:'pass'},
  processing:{label:'正在整理通话', image:'thinking', icon:FileText, motion:'consider'},
};
const previewPhases=['idle','dialing','listening','thinking','speaking','handoff'];
const statFields=[
  ['total','总拨打','今日已确认拨出的通话次数'],['connected','拨打成功','今日拨出且确认接通的通话次数'],['no_answer','未接听','本次结果由坐席登记为无人接听'],
  ['converted','有成效','坐席已确认成交的接通电话'],['remote_hangup','被挂断','电话接通后，对方提前挂断'],['success_rate','成功率','接通数 ÷ 总拨打数，按百分比显示'],
];
const clockLabel = d=> {const t=new Date(d);return Number.isNaN(t.getTime())?'':t.toLocaleTimeString('zh-CN',{hour12:false,hour:'2-digit',minute:'2-digit',second:'2-digit'})};

function ActivityFigure({s,controls,refresh}) {
  const runtime=s.runtime, selected=s.active?.voice_id||s.voice_id;
  const voice=s.voices.find(v=>v.id===selected);
  const attention=phoneAttention(s.active);
  const phase=attention?.phase||(poses[runtime?.phase]?runtime.phase:'idle');
  const [menu,setMenu]=useState(false),[preview,setPreview]=useState(null);
  const menuRef=useRef(null), trigger=useRef(null);
  useEffect(()=>{setPreview(null);setMenu(false)},[phase,runtime?.call_id]);
  useEffect(()=>{if(preview){const id=setTimeout(()=>setPreview(null),7000);return()=>clearTimeout(id)}},[preview]);
  useEffect(()=>{
    if(!menu)return;
    function dismiss(e){if(!menuRef.current?.contains(e.target))setMenu(false)}
    function esc(e){if(e.key==='Escape'){setMenu(false);trigger.current?.focus()}}
    document.addEventListener('pointerdown',dismiss);document.addEventListener('keydown',esc);
    return()=>{document.removeEventListener('pointerdown',dismiss);document.removeEventListener('keydown',esc)};
  },[menu]);
  const pose=poses[preview||phase];const Icon=pose.icon;
  const actual=attention?.label||runtime?.label||poses[phase].label;
  return <aside className="human-panel" aria-label="数字人状态" data-phase={phase} data-pose={preview||phase}>
    <div className="human-head"><VoicePicker roster={s.voices} selected={selected} provider={s.settings.voice_provider} locked={Boolean(s.active)} refresh={refresh}/>
      {phase==='idle'&&<div className="pose-control" ref={menuRef}>
        <button ref={trigger} type="button" className="pose-trigger" aria-haspopup="true" aria-expanded={menu} onClick={()=>setMenu(!menu)}>动作预览 <ChevronDown size={13}/></button>
        {menu&&<div className="pose-options" role="group" aria-label="预览数字人动作">{previewPhases.map(k=><button key={k} type="button" onClick={()=>{setPreview(k);setMenu(false);trigger.current?.focus()}}>{poses[k].label}{(preview||phase)===k&&<Check size={14}/>}</button>)}</div>}
      </div>}
    </div>
    <div className="portrait-stage"><div key={selected+pose.image} className="portrait-in"><img className={'character pose-'+pose.motion} src={portrait(selected,pose.image)} alt={voice.name+' · '+pose.label} draggable="false"/></div></div>
    <div className="human-caption"><div className={'state-seal state-'+(preview||phase)}><Icon size={23} strokeWidth={1.5}/></div>
      <div aria-live="polite"><span>{voice.tone} · {preview?'动作预览':'实时状态'}</span><strong>{preview?pose.label:actual}</strong></div>
      {preview?<button type="button" className="return-live" onClick={()=>setPreview(null)} title="结束预览，显示真实状态" aria-label="返回实时状态"><X size={17}/></button>:<div className={'signal signal-'+phase} aria-hidden="true">{Array.from({length:9},(_,i)=><i key={i} style={{'--n':i,'--h':`${[6,10,18,12,24,16,9,13,6][i]}px`}}/>)}</div>}
    </div>
    {controls && <div className="human-controls">{controls}</div>}
  </aside>;
}

function Metrics({stats}){
  return <dl className="live-metrics" aria-label="今日通话数量统计">{statFields.map(([k,label,detail])=>{
    const v=Number(stats?.[k]||0);
    return <div key={k} title={detail}><dt>{label}</dt><dd>{k==='success_rate'?<>{Number.isFinite(v)?Number(v.toFixed(1)):0}<small>%</small></>:v.toLocaleString('zh-CN')}</dd></div>;
  })}</dl>;
}

function BatchControl({s,dialog,act,refresh,notify}){
  const running=Boolean(s.unattended?.enabled);
  const [preparing,setPreparing]=useState(false);
  const [stopping,setStopping]=useState(false);
  const stopLock=useRef(false);
  function legacyStart(){
    act(async()=>{
      const current=await refresh();
      if(current.unattended?.enabled||current.active)throw Error('请先处理当前通话。');
      const rows=current.queue.filter(row=>row.status==='queued'&&!row.article_id);
      if(!rows.length)throw Error('今日没有待拨任务。请先在客户资料中安排排期。');
      const notices=rows.filter(row=>row.purpose==='notice').length;
      const names=new Map(current.notices.filter(row=>row.effective_status==='有效').map(row=>[row.code,row.name]));
      dialog({
        needsIdle:true,title:'开始无人值守',confirm:'开始拨打',
        hint:<>
          今日待拨含 {rows.length-notices} 项产品推荐、{notices} 项客户通知。工作台逐通拨打符合条件的号码，接通后先说明来电身份并征询本通授权。成交仍由坐席核实。
          <span className="batch-preview" role="list" tabIndex={0} aria-label="本批待拨任务">
            {rows.map(row=><span role="listitem" key={row.id}><b>{[row.name,mask(row.phone)].filter(Boolean).join(' ')}</b><span>{row.purpose==='notice'?[names.get(row.notice_code)||row.notice_code,row.case_ref].filter(Boolean).join(' · '):'产品推荐'}</span></span>)}
          </span>
        </>,
        fields:[
          {key:'caller_name',label:'来电单位或服务名称',required:true,initial:current.settings.caller_name||''},
          ...(notices?[{key:'notice_scope_checked',type:'checkbox',label:'已逐项核实现有联系许可涵盖本批客户通知',note:'仅勾选后才拨打本批通知任务。'}]:[]),
          {key:'record_calls',type:'checkbox',label:'在客户同意后录音'},
          {key:'consent_note',label:'录音补充告知（可选）',note:'可填写真实的资料保存期限等内容，系统会在询问授权时播报。',when:v=>v.record_calls},
        ],
        submit:v=>request('unattended_start',{caller_name:v.caller_name.trim(),notice_scope_checked:!!v.notice_scope_checked,record_calls:!!v.record_calls,consent_note:v.record_calls?(v.consent_note||'').trim():''}),
      });
    });
  }
  async function stop(){
    if(stopLock.current)return;
    stopLock.current=true;setStopping(true);
    try{await request('unattended_stop');await refresh();}
    catch(e){notify(readError(e),true);}
    finally{stopLock.current=false;setStopping(false);}
  }
  return <><Btn kind={running?'primary':'plain'} icon={running?Square:Play} disabled={stopping||(!running&&Boolean(s.active))}
    onClick={running?stop:()=>setPreparing(true)}>{stopping?'正在停止…':running?'停止无人值守':s.sdk_demo_enabled?'模拟拨前检查':'开始无人值守'}</Btn>
    {s.sdk_demo_model==='fixture'&&!s.active&&s.article_demo_remaining>0&&
      <Btn kind="primary" onClick={()=>act(()=>request('article_demo_next'))}>下一通模拟</Btn>}
    {preparing&&!running&&!s.active&&<ArticleBatch s={s} close={()=>setPreparing(false)} legacy={legacyStart} refresh={refresh} notify={notify}/>}</>;
}

function EventLog({logs,control,operatorStatus}){
  const [filter,setFilter]=useState('all');
  const list=filter==='all'?logs:logs.filter(r=>r.call_id);
  return <section className="live-journal" aria-labelledby="journal-title"><div className="journal-head"><h2 id="journal-title">运行日志</h2><div className="journal-tools"><select aria-label="筛选运行日志" value={filter} onChange={e=>setFilter(e.target.value)}><option value="all">全部事件</option><option value="calls">通话事件</option></select>{control}</div></div>
    {operatorStatus&&<p className="operator-status" role="status">{operatorStatus}</p>}
    <div className="journal-scroll" tabIndex={0} aria-label="今日运行日志">{list.length?<ol>{list.map((r,i)=><li key={r.id} className={i===0?'recent':''}><time dateTime={r.at}>{clockLabel(r.at)}</time><i aria-hidden="true"/><p>{r.message}{r.call_id!=null&&<span>通话 #{r.call_id}</span>}</p></li>)}</ol>:<div className="journal-empty"><Inbox size={22} strokeWidth={1.5}/><span>{filter==='all'?'今天还没有运行记录':'今天还没有通话事件'}</span></div>}</div>
  </section>;
}

export default function LiveHome({s,controls,refresh,act,dialog,notify}){
  return (
    <main className="live-home" aria-labelledby="nav-live">
      <section className="live-left">
        <Metrics stats={s.stats}/>
        <SdkDialogue s={s} refresh={refresh}/>
        <EventLog logs={s.logs || []} operatorStatus={s.sdk_demo_enabled?'':s.unattended?.status}
          control={(!s.sdk_demo_enabled||s.sdk_demo_model==='fixture')&&<BatchControl {...{s,act,dialog,refresh,notify}}/>}/>
      </section>
      <ActivityFigure s={s} controls={controls} refresh={refresh}/>
    </main>
  );
}
