import React, {useEffect, useRef, useState} from 'react';
import {createPortal} from 'react-dom';
import {Play, X} from 'lucide-react';
import {Btn, Field, SearchBox, mask, readError, request} from './shared';
import {purposeLabel} from './articles';

function RecipientList({rows, fields, values, setValue, selected, toggle}) {
  const [query, setQuery] = useState('');
  const term=query.trim().toLowerCase();
  const displayed=rows.filter(r=>[r.name,r.phone].some(x=>String(x||'').toLowerCase().includes(term)));
  return <section className="article-recipients" aria-label="本批客户">
    <div className="article-bar"><strong>本批客户 <small>已选 {selected.size} 人</small></strong>
      <SearchBox v={query} set={setQuery} placeholder="搜索客户或号码"/></div>
    <div className="article-recipient-scroll">
      {displayed.map(r=><div key={r.contact_id} className="article-recipient">
        <label><input type="checkbox" checked={selected.has(r.contact_id)} onChange={()=>toggle(r.contact_id)}/>
          <b>{r.name||'未填写姓名'}</b> <span>{mask(r.phone)}</span>{r.scheduled&&<small>今日排期</small>}
        </label>
        {selected.has(r.contact_id) && fields.length>0 && <div className="article-param-grid">{fields.map(f=>
          <Field key={f} label={f}><input aria-label={(r.name||mask(r.phone))+' · '+f}
            value={values[r.contact_id]?.[f]||''} onChange={e=>setValue(r.contact_id,f,e.target.value)}/></Field>)}</div>}
      </div>)}
      {!displayed.length&&<p className="muted">{rows.length?'没有匹配的客户。':'暂无许可覆盖本次用途的客户，请前往客户资料核实。'}</p>}
    </div>
  </section>;
}

function BatchPreparation({article, close, refresh, notify, settings, demo}) {
  const [rows,setRows]=useState(null), [selected,setSelected]=useState(new Set()), [values,setValues]=useState({});
  const [checked,setChecked]=useState(null), [busy,setBusy]=useState(false), [error,setError]=useState(''), [retry,setRetry]=useState(0);
  const [caller,setCaller]=useState(settings.caller_name||'');
  const [confirming,setConfirming]=useState(false);
  const [scopeChecked,setScopeChecked]=useState(false);
  const notice=article.purpose==='notice';
  const gemini=!demo&&settings.dialogue_provider==='gemini_live';
  const [record,setRecord]=useState(false), [note,setNote]=useState('');
  const lock=useRef(false);
  useEffect(()=>{
    let live=true;
    request('article_candidates',{article_id:article.id}).then(data=>{
      if (!live) return;
      setRows(data);setSelected(new Set(data.filter(r=>r.scheduled).map(r=>r.contact_id)));
      setValues(Object.fromEntries(data.map(r=>[r.contact_id,Object.fromEntries(article.fields.map(f=>[f,r.params?.[f]||'']))])));
    }).catch(e=>{if(live)setError(readError(e));});
    return ()=>{live=false;};
  },[article.id,retry]);
  function toggle(id) {
    setConfirming(false);setChecked(null);setError('');
    setSelected(old=>{const next=new Set(old);if(next.has(id))next.delete(id);else next.add(id);return next;});
  }
  function setValue(id,k,v) {
    setConfirming(false);setChecked(null);setError('');
    setValues(old=>({...old,[id]:{...old[id],[k]:v}}));
  }
  async function check() {
    if(lock.current)return;
    lock.current=true;setBusy(true);setError('');setChecked(null);setConfirming(false);setScopeChecked(false);
    try {
      const recipients=rows.filter(r=>selected.has(r.contact_id)).map(r=>({contact_id:r.contact_id,params:values[r.contact_id]||{}}));
      const result=await request('article_check',{article_id:article.id,version:article.version,recipients});
      setChecked(result);
    } catch(e){setError(readError(e));} finally{lock.current=false;setBusy(false);}
  }
  async function start(e) {
    e.preventDefault();
    if (!checked?.token || lock.current || ((!demo||notice)&&!scopeChecked) || (!demo && !caller.trim())) return;
    if (!demo&&!confirming) {setConfirming(true);return;}
    lock.current=true;setBusy(true);setError('');
    try {
      if (demo) await request('article_demo_start',{article_token:checked.token,notice_scope_checked:scopeChecked});
      else await request('unattended_start',{article_token:checked.token,caller_name:caller.trim(),
        notice_scope_checked:scopeChecked,record_calls:record,consent_note:record?note.trim():''});
      close();await refresh();notify(demo?'请确认接通并登记授权。':'文章批次已启动。');
    } catch(ex){setError(readError(ex));setChecked(null);} finally{lock.current=false;setBusy(false);}
  }
  return <>
    <fieldset className="article-batch-fields" disabled={busy}>
      {rows && <RecipientList rows={rows} fields={article.fields} values={values} selected={selected} toggle={toggle} setValue={setValue}/>}
      {!rows && (error?<Btn onClick={()=>{setError('');setRetry(n=>n+1);}}>重新读取名单</Btn>:<p role="status">正在读取名单…</p>)}
    </fieldset>
    {error && <p className="article-warning" role="alert">{error}</p>}
    <div className="article-bar"><Btn kind={checked?.token?'plain':'primary'} disabled={busy||!rows||!selected.size} onClick={check}>
      {busy&&!checked?'检查中…':'检查文章'}</Btn></div>
    {checked && <section className="article-check-result" aria-label="拨前检查结果" aria-live="polite">
      <strong>{checked.token?'检查通过':'请补齐以下内容'} · {checked.title} · v{checked.version} · {checked.count} 人</strong>
      {(checked.issues||[]).map((issue,i)=><div key={i}><b>{issue.severity==='error'?'需补齐':'提醒'}　{issue.location}</b><p>{issue.message}</p><small>{issue.fix}</small></div>)}
    </section>}
    {checked?.token && <form className="article-start" onSubmit={start} onChange={()=>setConfirming(false)}>
      {!demo && <Field label="来电单位或服务名称"><input required value={caller} maxLength={60} onChange={e=>setCaller(e.target.value)}/></Field>}
      {(!demo||notice) && <label className="article-check"><input type="checkbox" required checked={scopeChecked}
        onChange={e=>setScopeChecked(e.target.checked)}/>已逐一核实每位客户的联系许可覆盖本次{notice?'通知事项':'产品推荐'}</label>}
      {!demo && <label className="article-check"><input type="checkbox" checked={record} onChange={e=>setRecord(e.target.checked)}/>在客户同意后录音</label>}
      {!demo && record && <Field label="录音补充告知（可选）"><input maxLength={400} value={note} onChange={e=>setNote(e.target.value)}/></Field>}
      <p className="source">{demo?'仅在本机演练，不拨打电话。':gemini?
        '接通后由本机清禾征询同意。客户同意后，Google Gemini 4 Live 接收原始来话音频和文章标准段落。客户专属字段由本机填入并播报。':
        '接通后先征询本通授权。必要问句与文章标准段落将由火山方舟 DeepSeek 处理，客户专属字段在本机替换。'}</p>
      {!demo&&record&&settings.auto_analyze&&<p className="source">经客户授权后，录音由北京百炼转写，转写文字由火山方舟分析。</p>}
      {confirming&&<div role="alert" className="article-check-result">
        <strong>确认拨打真实电话？</strong>
        <p>{caller.trim()} · {article.title} v{article.version} · {checked.count} 人 · {record?'获准后录音':'不录音'}</p>
        <Btn type="button" disabled={busy} onClick={()=>setConfirming(false)}>返回核对</Btn>
      </div>}
      <Btn type="submit" icon={Play} kind="primary" disabled={busy||((!demo||notice)&&!scopeChecked)||(!demo&&!caller.trim())}>
        {demo?'开始演练':confirming?'确认开始实拨':'开始拨打'}</Btn>
    </form>}
  </>;
}

export default function ArticleBatch({s, close, refresh, notify}) {
  const dialogRef=useRef(null);
  const articles=(s.articles||[]).filter(a=>a.enabled);
  const [id,select]=useState('');
  const article=articles.find(a=>String(a.id)===id);
  useEffect(()=>{
    const el=dialogRef.current;
    const before=document.activeElement;
    el.showModal();
    return ()=>{el.close();before?.focus({preventScroll:true});};
  },[]);
  return createPortal(<dialog ref={dialogRef} className="article-batch-dialog" aria-labelledby="article-batch-title"
    onCancel={e=>{e.preventDefault();close();}}>
    <div className="article-batch-head"><h2 id="article-batch-title">开始无人值守</h2>
      <button className="icon-btn" aria-label="关闭" onClick={close}><X size={18}/></button></div>
    <div className="article-batch-body">
      <Field label="本批文章"><select aria-label="本批文章" value={article ? id : ''} onChange={e=>select(e.target.value)}>
        <option value="">选择已启用的文章</option>
        {articles.map(a=><option key={a.id} value={a.id}>{a.title} · v{a.version} · {purposeLabel(a.purpose)}</option>)}
      </select></Field>
      {!articles.length&&<p className="source">请先在「话术手册」上传并启用一篇文章。</p>}
      {article && <BatchPreparation key={article.id+':'+article.version} article={article} close={close}
        refresh={refresh} notify={notify} demo={s.article_demo_enabled} settings={s.settings}/>}
    </div>
  </dialog>,document.body);
}
