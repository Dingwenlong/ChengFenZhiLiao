"""Local SDK action receipts and explicitly isolated, synthetic demo data."""
import csv
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from catalog import PRODUCT_HEADERS
from customer_needs import HEADERS
from store import _now


def demo_mode(folder):
    if os.getenv('CALL_DESK_SDK_DEMO')!='1': return None
    selected=os.getenv('CALL_DESK_DATA')
    if not selected or Path(selected).resolve()!=folder: return None
    normal=(Path(os.getenv('LOCALAPPDATA') or Path.home())/'CustomerCallDesk').resolve()
    if normal==folder: raise ValueError('模拟工作台必须使用独立的新数据目录。')
    model=os.getenv('CALL_DESK_DEMO_MODEL','fixture')
    if model not in ('fixture','live'): raise ValueError('请选择明确的演示模型。')
    folder.mkdir(parents=True,exist_ok=True)
    marker=folder/'.sdk-demo-workspace'
    if (folder/'calls.sqlite3').exists() and not marker.is_file():
        raise ValueError('此目录已有其他工作台数据，请使用独立演示目录。')
    marker.touch(exist_ok=True)
    return model


def seed_demo(s):
    with TemporaryDirectory() as temp:
        def load(kind,rows):
            path=Path(temp)/(kind+'.csv')
            with path.open('w',encoding='utf-8-sig',newline='') as f: csv.writer(f).writerows(rows)
            return s.op_import_file(kind,path)
        load('contacts',[['姓名','手机号'],['林之夏（模拟）','13800000001'],['周承远（模拟）','13800000002']])
        for c in s.db.contacts():s.op_permission(c['id'],'allowed','本地虚构演示许可')
        products=[PRODUCT_HEADERS]
        for pid,name,tag,price,other in [('S1','轻行 S1','便携',98,88),('PRO','远航 Pro','长续航',128,118)]:
            for version,cost in [(1,other),(2,price)]:
                for topic,answer in [('推荐介绍',f'{name} 适合重视{tag}的客户。'),('价格',f'{name} 的最新审核售价是 {cost} 元一台。')]:
                    products.append([pid,version,name,topic,answer,f'演示产品价格手册 v{version}','2020-01-01','2099-12-31','发布',tag])
        load('products',products)
        load('profiles',[HEADERS,['13800000001','便携','虚构咨询资料',''],['13800000002','长续航','虚构咨询资料','']]);s.op_make_queue()


class SdkReceipts:
    def __init__(self,store):
        self.store=store
        with store._db() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS sdk_turns(
                id INTEGER PRIMARY KEY,call_id INTEGER NOT NULL REFERENCES calls(id),at TEXT NOT NULL,
                mode TEXT NOT NULL,kind TEXT NOT NULL,product_id TEXT,version INTEGER,topic TEXT,source TEXT,
                reply TEXT NOT NULL, tool TEXT NOT NULL, model_calls INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS sdk_turns_by_call ON sdk_turns(call_id,id);
                CREATE TRIGGER IF NOT EXISTS sdk_turns_wipe AFTER UPDATE OF recording,transcript ON calls
                WHEN NEW.recording='' AND NEW.transcript='' AND NEW.analysis='{}'
                 AND (NEW.outcome<>'active' OR NEW.recording_consent=0)
                BEGIN DELETE FROM sdk_turns WHERE call_id=NEW.id; END;''')

    def add(self,ident,mode,plan):
        row=plan.get('row') or {}
        with self.store._db(write=True) as db:
            allowed=db.execute('''SELECT 1 FROM calls a JOIN contacts c ON a.contact_id=c.id
                WHERE a.id=? AND a.outcome='active' AND a.connected_at IS NOT NULL AND a.recording_consent=1
                AND a.sdk_consent_at IS NOT NULL AND c.permission='allowed' ''',(ident,)).fetchone()
            if not allowed: return False
            db.execute('INSERT INTO sdk_turns(call_id,at,mode,kind,product_id,version,topic,source,reply,tool,model_calls) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                       (ident,_now(),mode,plan['kind'],row.get('product_id'),row.get('version'),row.get('topic'),row.get('source'),plan['text'],plan.get('sdk_tool',''),plan.get('model_calls',0)))
            return True

    def for_call(self,ident):
        with self.store._db() as db:
            return [dict(r) for r in db.execute('SELECT * FROM sdk_turns WHERE call_id=? ORDER BY id',(ident,))]
