import csv
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from electron_service import Service
from store import Store, _SCHEMA


class ActivityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.s = Service(self.folder)
        self.s.op_settings(audio_transport='local')
        self.addCleanup(lambda: self.s.call('shutdown', {'force':True}) if not self.s.closed else None)
        rows = self.folder/'simulated.csv'
        with rows.open('w', encoding='utf-8-sig', newline='') as f:
            csv.writer(f).writerows([['手机号']] + [[f'1380000{i:04d}'] for i in range(1,8)])
        self.s.call('import_file', {'kind':'contacts','path':str(rows)})
        for person in self.s.db.contacts():
            self.s.call('permission', {'contact_id': person['id'], 'permission':'allowed','evidence':'test only'})
        self.s.call('make_queue', {})

    def begin(self, task):
        self.s.call('start_call', {'queue_id':task, 'mode':'manual'})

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
            conn.executescript(_SCHEMA)
            at='2025-01-02T09:00:00+08:00'
            for i, outcome in enumerate(['connected','busy','failed','declined','interrupted'],1):
                conn.execute('INSERT INTO contacts(id,phone,created_at) VALUES(?,?,?)',(i,f'1380000{i:04d}',at))
                conn.execute("INSERT INTO daily_queue(id,day,contact_id,status) VALUES(?,?,?,'done')",(i,at[:10],i))
                conn.execute('INSERT INTO calls(id,queue_id,contact_id,started_at,ended_at,outcome,analysis) VALUES(?,?,?,?,?,?,?)',
                             (i,i,i,at,at,outcome,'{"customer_intent":{"value":"购买"}}'))
        conn.close()
        for _ in range(2):
            migrated=Store(original)
            stats,_=migrated.today_activity('2025-01-02')
            self.assertEqual((stats['total'],stats['connected'],stats['converted']),(2,1,0))
            self.assertIsNone(migrated.get_call(3)['dialed_at'])

    def test_audio_phase_events_follow_the_stream_and_cannot_outlive_it(self):
        self.begin(1)
        self.s.call('consent', {})
        with patch.object(self.s.catalog,'options',return_value=[{}]), patch('electron_service.GuidedAgent') as voice:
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
