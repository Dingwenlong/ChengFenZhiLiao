"""Immutable approved product FAQ editions and explicit per-customer assignments.

The latest version whose start time has passed supersedes older versions even
after it expires or is withdrawn. An end date covers the entire day in Beijing;
an explicit end timestamp is exclusive. Playback authorization records the text
released at dispatch time. It cannot retract audio already sent to the device.
"""
import csv
import io
import json
import re
import unicodedata
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from store import Store, normalize_phone


PRODUCT_HEADERS = ('产品编号','版本','产品名称','话题/问题','标准答复','来源','有效起始','有效截止','状态','适用需求')
ASSIGNMENT_HEADERS = ('手机号','产品编号','优先级')
OPENING = '推荐介绍'
CN = timezone(timedelta(hours=8))

SCHEMA = '''
CREATE TABLE IF NOT EXISTS product_editions (
    product_id TEXT NOT NULL, version INTEGER NOT NULL CHECK(version>0),
    product_name TEXT NOT NULL, starts TEXT NOT NULL, ends TEXT,
    status TEXT NOT NULL CHECK(status IN ('发布','停用')), withdrawal_source TEXT NOT NULL,
    PRIMARY KEY(product_id,version)
);
CREATE TABLE IF NOT EXISTS product_faq (
    product_id TEXT NOT NULL, version INTEGER NOT NULL, topic TEXT NOT NULL,
    answer TEXT NOT NULL, source TEXT NOT NULL,
    PRIMARY KEY(product_id,version,topic),
    FOREIGN KEY(product_id,version) REFERENCES product_editions(product_id,version)
);
CREATE TABLE IF NOT EXISTS product_assignments (
    contact_id INTEGER NOT NULL REFERENCES contacts(id), product_id TEXT NOT NULL,
    rank INTEGER NOT NULL CHECK(rank>0), UNIQUE(contact_id,rank), PRIMARY KEY(contact_id,product_id)
);
CREATE TABLE IF NOT EXISTS product_scopes (
    contact_id INTEGER PRIMARY KEY REFERENCES contacts(id)
);
CREATE TABLE IF NOT EXISTS product_reply_audit (
    id INTEGER PRIMARY KEY, call_id INTEGER NOT NULL REFERENCES calls(id) ON DELETE CASCADE,
    contact_id INTEGER NOT NULL REFERENCES contacts(id), checked_at TEXT NOT NULL,
    event TEXT NOT NULL CHECK(event='approved_for_playback'), product_id TEXT NOT NULL,
    version INTEGER NOT NULL, product_name TEXT NOT NULL, topic TEXT NOT NULL,
    answer TEXT NOT NULL, source TEXT NOT NULL, rank INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS product_reply_calls ON product_reply_audit(call_id,id);
CREATE TRIGGER IF NOT EXISTS product_reply_wipe AFTER UPDATE OF recording,transcript ON calls
WHEN NEW.recording='' AND NEW.transcript='' AND NEW.analysis='{}'
 AND (NEW.outcome<>'active' OR NEW.recording_consent=0)
BEGIN DELETE FROM product_reply_audit WHERE call_id=NEW.id; END;
CREATE TRIGGER IF NOT EXISTS approved_reply_log_wipe AFTER UPDATE OF recording,transcript ON calls
WHEN NEW.recording='' AND NEW.transcript='' AND NEW.analysis='{}'
 AND (NEW.outcome<>'active' OR NEW.recording_consent=0)
BEGIN DELETE FROM running_log WHERE call_id=NEW.id AND kind='approved_reply'; END;
'''

OPTIONS = '''
SELECT c.id AS contact_id, e.product_id, e.product_name, e.version, f.topic, f.answer, f.source,
       coalesce(a.rank,2147483647) AS rank, e.needs_json
FROM contacts c JOIN product_editions e ON e.version=(
    SELECT max(v.version) FROM product_editions v WHERE v.product_id=e.product_id AND v.starts<=:now
)
JOIN product_faq f ON f.product_id=e.product_id AND f.version=e.version
LEFT JOIN product_assignments a ON a.contact_id=c.id AND a.product_id=e.product_id
WHERE c.id=:contact AND ((c.permission='allowed' AND trim(c.evidence)<>'') OR (:preview=1 AND c.permission='pending'))
    AND (a.product_id IS NOT NULL OR NOT EXISTS (SELECT 1 FROM product_scopes ps WHERE ps.contact_id=c.id))
    AND e.status='发布' AND e.needs_json!='[]' AND (e.ends IS NULL OR :now<e.ends)
'''


def _now():
    return datetime.now(CN).isoformat(timespec='microseconds')


def _when(value, *, end=False):
    if value is None or not str(value).strip():
        if end:
            return None
        raise ValueError('请填写有效起始日期。')
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, date) or re.fullmatch(r'\d{4}-\d{2}-\d{2}', str(value).strip()):
        day = value if isinstance(value,date) else date.fromisoformat(str(value).strip())
        moment = datetime.combine(day + timedelta(days=int(end)), time())
    else:
        try:
            raw = str(value).strip()
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d{1,6})?)?([+-]\d{2}:\d{2}|Z)?',raw):
                raise ValueError()
            moment = datetime.fromisoformat(raw)
        except ValueError:
            raise ValueError('有效日期请使用 YYYY-MM-DD 或 ISO 日期时间。') from None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=CN)
    return moment.astimezone(CN).isoformat(timespec='microseconds')


def _string(value):
    return '' if value is None else str(value).strip()


def _positive(value, label):
    if not re.fullmatch('[1-9][0-9]{0,8}', _string(value)):
        raise ValueError(f'{label}须为 1 至 999999999 的整数。')
    return int(value)


def _needs(value):
    labels = unicodedata.normalize('NFKC',_string(value)).split('|')
    return sorted({tag.strip() for tag in labels if tag.strip()})


def _decode(row):
    out=dict(row)
    out['needs']=json.loads(out.pop('needs_json'))
    return out


@contextmanager
def _workbook(path):
    path = Path(path)
    if path.suffix.lower()=='.csv':
        raw = path.read_bytes()
        try:
            text = raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            text = raw.decode('gb18030')
        yield csv.reader(io.StringIO(text,newline=''),strict=True)
    elif path.suffix.lower()=='.xlsx':
        from openpyxl import load_workbook
        from openpyxl.styles.numbers import is_datetime
        book = load_workbook(path,read_only=True,data_only=False)
        def values():
            for cells in book.active.iter_rows():
                row=[]
                for c in cells:
                    if c.data_type=='f':
                        raise ValueError('请将 Excel 单元格公式转换成已审核的值后导入。')
                    value=c.value
                    if isinstance(value,datetime) and is_datetime(c.number_format)=='date':
                        value=value.date()
                    row.append(value)
                yield row
        try:
            yield values()
        finally:
            book.close()
    else:
        raise ValueError('请选择 CSV 或 XLSX 文件。')


def _read(path, headers):
    with _workbook(path) as rows:
        labels = [_string(v) for v in next(rows, ())]
        if any(labels.count(h)!=1 for h in headers):
            raise ValueError('文件必须包含下列不重复的列：'+ '、'.join(headers))
        indexes = [labels.index(h) for h in headers]
        for i,row in enumerate(rows,2):
            if any(_string(v) for v in row):
                yield i, [row[k] if k<len(row) else None for k in indexes]


class Catalog:
    def __init__(self,root):
        self.store = Store(root)
        with self.store._db() as db:
            db.executescript(SCHEMA)
        with self.store._db(write=True) as db:
            for name in ('product_editions','product_reply_audit'):
                if 'needs_json' not in {r['name'] for r in db.execute(f'PRAGMA table_info({name})')}:
                    db.execute(f"ALTER TABLE {name} ADD COLUMN needs_json TEXT NOT NULL DEFAULT '[]'")
            db.execute('INSERT OR IGNORE INTO product_scopes SELECT DISTINCT contact_id FROM product_assignments')

    def import_products(self,path):
        """Publish complete editions transactionally; identical imports are harmless."""
        editions = {}
        for i,row in _read(path,PRODUCT_HEADERS):
            sku,version,name,topic,answer,source,starts,ends,status,raw_needs=row
            sku,name,topic,source,status=map(_string,(sku,name,topic,source,status))
            answer=str(answer) if answer is not None else ''
            needs=_needs(raw_needs)
            try:
                ver=_positive(version,'版本')
                start=_when(starts)
                end=_when(ends,end=True)
                if not sku or not name or not source or status not in ('发布','停用'):
                    raise ValueError('请填写产品编号、名称、来源和状态（发布或停用）。')
                if end and end<=start:
                    raise ValueError('有效截止必须晚于起始。')
                if status=='发布' and (not topic or not answer.strip() or not needs):
                    raise ValueError('发布的话题、标准答复和适用需求均须填写。')
                if status=='停用' and (topic or answer.strip() or end or needs):
                    raise ValueError('停用版本填写名称、来源和生效时间；话题、答复、适用需求和截止时间留空。')
                key=(sku,ver)
                meta=(name,start,end,status,source if status=='停用' else '',json.dumps(needs,ensure_ascii=False))
                if key not in editions:
                    editions[key]=(meta,{})
                elif editions[key][0]!=meta or status=='停用':
                    raise ValueError('同版名称、生效时间、适用需求或状态不一致，或停用行重复。')
                faqs=editions[key][1]
                if topic in faqs:
                    raise ValueError('同一版本内的话题不可重复。')
                if status=='发布':
                    faqs[topic]=(answer,source)
            except (ValueError, OverflowError) as exc:
                raise ValueError(f'第 {i} 行：{exc}') from exc
        if not editions:
            raise ValueError('没有可发布的数据。')
        result={'versions':0,'questions':0,'unchanged':0}
        with self.store._db(write=True) as db:
            for (sku,ver),(meta,faqs) in sorted(editions.items()):
                if meta[3]=='发布' and OPENING not in faqs:
                    raise ValueError(f'{sku} 第 {ver} 版缺少“推荐介绍”。请导入完整版本。')
                existing=db.execute('SELECT product_name,starts,ends,status,withdrawal_source,needs_json FROM product_editions WHERE product_id=? AND version=?',(sku,ver)).fetchone()
                if existing:
                    saved={r['topic']:(r['answer'],r['source']) for r in db.execute('SELECT topic,answer,source FROM product_faq WHERE product_id=? AND version=?',(sku,ver))}
                    if tuple(existing)!=meta or saved!=faqs:
                        raise ValueError(f'{sku} 第 {ver} 版已发布，修改内容或停用请使用更高版本号。')
                    result['unchanged']+=1
                    continue
                last=db.execute('SELECT max(version) FROM product_editions WHERE product_id=?',(sku,)).fetchone()[0]
                if last is not None and ver<=last:
                    raise ValueError(f'{sku} 的新增版本号须大于 {last}。')
                db.execute('INSERT INTO product_editions(product_id,version,product_name,starts,ends,status,withdrawal_source,needs_json) VALUES(?,?,?,?,?,?,?,?)',(sku,ver,*meta))
                db.executemany('INSERT INTO product_faq VALUES(?,?,?,?,?)',[(sku,ver,k,*v) for k,v in faqs.items()])
                result['versions']+=1
                result['questions']+=len(faqs)
        return result

    def import_assignments(self,path):
        """Replace listed customers' entire assignment set. A lone blank SKU clears it."""
        groups={}
        for i,(raw_phone,raw_sku,raw_rank) in _read(path,ASSIGNMENT_HEADERS):
            phone=normalize_phone(raw_phone)
            sku=_string(raw_sku)
            if not phone:
                raise ValueError(f'第 {i} 行：手机号无效。')
            if not sku and _string(raw_rank):
                raise ValueError(f'第 {i} 行：清空客户分配时，产品编号和优先级均须留空。')
            try:
                rank=_positive(raw_rank,'优先级') if sku else None
            except ValueError as exc:
                raise ValueError(f'第 {i} 行：{exc}') from exc
            choices=groups.setdefault(phone,{})
            if sku in choices or rank in choices.values() or (not sku and choices) or '' in choices:
                raise ValueError(f'第 {i} 行：重复编号、优先级或互相冲突的清空指令。')
            choices[sku]=rank
        if not groups:
            raise ValueError('没有可导入的分配记录。')
        count=0
        with self.store._db(write=True) as db:
            for phone,choices in groups.items():
                who=db.execute('SELECT id FROM contacts WHERE phone=?',(phone,)).fetchone()
                if not who:
                    raise ValueError(f'尾号 {phone[-4:]} 的客户尚未导入。')
                db.execute('INSERT OR IGNORE INTO product_scopes VALUES(?)',(who[0],))
                db.execute('DELETE FROM product_assignments WHERE contact_id=?',(who[0],))
                for sku,rank in choices.items():
                    if not sku:
                        continue
                    if not db.execute('SELECT 1 FROM product_editions WHERE product_id=? LIMIT 1',(sku,)).fetchone():
                        raise ValueError(f'产品 {sku} 尚未登记。')
                    db.execute('INSERT INTO product_assignments VALUES(?,?,?)',(who[0],sku,rank))
                    count+=1
        return {'customers':len(groups),'assignments':count}

    def options(self,contact_id, *, preview=False):
        with self.store._db() as db:
            rows=db.execute(OPTIONS+" ORDER BY rank, e.product_id, (f.topic='推荐介绍') DESC, f.topic",{'contact':contact_id,'now':_now(),'preview':int(preview)})
            return [_decode(row) for row in rows]

    def assigned(self,contact_id):
        with self.store._db() as db:
            return [r[0] for r in db.execute('SELECT product_id FROM product_assignments WHERE contact_id=? ORDER BY rank',(contact_id,))]

    @staticmethod
    def _resolve(db,contact,product,version,topic,now):
        row=db.execute(OPTIONS+' AND e.product_id=:product AND e.version=:version AND f.topic=:topic',
                       {'contact':contact,'product':product,'version':version,'topic':topic,'now':now,'preview':0}).fetchone()
        return _decode(row) if row else None

    def resolve(self,contact_id,product_id,version,topic):
        with self.store._db() as db:
            return self._resolve(db,contact_id,product_id,version,topic,_now())

    def authorize_reply(self,call_id,row):
        if not isinstance(row,dict):
            return None
        with self.store._db(write=True) as db:
            now=_now()
            call=db.execute("SELECT contact_id FROM calls WHERE id=? AND outcome='active' AND recording_consent=1",(call_id,)).fetchone()
            if not call:
                return None
            actual=self._resolve(db,call[0],row.get('product_id'),row.get('version'),row.get('topic'),now)
            if actual is None or any(row.get(k)!=value for k,value in actual.items()):
                return None
            db.execute('''INSERT INTO product_reply_audit
                (call_id,contact_id,checked_at,event,product_id,version,product_name,topic,answer,source,rank,needs_json)
                VALUES(:call_id,:contact_id,:now,'approved_for_playback',:product_id,:version,:product_name,:topic,:answer,:source,:rank,:needs_json)''',
                dict(actual,call_id=call_id,now=now,needs_json=json.dumps(actual['needs'],ensure_ascii=False)))
            # The topic is from the approved catalog. Do not put the caller's utterance in the live feed.
            self.store._log(db, 'approved_reply',
                            f"已核验待播话术：{actual['product_name']} · {actual['topic']} · 第 {actual['version']} 版。",
                            call_id, call[0])
            return actual

    log_reply=authorize_reply

    def history(self,call_id):
        with self.store._db() as db:
            return [_decode(r) for r in db.execute('SELECT * FROM product_reply_audit WHERE call_id=? ORDER BY id',(call_id,))]

    def counts(self):
        with self.store._db() as db:
            return dict(db.execute('''SELECT
                 (SELECT count(DISTINCT product_id) FROM product_editions) products,
                 (SELECT count(*) FROM product_editions) versions,
                 (SELECT count(*) FROM product_assignments) assignments''').fetchone())
