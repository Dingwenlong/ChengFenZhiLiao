"""Locally maintained needs from a customer's profile. All imports are atomic."""
import csv
import io
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from store import normalize_phone

HEADERS = ('手机号', '客户需求标签', '资料来源', '预选产品编号')


def split_tags(value):
    return list(dict.fromkeys(t.strip() for t in str(value or '').replace('｜', '|').split('|') if t.strip()))


class CustomerNeeds:
    def __init__(self, root):
        self.db = Path(root) / 'calls.sqlite3'
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute('''CREATE TABLE IF NOT EXISTS customer_needs (
                contact_id INTEGER PRIMARY KEY REFERENCES contacts(id), tags TEXT NOT NULL,
                source TEXT NOT NULL, updated_at TEXT NOT NULL, preferred TEXT NOT NULL DEFAULT '')''')
            conn.commit()

    def get(self, contact_id):
        with closing(sqlite3.connect(self.db)) as conn:
            row = conn.execute('SELECT tags,source,updated_at,preferred FROM customer_needs WHERE contact_id=?', (contact_id,)).fetchone()
        return (split_tags(row[0]), row[1], row[2], row[3]) if row else ([], '', '', '')

    @staticmethod
    def _save(conn, contact_id, tags, source, preferred):
        if not conn.execute('SELECT 1 FROM contacts WHERE id=?',(contact_id,)).fetchone():
            raise ValueError('请先导入该客户的号码。')
        if len(tags) > 30 or any(len(t) > 80 for t in tags):
            raise ValueError('请使用不超过 30 个简短需求标签，每个最多 80 个字符。')
        if (tags or preferred) and not source:
            raise ValueError('请填写业务资料来源或客户原话的出处。')
        if preferred and not conn.execute('SELECT 1 FROM product_editions WHERE product_id=? LIMIT 1',(preferred,)).fetchone():
            raise ValueError('预选产品编号尚未登记，请核对并先发布产品资料。')
        if tags or preferred:
            conn.execute('''INSERT INTO customer_needs(contact_id,tags,source,updated_at,preferred) VALUES(?,?,?,?,?) ON CONFLICT(contact_id)
                DO UPDATE SET tags=excluded.tags,source=excluded.source,updated_at=excluded.updated_at,preferred=excluded.preferred''',
                (contact_id,'|'.join(tags),source,datetime.now().astimezone().isoformat(timespec='seconds'),preferred))
        else:
            conn.execute('DELETE FROM customer_needs WHERE contact_id=?',(contact_id,))

    def set(self, contact_id, tags, source, preferred=''):
        with closing(sqlite3.connect(self.db)) as conn, conn:
            self._save(conn,contact_id,split_tags(tags),source.strip(),preferred.strip())

    def import_file(self, path):
        path=Path(path)
        if path.suffix.lower()=='.xlsx':
            from openpyxl import load_workbook
            book=load_workbook(path,read_only=True,data_only=True)
            try: return self._import_rows(book.active.values)
            finally: book.close()
        if path.suffix.lower()!='.csv': raise ValueError('请选择 CSV 或 XLSX。')
        raw=path.read_bytes()
        try: text=raw.decode('utf-8-sig')
        except UnicodeDecodeError: text=raw.decode('gb18030')
        return self._import_rows(csv.reader(io.StringIO(text,newline=''),strict=True))

    def _import_rows(self, rows):
        rows=iter(rows)
        headers=[str(x or '').strip() for x in next(rows,())]
        if not all(col in headers for col in HEADERS[:3]): raise ValueError('表头需要：'+'、'.join(HEADERS[:3]))
        indices=[headers.index(col) if col in headers else None for col in HEADERS]
        seen=set()
        with closing(sqlite3.connect(self.db)) as conn, conn:
            for line, row in enumerate(rows,2):
                if not any(x is not None and str(x).strip() for x in row): continue
                phone,tags,source,preferred=[row[i] if i is not None and i<len(row) else '' for i in indices]
                number=normalize_phone(phone)
                contact=conn.execute('SELECT id FROM contacts WHERE phone=?',(number,)).fetchone()
                if not contact or number in seen: raise ValueError(f'第 {line} 行号码重复或不在已导入客户名单中。')
                self._save(conn,contact[0],split_tags(tags),str(source or '').strip(),str(preferred or '').strip()); seen.add(number)
        return len(seen)
