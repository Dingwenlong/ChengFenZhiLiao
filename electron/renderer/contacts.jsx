import React, {Fragment, useEffect, useRef, useState} from 'react';
import {CalendarDays, ChevronDown, ChevronLeft, ChevronRight, FileDown, ListPlus, MessageSquareText, NotebookPen, PhoneCall, Search, ShieldCheck, ShieldOff, UserRound, UserRoundPlus} from 'lucide-react';
import {Badge, Btn, Empty, Field, mask, permissions, readError, request, states} from './shared';
import {NoticePreview,ScheduleNotice} from './notice-case';
import {MatchDetails} from './library';
import './contacts.css';

export const emptyContactSearch = {keyword:'', day:'', permission:'', status:''};
const pageSize = 25;

function localDay() {
  const now = new Date();
  const pad = n => String(n).padStart(2, '0');
  return [now.getFullYear(), pad(now.getMonth() + 1), pad(now.getDate())].join('-');
}

function ContactFilters({draft, setDraft, search}) {
  function change(key, value) { setDraft({...draft, [key]: value}); }
  return (
    <form className="contact-filters" aria-label="筛选客户"
      onSubmit={event => {event.preventDefault(); search(draft);}}>
      <Field label="姓名或手机号">
        <input type="search" placeholder="输入姓名或手机号" value={draft.keyword}
          onChange={e => change('keyword', e.target.value)}/>
      </Field>
      <Field label="排期">
        <input type="date" value={draft.day} onChange={e => change('day', e.target.value)}/>
      </Field>
      <Field label="联系许可">
        <select value={draft.permission} onChange={e => change('permission', e.target.value)}>
          <option value="">全部许可</option>
          {Object.entries(permissions).map(([key, text]) => <option key={key} value={key}>{text}</option>)}
        </select>
      </Field>
      <Field label="名单状态">
        <select value={draft.status} onChange={e => change('status', e.target.value)}>
          <option value="">全部状态</option>
          {Object.entries(states).map(([key, text]) => <option key={key} value={key}>{text}</option>)}
        </select>
      </Field>
      <div className="filter-actions">
        <Btn type="submit" kind="primary" icon={Search}>搜索</Btn>
        <Btn type="button" icon={CalendarDays} onClick={() => search({...draft, day:localDay()})}>今日名单</Btn>
        <button type="button" className="text-btn" onClick={() => search(emptyContactSearch)}>重置</button>
      </div>
    </form>
  );
}

function ContactDetails({row, refreshToken, dialog, goPreview,refresh,notify}) {
  const [preview, setPreview] = useState(null);
  const [error, setError] = useState('');
  useEffect(() => {
    let current = true;
    setError('');
    if(row.article_id||row.purpose==='notice')return;
    request('preview', {contact_id:row.id}).then(value => {
      if (current) setPreview(value);
    }).catch(reason => {
      if (current) {setPreview(null); setError(readError(reason));}
    });
    return () => {current = false;};
  }, [row.id, row.queue_id, refreshToken]);

  const grant = () => dialog({
    title:'登记营销同意', hint:'为' + (row.name || '这位客户') + '登记已取得的新品营销电话许可。',
    fields:[{key:'evidence', label:'同意来源与适用范围', type:'area', required:true,
      note:'填写同意时间、渠道、可核验凭证及产品范围。'}],
    submit:v => request('permission', {contact_id:row.id, permission:'allowed', evidence:v.evidence.trim()}),
  });
  const edit = () => dialog({
    title:'编辑客户初配资料',
    fields:[
      {key:'tags', label:'客户需求标签', initial:preview.profile.tags.join('|'), note:'多个需求用 | 分隔。'},
      {key:'source', label:'资料来源', initial:preview.profile.source},
      {key:'preferred', label:'业务预选产品编号（可选）', initial:preview.profile.preferred},
    ],
    submit:v => request('profile', {contact_id:row.id, ...v}),
  });
  const block = () => dialog({
    title:'停止后续营销联系', hint:'将从待拨名单中移除这位客户。', danger:true, confirm:'停止联系',
    submit:() => request('permission', {contact_id:row.id, permission:'blocked', evidence:'操作员登记停止新品营销联系'}),
  });
  return (
    <div className="contact-detail" id={'customer-detail-' + (row.queue_id||'c'+row.id)}>
      <div className="contact-permission-note"><strong>营销同意依据</strong><span>{row.evidence || '尚未登记'}</span></div>
      {row.article_id ? <p>文章批次 · {row.article_title}　请在「现场」检查本批文章与客户资料后拨打。</p> : row.purpose==='notice' ? <NoticePreview row={row} refreshToken={refreshToken}/> : error ? <p role="alert">{error}</p> : preview ? <MatchDetails value={preview}/> : <p>正在读取初配资料…</p>}
      <div className="contact-detail-actions">
        {!row.article_id&&row.purpose!=='notice'&&<Btn icon={NotebookPen} disabled={!preview} onClick={edit}>编辑初配资料</Btn>}
        {!row.article_id&&row.purpose!=='notice'&&<Btn icon={MessageSquareText} onClick={() => goPreview(row.id)}>问答预演</Btn>}
        <Btn icon={ShieldCheck} onClick={grant}>{row.permission === 'allowed' ? '更新同意依据' : '登记营销同意'}</Btn>
        <Btn icon={ShieldOff} disabled={row.permission === 'blocked'} onClick={block}>停止联系</Btn>
      </div>
      {!row.article_id&&<ScheduleNotice row={row} s={refreshToken} refresh={refresh} notify={notify}/>}
    </div>
  );
}

export default function Contacts({s, act, dialog, loadFile, template, goPreview, go, notify, refresh, query, applyQuery}) {
  const [draft, setDraft] = useState(query);
  const [result, setResult] = useState(null);
  const [expanded, setExpanded] = useState(null);
  const [page, setPage] = useState(1);
  const [mode, setMode] = useState('manual');
  const [preparing, setPreparing] = useState(false);
  const prepareTicket = useRef(0);
  const scrollBox = useRef(null);
  useEffect(() => () => {prepareTicket.current++;}, []);
  useEffect(() => {
    let current = true;
    request('search_contacts', query).then(rows => {
      if (current) setResult({query, rows});
    }).catch(reason => {
      if (current) setResult({query, rows:[], error:readError(reason)});
    });
    return () => {current = false;};
  }, [query, s]);

  const ready = result?.query === query;
  const rows = ready ? result.rows : [];
  const pages = Math.max(1, Math.ceil(rows.length / pageSize));
  const currentPage = Math.min(page, pages);
  const visible = rows.slice((currentPage - 1) * pageSize, currentPage * pageSize);
  const search = filters => {
    setDraft({...filters});
    applyQuery({...filters, keyword:filters.keyword.trim()});
    setExpanded(null); setPage(1);
    if (scrollBox.current) scrollBox.current.scrollTop = 0;
  };
  const changePage = n => {
    setPage(n); setExpanded(null);
    if (scrollBox.current) scrollBox.current.scrollTop = 0;
  };
  const generate = () => act(async () => {
    const added = await request('make_queue');
    search({...emptyContactSearch, day:localDay()});
    notify(added ? '已加入今日名单：' + added + ' 位客户。' : '没有可新增的客户。已显示今日名单。');
  });
  async function start(row) {
    const ticket = ++prepareTicket.current;
    setPreparing(true);
    try {
      const isNotice = row.purpose === 'notice';
      const preview = isNotice ? await request('preview_notice',{queue_id:row.queue_id}) : await request('preview', {contact_id:row.id});
      if (prepareTicket.current !== ticket) return;
      const item = preview.plan?.row;
      const options = [['manual','手动拨号']];
      if (!s.sdk_demo_enabled) options.push(['tel','Windows 电话应用'], ['adb','已授权的安卓 ADB 设备']);
      dialog({
        title:'开始这通电话',
        hint:[row.name || '客户', mask(row.phone), isNotice ? preview.name+' · v'+preview.version+'　'+preview.body+'　来源：'+preview.source : item ? '初配产品：' + item.product_name : '需求或产品待核实'].join('　'),
        fields:[{key:'mode', type:'select', label:'拨号方式', initial:mode, options}, ...(isNotice?[{key:'scope',type:'checkbox',required:true,label:'已核实现有联系许可覆盖本次通知事项'}]:[])], confirm:'确认开始',
        submit:async ({mode:chosen,scope}) => {
          await request('start_call', {queue_id:row.queue_id, mode:chosen,scope_checked:scope===true,revision:isNotice?preview.revision:null});
          setMode(chosen); go('live');
          if (chosen === 'manual') notify(s.sdk_demo_enabled ? '已开始本次模拟联系。' : '请在手机上拨号，并按实际情况确认拨出与接通。');
        },
      });
    } catch (reason) {
      if (prepareTicket.current === ticket) notify(readError(reason), true);
    } finally {
      if (prepareTicket.current === ticket) setPreparing(false);
    }
  }
  return (
    <div className="contact-directory">
      <ContactFilters draft={draft} setDraft={setDraft} search={search}/>
      <div className="contact-list-tools">
        <span role="status">{ready && !result.error ? '共 ' + rows.length + ' 条记录' : ''}</span>
        <div>
          <Btn icon={FileDown} onClick={() => template('contacts')}>导入模板</Btn>
          <Btn icon={UserRoundPlus} onClick={() => loadFile('contacts')}>导入客户</Btn>
          <Btn icon={ListPlus} onClick={generate}>生成／补齐今日名单</Btn>
        </div>
      </div>
      <div className="contact-table-scroll" ref={scrollBox} tabIndex={0} role="region" aria-label="客户列表">
        <table className="contact-table" aria-label="客户资料" aria-busy={!ready}>
          <thead><tr>{['客户姓名','手机号','联系许可','用途／事项','排期','名单状态','操作'].map(title => <th key={title} scope="col">{title}</th>)}</tr></thead>
          <tbody>{visible.map(row => {
            const rowKey = row.queue_id ? 'q'+row.queue_id : 'c'+row.id;
            const open = expanded === rowKey;
            const current = s.active?.contact_id === row.id && s.active.queue_id === row.queue_id;
            const callable = row.scheduled_day === s.date && row.queue_status === 'queued' && row.permission === 'allowed';
            return (
              <Fragment key={rowKey}>
                <tr className={open ? 'contact-row expanded' : 'contact-row'}>
                  <th scope="row">{row.name || '未填写姓名'}</th>
                  <td className="contact-digits">{mask(row.phone)}</td>
                  <td><Badge value={row.permission} text={permissions[row.permission]}/></td>
                  <td>{row.article_id?<><strong>{row.purpose==='notice'?'消息通知':'产品介绍'}</strong><small className="case-label">{row.article_title}</small></>:row.purpose==='notice'?<><strong>客户通知</strong><small className="case-label">{row.notice_name||row.notice_code} · {row.case_ref}</small></>:row.queue_id?'产品推荐':'—'}</td>
                  <td className="contact-digits">{row.scheduled_day || '未安排'}</td>
                  <td>{row.queue_status ? <Badge value={row.queue_status} text={row.queue_status === 'queued' && row.scheduled_day < s.date ? '当日未拨' : states[row.queue_status]}/> : '—'}</td>
                  <td><div className="contact-row-actions">
                    <button className="text-btn" aria-expanded={open} aria-controls={open ? 'customer-detail-' + (row.queue_id||'c'+row.id) : undefined}
                      onClick={() => setExpanded(open ? null : rowKey)}>{open ? '收起' : '详情'}{open ? <ChevronDown/> : <ChevronRight/>}</button>
                    {current ? <Btn kind="quiet" onClick={() => go('live')}>回到现场</Btn> : callable && row.article_id ? <Btn kind="quiet" onClick={()=>go('live')}>批次拨打</Btn> : callable &&
                      <Btn icon={PhoneCall} disabled={!!s.active || preparing} onClick={() => start(row)}>拨打</Btn>}
                  </div></td>
                </tr>
                {open && <tr><td colSpan={7} className="contact-detail-cell"><ContactDetails row={row} refreshToken={s} dialog={dialog} goPreview={goPreview} refresh={refresh} notify={notify}/></td></tr>}
              </Fragment>
            );
          })}</tbody>
        </table>
        {!ready ? <p className="contact-load" role="status">正在搜索…</p> : result.error ?
          <p className="contact-load" role="alert">{result.error}</p> : !rows.length &&
          <Empty icon={UserRound} title={s.contacts.length ? '没有匹配的客户' : '还没有联系人'}
            description={s.contacts.length ? '可以调整筛选条件或重置搜索。' : '导入客户后即可在这里查看名单。'}/>}
      </div>
      {pages > 1 && <nav className="contact-pagination" aria-label="客户列表分页">
        <Btn icon={ChevronLeft} disabled={currentPage === 1} onClick={() => changePage(currentPage - 1)}>上一页</Btn>
        <span>第 {currentPage} / {pages} 页</span>
        <Btn icon={ChevronRight} disabled={currentPage === pages} onClick={() => changePage(currentPage + 1)}>下一页</Btn>
      </nav>}
    </div>
  );
}
