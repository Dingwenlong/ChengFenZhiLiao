import React,{useState} from 'react';
import {FileText,MessageSquarePlus,Users} from 'lucide-react';
import {Btn,Empty,SearchBox,mask,outcome} from './shared';
import {matchesCustomer,Pager,models,purposes,timingLabel} from './task-editor';

const statuses={pending:'未拨',active:'通话中',unresolved:'拨号待核实',done:'已处理',blocked:'已排除'};
const receipts={confirmed:'已确认收悉',follow_up:'需跟进',suggested:'待核实收悉'};

export function retryable(row) {
  return row.status==='done'&&!row.connected&&row.permission==='allowed'&&
    ['no_answer','busy','failed'].includes(row.outcome);
}

export function TaskSummary({task,demo}) {
  const details=[
    ['业务类型',purposes[task.purpose]],['计划日期',task.scheduled_day],['文章版本',task.article_title+' · v'+task.article_version],
    ['业务助手',task.assistant_name||'未指定'],['来电单位',task.caller_name],['对话模型',demo?'本机模拟':models[task.dialogue_provider]],
    ['业务目标',task.goal],['录音',!demo&&task.record_calls?'经客户同意后录音':'关闭'],
  ];
  if(!demo)details.push(['拨号设置',timingLabel(task)]);
  if(!demo&&task.record_calls&&task.consent_note)details.push(['录音补充告知',task.consent_note]);
  return <dl className="task-summary">{details.map(([label,value])=>
    <div key={label}><dt>{label}</dt><dd>{value||'—'}</dd></div>)}</dl>;
}

export function TaskResults({task,openCall,openFollowup}) {
  const [filter,select]=useState('');
  const [query,search]=useState('');
  const [number,setPage]=useState(1);
  const size=30;
  const rows=task.recipients.filter(row=>matchesCustomer(row,query)&&(!filter||
    (filter==='retry'?retryable(row):filter==='connected'?row.connected:filter==='review'?row.needs_review:row.status===filter)));
  const page=Math.min(number,Math.max(1,Math.ceil(rows.length/size)));
  const stats=[['总人数',task.total],['未拨',task.pending],['通话中',task.active],['已处理',task.done],
    ['已排除',task.blocked],['已接通',task.connected],task.purpose==='notice'?['已收悉',task.confirmed]:['已成交',task.converted]];
  if(task.unresolved)stats.push(['拨号待核实',task.unresolved]);
  return <div className="task-results">
    <dl className="task-stats" aria-label="执行统计">
      {stats.map(([label,value])=><div key={label}><dt>{label}</dt><dd>{value??0}</dd></div>)}
    </dl>
    {task.message&&<p className="task-message">{task.message}</p>}
    {task.needs_review>0&&<p className="task-alert">有 {task.needs_review} 项需要人工核对，请打开通话详情。</p>}
    <div className="task-roster-head">
      <SearchBox v={query} set={v=>{search(v);setPage(1);}} placeholder="搜索姓名或手机号"/>
      <select aria-label="筛选执行结果" value={filter} onChange={e=>{select(e.target.value);setPage(1);}}>
        <option value="">全部结果</option>
        {Object.entries({...statuses,connected:'已接通',review:'待人工核对',retry:'可重试的未接通'}).map(([value,label])=>
          <option key={value} value={value}>{label}</option>)}
      </select>
    </div>
    {rows.length?<table aria-label="逐客执行结果">
      <thead><tr><th>客户</th><th>通话结果</th><th>业务结果</th><th>操作</th></tr></thead>
      <tbody>{rows.slice((page-1)*size,page*size).map(row=>
        <tr key={row.contact_id}>
          <th scope="row">{row.name||'未填写姓名'}<small>{mask(row.phone)}</small>
            {Object.keys(row.params||{}).length>0&&<details><summary>客户字段</summary>
              {Object.entries(row.params).map(([k,v])=><p key={k}>{k}　{v||'—'}</p>)}</details>}
          </th>
          <td>{outcome[row.outcome]||statuses[row.status]}</td>
          <td>{row.converted?'已成交':receipts[row.receipt]||(row.needs_review?'待人工核对':'—')}
            {row.followup_status&&<small>{row.followup_status==='open'?'待跟进':'跟进已完成'}</small>}
          </td>
          <td>{row.call_id?<div className="task-actions">
            <Btn kind="quiet" icon={FileText} onClick={()=>openCall(row.call_id)}>详情</Btn>
            {row.status==='done'&&row.permission==='allowed'&&row.can_followup!==0&&<Btn kind="quiet" icon={MessageSquarePlus}
              onClick={()=>openFollowup({contact_id:row.contact_id,call_id:row.call_id})}>跟进</Btn>}
          </div>:'—'}</td>
        </tr>)}</tbody>
    </table>:<Empty icon={Users} title="没有符合条件的客户"/>}
    <Pager page={page} setPage={setPage} total={rows.length} size={size}/>
  </div>;
}
