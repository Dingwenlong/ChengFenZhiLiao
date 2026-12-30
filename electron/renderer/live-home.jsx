import React, {useEffect, useRef, useState} from 'react';
import {AudioLines, BookOpenText, CalendarDays, Check, ChevronDown, ChevronRight, Circle, FileText,
  Hand, Headphones, Inbox, MessageCircle, Mic, Phone, PhoneMissed, PhoneOff, PhoneOutgoing,
  Radio, Settings2, ShieldCheck, Square, UserPlus, Volume2, X, ListChecks, Plus, CalendarClock} from 'lucide-react';
import {Btn,request,readError} from './shared';
import VoicePicker from './voice-picker';
import {LiquidOrb,OrbPicker,storedStyle} from './liquid-orb';
import './live-home.css';
import ArticleDemo from './article-demo';
import {phoneAttention} from './call-controls';
import ArticleBatch from './article-batch';

const poses = {
  idle:      {label:'待机', icon:Circle},
  preparing: {label:'拨前准备', icon:FileText},
  dialing:   {label:'拨号中', icon:PhoneOutgoing},
  connected: {label:'已接通', icon:Phone},
  listening: {label:'正在聆听', icon:Headphones},
  thinking:  {label:'正在核对答复', icon:MessageCircle},
  speaking:  {label:'正在回答', icon:Volume2},
  handoff:   {label:'等待人工接手', icon:Hand},
  processing:{label:'正在整理通话', icon:FileText},
};
const previewPhases=['idle','dialing','listening','thinking','speaking','handoff'];
const counts=[
  ['total','总拨打','今天已确认拨出的通话次数'],
  ['connected','已接通','今天拨出且确认接通的通话次数'],
  ['converted','已成交','坐席已确认成交的接通电话'],
];
const eventTypes={
  permission:['授权',ShieldCheck],call:['通话',Phone],voice:['语音',AudioLines],
  import:['导入',UserPlus],analysis:['分析',FileText],handoff:['接手',Hand],crm:['跟进',CalendarClock],
  error:['异常',Radio],recording:['录音',Mic],notice:['通知',MessageCircle],sale:['成交',Check],trial:['试拨',Mic],
};
const clockLabel = d=> {const t=new Date(d);return Number.isNaN(t.getTime())?'':t.toLocaleTimeString('zh-CN',{hour12:false,hour:'2-digit',minute:'2-digit',second:'2-digit'})};

function ActivityFigure({s,controls,refresh,go}) {
  const gemini=!s.article_demo_enabled&&(s.active?s.active.inference_provider:s.settings.dialogue_provider)==='gemini_live';
  const runtime=s.runtime, selected=gemini?'qinghe':s.active?.voice_id||s.voice_id;
  const voice=s.voices.find(v=>v.id===selected)||s.voices[0];
  const attention=phoneAttention(s.active);
  const phase=attention?.phase||(poses[runtime?.phase]?runtime.phase:'idle');
  const [styleName,setStyleName]=useState(storedStyle);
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
  return <aside className="orb-panel" aria-label="语音助手状态" data-phase={phase}>
    <div className="orb-scene">
    <div className="orb-toolbar">{gemini?
      <span className="voice-trigger" title="本机清禾征询同意，Google Gemini 4 Live 提供实时语音"><Headphones size={16}/><b>Gemini 4 Live</b></span>:
      <VoicePicker roster={s.voices} selected={selected} provider={s.settings.voice_provider} locked={Boolean(s.active||s.unattended?.enabled)} refresh={refresh}/>}
      <OrbPicker key={phase==='handoff'?'handoff':'normal'} value={styleName} onChange={setStyleName}/>
    </div>
    <LiquidOrb phase={preview||phase} styleName={styleName}/>
    <div className="orb-caption">
      <div aria-live="polite"><strong>{preview?pose.label:actual}</strong>
        <span>{preview?'状态预览':s.article_demo_enabled?voice.tone:gemini?'Google · 原生语音':'方舟 DeepSeek · '+(voice.tone||'语音')}</span>
      </div>
      {phase==='idle'&&!s.active?<div className="pose-control" ref={menuRef}>
        <button type="button" ref={trigger} aria-expanded={menu} className="pose-trigger" onClick={()=>setMenu(!menu)}>
          <Icon size={15}/>{preview?'切换预览':'预览状态'}<ChevronDown size={13}/>
        </button>
        {preview&&<button type="button" className="return-live" onClick={()=>setPreview(null)} aria-label="结束预览"><X size={16}/></button>}
        {menu&&<div className="pose-options" role="group" aria-label="预览语音助手状态">{previewPhases.map(k=>
          <button key={k} type="button" onClick={()=>{setPreview(k);setMenu(false);trigger.current?.focus()}}>
            {poses[k].label}{(preview||phase)===k&&<Check size={14}/>}
          </button>)}</div>}
      </div>:<Icon size={25} strokeWidth={1.5}/>}
    </div>
    </div>
    {!controls&&!s.article_demo_enabled&&<button className="live-audio-link" type="button" onClick={()=>go('settings')}>
      <Settings2 size={16}/><span>{gemini||s.settings.audio_transport==='local'?'本机音频直连':'火山 RTC'} · {s.settings.input_id==null||s.settings.output_id==null?'待选择通话设备':'已选择通话设备'}</span><ChevronRight size={16}/>
    </button>}
    {controls && <div className="session-controls">{controls}</div>}
  </aside>;
}

function Metrics({stats={}}){
  const rate=Math.min(100,Math.max(0,Number(stats.success_rate)||0));
  const value=key=>Number(stats[key]||0).toLocaleString('zh-CN');
  return <section className="live-metrics" aria-label="今日通话数量统计">
    <div className="rate-dial" title="接通数 ÷ 总拨打数">
      <svg viewBox="0 0 120 120" aria-hidden="true">
        <circle cx="60" cy="60" r="54"/>
        {rate>0&&<circle cx="60" cy="60" r="54" pathLength="100" strokeDasharray={rate+' 100'} transform="rotate(-90 60 60)"/>}
      </svg>
      <b>{Number(rate.toFixed(1))}<small>%</small></b><span>接通率</span>
    </div>
    <div className="metrics-body">
      <dl className="main-counts">{counts.map(([key,label,detail])=>
        <div key={key} title={detail}><dt>{label}</dt><dd>{value(key)}</dd></div>)}
      </dl>
      <dl className="other-counts">
        <div><dt><PhoneMissed size={14}/>未接听</dt><dd>{value('no_answer')}</dd></div>
        <div><dt><PhoneOff size={14}/>对方挂断</dt><dd>{value('remote_hangup')}</dd></div>
      </dl>
    </div>
  </section>;
}

function Preparation({s,go}){
  if(s.article_demo_enabled||s.active||s.unattended?.enabled||s.stats?.total)return null;
  const tasks=[
    {page:'articles',icon:BookOpenText,text:'准备话术',done:s.articles?.some(a=>a.enabled)},
    {page:'contacts',icon:UserPlus,text:'导入客户',done:s.contacts?.some(c=>c.permission==='allowed')},
    {page:'settings',icon:Settings2,text:'配置通话',done:s.settings.input_id!=null&&s.settings.output_id!=null&&
      (s.settings.dialogue_provider==='gemini_live'?s.settings.has_gemini_key:s.settings.has_ark_key)}
  ];
  if(tasks.every(task=>task.done))return null;
  return <div className="prepare-links" role="group" aria-label="外呼准备">
    {tasks.map(({page,icon:Icon,text,done})=><button type="button" key={page} onClick={()=>go(page)}>
      <Icon size={16}/>{text}{done?<Check size={15} aria-label="已准备"/>:<ChevronRight size={15}/>}
    </button>)}
  </div>;
}

function BatchControl({s,act,refresh,notify}){
  const running=Boolean(s.unattended?.enabled);
  const [preparing,setPreparing]=useState(false);
  const [stopping,setStopping]=useState(false);
  const stopLock=useRef(false);
  async function stop(){
    if(stopLock.current)return;
    stopLock.current=true;setStopping(true);
    try{await request('unattended_stop');await refresh();}
    catch(e){notify(readError(e),true);}
    finally{stopLock.current=false;setStopping(false);}
  }
  return <><Btn kind={running?'danger':'primary'} icon={running?Square:PhoneOutgoing}
    disabled={stopping||(!running&&Boolean(s.active||(s.sim&&s.sim.state!=='ended')))}
    onClick={running?stop:()=>setPreparing(true)}>{stopping?'正在停止…':running?'停止无人值守':s.article_demo_enabled?'拨前检查':'开始无人值守'}</Btn>
    {s.article_demo_enabled&&!s.active&&s.article_demo_remaining>0&&
      <Btn kind="primary" onClick={()=>act(()=>request('article_demo_next'))}>下一通</Btn>}
    {preparing&&!running&&!s.active&&<ArticleBatch s={s} close={()=>setPreparing(false)} refresh={refresh} notify={notify}/>}</>;
}

function NextWork({s,openTask,go}){
  const tasks=s.tasks||[];
  const task=tasks.find(t=>t.active||t.state==='running')||
    tasks.find(t=>t.state==='paused')||tasks.find(t=>t.state==='draft'&&t.scheduled_day<=s.date);
  const labels={running:'执行中',paused:'待恢复',draft:'草稿'};
  const processed=task?task.done+task.blocked:0;
  return <section className="next-work" aria-label="任务与跟进">
    <button type="button" className="next-task" onClick={()=>openTask(task?.id||'new')}>
      {task?<ListChecks size={20}/>:<Plus size={20}/>}
      <span>
        <b>{task?task.name:'新建外呼任务'}</b>
        <small>{task?labels[task.state]+' · 已处理 '+task.done+' / '+task.total+
          (task.blocked?' · 排除 '+task.blocked:''):'准备名单，保存草稿并预演'}</small>
        {task&&task.total>0&&<progress aria-label="已处理及排除" value={processed} max={task.total}/>}
      </span><ChevronRight size={16}/>
    </button>
    <button type="button" className="due-work" onClick={()=>go('followups','due')}>
      <b>{s.crm.due}</b><span>已到期</span>
    </button>
    <button type="button" onClick={()=>go('followups','review')}>
      <b>{s.crm.review}</b><span>待复盘</span>
    </button>
    <button type="button" onClick={()=>go('followups')} title="全部待跟进">
      <b>{s.crm.open}</b><span>待跟进</span>
    </button>
  </section>;
}

// Rehearsal events share the call kind, but never carry a real call ID.
const trialEvents={'模拟来电已创建':'来电','模拟通话已接通':'已接通','模拟通话结束':'已结束'};
function rehearsalEvent(row){
  if(row.kind!=='call'||row.call_id!=null)return null;
  const split=row.message.indexOf('：');
  const event=row.message.slice(0,split);
  if(split<0||!Object.hasOwn(trialEvents,event))return null;
  const detail=row.message.slice(split+1);
  return event==='模拟通话结束'&&detail==='模拟通话异常结束'?'异常结束':trialEvents[event]+' · '+detail;
}

function EventLog({logs,operatorStatus,active,turns=[]}){
  const [filter,setFilter]=useState(active?'conversation':'all');
  const trials=[],live=[];
  for(const row of logs){
    const message=rehearsalEvent(row);
    if(message)trials.push({...row,kind:'trial',message});
    else live.push(row);
  }
  const selected=filter==='trial'&&!trials.length?'all':filter;
  const list=selected==='trial'?trials:selected==='calls'?live.filter(r=>r.call_id!=null):live;
  const events=['all',trials.length?'现场事件':'全部事件'];
  const options=active?[['conversation','本通对话'],events]:[events,['calls','通话事件']];
  if(!active&&trials.length)options.push(['trial','试拨记录']);
  const conversation=selected==='conversation';
  return <section className="live-journal" aria-labelledby="journal-title">
    <div className="journal-head">
      <h2 id="journal-title">{conversation?'通话现场':'运行日志'}</h2>
      <div className="journal-tools" role="group" aria-label="筛选运行日志">
        {options.map(([key,text])=>
          <button type="button" key={key} aria-pressed={selected===key} onClick={()=>setFilter(key)}>{text}</button>)}
      </div>
    </div>
    {operatorStatus&&<p className="operator-status" role="status">{operatorStatus}</p>}
    {conversation?<div className="current-turns" role="log" aria-label="本通对话与播报状态" tabIndex={0}>
      {turns.length?turns.map(t=><article key={t.id}>
        {(t.question||t.quote)&&<p><b>客户</b>{t.quote||t.question}</p>}
        {t.event!=='ack'&&<p><b>{t.event==='played'?'已播报':t.event==='interrupted'?'已中断':'播报中'}</b>{t.text}</p>}
      </article>):<div className="journal-empty"><CalendarClock size={20}/>
        <span>{active.article_authorized?'等待第一轮播报':'等待本通接通和授权'}</span></div>}
    </div>:<div key={selected} className="journal-scroll" tabIndex={0} aria-label={selected==='trial'?'今日试拨记录':'今日运行日志'}>
      {list.length?<ol>{list.map(r=>{
        const [label,Icon]=eventTypes[r.kind]||['系统',Settings2];
        return <li key={r.id} data-kind={r.kind}>
          <time dateTime={r.at}>{clockLabel(r.at)}</time>
          <span className="event-icon" title={label}><Icon size={14} aria-label={label}/></span>
          <p>{r.message}</p>{r.call_id!=null&&<span className="event-call">通话 #{r.call_id}</span>}
        </li>;
      })}</ol>:<div className="journal-empty"><Inbox size={25} strokeWidth={1.5}/>
        <span>{selected==='all'?'今天还没有运行记录':'今天还没有通话事件'}</span></div>}
    </div>}
  </section>;
}

export default function LiveHome({s,controls,refresh,act,notify,go,openTask}){
  const simActive=s.sim&&s.sim.state!=='ended';
  const date=s.date&&new Date(s.date+'T00:00:00');
  return <main className="live-home" aria-labelledby="nav-live">
    <section className="live-left">
      <div className="desk-heading">
        <div><h1>今日外呼</h1>
          {s.article_demo_enabled&&<span className="trial-label" title="仅使用演练资料，不连接手机">离线演练</span>}
          {date&&!isNaN(date)&&<time dateTime={s.date}><CalendarDays size={14}/>
            {date.toLocaleDateString('zh-CN',{month:'long',day:'numeric',weekday:'short'})}</time>}
        </div>
        <div className="desk-actions">
          {simActive&&<Btn icon={Mic} onClick={()=>go('sim')}>返回试拨</Btn>}
          <BatchControl {...{s,act,refresh,notify}}/>
        </div>
      </div>
      <Metrics stats={s.stats}/>
      {s.crm&&<NextWork s={s} go={go} openTask={openTask}/>}
      {!s.article_demo_enabled&&(!s.articles?.length||!s.contacts?.length)&&<Preparation s={s} go={go}/>}
      {s.article_demo_enabled&&s.active&&<ArticleDemo key={s.active.id} s={s} refresh={refresh}/>}
      <EventLog key={'log-'+(s.active?.id||0)} active={s.article_demo_enabled?null:s.active}
        turns={s.runtime?.call_id===s.active?.id?s.recent_turns:[]} logs={s.logs||[]}
        operatorStatus={s.article_demo_enabled?'':s.unattended?.status}/>
    </section>
    <ActivityFigure s={s} controls={controls} refresh={refresh} go={go}/>
  </main>;
}
