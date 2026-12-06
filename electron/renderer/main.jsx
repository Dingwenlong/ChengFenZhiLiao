import React,{useCallback,useEffect,useRef,useState} from 'react';
import {createRoot} from 'react-dom/client';
import {AlertCircle,BookUser,Check,Headset,RefreshCw,Settings,X} from 'lucide-react';
import {Btn,FormDialog,readError,request} from './shared';
import Archive from './archive';
import Handbook from './handbook';
import Contacts,{emptyContactSearch} from './contacts';
import DeviceSettings from './settings';
import WindowControls from './titlebar';
import LiveHome from './live-home';
import SimCall from './sim-call';
import CallControls,{phoneAttention} from './call-controls';
import BrandMark from './brand-mark';
import './styles.css';
import './window.css';

const nav=[['live','现场'],['products','话术手册'],['archive','通话记录'],['sim','模拟通话']];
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
 const [s,setS]=useState(null),[problem,err]=useState(''),[modal,setModal]=useState(null),[toast,setToast]=useState(null),[previewId,setPreviewId]=useState(null),[pending,setPending]=useState(false),[persistent,setPersistent]=useState(''),[dataRevision,bump]=useState(0); const t=useRef(),seq=useRef(0),executing=useRef(false);
 const notify=useCallback((message,bad=false)=>{setToast({message:readError(message),bad});clearTimeout(t.current);t.current=setTimeout(()=>setToast(null),bad?9000:5000)},[]);
 const refresh=useCallback(async()=>{const ticket=++seq.current;try{const activityTicket=activitySeq.current;const v=await request('snapshot');if(ticket===seq.current){setS(v);if(activityTicket===activitySeq.current)setActivity(null);err('')}return v}catch(e){if(ticket===seq.current)err(readError(e));throw e}},[]);
 useEffect(()=>{refresh().catch(()=>{});const unsub=window.desk?.onEvent(e=>{if(e.event==='fatal'){err(readError(e.message));return}if(e.event==='phone_state'){++activitySeq.current;setActivity(null);refresh().catch(()=>{});return}if(e.event==='activity'){refreshActivity().catch(()=>{});return}if(e.event==='handoff'){setPersistent(e.message)}notify(e.message,e.event==='fatal');if(e.event!=='status')refresh().catch(()=>{})});const timer=setInterval(()=>{if(!document.hidden)refresh().catch(()=>{})},60000);return()=>{unsub?.();clearInterval(timer);clearTimeout(t.current)}},[]);
 useEffect(()=>{
   setModal(spec=>{
     if(spec?.needsIdle&&(s?.active||s?.unattended?.enabled))return null;
     if(spec?.callId&&(spec.callId!==s?.active?.id||(spec.requiresLive&&phoneAttention(s.active))))return null;
     return spec;
   });
 },[s?.active?.id,s?.active?.phone_state,s?.active?.phone_hangup_pending,s?.active?.phone_transition,s?.active?.phone_needs_review,s?.unattended?.enabled]);
 async function act(fn,success){if(executing.current)return;executing.current=true;setPending(true);try{const r=await fn();await refresh();if(success)notify(success);return r}catch(e){notify(readError(e),true);await refresh().catch(()=>{})}finally{executing.current=false;setPending(false)}}
 function dialog(spec){setModal({...spec,submit:async v=>{try{await spec.submit(v);await refresh()}catch(e){await refresh().catch(()=>{});throw Error(readError(e))}}})}
 async function loadFile(kind){async function run(){const r=await window.desk.importFile(kind);if(r===null||r===undefined)return;bump(v=>v+1);let msg;if(kind==='contacts')msg=`新增 ${r.added} 位客户，重复 ${r.duplicate} 条，无效 ${r.invalid} 条。`;else if(kind==='products')msg=`新增 ${r.versions} 个版本、${r.questions} 条答复。`;else msg=`已更新 ${typeof r==='number'?r:r.customers} 位客户资料。`;notify(msg);if(kind==='contacts'&&r.added)setPage('contacts')}
 if(kind==='products')dialog({title:'发布审核后的产品问答',hint:'选择包含来源、适用需求与生效时间的整版产品问答。发布与停用均按表中的时间生效，并会影响实际通话。',confirm:'选择审核文件',submit:run});else await act(run)}
 function template(kind){act(async()=>{const ok=await window.desk.saveTemplate(kind);if(ok)notify('模板已保存。')})}
 function goPreview(id){setPreviewId(id);setPage('products')}
 const windowError=useCallback(error=>notify(readError(error),true),[notify]);
 const common={s,act,dialog,loadFile,template,notify,go:setPage,refresh,previewId,setPreviewId,goPreview,dataRevision};
 return <div className="app-shell" aria-busy={pending}><header className="global-nav"><div className="brand"><BrandMark running={Boolean(s?.unattended?.enabled && !problem)}/><span>成分知了</span></div><nav aria-label="主要导航">{nav.map(([p,label])=><button key={p} id={'nav-'+p} aria-current={page===p?'page':undefined} className={page===p?'sel':''} onClick={()=>{setPage(p);if(p==='products')setPreviewId(null)}}>{label}</button>)}</nav><div className="app-utilities"><button id="nav-contacts" aria-label="客户资料" title="客户资料" aria-current={page==='contacts'?'page':undefined} className={'icon-btn '+(page==='contacts'?'sel':'')} onClick={()=>setPage('contacts')}><BookUser size={20}/></button><button id="nav-settings" aria-label="设备设置" title="设备设置" aria-current={page==='settings'?'page':undefined} className={'icon-btn settings-btn '+(page==='settings'?'sel':'')} onClick={()=>setPage('settings')}><Settings size={21}/></button></div><WindowControls onError={windowError}/></header>{persistent&&s?.active&&<div className="handoff" role="alert"><Headset size={16}/>{persistent}<button aria-label="关闭接手通知" onClick={()=>setPersistent('')}><X size={15}/></button></div>}{problem?<div className="offline"><AlertCircle/><h2>工作台连接中断</h2><p>{problem}</p><Btn onClick={()=>refresh().catch(()=>{})} icon={RefreshCw}>重新连接</Btn></div>:!s?<div className="offline">正在打开本地工作区…</div>:page==='live'?<LiveHome act={act} dialog={dialog} notify={notify} refresh={refresh} s={activity?{...s,...activity}:s} controls={s.active?<CallControls s={s} act={act} dialog={dialog} showContact/>:null}/>:<main aria-labelledby={'nav-'+page} className={'page-body page-'+page} key={page}>{page==='contacts'?<Contacts {...common} query={contactQuery} applyQuery={applyContactQuery}/>:page==='products'?<Handbook {...common}/>:page==='archive'?<Archive {...common}/>:page==='sim'?<SimCall s={s} refresh={refresh} notify={notify}/>:<DeviceSettings {...common}/>}</main>}{modal&&<FormDialog spec={modal} close={()=>setModal(null)}/>} {toast&&<div role={toast.bad?'alert':'status'} className={'toast '+(toast.bad?'bad':'')}>{toast.bad?<AlertCircle size={18}/>:<Check size={18}/>}<span>{toast.message}</span><button aria-label="关闭通知" onClick={()=>setToast(null)}><X size={15}/></button></div>}</div>
}
createRoot(document.getElementById('root')).render(<App/>);
