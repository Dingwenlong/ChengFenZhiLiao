import React,{useCallback,useEffect,useLayoutEffect,useRef,useState} from 'react';
import {createRoot} from 'react-dom/client';
import {BookOpenText,BookUser,Headphones,History,NotebookPen,Phone,PhoneCall,PhoneOff,AudioLines,Upload,ChevronRight,ChevronDown,Plus,Check,Info,X,Settings,Radio,Mic,MicOff,Volume2,UserRound,ShieldCheck,List,ArrowRight,Copy,RefreshCw,Headset,FileText,ContactRound,AlertCircle} from 'lucide-react';
import {Badge,Btn,Empty,Field,FormDialog,Identity,InfoLine,SearchBox,localTime,mask,outcome,permissions,readError,request,states} from './shared';
import {Archive,Contacts,Head,MatchDetails,Products} from './library';
import DeviceSettings from './settings';
import phoneImage from './assets/handset.png';
import WindowControls from './titlebar';
import LiveHome from './live-home';
import CallControls from './call-controls';
import './styles.css';
import './window.css';

const nav=[['live','现场'],['desk','通话准备'],['products','产品手册'],['archive','通话记录']];
const routes=new Set([...nav.map(([key])=>key),'contacts','settings']);
function currentRoute(){
  const slug=window.location.hash.slice(1).replace(/^\//,'');
  return routes.has(slug)?slug:'live';
}
function useDeskRoute(){
  const [page,update]=useState(currentRoute);
  useEffect(()=>{
    if(!window.location.hash)window.history.replaceState(null,'','#/live');
    const sync=()=>update(currentRoute());
    window.addEventListener('hashchange',sync);
    return ()=>window.removeEventListener('hashchange',sync);
  },[]);
  const go=useCallback(next=>{
    if(routes.has(next))window.location.hash='/'+next;
  },[]);
  return [page,go];
}
function dateText(value){return new Date(`${value}T12:00:00`).toLocaleDateString('zh-CN',{month:'long',day:'numeric',weekday:'long'})}
function Drawer({s,picked,onPick,close,plan,search,setSearch}){
 const [f,setFilter]=useState('all'); const ref=useRef();
 useEffect(()=>{const prior=document.activeElement;ref.current?.focus();function key(e){if(e.key==='Escape'){close();return}if(e.key==='Tab'){const list=Array.from(ref.current.querySelectorAll('input,select,button')).filter(x=>!x.disabled);if(e.shiftKey&&(document.activeElement===list[0]||document.activeElement===ref.current)){e.preventDefault();list.at(-1)?.focus()}else if(!e.shiftKey&&document.activeElement===list.at(-1)){e.preventDefault();list[0]?.focus()}}}document.addEventListener('keydown',key);return()=>{document.removeEventListener('keydown',key);prior?.focus?.()}},[]);
 const rows=s.queue.filter(r=>(f==='all'||r.status===f)&&`${r.name} ${r.phone}`.includes(search));
 return <div className="drawer-cover" onMouseDown={e=>{if(e.target===e.currentTarget)close()}}><aside ref={ref} tabIndex={-1} className="drawer" role="dialog" aria-modal="true" aria-label="今日名单"><div className="sub-head"><h2>今日名单</h2><button className="icon-btn" aria-label="关闭名单" onClick={close}><X/></button></div><div className="tools"><SearchBox v={search} set={setSearch}/><select aria-label="任务状态" value={f} onChange={e=>setFilter(e.target.value)}><option value="all">全部状态</option>{Object.entries(states).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select></div><div className="drawer-list">{rows.map(r=><button className={'index-row '+(r.id===picked?'chosen':'')} key={r.id} onClick={()=>onPick(r.id)}><div><Identity row={r}/><small>{mask(r.phone)}</small></div><Badge value={r.status} text={states[r.status]}/><ChevronRight size={15}/></button>)}{!rows.length&&<Empty title={s.queue.length?'没有匹配的任务':'今日名单为空'} description="已登记营销同意的客户可加入今日名单。" icon={ContactRound}/>}</div><div className="drawer-bottom"><span>{s.queue.length} / 300 位</span><Btn icon={Plus} kind="primary" onClick={plan}>补齐今日名单</Btn></div></aside></div>
}

function Desk({s,act,dialog,go,goPreview,loadFile,notify,refresh}){
 const [drawer,openDrawer]=useState(false),[picked,choose]=useState(null),[search,setSearch]=useState(''),[preview,putPreview]=useState(null),[previewError,pe]=useState(''),[mode,setMode]=useState('manual');
 const row=s.active?s.queue.find(r=>r.contact_id===s.active.contact_id)||{...s.active,status:'active'}:s.queue.find(r=>r.id===picked)||s.queue.find(r=>r.status==='queued')||s.queue[0];
 const cid=s.active?.contact_id??row?.contact_id, date=dateText(s.date), done=s.queue.filter(r=>r.status==='done').length;
 useLayoutEffect(()=>{let live=true;putPreview(null);pe('');if(cid)request('preview',{contact_id:cid}).then(v=>live&&putPreview(v)).catch(e=>live&&pe(readError(e)));return()=>{live=false}},[cid,s]);
 async function make(){await act(async()=>{let n=await request('make_queue');notify(n?`已将 ${n} 位客户加入今日名单。`:'没有可新增的客户。请核对营销同意及既往联系记录。');return n})}
 function start(){dialog({title:'开始这通电话',hint:`${row.name||'客户'}　${mask(row.phone)}。${preview?.plan?.row?'本次初配为 '+preview.plan.row.product_name+'。':'当前尚无唯一的初配产品。'}`,fields:[{key:'mode',type:'select',label:'拨号方式',initial:mode,options:[['manual','手动拨号'],['tel','Windows 电话应用'],['adb','已授权的安卓 ADB 设备']]}],confirm:'确认开始',submit:async v=>{setMode(v.mode);const r=await request('start_call',{queue_id:row.id,mode:v.mode});if(v.mode==='manual'){notify('已建立通话记录。请复制号码并在手机上拨打。')}go('live');return r}})}
 const menu=<button className="roster-link" onClick={()=>openDrawer(true)}>查看名单 <ChevronRight size={16}/></button>;
 return <main className={'desk-page '+(!row?'hero-view':'occupied-view')}>{!row?<><img className="handset" src={phoneImage} alt=""/><div className="desk-hero"><div className="desk-date">{date}</div><h1>准备下一通电话</h1><span className="ink-underline"/><p>{s.contacts.length?'从已登记营销同意的客户中生成今日名单，查看需求与初配产品后开始联系。':'打开客户资料，整理需求与产品资料，为下一通对话做好准备。'}</p><div className="hero-actions"><Btn kind="primary" icon={s.contacts.length?List:Upload} onClick={s.contacts.length?make:()=>loadFile('contacts')}>{s.contacts.length?'生成今日名单':'导入客户'}</Btn><Btn icon={BookUser} onClick={()=>go('contacts')}>客户资料</Btn></div></div></>:<section className="call-sheet"><header className="call-header"><div><span className="desk-date">{date}</span><h1>{s.active?'正在联系':row.status==='done'?'本通已处理':'拨前准备'}</h1></div><Badge value={row.status} text={states[row.status]}/></header><div className="sheet-columns"><div className="person-sheet"><span className="section-kicker">本次联系人</span><h2>{row.name||'未填写姓名'}</h2><strong className="phone-num">{mask(row.phone)}</strong>{s.active&&<Btn kind="quiet" icon={Copy} onClick={()=>act(()=>window.desk.copyActiveNumber(),'当前号码已复制。')}>复制号码</Btn>}<div className="sheet-note"><NotebookPen size={18}/><div><strong>客户需求</strong><p>{preview?.profile?.tags?.join(' · ')||'尚未登记，通话时核实'}</p>{preview?.profile?.source&&<small>{preview.profile.source}</small>}</div></div></div><div className="prep-note"><div className="sub-head"><h3>初配产品</h3><button className="text-btn" onClick={()=>goPreview(cid)}>问答预演 <ArrowRight size={14}/></button></div>{preview?.plan?.row?<><h2>{preview.plan.row.product_name}</h2><div className="chips"><span>v{preview.plan.row.version}</span>{preview.plan.row.needs?.map(t=><span key={t}>{t}</span>)}</div><p className="quote">{preview.plan.text}</p><small>审核依据　{preview.plan.row.source}</small></>:<p className="quote">{previewError||preview?.plan?.text||'加载客户初配资料…'}</p>}</div></div>{s.active?<CallControls s={s} act={act} dialog={dialog}/>:<div className="call-actions"><span><ShieldCheck size={15}/>{permissions[s.contacts.find(person=>person.id===cid)?.permission]||'联系状态待核对'}</span>{row.status==='queued'?<Btn kind="primary" icon={PhoneCall} onClick={start}>开始这通电话</Btn>:<Btn icon={List} onClick={()=>openDrawer(true)}>选择其他客户</Btn>}</div>}</section>}
 <footer className="desk-roster"><strong>今日名单</strong>{s.queue.length>0&&<small>{done} / {s.queue.length} 已完成</small>}<i/>{menu}</footer>{drawer&&<Drawer s={s} picked={row?.id} onPick={id=>{if(s.active&&row?.id!==id){notify('先结束当前通话后再切换客户。');return}choose(id);openDrawer(false)}} close={()=>openDrawer(false)} plan={make} search={search} setSearch={setSearch}/>}</main>
}

function App(){
 const [page,setPage]=useDeskRoute();
 const [activity,setActivity]=useState(null),activitySeq=useRef(0);
 const refreshActivity=useCallback(async()=>{
   const ticket=++activitySeq.current;
   const data=await request('activity');
   if(ticket===activitySeq.current)setActivity(data);
 },[]);
 useEffect(()=>{if(page==='live')refreshActivity().catch(()=>{})},[page,refreshActivity]);
 const [s,setS]=useState(null),[problem,err]=useState(''),[modal,setModal]=useState(null),[toast,setToast]=useState(null),[previewId,setPreviewId]=useState(null),[pending,setPending]=useState(false),[persistent,setPersistent]=useState(''),[dataRevision,bump]=useState(0); const t=useRef(),seq=useRef(0),executing=useRef(false);
 const notify=useCallback((message,bad=false)=>{setToast({message:readError(message),bad});clearTimeout(t.current);t.current=setTimeout(()=>setToast(null),bad?9000:5000)},[]);
 const refresh=useCallback(async()=>{const ticket=++seq.current;try{const activityTicket=activitySeq.current;const v=await request('snapshot');if(ticket===seq.current){setS(v);if(activityTicket===activitySeq.current)setActivity(null);err('')}return v}catch(e){if(ticket===seq.current)err(readError(e));throw e}},[]);
 useEffect(()=>{refresh().catch(()=>{});const unsub=window.desk?.onEvent(e=>{if(e.event==='fatal'){err(readError(e.message));return}if(e.event==='activity'){refreshActivity().catch(()=>{});return}if(e.event==='handoff'){setPersistent(e.message)}notify(e.message,e.event==='fatal');if(e.event!=='status')refresh().catch(()=>{})});const timer=setInterval(()=>{if(!document.hidden)refresh().catch(()=>{})},60000);return()=>{unsub?.();clearInterval(timer);clearTimeout(t.current)}},[]);
 async function act(fn,success){if(executing.current)return;executing.current=true;setPending(true);try{const r=await fn();await refresh();if(success)notify(success);return r}catch(e){notify(readError(e),true);await refresh().catch(()=>{})}finally{executing.current=false;setPending(false)}}
 function dialog(spec){setModal({...spec,submit:async v=>{try{await spec.submit(v);await refresh()}catch(e){await refresh().catch(()=>{});throw Error(readError(e))}}})}
 async function loadFile(kind){async function run(){const r=await window.desk.importFile(kind);if(r===null||r===undefined)return;bump(v=>v+1);let msg;if(kind==='contacts')msg=`新增 ${r.added} 位客户，重复 ${r.duplicate} 条，无效 ${r.invalid} 条。`;else if(kind==='products')msg=`新增 ${r.versions} 个版本、${r.questions} 条答复。`;else msg=`已更新 ${typeof r==='number'?r:r.customers} 位客户资料。`;notify(msg);if(kind==='contacts'&&r.added)setPage('contacts')}
 if(kind==='products')dialog({title:'发布审核后的产品问答',hint:'选择包含来源、适用需求与生效时间的整版产品问答。发布与停用均按表中的时间生效，并会影响实际通话。',confirm:'选择审核文件',submit:run});else await act(run)}
 function template(kind){act(async()=>{const ok=await window.desk.saveTemplate(kind);if(ok)notify('模板已保存。')})}
 function goPreview(id){setPreviewId(id);setPage('products')}
 const windowError=useCallback(error=>notify(readError(error),true),[notify]);
 const common={s,act,dialog,loadFile,template,notify,go:setPage,refresh,previewId,setPreviewId,goPreview,dataRevision};
 return <div className="app-shell" aria-busy={pending}><header className="global-nav"><div className="brand"><span className="brand-mark"><Phone size={25} strokeWidth={2.3}/></span><span>成分知了</span></div><nav aria-label="主要导航">{nav.map(([p,label])=><button key={p} aria-current={page===p?'page':undefined} className={page===p?'sel':''} onClick={()=>{setPage(p);if(p==='products')setPreviewId(null)}}>{label}</button>)}</nav><div className="app-utilities"><button aria-label="客户资料" title="客户资料" aria-current={page==='contacts'?'page':undefined} className={'icon-btn '+(page==='contacts'?'sel':'')} onClick={()=>setPage('contacts')}><BookUser size={20}/></button><button aria-label="设备设置" title="设备设置" className={'icon-btn settings-btn '+(page==='settings'?'sel':'')} onClick={()=>setPage('settings')}><Settings size={21}/></button></div><WindowControls onError={windowError}/></header>{persistent&&s?.active&&<div className="handoff" role="alert"><Headset size={16}/>{persistent}<button aria-label="关闭接手通知" onClick={()=>setPersistent('')}><X size={15}/></button></div>}{problem?<div className="offline"><AlertCircle/><h2>工作台连接中断</h2><p>{problem}</p><Btn onClick={()=>refresh().catch(()=>{})} icon={RefreshCw}>重新连接</Btn></div>:!s?<div className="offline">正在打开本地工作区…</div>:page==='live'?<LiveHome refresh={refresh} s={activity?{...s,...activity}:s} goDesk={()=>setPage('desk')} goArchive={()=>setPage('archive')} controls={s.active?<CallControls s={s} act={act} dialog={dialog} showContact/>:null}/>:page==='desk'?<Desk {...common}/>:<main className={'page-body page-'+page} key={page}>{page==='contacts'?<Contacts {...common}/>:page==='products'?<Products {...common}/>:page==='archive'?<Archive {...common}/>:<DeviceSettings {...common}/>}</main>}{modal&&<FormDialog spec={modal} close={()=>setModal(null)}/>} {toast&&<div role={toast.bad?'alert':'status'} className={'toast '+(toast.bad?'bad':'')}>{toast.bad?<AlertCircle size={18}/>:<Check size={18}/>}<span>{toast.message}</span><button aria-label="关闭通知" onClick={()=>setToast(null)}><X size={15}/></button></div>}</div>
}
createRoot(document.getElementById('root')).render(<App/>);
