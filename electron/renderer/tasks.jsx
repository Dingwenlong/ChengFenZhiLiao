import React,{useEffect,useRef,useState} from 'react';
import {ArrowRight,ClipboardList,Copy,ListChecks,Pause,PhoneCall,Plus,RefreshCw,RotateCcw,Save} from 'lucide-react';
import {Badge,Btn,Empty,SearchBox,readError,request} from './shared';
import {callTiming,limit,matchingAssistant,models,purposes,Recipients,selectedArticle,TaskForm} from './task-editor';
import {ConfirmTask,DialNotice,TaskReview} from './task-review';
import {retryable,TaskResults,TaskSummary} from './task-results';
import './tasks.css';

const states={draft:'草稿',running:'执行中',paused:'已暂停',completed:'已完成',cancelled:'已取消'};
const tones={running:'active',paused:'pending',completed:'done',cancelled:'declined'};
const tabs={form:'任务设置',contacts:'客户名单',review:'预演与检查',results:'执行结果'};
const identity=task=>({task_id:task.id,revision:task.revision});
const signature=task=>task&&[task.id,task.revision,task.state,task.updated_at,task.active,task.done,task.blocked,
  task.connected,task.converted,task.confirmed,task.needs_review,task.message].join('|');

function newTask(s) {
  const purpose=s.articles?.find(a=>a.enabled)?.purpose||'product';
  return {name:'',purpose,state:'draft',goal:'',scheduled_day:s.date,recipients:[],assistant_id:null,
    record_calls:false,consent_note:'',caller_name:s.settings.caller_name||(s.article_demo_enabled?'模拟门店':''),
    dialogue_provider:s.settings.dialogue_provider||'ark'};
}

function payload(task,article) {
  const fields=article.fields||[];
  return {
    ...(task.id?identity(task):{}),name:task.name.trim(),article_id:article.id,article_version:article.version,
    assistant_id:task.assistant_id||null,goal:task.goal.trim(),caller_name:task.caller_name.trim(),
    scheduled_day:task.scheduled_day,dialogue_provider:task.dialogue_provider,record_calls:Boolean(task.record_calls),
    consent_note:task.record_calls?task.consent_note.trim():'',...callTiming(task),
    recipients:task.recipients.map(r=>({contact_id:r.contact_id,
      params:Object.fromEntries(fields.filter(k=>Object.hasOwn(r.params||{},k)||(k==='姓名'&&r.name))
        .map(k=>[k,r.params?.[k]??(k==='姓名'?r.name:'')]))})),
  };
}

function nextDay(day) {
  const date=new Date(day+'T00:00:00Z');
  date.setUTCDate(date.getUTCDate()+1);
  return date.toISOString().slice(0,10);
}

function TaskList({tasks,selected,open,disabled}) {
  const [query,setQuery]=useState('');
  const [filter,setFilter]=useState('');
  const term=query.trim().toLowerCase();
  const rows=tasks.filter(t=>(!filter||t.state===filter)&&[t.name,t.article_title,t.assistant_name]
    .some(value=>String(value||'').toLowerCase().includes(term)));
  return <aside className="task-list" aria-label="任务列表">
    <SearchBox v={query} set={setQuery} placeholder="搜索任务、文章或助手"/>
    <div className="task-list-filter">
      <select aria-label="任务状态" value={filter} onChange={e=>setFilter(e.target.value)}>
        <option value="">全部任务</option>
        {Object.entries(states).map(([key,label])=><option value={key} key={key}>{label}</option>)}
      </select>
      <small>{rows.length} 项</small>
    </div>
    <div className="task-entries">
      {rows.map(row=><button type="button" key={row.id} disabled={disabled} title={row.name}
        aria-current={selected===row.id?'true':undefined} onClick={()=>open(row.id)}>
        <span><b>{row.name}</b><Badge value={tones[row.state]} text={states[row.state]}/></span>
        <small>{purposes[row.purpose]} · {row.scheduled_day} · {row.total} 人</small>
        {row.state==='running'&&<progress value={row.done+row.blocked} max={Math.max(row.total,1)} aria-label="处理进度"/>}
      </button>)}
      {!rows.length&&<p className="task-note">{tasks.length?'没有符合条件的任务':'暂无任务'}</p>}
    </div>
  </aside>;
}

export default function Tasks({s,go,notify,refresh,initialId,openFollowup,openCall,registerLeaveGuard}) {
  const tasks=s.tasks||[];
  const [selected,select]=useState(initialId==='new'?null:initialId||tasks.find(t=>t.state==='running')?.id||tasks[0]?.id||null);
  const [task,setTask]=useState(()=>initialId==='new'?newTask(s):null);
  const [dirty,setDirty]=useState(false);
  const [tab,show]=useState('form');
  const [error,setError]=useState('');
  const [busy,setBusy]=useState(false);
  const [loading,setLoading]=useState(false);
  const [reload,setReload]=useState(0);
  const [preview,setPreview]=useState(null);
  const [checked,setChecked]=useState(null);
  const [scope,setScope]=useState(false);
  const [modal,setModal]=useState(null);
  const [report,setReport]=useState('');
  const lock=useRef(false),viewport=useRef(null);
  const summary=tasks.find(t=>t.id===selected);
  const stamp=signature(summary);
  const draft=task?.state==='draft',paused=task?.state==='paused',running=task?.state==='running';
  const demo=s.article_demo_enabled===true;
  const article=task&&selectedArticle(task,s.articles||[]);
  const matchesModel=task?.dialogue_provider===(s.settings.dialogue_provider||'ark');
  const idle=!s.active&&!s.dispatch_review&&!s.unattended?.enabled&&!s.unattended?.task_id&&(!s.sim||s.sim.state==='ended');
  const staleAssistant=task?.assistant_id&&!s.assistants?.some(a=>a.id===task.assistant_id&&
    a.revision===task.assistant_revision&&matchingAssistant(a,task));
  const blocked=s.dispatch_review?'请先核实上次拨号。':!idle||task?.active>0?(demo?'请先在现场结束当前演练并保存结果。':'请先在现场核实手机已挂机，登记当前通话结果，结束模拟或批次后重新检查。'):
    staleAssistant?'任务助手已失效，请重新选择助手。':
    !matchesModel?'任务模型与设备设置不一致。请先核对设备设置。':
    !article?'原文章版本已停用或更新，请重新选择文章。':
    task?.scheduled_day>s.date?'尚未到计划日期。届时请重新检查并手动确认。':'';
  const ready=checked?.token&&checked.count>0&&checked.id===task?.id&&checked.revision===task?.revision;
  const canStart=ready&&scope&&!blocked&&(draft||paused)&&!dirty&&!loading&&checked.day===s.date;
  const retryRows=task?.recipients.filter(retryable)||[];

  function clearReview() {
    setChecked(null);setScope(false);setPreview(null);
  }
  function display(next,nextTab) {
    setTask(next);select(next?.id||null);show(nextTab);setDirty(false);setError('');setReport('');
    setModal(null);clearReview();
  }
  useEffect(()=>{
    if(!selected||dirty||busy)return;
    if(task?.id===selected&&(!summary||signature(task)===stamp))return;
    let current=true;
    setLoading(true);
    request('task_get',{task_id:selected}).then(result=>{
      if(!current)return;
      if(result.id!==selected)throw Error('任务已切换，请重新打开。');
      const nextTab=result.state==='draft'?'form':'results';
      display(result,task?.id===result.id&&result.state===task.state?tab:nextTab);
    }).catch(e=>{if(current)setError(readError(e));}).finally(()=>{if(current)setLoading(false);});
    return ()=>{current=false;};
  },[selected,stamp,reload,dirty,busy]);
  useEffect(()=>{if(viewport.current)viewport.current.scrollTop=0;},[tab,selected]);
  useEffect(()=>{
    if(blocked||s.article_demo_enabled){setScope(false);setModal(m=>m?.dial?null:m);}
    if(blocked||!idle)setChecked(null);
  },[blocked,idle,s.article_demo_enabled]);
  useEffect(()=>{setChecked(null);setScope(false);setModal(m=>m?.dial?null:m);},[s.date]);

  function edit(values) {
    if(!draft||lock.current)return;
    if(values.recipients?.length>limit){setError('每项任务最多选择 '+limit+' 人，请缩小选择范围。');return;}
    setTask(previous=>({...previous,...values}));
    setDirty(true);setError('');clearReview();
    if('article_id' in values)setReport('');
  }
  function leave(action) {
    if(lock.current)return;
    if(dirty)setModal({title:'放弃未保存的修改？',content:<p>当前编辑的内容还没有保存。返回后可以先保存草稿。</p>,
      confirm:'放弃修改',danger:true,execute:action});
    else action();
  }
  useEffect(()=>{
    if(!registerLeaveGuard)return;
    const unregister=registerLeaveGuard(dirty?action=>leave(action):null);
    return typeof unregister==='function'?unregister:()=>registerLeaveGuard(null);
  },[dirty,registerLeaveGuard]);
  function open(id) {
    if(id&&id===selected)return;
    leave(()=>{display(id?null:newTask(s),'form');select(id);});
  }
  function navigate(route){leave(()=>go(route));}
  function readAgain(id) {
    display(null,'form');select(id);setReload(v=>v+1);
  }
  async function run(action) {
    if(lock.current)return;
    lock.current=true;setBusy(true);setError('');
    try{await action();}
    catch(e){setError(readError(e));clearReview();}
    finally{lock.current=false;setBusy(false);}
  }
  async function save(value) {
    const chosen=selectedArticle(value,s.articles||[]);
    if(!value.name.trim())throw Error('请填写任务名称。');
    if(!value.scheduled_day)throw Error('请选择计划日期。');
    if(!chosen)throw Error('请选择已启用的文章及版本。');
    if(value.assistant_id&&!s.assistants?.some(a=>a.id===value.assistant_id&&a.revision===value.assistant_revision&&matchingAssistant(a,value)))
      throw Error('业务助手已更新或与文章不匹配，请重新选择。');
    const result=await request('task_save',payload(demo?{...value,record_calls:false}:value,chosen));
    setTask(result);select(result.id);setDirty(false);clearReview();
    await refresh();
    return result;
  }
  async function saved() {
    return dirty||!task.id?save(task):task;
  }
  function importRows() {
    run(async()=>{
      const result=await window.desk.importTaskRows(article.id);
      if(!result)return;
      const merged=new Map(task.recipients.map(r=>[r.contact_id,r]));
      let overflow=0;
      for(const row of result.recipients){
        const prior=merged.get(row.contact_id);
        if(!prior&&merged.size>=limit){overflow++;continue;}
        merged.set(row.contact_id,{...prior,...row,status:row.permission==='pending'?'blocked':'pending',params:{...row.params,...prior?.params}});
      }
      setTask({...task,recipients:[...merged.values()]});setDirty(true);clearReview();
      setReport('客户库新增 '+result.added+' 人，重复 '+result.duplicate+' 条，许可待核实 '+(result.pending||0)+' 人，停联 '+result.blocked+' 条，无效 '+result.invalid+
        ' 条。'+(overflow?'已达上限，另有 '+overflow+' 人未加入任务。':'')+
        (result.missing?.length?'缺少表头 '+result.missing.join('、')+'，请补齐字段。':''));
      await refresh();
    });
  }
  function ask(contactId,question) {
    run(async()=>{
      setPreview(null);
      const current=await saved();
      const result=await request('task_preview',{task_id:current.id,contact_id:contactId,question});
      setPreview({...result,question,contact_id:contactId});
    });
  }
  function check() {
    run(async()=>{
      setChecked(null);setScope(false);
      const current=await saved();
      const result=await request('task_check',identity(current));
      if(result.token&&(result.issues?.some(i=>i.severity==='error')||
        result.count!==current.recipients.filter(r=>r.status==='pending').length)){
        readAgain(current.id);
        notify('检查结果与当前名单不符，已重新读取任务，请核对后再检查。',true);
        return;
      }
      setChecked({...result,id:current.id,revision:current.revision,day:s.date});
    });
  }
  function confirmDial() {
    if(demo||!canStart)return;
    setModal({title:paused?'确认恢复真实外呼？':'确认拨打真实电话？',danger:true,dial:true,
      content:<DialNotice task={task} count={checked.count} settings={s.settings}/>,
      confirm:paused?'确认恢复实拨':'确认开始实拨'});
  }
  async function start(simulated=false) {
    if(!canStart||demo!==simulated)throw Error('本次确认已失效，请重新检查。');
    clearReview();
    try{
      const args={...identity(task),token:checked.token,scope_checked:true};
      if(simulated)await request('task_demo_start',args);
      else await request('task_start',args);
    }finally{await refresh();}
    go('live');
  }
  function stop(pause) {
    setModal({title:pause?'暂停任务？':'取消任务？',danger:true,confirm:pause?'确认暂停':'确认取消任务',
      content:<p>{pause?'将停止后续拨打，并尝试安全挂断当前通话。请在手机上核实是否结束，恢复时只拨未拨客户。':
        '取消后将停止本任务，已生成的通话记录保留。'+(dirty?'未保存的修改会丢失。':'')}</p>,
      execute:async()=>{
        await request(pause?'task_pause':'task_cancel',identity(task));
        readAgain(task.id);await refresh();
      }});
  }
  function copy(retry) {
    const people=retry?retryRows:task.recipients;
    const calls=new Set(people.map(p=>p.call_id).filter(Boolean));
    const attemptedToday=(s.calls||[]).some(c=>calls.has(c.id)&&(c.dialed_at||c.started_at)?.slice(0,10)===s.date);
    const day=retry&&(attemptedToday||task.scheduled_day>=s.date)?nextDay(s.date):s.date;
    const title=retry?'创建重试草稿':'复制为新草稿';
    setModal({title,confirm:'创建草稿',content:<p>将{retry?'明确未接通且仍获许可的':''} {people.length} 位客户加入新草稿，计划日期为 {day}。新草稿需要重新核对字段、检查并确认实拨。</p>,
      execute:async()=>{
        const next={...newTask(s),...task,id:null,revision:null,state:'draft',active:0,name:Array.from(task.name).slice(0,75).join('')+(retry?' · 重试':' · 副本'),
          scheduled_day:day,recipients:people.map(({contact_id,name,phone,params,permission})=>({
            contact_id,name,phone,params,permission,status:permission==='allowed'?'pending':'blocked'}))};
        display(next,'form');setDirty(true);
        await save(next);notify('新草稿已保存，请核对名单和排期。');
      }});
  }
  function submitModal() {
    if(lock.current)return;
    const action=modal.dial?start:modal.execute;
    setModal(null);
    run(action);
  }
  const panes=draft?['form','contacts','review']:paused?['results','review','form']:['results','form'];
  const changeTab=next=>{show(next);setScope(false);setError('');};
  return <section className="tasks" aria-label="任务中心">
    <header className="tasks-top">
      <h1>任务中心</h1>
      {demo&&<small>独立演练 · 仅使用本机模拟资料</small>}
      <Btn kind="primary" icon={Plus} disabled={busy||loading} onClick={()=>open(null)}>新建任务</Btn>
    </header>
    <div className="task-workspace">
      <TaskList tasks={tasks} selected={selected} disabled={busy||loading} open={open}/>
      <div className="task-detail" aria-busy={busy||loading}>
        {error&&<p className="task-alert" role="alert">{error}</p>}
        {loading&&!task?<p className="task-note" role="status">读取任务中…</p>:!task?selected?
          <Btn onClick={()=>readAgain(selected)} icon={RefreshCw}>重新读取任务</Btn>:
          <Empty title={demo?'创建第一个演练任务':'创建第一个外呼任务'} icon={ClipboardList}
            description={demo?'选择文章和模拟客户，依次练习接通、对话和结果登记。':'选择文章和客户，在本机预演。通过检查并确认后才能拨号。'}
            action={<Btn kind="plain" icon={Plus} onClick={()=>open(null)}>创建草稿</Btn>}/>:<>
          <div className="task-detail-head">
            <div>
              <h2 title={task.name}>{task.name||'新建任务'}</h2>
              <small>{dirty?'未保存 · ':''}{states[task.state]}　·　{task.recipients.length} 人
                {task.article_id&&'　·　'+task.article_title+' v'+task.article_version}</small>
            </div>
            <div className="task-actions">
              {running&&<><Btn onClick={()=>go('live')} icon={PhoneCall}>回到现场</Btn>
                {!demo&&<Btn kind="danger" disabled={busy||loading} icon={Pause} onClick={()=>stop(true)}>暂停任务</Btn>}</>}
              {!running&&task.id&&<Btn kind="quiet" icon={Copy} disabled={busy||loading||dirty} onClick={()=>copy(false)}>复制任务</Btn>}
              {(draft||paused)&&task.id&&<Btn kind="quiet" disabled={busy||loading||!!task.active||!!task.unresolved} onClick={()=>stop(false)}>取消任务</Btn>}
              {paused&&!!task.active&&<Btn icon={PhoneCall} onClick={()=>go('live')}>核实当前通话</Btn>}
              {draft&&<Btn icon={Save} disabled={busy||loading||(!dirty&&!!task.id)} onClick={()=>run(async()=>{
                await save(task);notify('草稿已保存。');
              })}>保存草稿</Btn>}
              {!running&&!draft&&!paused&&!!retryRows.length&&<Btn icon={RotateCcw} disabled={busy||loading} onClick={()=>copy(true)}>重试未接通</Btn>}
            </div>
          </div>
          <nav className="task-tabs" aria-label="任务操作">
            {panes.map(key=><button type="button" key={key} disabled={busy||loading} aria-current={tab===key?'step':undefined}
              onClick={()=>changeTab(key)}>{key==='form'&&!draft?'任务信息':tabs[key]}</button>)}
          </nav>
          <div className="task-scroll" ref={viewport}>
            <fieldset disabled={busy||loading}>
              {tab==='form'&&(draft?<TaskForm task={task} s={s} edit={edit} navigate={navigate}/>:<TaskSummary task={task} demo={demo}/>)}
              {tab==='contacts'&&draft&&<Recipients task={task} article={article} contacts={s.contacts||[]} canImport={idle} crm={s.crm}
                edit={edit} importRows={importRows} importReport={report} navigate={navigate} showForm={()=>changeTab('form')}/>}
              {tab==='review'&&(draft||paused)&&<TaskReview task={task} dirty={dirty} checked={checked} scope={scope} setScope={setScope}
                ask={ask} preview={preview} busy={busy} idle={idle} check={check} confirm={confirmDial} blocked={blocked}
                demo={demo} rehearse={()=>run(()=>start(true))}/>}
              {tab==='results'&&<TaskResults task={task} openCall={openCall} openFollowup={openFollowup}/>}
            </fieldset>
          </div>
          {(draft||paused)&&<footer className="task-footer">
            <span>{demo?'本机演练 · 不连接手机':!matchesModel?'设备当前使用 '+models[s.settings.dialogue_provider||'ark']:busy?'正在处理…':
              task.scheduled_day<s.date?'已过计划日期，今天可重新检查后确认':paused?'仅恢复未拨客户':task.scheduled_day+'　·　'+models[task.dialogue_provider]}</span>
            {!demo&&!matchesModel&&<Btn kind="quiet" disabled={busy} onClick={()=>navigate('settings')}>设备设置</Btn>}
            {tab!=='review'&&<Btn kind="primary" disabled={busy||loading||(paused&&(!!task.active||!!s.dispatch_review))} icon={draft&&tab==='form'?ArrowRight:ListChecks}
              onClick={()=>changeTab(draft&&tab==='form'?'contacts':'review')}>
              {draft&&tab==='form'?'选择客户':paused?'恢复前检查':'下一步'}</Btn>}
          </footer>}
        </>}
      </div>
    </div>
    {modal&&<ConfirmTask spec={modal} busy={busy} close={()=>setModal(null)} submit={submitModal}/>}
  </section>;
}
