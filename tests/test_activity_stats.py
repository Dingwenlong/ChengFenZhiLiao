import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.app.service import Service
from backend.storage.store import Store
from tests.test_article_fixtures import allow_sample_contacts, begin_task


class ActivityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.s = Service(self.folder)
        self.s.devices.op_settings(audio_transport='local')
        self.addCleanup(lambda: self.s.call('shutdown', {'force':True}) if not self.s.closed else None)
        self.tasks = allow_sample_contacts(self.s, 7)

    def begin(self, task):
        return begin_task(self.s, self.tasks[task-1])

    def end(self, outcome, **kwargs):
        self.s.call('finish', {'outcome':outcome, **kwargs})

    def activity(self):
        return self.s.call('activity', {})

    def test_seat_can_confirm_archived_connected_sale_once(self):
        self.begin(1)
        with self.assertRaises(ValueError):self.s.call('confirm_sale',{'call_id':1})
        self.end('no_answer')
        with self.assertRaises(ValueError):self.s.call('confirm_sale',{'call_id':1})
        self.begin(2)
        self.end('connected')
        self.assertEqual(self.activity()['stats']['converted'],0)
        for _ in range(2):self.s.call('confirm_sale',{'call_id':2})
        self.assertEqual(self.activity()['stats']['converted'],1)

    def test_queue_is_not_a_call_and_each_counter_has_its_own_evidence(self):
        self.begin(1)
        self.assertEqual(self.activity()['runtime']['phase'], 'preparing')
        self.assertEqual(self.activity()['stats']['total'], 0)
        self.end('failed')
        self.begin(2)
        self.s.call('mark_dialed', {})
        self.s.call('mark_dialed', {})
        self.assertEqual(self.activity()['runtime']['phase'], 'dialing')
        self.s.call('mark_connected', {})
        self.assertEqual(self.activity()['runtime']['phase'], 'connected')
        with self.assertRaises(ValueError): self.end('no_answer')
        self.end('remote_hangup')
        self.begin(3)
        with self.assertRaises(ValueError): self.end('no_answer', converted=True)
        self.end('no_answer')
        self.begin(4)
        self.end('connected', converted=True)
        self.begin(5)
        self.end('busy')
        self.begin(6)
        self.s.call('mark_dialed', {})
        self.end('declined')
        a = self.activity()
        self.assertEqual(a['stats'], {'total':5,'connected':2,'no_answer':1,'remote_hangup':1,'converted':1,'success_rate':40.0})
        self.assertEqual(a['runtime']['phase'], 'idle')
        self.assertEqual(self.s.db.contacts()[1]['permission'], 'allowed')
        self.assertEqual(self.s.db.contacts()[5]['permission'], 'blocked')
        self.assertNotIn('1380000', str(a['logs']))
        self.assertEqual([log['id'] for log in a['logs']],sorted((log['id'] for log in a['logs']),reverse=True))
        self.assertEqual(sum(log['kind']=='sale' for log in a['logs']),1)
        self.assertEqual(self.s.db.today_activity('2020-01-02')[0]['total'],0)
        self.assertEqual(self.s.db.today_activity('2020-01-02')[0]['success_rate'],0)

    def test_legacy_db_does_not_count_abandoned_preparations_or_infer_sales(self):
        original = self.folder/'legacy'
        original.mkdir()
        conn=sqlite3.connect(original/'calls.sqlite3')
        with conn:
            conn.executescript("""
                CREATE TABLE contacts(id INTEGER PRIMARY KEY, name TEXT DEFAULT '', phone TEXT UNIQUE,
                    permission TEXT DEFAULT 'pending', evidence TEXT DEFAULT '', source TEXT DEFAULT '',
                    created_at TEXT, permission_updated_at TEXT);
                CREATE TABLE daily_queue(id INTEGER PRIMARY KEY, day TEXT, contact_id INTEGER,
                    status TEXT, purpose TEXT DEFAULT 'product', notice_code TEXT DEFAULT '',
                    params_json TEXT DEFAULT '{}', UNIQUE(day,contact_id));
                CREATE TABLE calls(id INTEGER PRIMARY KEY, queue_id INTEGER UNIQUE, contact_id INTEGER,
                    started_at TEXT, ended_at TEXT, outcome TEXT DEFAULT 'active', recording_consent INTEGER DEFAULT 0,
                    recording_consent_at TEXT, recording TEXT DEFAULT '', transcript TEXT DEFAULT '',
                    analysis TEXT DEFAULT '{}', analysis_updated_at TEXT, purpose TEXT DEFAULT 'product');
                CREATE TABLE notice_versions(code TEXT, version INTEGER, name TEXT);
                INSERT INTO notice_versions VALUES('A',7,'旧模板快照');
                CREATE TABLE products(product_id TEXT);
                INSERT INTO products VALUES('original');
                CREATE TABLE product_reply_audit(id INTEGER PRIMARY KEY,call_id INTEGER,answer TEXT);
                INSERT INTO product_reply_audit VALUES(1,1,'当时播报的内容');
                CREATE TABLE notice_receipts(call_id INTEGER PRIMARY KEY, name TEXT,confirmed_at TEXT);
                INSERT INTO notice_receipts VALUES(2,'历史预约',NULL);
            """)
            at='2025-01-02T09:00:00+08:00'
            for i, outcome in enumerate(['connected','busy','failed','declined','interrupted'],1):
                conn.execute('INSERT INTO contacts(id,phone,created_at) VALUES(?,?,?)',(i,f'1380000{i:04d}',at))
                conn.execute("INSERT INTO daily_queue(id,day,contact_id,status) VALUES(?,?,?,'done')",(i,at[:10],i))
                conn.execute('INSERT INTO calls(id,queue_id,contact_id,started_at,ended_at,outcome,analysis) VALUES(?,?,?,?,?,?,?)',
                             (i,i,i,at,at,outcome,'{"customer_intent":{"value":"购买"}}'))
            conn.execute("UPDATE calls SET purpose='notice' WHERE id=2")
            conn.execute("UPDATE daily_queue SET purpose='notice',notice_code='A' WHERE id=2")
            conn.execute("INSERT INTO daily_queue(day,contact_id,status,purpose,notice_code,params_json) "
                         "VALUES(date('now','localtime'),1,'queued','notice','A',?)", ('{"地点":"旧预约地点"}',))
        conn.close()
        original_bytes = (original/'calls.sqlite3').read_bytes()
        for _ in range(2):
            svc = Service(original)
            try:
                self.assertEqual(len(svc.call('snapshot', {})['calls']), 5)
                self.assertEqual({r['id'] for r in svc.call('search_contacts', {'keyword':'1380000'})}, set(range(1,6)))
                detail = svc.call('call_detail', {'call_id':1})
                self.assertEqual(detail['call']['analysis']['customer_intent']['value'], '购买')
                self.assertIsNone(detail['article'])
                self.assertTrue(detail['call']['historical'])
                self.assertEqual(detail['audit'][0]['answer'],'当时播报的内容')
                receipt = svc.call('call_detail',dict(call_id=2))['notice']
                self.assertEqual((receipt['name'],receipt['result']),('历史预约','未播完'))
                for op in ('delete_media','confirm_sale'):
                    with self.subTest(op=op), self.assertRaisesRegex(ValueError,'历史'):
                        svc.call(op,dict(call_id=1))
                svc.call('permission', dict(contact_id=1, permission='allowed', evidence='本次联系许可',scope='notice'))
            finally:
                svc.op_shutdown(True)
            self.assertEqual((original/'calls.sqlite3').read_bytes(), original_bytes)
            migrated=Store(original)
            self.assertEqual(migrated.contacts()[0]['evidence'], '本次联系许可')
            stats,_=migrated.today_activity('2025-01-02')
            self.assertEqual((stats['total'],stats['connected'],stats['converted']),(2,1,0))
            self.assertIsNone(migrated.get_call(3)['dialed_at'])

        svc = Service(original)
        try:
            article = svc.workspace.op_article_publish('旧模板快照','请到{{地点}}报到。','notice')
            candidates = svc.workspace.op_article_candidates(article['id'])
            candidate = next(c for c in candidates if c['contact_id'] == 1)
            self.assertEqual(candidate['params'],{})
            self.assertFalse(candidate['scheduled'])
            self.assertIsNone(svc.workspace.op_article_check(article['id'], [dict(contact_id=1,params={})])['token'])
            checked = svc.workspace.op_article_check(article['id'], [dict(contact_id=1,params={'地点':'新门店'})])
            task, = svc.article_runs.activate(checked['token'])
            cid = begin_task(svc,task)
            svc.line.op_finish('connected',notice_result=dict(action='confirm',quote='我已收悉',manual_delivery=True))
            detail = svc.history.op_call_detail(cid)
            self.assertFalse(detail['call']['historical'])
            self.assertEqual(detail['article']['confirmed_quote'],'我已收悉')
        finally:
            svc.op_shutdown(True)
        self.assertEqual((original/'calls.sqlite3').read_bytes(),original_bytes)

    def test_audio_phase_events_follow_the_stream_and_cannot_outlive_it(self):
        self.begin(1)
        self.s.devices.op_settings(ark_key='test-only')
        self.s.call('mark_connected', {})
        self.s.call('consent', {'article_authorized':True})
        with patch('backend.calls.conversation.GuidedAgent') as voice:
            self.s.call('bot_start', {})
            args=voice.call_args.kwargs
            for event,expect in [('recognizing','thinking'),('speaking','speaking'),('interrupted','listening')]:
                args['on_phase'](event)
                self.assertEqual(self.activity()['runtime']['phase'],expect)
            args['on_handoff']('mock private details')
            self.assertEqual(self.activity()['runtime']['phase'],'handoff')
            self.assertNotIn('mock private details',str(self.activity()['logs']))
            self.s.call('bot_stop', {})
            args['on_phase']('speaking')
            self.assertEqual(self.activity()['runtime']['phase'],'connected')


if __name__ == '__main__':
    unittest.main()
