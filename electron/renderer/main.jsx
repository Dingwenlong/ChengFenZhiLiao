import React,{useCallback,useEffect,useRef,useState} from 'react';
import {createRoot} from 'react-dom/client';
import {AlertCircle,BookUser,Check,Headset,RefreshCw,Settings,X} from 'lucide-react';
import {Btn,FormDialog,readError,request} from './shared';
import Archive from './archive';
import Articles from './articles';
import Contacts,{emptyContactSearch} from './contacts';
import DeviceSettings from './settings';
import WindowControls from './titlebar';
import LiveHome from './live-home';
import SimCall from './sim-call';
import CallControls,{phoneAttention} from './call-controls';
import BrandMark from './brand-mark';
import './styles.css';
import './window.css';

const nav=[['live','现场'],['articles','话术手册'],['archive','通话记录'],['sim','模拟通话']];
const routes=new Set([...nav.map(([key])=>key),'contacts','settings']);
function currentRoute(){
  const slug=window.location.hash.slice(1).replace(/^\//,'');
  return slug === 'desk' ? 'contacts' : routes.has(slug) ? slug : 'live';
}
function usePageRoute(){
  const [page,update]=useState(currentRoute);
  useEffect(()=>{
    const sync=()=>{
      const route=currentRoute();
      const hash='#/'+route;
      if(window.location.hash!==hash)window.history.replaceState(null,'',hash);
      update(route);
    };
    sync();
    window.addEventListener('hashchange',sync);
    return ()=>window.removeEventListener('hashchange',sync);
  },[]);
  const go=useCallback(next=>{
    if(routes.has(next))window.location.hash='/'+next;
  },[]);
  return [page,go];
}
class ErrorBoundary extends React.Component {
 state={failed:false};
 static getDerivedStateFromError(){return {failed:true}}
 render(){
   if(this.state.failed)return <main className="offline" role="alert"><AlertCircle/><h2>工作台显示异常</h2>
     <Btn icon={RefreshCw} onClick={()=>window.location.reload()}>重新加载工作台</Btn></main>;
   return this.props.children;
 }
}
function App(){
 const [page,setPage]=usePageRoute();
 const [contactQuery,applyContactQuery]=useState(emptyContactSearch);
 const [activity,setActivity]=useState(null),activitySeq=useRef(0);
 const refreshActivity=useCallback(async()=>{
   const ticket=++activitySeq.current;
   const data=await request('activity');
   if(ticket===activitySeq.current)setActivity(data);
 },[]);
 useEffect(()=>{if(page==='live')refreshActivity().catch(()=>{})},[page,refreshActivity]);
 const [s,setS]=useState(null),[problem,err]=useState(''),[modal,setModal]=useState(null),[toast,setToast]=useState(null),[historyContact,setHistoryContact]=useState(null),[pending,setPending]=useState(false),[persistent,setPersistent]=useState(null); const t=useRef(),seq=useRef(0),executing=useRef(false);
 const notify=useCallback((message,bad=false)=>{setToast({message:readError(message),bad});clearTimeout(t.current);t.current=setTimeout(()=>setToast(null),bad?9000:5000)},[]);
 const refresh=useCallback(async()=>{const ticket=++seq.current;try{const activityTicket=activitySeq.current;const v=await request('snapshot');if(ticket===seq.current){setS(v);if(activityTicket===activitySeq.current)setActivity(null);err('')}return v}catch(e){if(ticket===seq.current)err(readError(e));throw e}},[]);
 useEffect(()=>{
   refresh().catch(()=>{});
   const unsub=window.desk?.onEvent(e=>{
     if(e.event==='fatal'){++seq.current;err(readError(e.message));notify(e.message,true);return}
     if(e.event==='phone_state'){++activitySeq.current;setActivity(null);refresh().catch(()=>{});return}
     if(e.event==='activity'){refreshActivity().catch(()=>{});return}
     if(e.event==='handoff')setPersistent({callId:e.call_id,message:e.message});
     notify(e.message,e.event==='error');
     if(e.event!=='status')refresh().catch(()=>{});
   });
   const timer=setInterval(()=>{if(!document.hidden)refresh().catch(()=>{})},60000);
   return()=>{unsub?.();clearInterval(timer);clearTimeout(t.current)};
 },[refresh,refreshActivity,notify]);
 useEffect(()=>{setPersistent(p=>p?.callId===s?.active?.id?p:null)},[s?.active?.id]);
 useEffect(()=>{
   setModal(spec=>{
     if(spec?.needsIdle&&(s?.active||s?.unattended?.enabled))return null;
     if(spec?.callId&&(spec.callId!==s?.active?.id||(spec.requiresLive&&phoneAttention(s.active))))return null;
     return spec;
   });
 },[s?.active?.id,s?.active?.phone_state,s?.active?.phone_hangup_pending,s?.active?.phone_transition,s?.active?.phone_needs_review,s?.unattended?.enabled]);
 async function act(fn,success){if(executing.current)return;executing.current=true;setPending(true);try{const r=await fn();await refresh();if(success)notify(success);return r}catch(e){notify(readError(e),true);await refresh().catch(()=>{})}finally{executing.current=false;setPending(false)}}
 function dialog(spec){setModal({...spec,submit:async v=>{try{await spec.submit(v);await refresh()}catch(e){await refresh().catch(()=>{});throw Error(readError(e))}}})}
 function importContacts(){return act(async()=>{
   const result=await window.desk.importFile('contacts');
   if(result)notify(`新增 ${result.added} 位客户，重复 ${result.duplicate} 条，无效 ${result.invalid} 条。`);
 })}
 function saveContactTemplate(){return act(async()=>{if(await window.desk.saveTemplate('contacts'))notify('模板已保存。')})}
 function showContactHistory(row){setHistoryContact({id:row.id,name:row.name||'客户'});setPage('archive')}
 const windowError=useCallback(error=>notify(readError(error),true),[notify]);
 const common={s,act,dialog,notify,refresh};
 return <div className="app-shell" aria-busy={pending}><header className="global-nav"><div className="brand"><BrandMark running={Boolean(s?.unattended?.enabled && !problem)}/><span>成分知了</span></div><nav aria-label="主要导航">{nav.map(([p,label])=><button key={p} id={'nav-'+p} aria-current={page===p?'page':undefined} className={page===p?'sel':''} onClick={()=>{if(p==='archive')setHistoryContact(null);setPage(p)}}>{label}</button>)}</nav><div className="app-utilities"><button id="nav-contacts" aria-label="客户资料" title="客户资料" aria-current={page==='contacts'?'page':undefined} className={'icon-btn '+(page==='contacts'?'sel':'')} onClick={()=>setPage('contacts')}><BookUser size={20}/></button><button id="nav-settings" aria-label="设备设置" title="设备设置" aria-current={page==='settings'?'page':undefined} className={'icon-btn settings-btn '+(page==='settings'?'sel':'')} onClick={()=>setPage('settings')}><Settings size={21}/></button></div><WindowControls onError={windowError}/></header>{s?.active&&persistent?.callId===s.active.id&&<div className="handoff" role="alert"><Headset size={16}/>{persistent.message}<button aria-label="关闭接手通知" onClick={()=>setPersistent(null)}><X size={15}/></button></div>}{problem?<div className="offline"><AlertCircle/><h2>工作台连接中断</h2><p>{problem}</p><Btn onClick={()=>refresh().catch(()=>{})} icon={RefreshCw}>重新连接</Btn></div>:!s?<div className="offline">正在打开本地工作区…</div>:page==='live'?<LiveHome act={act} notify={notify} refresh={refresh} s={activity?{...s,...activity}:s} controls={s.active?<CallControls s={s} act={act} dialog={dialog} showContact/>:null}/>:<main aria-labelledby={'nav-'+page} className={'page-body page-'+page} key={page}>{page==='contacts'?<Contacts {...common} go={setPage} importContacts={importContacts} saveContactTemplate={saveContactTemplate} showHistory={showContactHistory} query={contactQuery} applyQuery={applyContactQuery}/>:page==='articles'?<Articles {...common}/>:page==='archive'?<Archive {...common} contact={historyContact} clearContact={()=>setHistoryContact(null)}/>:page==='sim'?<SimCall s={s} refresh={refresh} notify={notify}/>:<DeviceSettings {...common}/>}</main>}{modal&&<FormDialog spec={modal} close={()=>setModal(null)}/>} {toast&&<div role={toast.bad?'alert':'status'} className={'toast '+(toast.bad?'bad':'')}>{toast.bad?<AlertCircle size={18}/>:<Check size={18}/>}<span>{toast.message}</span><button aria-label="关闭通知" onClick={()=>setToast(null)}><X size={15}/></button></div>}</div>
}
createRoot(document.getElementById('root')).render(<ErrorBoundary><App/></ErrorBoundary>);
