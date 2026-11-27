import React, {useEffect, useRef, useState} from 'react';
import {Activity, ArrowUpRight, AudioLines, Check, ChevronDown, Circle, Clock3, FileText, Hand, Headphones, Inbox, MessageCircle, Phone, PhoneOutgoing, Radio, Volume2, X} from 'lucide-react';
import idleImage from './assets/assistant/idle.webp';
import dialingImage from './assets/assistant/dialing.webp';
import listeningImage from './assets/assistant/listening.webp';
import thinkingImage from './assets/assistant/thinking.webp';
import speakingImage from './assets/assistant/speaking.webp';
import handoffImage from './assets/assistant/handoff.webp';
import './live-home.css';
import SdkDialogue from './sdk-dialogue';

const poses = {
  idle:      {label:'待机', image:idleImage, icon:Circle, motion:'breathe'},
  preparing: {label:'拨前准备', image:thinkingImage, icon:FileText, motion:'consider'},
  dialing:   {label:'拨号中', image:dialingImage, icon:PhoneOutgoing, motion:'dial'},
  connected: {label:'已接通', image:idleImage, icon:Phone, motion:'greet'},
  listening: {label:'正在聆听', image:listeningImage, icon:Headphones, motion:'listen'},
  thinking:  {label:'正在核对答复', image:thinkingImage, icon:MessageCircle, motion:'consider'},
  speaking:  {label:'正在回答', image:speakingImage, icon:Volume2, motion:'speak'},
  handoff:   {label:'等待人工接手', image:handoffImage, icon:Hand, motion:'pass'},
  processing:{label:'正在整理通话', image:thinkingImage, icon:FileText, motion:'consider'},
};
const previewPhases=['idle','dialing','listening','thinking','speaking','handoff'];
const statFields=[
  ['total','总拨打','今日已确认拨出的通话次数'],['connected','拨打成功','今日拨出且确认接通的通话次数'],['no_answer','未接听','本次结果由坐席登记为无人接听'],
  ['converted','有成效','坐席已确认成交的接通电话'],['remote_hangup','被挂断','电话接通后，对方提前挂断'],['success_rate','成功率','接通数 ÷ 总拨打数，按百分比显示'],
];
const dateLabel = d=>new Intl.DateTimeFormat('zh-CN',{month:'long',day:'numeric',weekday:'long'}).format(new Date(d+'T12:00:00'));
const clockLabel = d=> {const t=new Date(d);return Number.isNaN(t.getTime())?'':t.toLocaleTimeString('zh-CN',{hour12:false,hour:'2-digit',minute:'2-digit',second:'2-digit'})};

function ActivityFigure({runtime,controls}) {
  const phase=poses[runtime?.phase]?runtime.phase:'idle';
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
  const actual=runtime?.label||poses[phase].label;
  return <aside className="human-panel" aria-label="数字人状态" data-phase={phase} data-pose={preview||phase}>
    <div className="human-head"><div><Headphones size={17}/><span>数字人</span></div>
      {phase==='idle'&&<div className="pose-control" ref={menuRef}>
        <button ref={trigger} type="button" className="pose-trigger" aria-haspopup="true" aria-expanded={menu} onClick={()=>setMenu(!menu)}>动作预览 <ChevronDown size={13}/></button>
        {menu&&<div className="pose-options" role="group" aria-label="预览数字人动作">{previewPhases.map(k=><button key={k} type="button" onClick={()=>{setPreview(k);setMenu(false);trigger.current?.focus()}}>{poses[k].label}{(preview||phase)===k&&<Check size={14}/>}</button>)}</div>}
      </div>}
    </div>
    <div className="portrait-stage"><div key={pose.image} className="portrait-in"><img className={'character pose-'+pose.motion} src={pose.image} alt={'数字人 · '+pose.label} draggable="false"/></div></div>
    <div className="human-caption"><div className={'state-seal state-'+(preview||phase)}><Icon size={23} strokeWidth={1.5}/></div>
      <div aria-live="polite"><span>{preview?'动作预览':'实时状态'}</span><strong>{preview?pose.label:actual}</strong></div>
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

function EventLog({logs,goArchive}){
  const [filter,setFilter]=useState('all');
  const list=filter==='all'?logs:logs.filter(r=>r.call_id);
  return <section className="live-journal" aria-labelledby="journal-title"><div className="journal-head"><h2 id="journal-title">运行日志</h2><select aria-label="筛选运行日志" value={filter} onChange={e=>setFilter(e.target.value)}><option value="all">全部事件</option><option value="calls">通话事件</option></select></div>
    <div className="journal-scroll" tabIndex={0} aria-label="今日运行日志">{list.length?<ol>{list.map((r,i)=><li key={r.id} className={i===0?'recent':''}><time dateTime={r.at}>{clockLabel(r.at)}</time><i aria-hidden="true"/><p>{r.message}{r.call_id!=null&&<span>通话 #{r.call_id}</span>}</p></li>)}</ol>:<div className="journal-empty"><Inbox size={22} strokeWidth={1.5}/><span>{filter==='all'?'今天还没有运行记录':'今天还没有通话事件'}</span></div>}</div>
    <div className="journal-foot"><Clock3 size={13}/><span>按事件发生时间排列</span><button type="button" onClick={goArchive}>通话记录 <ArrowUpRight size={14}/></button></div>
  </section>;
}

export default function LiveHome({s,goDesk,goArchive,controls,refresh}){
  return <main className="live-home"><section className="live-left"><header className="live-heading"><div><h1>通话现场</h1><p>{dateLabel(s.date)}</p></div><button type="button" className="live-prepare" onClick={goDesk}>通话准备 <ArrowUpRight size={17}/></button></header>
    <Metrics stats={s.stats}/><SdkDialogue s={s} refresh={refresh}/><EventLog logs={s.logs||[]} goArchive={goArchive}/></section><ActivityFigure runtime={s.runtime} controls={controls}/></main>;
}
