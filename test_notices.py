import csv
from datetime import date, timedelta
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from electron_service import Service
from guided_voice import GuidedAgent
from notices import NoticeDialogue, RECIPIENT_HEADERS, TEMPLATE_HEADERS
from store import Store
from test_guided_voice import Output


class NoticesTest(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.base=Path(temp.name); self.data=self.base/'demo'
        env=patch.dict(os.environ, {'CALL_DESK_DATA':str(self.data),'CALL_DESK_SDK_DEMO':'1','CALL_DESK_SEED_DEMO':'1','CALL_DESK_DEMO_MODEL':'fixture'})
        env.start();self.addCleanup(env.stop)
        self.s=Service(self.data);self.addCleanup(self.s.op_shutdown,True)
        self.day=date.today().isoformat()
        self.record=dict(code='APPT',version=1,name='到店预约',body='您于{{预约时间}}在{{地点}}有预约。',
                         questions=[dict(q='在哪里？',a='地点是{{地点}}。')],source='预约中心公告',starts='2020-01-01',ends='',status='发布')
        self.s.op_publish_notice(self.record)

    def sheet(self,rows,headers=None):
        p=self.base/'recipients.csv'
        with p.open('w',encoding='utf-8-sig',newline='') as stream:
            out=csv.writer(stream);out.writerow(headers or [*RECIPIENT_HEADERS,'预约时间','地点']);out.writerows(rows)
        return p

    def import_list(self,rows):
        result=self.s.op_notice_file('recipients',self.sheet(rows),'APPT')
        self.assertTrue(result['valid'],result['rows']);self.s.op_notice_commit(result['token'])
        return result['rows']

    def schedule_two(self):
        rows=[['13800000001',self.day,'A1','09:30','东区'],['13800000002',self.day,'B2','15:10','西区']]
        view=self.import_list(rows)
        self.assertEqual([r['body'] for r in view],['您于09:30在东区有预约。','您于15:10在西区有预约。'])
        return [r['queue_id'] for r in self.s.op_search_contacts(day=self.day) if r['purpose']=='notice']

    def begin(self,qid):
        view=self.s.op_preview_notice(qid)
        call=self.s.op_start_call(qid,scope_checked=True,revision=view['revision'])['call_id']
        self.s.op_mark_connected();self.s.op_consent()
        return call

    def test_bulk_rollback_repeat_edit_and_separate_product(self):
        invalid=[['13800000001',self.day,'A1','09:30','东区'],['13800000002',self.day,'B2','','西区']]
        bad=self.s.op_notice_file('recipients',self.sheet(invalid),'APPT')
        self.assertFalse(bad['valid']);self.assertIn('预约时间',bad['rows'][1]['error'])
        self.assertEqual(len(self.s.db.queue()),2)
        a,b=self.schedule_two();self.assertEqual([a,b],self.schedule_two())
        product=next(r for r in self.s.db.queue() if r['purpose']=='product' and r['contact_id']==1)
        self.s.op_start_call(product['id']);self.s.op_finish('no_answer')
        with self.assertRaises(ValueError):self.s.op_start_call(a)
        with self.assertRaises(ValueError):self.s.op_start_call(a,scope_checked=True,revision='stale')
        self.assertIn('东区',self.s.op_preview_notice(a,'在哪里？')['text'])
        self.assertNotIn('西区',self.s.op_preview_notice(a,'在哪里？')['text'])
        call=self.begin(a)
        with self.assertRaises(ValueError):self.s.op_bot_start('sdk')
        self.s.op_bot_start('notice')
        self.assertEqual(self.s.op_sdk_demo_turn('多少钱？')['plan']['kind'],'handoff')
        self.assertEqual(self.s.op_snapshot()['active']['id'],call)
        with self.assertRaises(ValueError):self.s.op_finish('connected',converted=True)
        self.s.op_finish('connected',notice_result={'action':'follow_up'})
        self.assertEqual(self.s.op_call_detail(call)['notice']['result'],'需跟进')
        imported=self.import_list([['13800000001',self.day,'A1','新时间','新地点']])
        self.assertIn('保留原记录',imported[0]['detail'])
        self.assertEqual(self.s.op_preview_notice(a)['body'],'您于09:30在东区有预约。')
        self.s.op_schedule_notice(2,'APPT',self.day,{'地点':'南区','预约时间':'16:30'},'B2',b)
        self.assertEqual(self.s.op_preview_notice(b)['body'],'您于16:30在南区有预约。')

    def test_receipt_requires_drained_audio_and_human_ack(self):
        q=self.schedule_two()[0];call=self.begin(q)
        self.s.op_bot_start('notice')
        self.s.op_sdk_demo_turn('我知道了')
        receipt=lambda:self.s.op_call_detail(call)['notice']
        self.assertIsNone(receipt()['played_at']);self.assertIsNone(receipt()['confirmed_at'])
        self.assertEqual(receipt()['suggested_quote'],'我知道了')
        self.s.op_bot_stop()
        dialogue=NoticeDialogue(self.s.db,self.s._current())
        voice=GuidedAgent(1,2,lambda _:None,get_initial=dialogue.initial,get_reply=dialogue.reply,authorize=dialogue.authorize,
            still_current=dialogue.still_current,can_process=dialogue.can_process,on_played=dialogue.completed)
        voice.output_rate=16000
        def interrupt(): voice.vad.generation+=1
        with patch('guided_voice.synthesize',return_value=bytes(16384)):
            voice._speak(Output(interrupt),dialogue.initial(),0)
            self.assertIsNone(receipt()['played_at'])
            stopped=Output();stopped.stop=voice.stop
            voice._speak(stopped,dialogue.initial(),voice.vad.generation)
            self.assertIsNone(receipt()['played_at'])
            voice.ended.clear()
            voice._speak(Output(),dialogue.initial(),voice.vad.generation)
            self.assertEqual(receipt()['result'],'已播完待确认')
        self.s.op_finish('connected',notice_result={'action':'confirm','quote':'我知道了'})
        self.assertEqual(receipt()['result'],'已确认');self.assertEqual(self.s.op_activity()['stats']['converted'],0)

    def test_change_invalidates_preview_and_running_script(self):
        raw=[['13800000001',self.day,'X','九点','东区']]
        preview=self.s.op_notice_file('recipients',self.sheet(raw),'APPT')
        self.s.op_publish_notice({**self.record,'version':2,'body':'新通知：{{预约时间}}在{{地点}}。'})
        with self.assertRaisesRegex(ValueError,'重新预览'):self.s.op_notice_commit(preview['token'])
        self.assertFalse(any(r['purpose']=='notice' for r in self.s.db.queue()))
        self.import_list(raw);q=next(r['id'] for r in self.s.db.queue() if r['purpose']=='notice')
        self.begin(q); dialogue=NoticeDialogue(self.s.db,self.s._current()); plan=dialogue.initial()
        self.assertTrue(dialogue.still_current(plan))
        self.s.op_publish_notice({**self.record,'version':3,'status':'停用','questions':[],'body':''})
        self.assertFalse(dialogue.still_current(plan));self.assertFalse(dialogue.authorize(plan))
        tomorrow=(date.today()+timedelta(days=1)).isoformat()
        self.s.op_publish_notice({**self.record,'version':4,'starts':tomorrow})
        self.assertFalse(dialogue.can_process())
        self.s.db.set_permission(2,'blocked','测试停联')
        with self.assertRaises(ValueError):
            self.s.op_schedule_notice(2,'APPT',tomorrow,{'预约时间':'十点','地点':'北区'})

    def test_service_audio_path_notifies_client_and_seat_reviews_after_call(self):
        from test_guided_call_flow import SyntheticDevice
        q=self.schedule_two()[1];ident=self.begin(q)
        heard=threading.Event(); self.s.notify=lambda typ,msg: heard.set() if typ=='activity' and self.s.voice_phase=='listening' else None
        self.s.op_settings(key='offline-test',input_id=1,output_id=2)
        device=SyntheticDevice(); spoken=[]
        def speak(text,rate,*voice):
            spoken.append(text); return bytes(8192)
        with patch.object(self.s,'demo_model',None),patch('guided_voice._sound',return_value=device),patch('voices.synthesize',side_effect=speak),patch('guided_voice._recognize',return_value='好的，我知道了。'):
            self.s.op_bot_start('notice');voice=self.s.bot
            try:
                self.assertTrue(heard.wait(5));heard.clear()
                self.assertEqual(spoken[0],'您于15:10在西区有预约。')
                self.assertEqual(self.s._current()['notice']['result'],'已播完待确认')
                device.remote_utterance();self.assertTrue(heard.wait(5))
                self.assertEqual(self.s._current()['notice']['suggested_quote'],'好的，我知道了。')
            finally:
                self.s.op_bot_stop();voice.thread.join(5)
        self.s.op_finish('connected')
        self.assertIsNone(self.s.op_call_detail(ident)['notice']['confirmed_at'])
        self.s.op_review_notice(ident,'confirm','好的，我知道了。')
        self.assertEqual(self.s.op_call_detail(ident)['notice']['case_ref'],'B2')
        self.assertEqual(self.s.op_call_detail(ident)['notice']['result'],'已确认')
        self.assertEqual(self.s.op_activity()['stats']['converted'],0)

    def test_import_xlsx_and_expired_newest_does_not_fall_back(self):
        from openpyxl import Workbook
        book=Workbook();ws=book.active;ws.append(TEMPLATE_HEADERS)
        ws.append(['APPT',2,'过期通知','已过期','','','旧公告','2020-01-01','2020-01-02','发布'])
        file=self.base/'通知.xlsx';book.save(file);book.close()
        prepared=self.s.op_notice_file('definitions',file);self.s.op_notice_commit(prepared['token'])
        self.assertFalse(self.s.op_notice_file('recipients',self.sheet([['13800000001',self.day,'X','一','二']]),'APPT')['valid'])

    def test_local_audition_is_bound_to_approved_recipient_and_not_phone_playout(self):
        first,second=self.schedule_two()
        with self.assertRaises(ValueError):self.s.op_prepare_notice_audio(1)
        call=self.begin(first);self.s.op_bot_start('notice')
        pcm=bytes(32000)
        with patch('voices.synthesize',return_value=pcm) as voice:
            token=self.s.op_prepare_notice_audio(call)['token']
            voice.assert_called_once_with('您于09:30在东区有预约。',16000,'qinghe','local')
            self.s.op_notice_audio_event(call,token,'start')
            with self.assertRaises(ValueError):self.s.op_notice_audio_event(call,token,'finish')
            self.s.op_notice_audio_event(call,token,'cancel')
            self.assertIsNone(self.s.op_call_detail(call)['notice']['auditioned_at'])
            token=self.s.op_prepare_notice_audio(call)['token']
            with patch('electron_service.time.monotonic',side_effect=[1,2.1]):
                self.s.op_notice_audio_event(call,token,'start')
                self.s.op_notice_audio_event(call,token,'finish')
            receipt=self.s.op_call_detail(call)['notice']
            self.assertTrue(receipt['auditioned_at']);self.assertIsNone(receipt['played_at']);self.assertIsNone(receipt['confirmed_at'])
            self.s.op_finish('connected')
            next_call=self.begin(second);self.s.op_bot_start('notice')
            self.assertFalse(self.s.op_notice_audio_event(next_call,token,'check'))
            next_token=self.s.op_prepare_notice_audio(next_call)['token']
            self.s.op_revoke()
            self.assertFalse(self.s.op_notice_audio_event(next_call,next_token,'check'))

    def test_distinct_people_cap_and_item_scope(self):
        self.schedule_two()
        rows=[['手机号','姓名']]+[[f'139{i:08d}','测试'] for i in range(299)]
        p=self.sheet(rows[1:],rows[0]);self.s.op_import_file('contacts',p)
        for c in self.s.db.contacts():
            if c['permission']!='allowed':self.s.db.set_permission(c['id'],'allowed','测试依据')
        self.s.op_make_queue()
        self.assertEqual(len(set(r['contact_id'] for r in self.s.db.queue())),300)
        last=self.s.db.contacts()[-1]['id']
        with self.assertRaisesRegex(ValueError,'300'):
            self.s.op_schedule_notice(last,'APPT',self.day,{'预约时间':'午后','地点':'北区'})
        self.s.op_schedule_notice(1,'APPT',self.day,{'预约时间':'晚间','地点':'南区'},'A2')
        self.assertEqual(len(set(r['contact_id'] for r in self.s.db.queue())),300)

    def test_old_unique_queue_migrates_with_ids_files_and_audit(self):
        from store import _SCHEMA
        root=self.base/'legacy';root.mkdir()
        with closing(sqlite3.connect(root/'calls.sqlite3')) as db, db:
            db.executescript(_SCHEMA)
            db.execute("INSERT INTO contacts(id,phone,created_at) VALUES(19,'13900000000','2026-01-01')")
            db.execute("INSERT INTO daily_queue(id,day,contact_id,status) VALUES(81,'2026-01-01',19,'done')")
            db.execute("INSERT INTO calls(id,queue_id,contact_id,outcome,started_at,recording) VALUES(73,81,19,'connected','2026-01-01','example.wav')")
            db.execute("INSERT INTO call_facts VALUES(73,'test','{}')")
        for _ in range(2):
            db=Store(root);call=db.get_call(73)
            self.assertEqual((call['purpose'],call['queue_id'],call['recording']),('product',81,'example.wav'))
            with db._db() as conn:
                self.assertEqual(conn.execute('PRAGMA foreign_key_check').fetchall(),[])
                self.assertEqual(conn.execute('SELECT count(*) FROM call_facts WHERE call_id=73').fetchone()[0],1)
