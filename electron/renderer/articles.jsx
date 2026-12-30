import React, {useEffect, useRef, useState} from 'react';
import {ArrowLeft, BookOpen, ChevronRight, ClipboardPaste, FileUp, Pencil, Send} from 'lucide-react';
import {Btn, Empty, Field, SearchBox, localTime, readError, request} from './shared';
import './articles.css';

export const purposeLabel = purpose => purpose === 'notice' ? '消息通知' : '产品介绍';
const newDraft = {title:'', body:'', purpose:'', source:'粘贴正文'};

export function Citations({items = []}) {
  return items.map((item,index) => <blockquote className="article-citation" key={index}>
    <small>{item.title&&('《'+item.title+'》v'+item.version+' · ')}{item.location || (item.paragraph ? '第 '+item.paragraph+' 段' : '引用原文')}</small>
    <p>{item.text}</p>
  </blockquote>);
}

function ArticleEditor({initial, onBack, saved}) {
  const [draft, setDraft] = useState(initial);
  const [busy, setBusy] = useState(false), [error, setError] = useState('');
  const manualPurpose = useRef(Boolean(initial.id || initial.body));
  const formLock = useRef(false);
  const bodyInput = useRef(null);
  function addFaq() {
    const field=bodyInput.current;
    const at=field.selectionStart || draft.body.length;
    const before=draft.body.slice(0,at).trimEnd()+'\n\n【问答】\n';
    set('body',before+draft.body.slice(at).trimStart());
    requestAnimationFrame(()=>{
      if(bodyInput.current!==field)return;
      field.focus();
      field.setSelectionRange(before.length,before.length);
    });
  }
  const tooLong = draft.body.length > 60000 && Array.from(draft.body).length > 60000;
  function set(key,value) {setDraft(old => ({...old,[key]:value}));}
  useEffect(()=>{
    const text=draft.body.trim();
    if (!text || tooLong || manualPurpose.current) return;
    let current=true;
    const timer=setTimeout(()=>{
      request('article_suggest',{body:text}).then(r=>{
        if (current && !manualPurpose.current) set('purpose',r.purpose);
      }).catch(()=>{});
    },220);
    return ()=>{current=false;clearTimeout(timer);};
  },[draft.body,tooLong]);
  async function save(e) {
    e.preventDefault();
    if (tooLong || formLock.current) return;
    formLock.current=true;setBusy(true);setError('');
    try {
      const {title,body,purpose,source}=draft;
      const result=await request('article_publish',{title:title.trim(),body:body.trim(),purpose,source,
        ...(initial.id ? {article_id:initial.id,expected_version:initial.version} : {})});
      await saved(result);
    } catch(ex) {setError(readError(ex));}
    finally {formLock.current=false;setBusy(false);}
  }
  return <form className="article-editor" onSubmit={save}>
    <div className="article-bar"><Btn type="button" kind="quiet" icon={ArrowLeft} disabled={busy} onClick={onBack}>取消</Btn>
      <Btn type="submit" kind="primary" disabled={busy || tooLong || !draft.title.trim() || !draft.body.trim() || !draft.purpose}>{busy?'正在保存…':'启用此版本'}</Btn></div>
    <div className="article-fields"><Field label="文章标题"><input required value={draft.title} onChange={e=>set('title',e.target.value)}/></Field>
      <Field label="用途"><select aria-label="用途" required value={draft.purpose} onChange={e=>{manualPurpose.current=!!e.target.value;set('purpose',e.target.value);}}>
        <option value="">选择用途</option>
        <option value="product">产品介绍</option><option value="notice">消息通知</option>
      </select></Field></div>
    {initial.warnings?.map((warning,i)=><p role="alert" className="article-warning" key={i}>{warning}</p>)}
    {draft.purpose==='notice' && <div className="article-bar">
      <span className="source">默认全文必播。「【问答】」下方仅供追问时使用。</span>
      <Btn type="button" kind="quiet" disabled={!draft.body.trim()||draft.body.includes('【问答】')} onClick={addFaq}>插入问答分隔行</Btn>
    </div>}
    <Field label="原文预览" note={draft.purpose==='notice'?'用 {{预约时间}} 等字段区分客户。含标题、开场及替换值的必播内容限 1950 字。':'价格有效期请写完整年月日。限时优惠请写明起止日期。'}>
      <textarea ref={bodyInput} aria-label="原文预览" aria-invalid={tooLong} required rows={13} value={draft.body} placeholder="在这里粘贴文章正文"
        onChange={e=>{const body=e.target.value;setDraft(old=>({...old,body,purpose:manualPurpose.current?old.purpose:''}));}}/>
    </Field>
    {tooLong && <p role="alert" className="article-warning">正文超过 60,000 字，请按事项拆分再启用。</p>}
    {error && <p role="alert" className="article-warning">{error}</p>}
  </form>;
}

function ArticleTrial({article, online}) {
  const [query,setQuery]=useState(''), [turns,setTurns]=useState([]);
  const [params,setParams]=useState({}), [busy,setBusy]=useState(false), [error,setError]=useState('');
  const busyRef=useRef(false);
  const newest=useRef(null);
  useEffect(()=>{
    if(turns.length)newest.current?.scrollIntoView({block:'nearest'});
  },[turns.length]);
  async function ask(e) {
    e.preventDefault();
    const question=query.trim();
    if (!question || busyRef.current) return;
    busyRef.current=true;setBusy(true);setError('');
    try {
      const response=await request('article_try',{article_id:article.id,version:article.version,question,
        history:turns.slice(-6).map(t=>t.question),params});
      setTurns(list=>[...list,{question,...response}]);setQuery('');
    } catch(ex){setError(readError(ex));}
    finally {busyRef.current=false;setBusy(false);}
  }
  return <section aria-label="文章试问" className="article-trial">
    <p className="source">{online?'试问会将必要问句和文章标准段落交给火山方舟，示例字段在本机替换。':'本机试问，使用本篇文章查找回答。'}</p>
    <form onSubmit={ask}>
      {!!article.fields.length && <div className="article-trial-fields">{article.fields.map(field=><Field label={field+'（示例）'} key={field}>
        <input disabled={busy} value={params[field]||''} onChange={e=>{setParams({...params,[field]:e.target.value});setTurns([]);}}/></Field>)}</div>}
      <Field label="客户问题"><input maxLength={500} value={query} required onChange={e=>setQuery(e.target.value)} placeholder="例如：会员价是多少钱？"/></Field>
      <Btn type="submit" icon={Send} disabled={busy || !query.trim()}>{busy?'正在核对原文…':'试问'}</Btn>
    </form>
    {error && <p role="alert" className="article-warning">{error}</p>}
    <div aria-live="polite">{turns.map((turn,i)=><section key={i} ref={i===turns.length-1?newest:null} className="article-answer"><small>客户</small><p>{turn.question}</p>
      <small>AI 拟答</small><p>{turn.text}</p><Citations items={turn.citations}/></section>)}</div>
  </section>;
}

export default function Articles({s,dialog,refresh,notify}) {
  const [keyword,setKeyword]=useState(''), [selected,setSelected]=useState(null), [draft,edit]=useState(null);
  const [article,setArticle]=useState(null), [busy,setBusy]=useState(false), [error,setError]=useState('');
  const [tab,setTab]=useState('body'), [retry,setRetry]=useState(0);
  const articles=s.articles||[];
  const latest=articles.find(a=>a.id===selected);
  const entries=articles.filter(a=>a.title.toLowerCase().includes(keyword.trim().toLowerCase()));
  useEffect(()=>{
    if (!selected) return;
    let live=true;setArticle(null);setError('');
    request('article_get',{article_id:selected}).then(r=>{if(live)setArticle(r);}).catch(e=>{if(live)setError(readError(e));});
    return ()=>{live=false;};
  },[selected,latest?.version,latest?.enabled,retry]);
  async function upload() {
    setBusy(true);setError('');
    try {const result=await window.desk.importArticle();if(result)edit(result);}
    catch(e){setError(readError(e));}finally{setBusy(false);}
  }
  async function saved(value) {
    edit(null);setArticle(value);setSelected(value.id);setTab('body');setRetry(n=>n+1);
    await refresh();notify('文章已启用。');
  }
  if (draft) return <ArticleEditor initial={draft} onBack={()=>edit(null)} saved={saved}/>;
  if (selected) return <section className="article-page">
    <div className="article-bar"><Btn icon={ArrowLeft} kind="quiet" onClick={()=>{setSelected(null);setArticle(null);setError('');}}>返回文章</Btn>
      {article?.id===selected && <div>
        {article.enabled && <Btn kind="quiet" onClick={()=>dialog({title:'停用文章',hint:'“'+article.title+'”将停止用于外呼。',confirm:'停用文章',
          submit:()=>request('article_disable',{article_id:article.id,expected_version:article.version})})}>停用</Btn>}
        <Btn icon={Pencil} onClick={()=>edit(article)}>编辑新版本</Btn>
      </div>}</div>
    {error?<div role="alert" className="article-warning">{error} <Btn onClick={()=>setRetry(n=>n+1)}>重新读取</Btn></div>
      :article?.id===selected?<article className="article-paper">
        <div className="article-meta">{purposeLabel(article.purpose)}　·　v{article.version}　·　{article.enabled?'已启用':'已停用'}</div>
        <h2>{article.title}</h2><p className="source">{[article.source,article.updated_at&&localTime(article.updated_at)].filter(Boolean).join('　·　')}</p>
        <div className="under-tabs article-tabs">{[['body','文章原文'],['try','试问']].map(([key,label])=>
          <button key={key} aria-pressed={tab===key} className={tab===key?'on':''} onClick={()=>setTab(key)}>{label}</button>)}</div>
        {tab==='body'?<div className="article-prose">{article.body}</div>
          :article.enabled?<ArticleTrial key={article.id+':'+article.version} article={article} online={s.settings.has_ark_key && s.settings.dialogue_provider!=='gemini_live' && !s.article_demo_enabled}/>
            :<p>此版本已停用。</p>}
      </article>:<p role="status">正在读取文章…</p>}
  </section>;
  return <section className="article-page">
    <div className="article-bar"><SearchBox v={keyword} set={setKeyword} placeholder="搜索文章标题"/>
      <div>
        <Btn icon={ClipboardPaste} onClick={()=>{setError('');edit(newDraft);}}>粘贴正文</Btn>
        <Btn kind="primary" icon={FileUp} onClick={upload} disabled={busy}>{busy?'正在读取…':'上传文章'}</Btn></div></div>
    {error && <p role="alert" className="article-warning">{error}</p>}
    <div className="article-index">{entries.length ? <>
      <div className="article-index-head" aria-hidden="true"><span>文章标题</span><span>用途</span><span>状态</span><span>更新时间</span><span/></div>
      <ul>{entries.map(row=><li key={row.id}><button className="article-index-row" onClick={()=>{setArticle(null);setTab('body');setSelected(row.id);}}>
        <span><strong>{row.title}</strong><small>v{row.version}</small></span><span>{purposeLabel(row.purpose)}</span>
        <span>{row.enabled?'已启用':'已停用'}</span><time>{localTime(row.updated_at)}</time><ChevronRight aria-hidden="true" size={18}/>
      </button></li>)}</ul></>:<Empty icon={BookOpen} title={keyword?'没有符合条件的文章':'还没有文章'}
        description={!keyword?'上传 Word、文本、Markdown 或可复制文字的 PDF，预览原文后即可启用。':undefined}/>}</div>
  </section>;
}
