import React,{useEffect,useRef,useState} from 'react';
import {X,Check,Info,Search,ChevronRight,FileText,Layers3,Phone,Inbox,AlertCircle} from 'lucide-react';

export const request=(op,args={})=>window.desk.request(op,args);
export const mask=phone=>String(phone||'').replace(/^(\d{3})\d{4}(\d{4})$/,'$1 **** $2');
export const localTime=s=>s?String(s).replace('T',' ').slice(0,16):'—';
export const outcome={active:'进行中',connected:'接通并结束',remote_hangup:'接通后对方提前挂断',no_answer:'无人接听',busy:'忙线',declined:'拒绝后续营销',failed:'拨号失败',interrupted:'中途停止',
  dispatch_pending:'拨号待核实',not_dispatched:'确认未拨出',unknown_end:'已断开，原因待核实'};
export const permissions={pending:'待确认',allowed:'已获营销同意',blocked:'停止联系'};
export const states={queued:'待拨打',active:'进行中',done:'已完成'};
export const names={summary:'通话摘要',needs:'客户需求',next_action:'下一步',follow_up_time:'回访时间',customer_intent:'明确表达的意向'};
export function PageTools({summary, children}) {
  return (
    <div className="page-tools">
      {summary && <p>{summary}</p>}
      {children && <div className="tools">{children}</div>}
    </div>
  );
}
export function Btn({children,icon:Icon,kind='plain',...props}){return <button className={'btn '+kind} {...props}>{Icon&&<Icon size={16} strokeWidth={1.8}/>}<span>{children}</span></button>}
export function Badge({value,text}){return <span className={'badge '+({allowed:'green',connected:'green',done:'green',active:'blue','有效':'green','待生效':'amber',declined:'rose',blocked:'rose',pending:'amber'}[value]||'neutral')}><i/>{text||value}</span>}
export function SearchBox({v,set,placeholder='搜索姓名或手机号'}){return <label className="search"><Search size={15}/><input aria-label={placeholder} placeholder={placeholder} value={v} onChange={e=>set(e.target.value)}/>{v&&<button type="button" aria-label="清除搜索" onClick={()=>set('')}><X size={14}/></button>}</label>}
export function Empty({title,description,action,icon:Icon=Inbox,large=false}){return <div className={'empty '+(large?'large':'')}><div className={'empty-symbol '+(large?'stack':'')}>{large?<><i/><i/><FileText size={61} strokeWidth={1.15}/></>:<Icon size={32} strokeWidth={1.4}/>}</div><h3>{title}</h3>{description&&<p>{description}</p>}{action}</div>}
export function Table({cols,rows,onSelect,selected,empty}){return <div className="table-scroll"><table><thead><tr>{cols.map(c=><th key={c.label} style={c.width?{width:c.width}:undefined}>{c.label}</th>)}</tr></thead><tbody>{rows.map((r,i)=><tr key={r.key??r.id??i} className={(onSelect?'selectable ':'')+(selected===(r.key??r.id)?'selected':'')} onClick={()=>onSelect?.(r)} tabIndex={onSelect?0:undefined} onKeyDown={e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();onSelect?.(r)}}} aria-selected={onSelect?selected===(r.key??r.id):undefined}>{cols.map(c=><td key={c.label}>{c.render(r)}</td>)}</tr>)}</tbody></table>{!rows.length&&empty}</div>}
export function Identity({row}){const name=row?.name||'未填写姓名'; return <span className="identity"><span className={'avatar hue-'+(Number(row?.contact_id??row?.id??0)%4)}>{row?.name?.trim().slice(-2,-1)||row?.name?.trim().slice(0,1)||<Phone size={14}/>}</span><strong>{name}</strong></span>}
export function InfoLine({children}){return <div className="info-line"><Info size={16}/><span>{children}</span></div>}
export function Field({label,children,note}){return <label className="field"><span>{label}</span>{children}{note&&<small>{note}</small>}</label>}
export function FormDialog({spec,close}){
 const [values,setValues]=useState(Object.fromEntries((spec.fields||[]).map(f=>[f.key,f.initial??(f.type==='checkbox'?false:'')]))),[busy,setBusy]=useState(false),[error,setError]=useState('');const ref=useRef();
 useEffect(()=>{const before=document.activeElement;const el=ref.current;const focusable=()=>Array.from(el.querySelectorAll('input,textarea,select,button')).filter(e=>!e.disabled);(el.querySelector('input,select,textarea')||focusable()[0])?.focus();const kb=e=>{if(e.key==='Escape'&&!busy){close();return}if(e.key==='Tab'){const list=focusable();if(!list.length)return;if(e.shiftKey&&document.activeElement===list[0]){e.preventDefault();list.at(-1).focus()}else if(!e.shiftKey&&document.activeElement===list.at(-1)){e.preventDefault();list[0].focus()}}};el.addEventListener('keydown',kb);return()=>{el.removeEventListener('keydown',kb);before?.focus?.()}},[busy]);
 async function save(e){e.preventDefault();if(busy)return;setBusy(true);setError('');try{await spec.submit(values);close()}catch(err){setError(err.message||String(err));setBusy(false)}}
 return <div className="scrim"><form ref={ref} className="dialog" onSubmit={save} role="dialog" aria-modal="true" aria-labelledby="dialog-title"><div className="dialog-head"><h2 id="dialog-title">{spec.title}</h2><button type="button" aria-label="关闭" disabled={busy} onClick={close}><X size={19}/></button></div>{spec.hint&&<p className="dialog-hint">{spec.hint}</p>}{(spec.fields||[]).filter(f=>!f.when||f.when(values)).map(f=><Field key={f.key} label={f.label} note={f.note}>{f.type==='select'?<select required={f.required} value={values[f.key]} onChange={e=>setValues({...values,[f.key]:e.target.value})}>{f.options.map(([v,l])=><option key={v} value={v}>{l}</option>)}</select>:f.type==='area'?<textarea required={f.required} rows="3" value={values[f.key]} onChange={e=>setValues({...values,[f.key]:e.target.value})}/>:f.type==='checkbox'?<input type="checkbox" required={f.required} checked={!!values[f.key]} onChange={e=>setValues({...values,[f.key]:e.target.checked})}/>:<input required={f.required} value={values[f.key]} onChange={e=>setValues({...values,[f.key]:e.target.value})}/>}</Field>)}{error&&<p className="error-inline" role="alert">{error}</p>}<div className="dialog-actions"><Btn type="button" disabled={busy} onClick={close}>取消</Btn><Btn type="submit" kind={spec.danger?'danger':'primary'} disabled={busy}>{busy?'正在处理…':spec.confirm||'保存'}</Btn></div></form></div>
}
export function readError(err){return String(err?.message||err||'操作未完成').replace(/^Error invoking remote method '[^']+':\s*(?:Error:\s*)?/,'')}
