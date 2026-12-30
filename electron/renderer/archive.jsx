import React, {useEffect, useLayoutEffect, useMemo, useRef, useState} from 'react';
import {ChevronLeft, ChevronRight, History} from 'lucide-react';
import {Badge, Btn, Empty, SearchBox, localTime, mask, outcome, readError, request} from './shared';
import ArchiveDetail from './archive-detail';
import './archive.css';

const pageSize = 50;
const callTime = call => localTime(call.dialed_at || call.started_at);

function matches(call, keyword, from, to) {
  // Compare the same local calendar day shown on the row, including older records.
  const day = callTime(call).slice(0, 10);
  if ((from && day < from) || (to && day > to)) return false;
  if (!keyword) return true;
  return [call.name, call.phone, mask(call.phone), outcome[call.outcome], call.converted ? '已成交' : '',
    call.purpose === 'notice' ? '消息通知' : '产品介绍', call.article_title, call.notice_name, call.case_ref]
    .some(value => value && String(value).toLowerCase().includes(keyword));
}

function ArchiveRow({call, open}) {
  const [day, time] = callTime(call).split(' ');
  const notice = call.purpose === 'notice';
  return <li>
    <button type="button" className="archive-row" onClick={event => open(call.id, event.currentTarget)}>
      <span className="archive-when"><time>{day}</time><small>{time}</small></span>
      <span><strong>{call.name || '未填写姓名'}</strong><small>{mask(call.phone)}</small></span>
      <span><span>{call.article_title || (notice ? call.notice_name || '历史通知' : '历史通话')}</span>
        {call.article_title ? <small>{notice?'消息通知':'产品介绍'} · v{call.article_version}</small>
          : notice && <small>{['历史通知', call.case_ref].filter(Boolean).join(' · ')}</small>}</span>
      <span><Badge value={call.outcome} text={outcome[call.outcome]}/>{!!call.converted && <small>已成交</small>}</span>
      <ChevronRight size={18} aria-hidden="true"/>
    </button>
  </li>;
}

export default function Archive({s, act, dialog, contact, clearContact,initialId=null,openFollowup,openTask}) {
  const [search, setSearch] = useState('');
  const [from, setFrom] = useState('');
  const [to, setTo] = useState('');
  const [page, setPage] = useState(1);
  const [picked, setPicked] = useState(initialId);
  const [showDetail, setShowDetail] = useState(initialId!=null);
  const [detail, setDetail] = useState(null);
  const [loadError, setLoadError] = useState('');
  const [retry, setRetry] = useState(0);
  const viewport = useRef(null);
  const opener = useRef(null);
  const backButton = useRef(null);
  const badRange = Boolean(from && to && from > to);
  const rows = useMemo(() => {
    const keyword = search.trim().toLowerCase();
    return badRange ? [] : s.calls.filter(call => (!contact || contact.id === call.contact_id) && matches(call, keyword, from, to));
  }, [s.calls, search, from, to, badRange, contact]);
  const pages = Math.max(1, Math.ceil(rows.length / pageSize));
  const currentPage = Math.min(page, pages);
  const filtered = Boolean(search || from || to || contact);

  useLayoutEffect(() => {
    if (viewport.current) viewport.current.scrollTop = 0;
  }, [search, from, to, currentPage]);

  useLayoutEffect(() => {
    if (showDetail) backButton.current?.focus({preventScroll:true});
    else if (opener.current) opener.current.focus({preventScroll:true});
  }, [showDetail]);

  useEffect(() => {
    if (!showDetail || picked == null) return;
    let current = true;
    request('call_detail', {call_id:picked}).then(value => {
      if (current) {setDetail(value); setLoadError('');}
    }).catch(error => {
      if (current) {setDetail(null); setLoadError(readError(error));}
    });
    return () => {current = false;};
  }, [picked, showDetail, s, retry]);

  function open(id, button) {
    opener.current = button;
    setDetail(null); setLoadError(''); setPicked(id); setShowDetail(true);
  }

  function clear() {
    clearContact(); setSearch(''); setFrom(''); setTo(''); setPage(1);
  }

  return <div className="archive-viewport">
    <div className={'archive-track' + (showDetail ? ' show-detail' : '')}>
      <section className="archive-screen archive-list" aria-label="通话记录列表" inert={showDetail}>
        <div className="archive-filters">
          {contact && <span className="source">{contact.name}的通话记录</span>}
          <SearchBox v={search} set={value => {setSearch(value); setPage(1);}} placeholder="搜索客户、号码或结果"/>
          <div className="archive-dates" role="group" aria-label="通话日期">
            <span>通话日期</span>
            <input type="date" aria-label="开始日期" aria-invalid={badRange} max={to || undefined}
              value={from} onChange={e => {setFrom(e.target.value); setPage(1);}}/>
            <span>至</span>
            <input type="date" aria-label="结束日期" aria-invalid={badRange} min={from || undefined}
              value={to} onChange={e => {setTo(e.target.value); setPage(1);}}/>
          </div>
          {filtered && <button type="button" className="archive-clear" onClick={clear}>重置</button>}
        </div>
        {badRange && <p className="archive-range-error" role="alert">开始日期须早于或等于结束日期。</p>}
        <div className="archive-table">
          <div className="archive-scroll" ref={viewport}>
            <div className="archive-columns" aria-hidden="true">
              <span>通话时间</span><span>客户</span><span>用途／事项</span><span>通话结果</span><span/>
            </div>
            {rows.length ? <ul className="archive-rows">{rows.slice((currentPage-1)*pageSize, currentPage*pageSize)
              .map(call => <ArchiveRow key={call.id} call={call} open={open}/>)}</ul>
              : <Empty icon={History} title={filtered ? '没有符合条件的通话记录' : '没有通话记录'}/>}
          </div>
          <div className="archive-footer">
            <span aria-live="polite">{filtered ? '筛选结果 ' : '共 '}{rows.length} 条记录</span>
            {pages > 1 && <div>
              <button aria-label="上一页" disabled={currentPage === 1} onClick={() => setPage(currentPage-1)}><ChevronLeft size={16}/></button>
              <span>{currentPage} / {pages}</span>
              <button aria-label="下一页" disabled={currentPage === pages} onClick={() => setPage(currentPage+1)}><ChevronRight size={16}/></button>
            </div>}
          </div>
        </div>
      </section>
      <section className="archive-screen archive-detail" aria-label="通话明细" inert={!showDetail}>
        <div className="archive-detail-nav">
          <button type="button" ref={backButton} aria-label="返回通话记录列表" onClick={() => setShowDetail(false)}>
            <ChevronLeft size={18} aria-hidden="true"/>返回列表
          </button>
          {detail?.task&&<button type="button" onClick={()=>openTask(detail.task.id)}>所属任务 · {detail.task.name}</button>}
        </div>
        <article className="reader" key={picked}>
          {loadError ? <div role="alert"><p>{loadError}</p><Btn onClick={() => {setLoadError(''); setRetry(n => n+1);}}>重新读取</Btn></div>
            : detail?.call?.id === picked && picked != null ? <ArchiveDetail detail={detail} s={s} act={act} dialog={dialog} openFollowup={openFollowup}/>
            : showDetail && <p role="status">正在读取通话明细…</p>}
        </article>
      </section>
    </div>
  </div>;
}
