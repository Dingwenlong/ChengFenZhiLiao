"""Versioned notice scripts, atomic recipient scheduling and scoped dialogue."""
from datetime import date
import hashlib
import json
import re
import uuid

from answer_rules import _decline_kind, _explicit_withdrawal, _utterance
from catalog import _now, _when, _positive, _string, _workbook
from store import normalize_phone

TEMPLATE_HEADERS = ('通知编号','版本','名称','通知正文','问题','审核答复','来源','有效起始','有效截止','状态')
RECIPIENT_HEADERS = ('手机号','排期','业务事项号')
TOKEN = re.compile(r'\{\{([^\W\d]\w{0,31})\}\}')
ACK = {'收到','收到了','我收到了','知道了','我知道了','明白了','我已知悉','我确认收到','好的我知道了','好的收到了','好的知道了'}


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',',':'))


def variables(body, faqs):
    names = {}
    for text in [body, *faqs.values()]:
        for name in TOKEN.findall(text):
            if name in RECIPIENT_HEADERS:
                raise ValueError('模板变量与名单固定列重名：'+name)
            names[name] = True
        if any(c in TOKEN.sub('',text) for c in '{}'):
            raise ValueError('变量格式应为 {{预约时间}}，名称可用中文、字母、数字和下划线。')
    return list(names)


def definition(record):
    code,name,body,source,status = (_string(record.get(k,'')) for k in ('code','name','body','source','status'))
    if not code or not name or not source or status not in ('发布','停用'):
        raise ValueError('请填写通知编号、名称、来源和发布状态。')
    version = _positive(record.get('version'), '版本')
    starts = _when(record.get('starts'))
    ends = _when(record.get('ends'),end=True)
    if ends and ends <= starts: raise ValueError('截止时间必须晚于起始时间。')
    if status=='发布' and not body: raise ValueError('通知正文不能为空。')
    faqs = {}
    for item in record.get('questions',[]):
        q,a = _string(item.get('q')), _string(item.get('a'))
        if not q or not a or '{' in q or '}' in q: raise ValueError('常见问答需填写固定问题与审核答复。')
        if _utterance(q) in {_utterance(key) for key in faqs}: raise ValueError('常见问题重复：'+q)
        faqs[q]=a
    if status=='停用' and (body or faqs or ends): raise ValueError('停用版本只填写编号、名称、版本、来源和起始时间。')
    variables(body,faqs)
    if any(len(TOKEN.sub('字',text))>2000 for text in (body,*faqs.values())):
        raise ValueError('单段正文或答复过长，请控制在 2000 字以内。')
    return dict(code=code,version=version,name=name,body=body,faqs=dump(faqs),source=source,starts=starts,ends=ends,status=status)


def publish(db, records):
    for r in sorted(records,key=lambda item:(item['code'],item['version'])):
        previous=db.execute('SELECT * FROM notice_versions WHERE code=? ORDER BY version DESC LIMIT 1',(r['code'],)).fetchone()
        if previous and previous['version']>=r['version']:
            old=db.execute('SELECT * FROM notice_versions WHERE code=? AND version=?',(r['code'],r['version'])).fetchone()
            if old and dict(old)==r: continue
            raise ValueError(r['code']+' 的版本已发布或过低，请使用更高版本号。')
        db.execute('INSERT INTO notice_versions(code,version,name,body,faqs,source,starts,ends,status) VALUES(:code,:version,:name,:body,:faqs,:source,:starts,:ends,:status)',r)


def editions(db):
    rows = db.execute('SELECT * FROM notice_versions ORDER BY code,version DESC')
    now = _now()
    result=[]; started=set()
    for row in rows:
        r=dict(row); r['faqs']=json.loads(r['faqs']); r['fields']=variables(r['body'],r['faqs'])
        if r['starts']>now: label='待生效'
        elif r['code'] in started: label='已替代'
        else:
            started.add(r['code'])
            label='已停用' if r['status']=='停用' else '已过期' if r['ends'] and r['ends']<=now else '有效'
        r['effective_status']=label;result.append(r)
    return result


def effective(db,code,at=None):
    at=at or _now()
    row=db.execute('SELECT * FROM notice_versions WHERE code=? AND starts<=? ORDER BY version DESC LIMIT 1',(code,at)).fetchone()
    if not row or row['status']!='发布' or (row['ends'] and row['ends']<=at):
        raise ValueError('该事项在指定时间没有有效通知，请核对发布版本、有效期或停用状态。')
    return row


def render(row,values):
    faqs=json.loads(row['faqs'])
    fields=variables(row['body'],faqs)
    missing=[n for n in fields if not _string(values.get(n))]
    if missing: raise ValueError('缺少字段：'+'、'.join(missing))
    clean={n:_string(values[n]) for n in fields}
    if any('{' in v or '}' in v or len(v)>500 for v in clean.values()):
        raise ValueError('个性化字段不能包含花括号，每项最多 500 字。')
    def fill(text):
        result=TOKEN.sub(lambda m:clean[m[1]],text)
        if len(result)>2000: raise ValueError('填入字段后单段超过 2000 字，请缩短正文或答复。')
        return result
    return dict(code=row['code'],version=row['version'],name=row['name'],source=row['source'],
                body=fill(row['body']),faqs={q:fill(a) for q,a in faqs.items()},values=clean)


def task_preview(db,queue_id,at=None):
    task=db.execute("SELECT * FROM daily_queue WHERE id=? AND purpose='notice' AND article_id IS NULL",(queue_id,)).fetchone()
    if not task: raise ValueError('通知任务不存在。')
    result=render(effective(db,task['notice_code'],at),json.loads(task['params_json']))
    return {**result,'queue_id':task['id'],'contact_id':task['contact_id'],'case_ref':task['case_ref'],'day':task['day']}


def signature(item):
    return hashlib.sha256(dump(item).encode()).hexdigest()


def table_rows(path,required):
    with _workbook(path) as rows:
        titles=[_string(v) for v in next(rows,())]
        if len(set(titles))!=len(titles) or any(h not in titles for h in required):
            raise ValueError('表头缺失或重复；需要：'+'、'.join(required))
        return [dict(zip(titles,list(row)+['']*len(titles)),_line=i) for i,row in enumerate(rows,2) if any(_string(v) for v in row)]


def definitions_from_file(path):
    groups={}; preview=[]
    for row in table_rows(path,TEMPLATE_HEADERS):
        vals=[_string(row[k]) for k in TEMPLATE_HEADERS]
        code,version,name,body,q,a,source,starts,ends,status=vals
        r=dict(code=code,version=version,name=name,body=body,source=source,starts=starts,ends=ends,status=status)
        key=(code,version)
        if key not in groups: groups[key]=(r,[])
        if groups[key][0]!=r: raise ValueError(f"第 {row['_line']} 行同版正文或基本信息不同。")
        if q or a: groups[key][1].append(dict(q=q,a=a))
        preview.append(dict(line=row['_line'],label=f'{code} · v{version} · {name}',body=body,detail=q+' '+a,error=''))
    if not groups: raise ValueError('表格为空。')
    return [definition({**r,'questions':questions}) for r,questions in groups.values()],preview


def schedule_rows(db,code,records,*,commit=False):
    """Stage all changes in one transaction/savepoint, including cross-date capacity."""
    if not records:raise ValueError('名单为空。')
    seen=set(); result=[]; days={}
    db.execute('SAVEPOINT notice_batch')
    try:
        for i,r in enumerate(records,2):
            day=_string(r.get('排期')); phone=normalize_phone(r.get('手机号')); ref=_string(r.get('业务事项号'))
            entry=dict(line=r.get('_line',i),label=f'{(phone[:3]+"****"+phone[-4:]) if phone else "无效号码"} · {ref}',day=day,body='',detail='',error='')
            result.append(entry)
            try:
                if not phone or not ref: raise ValueError('手机号和业务事项号必填。')
                try:
                    if date.fromisoformat(day).isoformat()!=day: raise ValueError
                except ValueError:
                    raise ValueError('排期应为有效的 YYYY-MM-DD 日期。') from None
                if (phone,ref) in seen:raise ValueError('本批次业务事项重复。')
                seen.add((phone,ref))
                customer=db.execute('SELECT * FROM contacts WHERE phone=?',(phone,)).fetchone()
                if not customer:raise ValueError('请先在客户资料中导入该手机号。')
                if customer['name']:entry['label']=customer['name']+' · '+entry['label']
                old=db.execute("SELECT * FROM daily_queue WHERE purpose='notice' AND article_id IS NULL AND contact_id=? AND notice_code=? AND case_ref=?",(customer['id'],code,ref)).fetchone()
                if old and old['status']!='queued':
                    entry['detail']='已开始／已处理，保留原记录';continue
                if customer['permission']!='allowed' or not customer['evidence'].strip(): raise ValueError('缺少可用于通知的联系许可。')
                if day<date.today().isoformat(): raise ValueError('未开始任务的排期不能早于今天。')
                v=effective(db,code,max(_now(),_when(day)))
                view=render(v,r); values=dump(view['values'])
                entry.update(body=view['body'], detail='更新' if old else '新增',version=v['version'],values=view['values'])
                if old:
                    db.execute('UPDATE daily_queue SET day=?,params_json=? WHERE id=?',(day,values,old['id']))
                else:
                    db.execute("""INSERT INTO daily_queue(day,contact_id,status,purpose,notice_code,case_ref,params_json)
                               VALUES(?,?,'queued','notice',?,?,?)""",(day,customer['id'],code,ref,values))
                days.setdefault(day,[]).append(entry)
            except (ValueError,OverflowError) as exc:entry['error']=str(exc)
        for day, affected in days.items():
            if db.execute('SELECT count(DISTINCT contact_id) FROM daily_queue WHERE day=?',(day,)).fetchone()[0]>300:
                for entry in affected:entry['error']='该排期超过 300 位不同客户。'
        if not commit or any(r['error'] for r in result): db.execute('ROLLBACK TO notice_batch')
    except Exception:
        db.execute('ROLLBACK TO notice_batch')
        raise
    finally:db.execute('RELEASE notice_batch')
    return result


class NoticeDialogue:
    def __init__(self,store,call):
        self.store=store; self.call=call
        with store._db() as db:
            self.item=task_preview(db,call['queue_id'])
            self.fingerprint=signature(self.item)
            receipt=db.execute('SELECT signature FROM notice_receipts WHERE call_id=?',(call['id'],)).fetchone()
            if not receipt or receipt[0]!=self.fingerprint:raise ValueError('通话准备后通知发生变化，请人工核实。')

    def plan(self,kind,text,**flags):
        return dict(kind=kind,text=text,row=None,end=kind=='handoff',declined=False,**flags)

    def initial(self): return self.plan('body',self.item['body'])

    def reply(self,text):
        q=_utterance(text or '')
        if _explicit_withdrawal(q):return self.plan('stop','已停止本次处理。',withdraw=True)
        stop=_decline_kind(q)
        if stop:return dict(self.plan('stop','好的。'),end=True,declined=stop=='opt_out')
        if re.sub(r'[，,\s]','',q) in ACK:
            with self.store._db(write=True) as db:
                if not self._current(db):raise ValueError('通知版本或当次授权已变化，请人工核实。')
                db.execute('UPDATE notice_receipts SET suggested_quote=? WHERE call_id=?',(text.strip(),self.call['id']))
            return self.plan('ack','谢谢您的反馈。',quote=text.strip())
        if q in ('再说一遍','请再说一遍','请重复通知'):return self.initial()
        for topic,answer in self.item['faqs'].items():
            if q==_utterance(topic):return self.plan('faq',answer,topic=topic)
        return self.plan('handoff','这个问题需要工作人员核实。')

    def can_process(self):
        with self.store._db() as db:
            return self._current(db)

    def _current(self,db):
        call=db.execute("""SELECT 1 FROM calls a JOIN contacts c ON c.id=a.contact_id WHERE a.id=? AND a.outcome='active'
            AND a.recording_consent=1 AND a.phone_ended_at IS NULL AND COALESCE(a.seat_confirmed_connection_at,a.phone_connected_at) IS NOT NULL
            AND c.permission='allowed' AND trim(c.evidence)<>''""",(self.call['id'],)).fetchone()
        if not call:return False
        try:return signature(task_preview(db,self.call['queue_id']))==self.fingerprint
        except ValueError:return False

    def still_current(self,plan):
        with self.store._db() as db:return self._current(db)

    def authorize(self,plan,mode='voice'):
        with self.store._db(write=True) as db:
            if not self._current(db):return False
            kind=plan['kind']
            expected={'body':self.item['body'],'faq':self.item['faqs'].get(plan.get('topic')),
                      'ack':'谢谢您的反馈。','handoff':'这个问题需要工作人员核实。','stop':'好的。'}.get(kind)
            if not expected or plan['text']!=expected:return False
            db.execute('INSERT INTO notice_turns(call_id,at,topic,reply,mode) VALUES(?,?,?,?,?)',
                       (self.call['id'],_now(),plan.get('topic') or {'body':'通知正文','ack':'客户反馈','handoff':'需人工核实'}.get(plan['kind'],'结束'),
                        plan['text'],mode))
            return True

    def completed(self,plan):
        if plan['kind']!='body' or plan['text']!=self.item['body']:return False
        with self.store._db(write=True) as db:
            if not self._current(db):return False
            db.execute('UPDATE notice_receipts SET played_at=COALESCE(played_at,?) WHERE call_id=?',(_now(),self.call['id']))
            self.store._log(db,'notice','通知正文已完整播放到通话输出端。',self.call['id'],self.call['contact_id'])
            return True

    def audition_completed(self):
        # A local rehearsal never supplies a telephone playout receipt.
        with self.store._db(write=True) as db:
            if not self._current(db):return False
            db.execute('INSERT INTO notice_turns(call_id,at,topic,reply,mode) VALUES(?,?,?,?,?)',
                       (self.call['id'],_now(),'本机试听',self.item['body'],'audition'))
            self.store._log(db,'notice','模拟通知已在本机播放完毕。',self.call['id'],self.call['contact_id'])
            return True


def public_receipt(db,call_id):
    row=db.execute('''SELECT n.*,q.case_ref,q.day AS scheduled_day FROM notice_receipts n
                      JOIN calls a ON a.id=n.call_id JOIN daily_queue q ON a.queue_id=q.id
                      WHERE n.call_id=?''',(call_id,)).fetchone()
    if not row:return None
    item=dict(row);item.pop('signature');item['faqs']=json.loads(item['faqs'])
    item['auditioned_at']=db.execute("SELECT max(at) FROM notice_turns WHERE call_id=? AND mode='audition'",(call_id,)).fetchone()[0]
    item['result']='已确认' if item['confirmed_at'] else '需跟进' if item['follow_up'] else '已播完待确认' if item['played_at'] else '未播完'
    return item


class NoticeBook:
    def __init__(self,store):
        self.store=store
        self.pending=None

    def list(self):
        with self.store._db() as db:return editions(db)

    def save_version(self,record):
        value=definition(record)
        with self.store._db(write=True) as db:publish(db,[value])
        return value['version']

    def preview(self,queue_id,question=None):
        with self.store._db() as db:
            task=db.execute("SELECT day,status,notice_code,case_ref,params_json FROM daily_queue WHERE id=? AND purpose='notice'",(queue_id,)).fetchone()
            if not task:raise ValueError('请选择通知任务。')
            if task['status']!='queued':
                r=db.execute('SELECT id FROM calls WHERE queue_id=?',(queue_id,)).fetchone()
                view=public_receipt(db,r[0]) if r else None
                if not view or not view['body']:raise ValueError('本通通知原文已清除。')
            else:view=task_preview(db,queue_id,max(_now(),_when(task['day'])))
        text=view['body']; topic='通知正文'
        if question:
            match=next((k for k in view['faqs'] if _utterance(k)==_utterance(question)),None)
            text=view['faqs'][match] if match else '这个问题需要工作人员核实。';topic=match or '转人工'
        return {**view,'topic':topic,'text':text,'revision':signature(view)}

    def manual(self,contact_id,code,day,case_ref,params,queue_id=None):
        if not isinstance(params,dict) or set(params)&set(RECIPIENT_HEADERS):raise ValueError('客户字段无效。')
        with self.store._db(write=True) as db:
            c=db.execute('SELECT phone FROM contacts WHERE id=?',(contact_id,)).fetchone()
            if not c:raise ValueError('客户不存在。')
            if queue_id is not None:
                old=db.execute("SELECT * FROM daily_queue WHERE id=? AND purpose='notice' AND article_id IS NULL AND contact_id=?",(queue_id,contact_id)).fetchone()
                if not old or old['status']!='queued' or (old['notice_code'],old['case_ref'])!=(code,case_ref):
                    raise ValueError('仅可修改原客户未开始的同一项通知。')
            ref=_string(case_ref) or uuid.uuid4().hex
            result=schedule_rows(db,code,[{**params,'手机号':c[0],'排期':day,'业务事项号':ref}],commit=True)[0]
            if result['error']:raise ValueError(result['error'])
            if result['detail'].startswith('已开始'):raise ValueError('该事项已开始，不能修改。')
            return ref

    def prepare_file(self,kind,path,code=None):
        self.pending=None
        if kind=='definitions':
            records,view=definitions_from_file(path)
            with self.store._db(write=True) as db:
                db.execute('SAVEPOINT template_preview')
                try:publish(db,records)
                finally:
                    db.execute('ROLLBACK TO template_preview');db.execute('RELEASE template_preview')
        elif kind=='recipients':
            records=table_rows(path,RECIPIENT_HEADERS)
            with self.store._db(write=True) as db:view=schedule_rows(db,code,records)
        else:raise ValueError('未知的通知导入类型。')
        valid=not any(r['error'] for r in view)
        token=uuid.uuid4().hex if valid else None
        if valid:self.pending=(token,kind,code,records,signature(view))
        return dict(token=token,rows=view,valid=valid)

    def confirm_file(self,token):
        pending,self.pending=self.pending,None
        if not pending or not token or pending[0]!=token:raise ValueError('请重新预览导入文件。')
        _,kind,code,records,reviewed=pending
        with self.store._db(write=True) as db:
            if kind=='definitions':publish(db,records)
            else:
                actual=schedule_rows(db,code,records,commit=True)
                if signature(actual)!=reviewed:raise ValueError('名单或通知已变化，请重新预览，整批未写入。')
        return len(records)
