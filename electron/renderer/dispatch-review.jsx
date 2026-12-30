import React from 'react';
import {AlertCircle} from 'lucide-react';
import {localTime,mask,request} from './shared';

export function dispatchDialog(dialog,row,correctEnd=false) {
  const options=[['','请选择核实结果']];
  if(!correctEnd&&!row.dialed&&!row.connected)options.push(['not_dispatched','确认未拨出，释放排期']);
  if(!row.connected)options.push(['no_answer','已拨出，无人接听'],['busy','已拨出，忙线']);
  options.push(['connected','已接通并结束'],['remote_hangup','已接通，对方提前挂断']);
  if(!correctEnd)options.push(['unknown_end',row.connected?'已接通，结束原因不明':'确认已拨出，结束原因不明']);
  dialog({title:correctEnd?'核实结束原因':'核实上次拨号',
    hint:[row.name,mask(row.phone),localTime(row.started_at)].filter(Boolean).join('　'),
    confirm:'确认登记',
    fields:[
      {key:'outcome',type:'select',label:'手机通话记录',options,required:true,
        note:correctEnd?'只有明确的挂断证据才记为对方挂断。':'无法判断是否拨出时请取消，任务将保持暂停。确认未拨出后仍需重新检查任务。'},
      {key:'phone_checked',type:'checkbox',required:true,label:'已核对本通手机记录并确认线路空闲'},
    ],
    submit:v=>request('resolve_dispatch',{call_id:row.call_id,outcome:v.outcome,
      phone_checked:v.phone_checked,correct_end:correctEnd})});
}

export function DispatchAlert({row,dialog}) {
  return <div className="handoff" role="alert">
    <AlertCircle size={16}/>上次拨号待核实，已暂停外呼　{mask(row.phone)}　{localTime(row.started_at)}
    <button className="back-to-call" onClick={()=>dispatchDialog(dialog,row)}>核实拨号</button>
  </div>;
}
