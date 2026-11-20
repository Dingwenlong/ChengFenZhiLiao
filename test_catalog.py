import csv
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from catalog import ASSIGNMENT_HEADERS, PRODUCT_HEADERS, Catalog
from store import Store


class CatalogTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = Store(self.root)
        self.catalog = Catalog(self.root)
        self.phone = '13800000001'
        persons = self.file('people', ['手机号'], [[self.phone],['13800000002']])
        self.db.import_file(persons)
        self.first,self.second=[p['id'] for p in self.db.contacts()]
        for customer in (self.first,self.second):
            self.db.set_permission(customer,'allowed','虚构测试授权记录')

    def file(self,name,headers,rows,encoding='utf-8-sig'):
        path=self.root/(name+'.csv')
        with path.open('w',encoding=encoding,newline='') as out:
            writer=csv.writer(out)
            writer.writerow(headers)
            writer.writerows(rows)
        return path

    def pub(self,rows):
        return self.catalog.import_products(self.file('products',PRODUCT_HEADERS,rows,encoding='gb18030'))

    def assign(self,*rows):
        return self.catalog.import_assignments(self.file('scopes',ASSIGNMENT_HEADERS,rows))

    def item(self,sku='A',version=1,start='2025-01-01',end='',topic='推荐介绍',answer='产品 A 适合轻量携带。'):
        return [sku,version,'产品 '+sku,topic,answer,'测试公告',start,end,'发布','轻量携带|便携']

    def current(self,when):
        return patch('catalog._now',return_value=when+'+08:00')

    def test_latest_edition_including_future_expiry_and_withdrawal(self):
        self.pub([self.item(),self.item(version=2,start='2026-01-01',end='2026-01-01',answer='新版本')])
        for when,expected in [('2025-12-31T23:59:59.000000',[1]),('2026-01-01T00:00:00.000000',[2]),('2026-01-01T23:59:59.999999',[2]),('2026-01-02T00:00:00.000000',[])]:
            with self.current(when):
                self.assertEqual([o['version'] for o in self.catalog.options(self.first)],expected)
        withdrawal=['A',3,'产品 A','','','测试下架公告','2026-03-01','','停用','']
        self.pub([withdrawal])
        with self.current('2026-03-01T00:00:00.000000'):
            self.assertEqual(self.catalog.options(self.first),[])
            self.assertIsNone(self.catalog.resolve(self.first,'A',1,'推荐介绍'))

    def test_immutable_and_atomic_editions_with_per_question_sources(self):
        first=self.item(topic='价格',answer='建议零售价为 56 元。')
        rows=[self.item(),first]
        first[5]='价目表'
        self.assertEqual(self.pub(rows),{'versions':1,'questions':2,'unchanged':0})
        self.assertEqual(self.pub(list(reversed(rows)))['unchanged'],1)
        self.assertEqual(self.catalog.options(self.first)[1]['source'],'价目表')
        with self.assertRaises(ValueError): self.pub([self.item('0'),self.item(answer='悄悄改价')])
        self.assertEqual(self.catalog.counts()['products'],1)
        with self.assertRaises(ValueError): self.pub([self.item('B',topic='价格')])
        with self.assertRaises(ValueError): self.pub([self.item('B'),self.item('B')])
        self.assertEqual(self.catalog.counts()['products'],1)

    def test_explicit_scope_replacement_empty_and_import_rollback(self):
        self.pub([self.item(),self.item('B')])
        self.assertEqual({r['product_id'] for r in self.catalog.options(self.first)},{'A','B'})
        self.assertEqual(self.catalog.assigned(self.first),[])
        self.assign([self.phone,'B',2],[self.phone,'A',1])
        self.assertEqual(self.catalog.assigned(self.first),['A','B'])
        with self.assertRaises(ValueError): self.assign([self.phone,'A',1],[self.phone,'B',1])
        with self.assertRaises(ValueError): self.assign([self.phone,'A',1],['13800000002','UNKNOWN',1])
        self.assertEqual(self.catalog.assigned(self.first),['A','B'])
        self.assign([self.phone,'B',1])
        self.assertEqual([r['product_id'] for r in self.catalog.options(self.first)],['B'])
        self.assertEqual(len(self.catalog.options(self.second)),2)
        self.assign([self.phone,'',''])
        self.assertEqual(self.catalog.options(self.first),[])
        self.db.set_permission(self.second,'blocked','停止联系')
        self.assign(['13800000002','A',1])
        self.assertEqual(self.catalog.options(self.second),[])

    def test_dispatch_rechecks_identity_wording_current_approval_and_history(self):
        self.pub([self.item()]); first=self.catalog.options(self.first)[0]
        self.db.make_queue(); call=self.db.start_call(self.db.queue()[0]['id'])
        self.assertIsNone(self.catalog.authorize_reply(call,first))
        self.db.set_recording_consent(call)
        self.assertIsNone(self.catalog.authorize_reply(call,self.catalog.options(self.second)[0]))
        self.assertIsNone(self.catalog.authorize_reply(call,dict(first,answer='other')))
        self.assertIsNone(self.catalog.authorize_reply(call,dict(first,needs=[])))
        self.assertEqual(self.catalog.authorize_reply(call,first),first)
        self.pub([self.item(version=2,answer='版本 2')]); self.assertIsNone(self.catalog.authorize_reply(call,first))
        issued,=self.catalog.history(call)
        self.assertEqual((issued['version'],issued['answer'],issued['event']),(1,first['answer'],'approved_for_playback'))
        self.db.revoke_recording_consent(call)
        self.assertEqual(self.catalog.history(call),[])
        new=self.catalog.options(self.first)[0];self.assertIsNone(self.catalog.authorize_reply(call,new))
        self.db.set_recording_consent(call);other=Catalog(self.root);other.import_assignments(self.file('withdraw',ASSIGNMENT_HEADERS,[[self.phone,'','']]))
        self.assertIsNone(self.catalog.authorize_reply(call,new))
        self.assign([self.phone,'A',1]);new=self.catalog.options(self.first)[0]
        self.db.set_permission(self.first,'blocked','撤回');self.assertIsNone(self.catalog.authorize_reply(call,new))
        self.db.set_permission(self.first,'allowed','新授权');self.db.finish_call(call,'connected');self.assertIsNone(self.catalog.authorize_reply(call,new))

    def test_excel_date_only_includes_end_day_and_formula_not_accepted(self):
        from openpyxl import Workbook
        book=Workbook(); ws=book.active;ws.append(PRODUCT_HEADERS)
        ws.append(self.item(end=datetime(2026,2,1))); ws['H2'].number_format='yyyy-mm-dd';path=self.root/'approved.xlsx';book.save(path)
        self.catalog.import_products(path)
        with self.current('2026-02-01T12:00:00.000000'):
            self.assertEqual(len(self.catalog.options(self.first)),1)
        ws['E2']='=1+2';book.save(path);book.close()
        with self.assertRaisesRegex(ValueError,'公式'): self.catalog.import_products(path)


if __name__=='__main__':
    unittest.main()
