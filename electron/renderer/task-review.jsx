import React,{useEffect,useRef,useState} from 'react';
import {createPortal} from 'react-dom';
import {CheckCircle2,ListChecks,PhoneOutgoing,Play,Send,TriangleAlert} from 'lucide-react';
import {Btn,Field} from './shared';
import {customerLabel,models,purposes,timingLabel} from './task-editor';

export function ConfirmTask({spec,busy,close,submit}) {
  const ref=useRef();
  useEffect(()=>{
    const el=ref.current,previous=document.activeElement;
    el.showModal();
    el.querySelector('button')?.focus();
    return ()=>{el.close();previous?.focus({preventScroll:true});};
  },[]);
  return createPortal(<dialog className={'task-confirm'+(spec.danger?' critical':'')} aria-labelledby="task-confirm-title"
    ref={ref} onCancel={e=>{e.preventDefault();if(!busy)close();}}>
    <h2 id="task-confirm-title">{spec.danger&&<TriangleAlert size={22}/>}{spec.title}</h2>
    {spec.content}
    <div className="task-actions">
      <Btn disabled={busy} onClick={close}>返回</Btn>
      <Btn kind={spec.danger?'danger':'primary'} disabled={busy} onClick={submit}>{busy?'处理中…':spec.confirm}</Btn>
    </div>
  </dialog>,document.body);
}

export function DialNotice({task,count,settings}) {
  const live=task.dialogue_provider==='gemini_live';
  return <>
    <p>将使用已连接的手机拨打 <strong>{count} 位客户</strong>，产生真实通话。</p>
    <dl>
      <div><dt>任务</dt><dd>{task.name} · {purposes[task.purpose]}</dd></div>
      <div><dt>单位</dt><dd>{task.caller_name}</dd></div>
      <div><dt>文章</dt><dd>{task.article_title} · v{task.article_version}</dd></div>
      <div><dt>模型</dt><dd>{models[task.dialogue_provider]}</dd></div>
      <div><dt>录音</dt><dd>{task.record_calls?'客户同意后录音':'关闭'}</dd></div>
      <div><dt>拨号</dt><dd>{timingLabel(task)}</dd></div>
    </dl>
    <p>接通后先在本机征询同意。{live?'Google 将处理原始来话音频和文章标准段落。':'方舟将处理必要的问题文字和文章标准段落。'}
      {!live&&settings.audio_transport==='rtc'&&'双方语音通过火山 RTC 传输。'}
      {!live&&settings.asr_provider==='dashscope'&&'客户来话由百炼识别。'}
      {!live&&settings.voice_provider==='fish'&&'播报文字交由 Fish Audio 合成。'}
      {task.record_calls&&settings.auto_analyze&&'经授权的录音由百炼转写，方舟提取要点。'}</p>
  </>;
}

export function TaskReview({task,dirty,checked,scope,setScope,ask,preview,busy,idle,check,confirm,blocked,demo,rehearse}) {
  const [selected,select]=useState('');
  const [question,write]=useState('');
  const inspection=useRef(null);
  useEffect(()=>{
    if(checked)inspection.current?.scrollIntoView?.({block:'start'});
  },[checked]);
  const pending=task.recipients.filter(r=>r.status==='pending');
  const contact=pending.find(r=>String(r.contact_id)===selected)||pending[0];
  const passed=Boolean(checked?.token&&checked.count>0);
  const resume=task.state==='paused';
  const scopeLabel=resume?'已逐一核实剩余客户的联系许可覆盖本次':'已逐一核实所选客户的联系许可覆盖本次';
  return <div className="task-review">
    <h3>本地预演</h3>
    <p className="task-note">按客户字段和文章版本试问，不拨号、不调用云服务。{dirty&&'试问或检查前会先保存草稿。'}</p>
    <form onSubmit={e=>{e.preventDefault();if(contact&&!busy)ask(contact.contact_id,question.trim());}}>
      <Field label="预演客户">
        <select aria-label="预演客户" value={contact?.contact_id||''} disabled={!contact}
          onChange={e=>select(e.target.value)}>
          {!contact&&<option value="">请先选择客户</option>}
          {pending.map(r=><option key={r.contact_id} value={r.contact_id}>{customerLabel(r)}</option>)}
        </select>
      </Field>
      <Field label="客户问题">
        <input aria-label="客户问题" value={question} placeholder="留空预演开场，或输入客户问题" maxLength={500} onChange={e=>write(e.target.value)}/>
      </Field>
      <Btn type="submit" icon={Send} disabled={busy||!contact}>{question.trim()?'试问':'预演开场'}</Btn>
    </form>
    {preview&&preview.contact_id===contact?.contact_id&&<div className="task-preview" role="status">
      <small>{preview.question?'客户　'+preview.question:'开场白'}</small>
      <p>{preview.text}</p>
      {preview.citations?.map((c,i)=><blockquote key={i}>
        {c.title&&'《'+c.title+'》'}{c.version&&'v'+c.version+'　'}第 {c.paragraph} 段　{c.text}
      </blockquote>)}
    </div>}
    <div className="task-roster-head">
      <h3>{demo?'演练前检查':'拨前检查'}</h3>
      <Btn kind={passed?'plain':'primary'} icon={ListChecks} disabled={!idle||!!task.active} onClick={check}>{checked?'重新检查':'检查任务'}</Btn>
    </div>
    <p className="task-note">{demo?'每次只演练一位模拟客户，已完成的客户不会重复加入。':
      resume?'仅继续未拨的客户，已拨客户不会重复联系。':'核对文章版本、客户许可、专属字段和排期。'}</p>
    {checked&&<section ref={inspection} className="task-inspection" aria-live="polite">
      <strong className={passed?'pass':'fail'}>{passed?<CheckCircle2 size={17}/>:<TriangleAlert size={17}/>}
        {passed?'检查通过':'请处理以下问题'} · {checked.count} 人</strong>
      {checked.issues?.map((issue,i)=><div key={i}>
        <b>{issue.severity==='error'?'需处理':'提示'}　{issue.location}</b>
        <p>{issue.message}</p>{issue.fix&&<small>{issue.fix}</small>}
      </div>)}
    </section>}
    {blocked&&<p className="task-alert">{blocked}</p>}
    {demo?<>
      <p className="task-message">独立模拟工作台不会拨打真实电话。在现场手动确认模拟接通、登记同意并完成对话。保存结果后，返回任务检查下一位。</p>
      {passed&&!blocked&&<div className="task-demo-step">
        <label className="task-check"><input type="checkbox" checked={scope} onChange={e=>setScope(e.target.checked)}/>
          已核实模拟名单和本次{purposes[task.purpose]}的联系范围</label>
        <Btn kind="primary" icon={Play} disabled={!scope||busy} onClick={rehearse}>演练下一位</Btn>
      </div>}
    </>:<>
      {passed&&!blocked&&<div className="task-launch">
        <label className="task-check"><input type="checkbox" checked={scope} onChange={e=>setScope(e.target.checked)}/>
          {scopeLabel}{purposes[task.purpose]}</label>
        <Btn kind="danger" icon={PhoneOutgoing} disabled={!scope||busy} onClick={confirm}>
          {resume?'恢复手机实拨':'开始手机实拨'}
        </Btn>
      </div>}
    </>}
  </div>;
}
