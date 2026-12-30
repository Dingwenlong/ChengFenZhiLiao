import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from backend.storage.store import Store, normalize_phone
from datetime import date, timedelta
from backend.dialogue.article_book import ArticleBook
from backend.tasks.article_runs import ArticleRuns
from tests.test_article_fixtures import article_tasks


class CallStoreTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.store = Store(self.root / "workspace")
        self.book = ArticleBook(self.store)
        self.runs = ArticleRuns(self.store,self.book)
        self.article = self.book.publish('服务说明', '本服务提供到店预约。', 'product')

    def tasks(self, ids):
        return article_tasks(self.store,ids,book=self.book,runs=self.runs,article=self.article)

    def begin(self, task, store=None):
        qid, contact, phone, purpose, revision = task
        return (store or self.store).start_call(qid, scope_checked=True, revision=revision, expected_target=(contact,phone,purpose))

    def add_numbers(self, count):
        path = self.root / "contacts.csv"
        path.write_text("姓名,手机号\n" + "".join(f"客户{i},138{i:08}\n" for i in range(count)), encoding="utf-8-sig")
        self.store.import_file(path)
        for c in self.store.contacts():
            self.store.set_permission(c["id"], "allowed", "测试客户同意服务回电", 'both')

    def test_connection_settings_and_lookup_indexes_survive_reopen(self):
        for store in (self.store, Store(self.store.root)):
            with store._db() as db:
                for key, expected in [('journal_mode','wal'),('foreign_keys',1),('synchronous',1),('busy_timeout',8000)]:
                    self.assertEqual(db.execute('PRAGMA '+key).fetchone()[0],expected)
                for table, columns in [('running_log',('call_id',)),('daily_queue',('contact_id','purpose','article_id','day')),
                                       ('calls',('contact_id','purpose')),('permissions_history',('contact_id',))]:
                    indexes=[tuple(col['name'] for col in db.execute('PRAGMA index_info('+idx['name']+')'))
                             for idx in db.execute('PRAGMA index_list('+table+')')]
                    self.assertIn(columns,indexes)

    def test_uncommitted_changes_are_invisible_to_crm_readers(self):
        self.add_numbers(1)
        contact, = self.store.contacts()
        with self.store._db(write=True) as db:
            db.execute("UPDATE contacts SET name='新姓名' WHERE id=?",(contact['id'],))
            self.assertEqual(self.store.contacts()[0]['name'],contact['name'])
        self.assertEqual(self.store.contacts()[0]['name'],'新姓名')

    def test_consent_column_upgrade_preserves_marked_workspace_and_original_archive(self):
        self.add_numbers(1)
        cid = self.begin(self.tasks([1])[0])
        self.store.finish_call(cid, 'no_answer')
        self.store.set_permission(1, 'pending', '待复核')
        with self.store._db(write=True) as db:
            db.execute('ALTER TABLE calls DROP COLUMN gemini_consent_at')
        reopened = Store(self.store.root)
        self.assertEqual(reopened.path, self.store.path)
        self.assertEqual(reopened.contacts()[0]['permission'], 'pending')
        self.assertIsNone(reopened.get_call(cid)['gemini_consent_at'])
        self.assertEqual(reopened.get_call(cid)['outcome'], 'no_answer')
        self.assertFalse(reopened.get_call(cid)['historical'])

        # An unmarked pre-article database is copied to a separate workspace.
        with reopened._db(write=True) as db:
            db.execute('ALTER TABLE calls DROP COLUMN gemini_consent_at')
            db.execute('DROP TABLE article_workspace')
        original = reopened.path.read_bytes()
        migrated = Store(self.store.root)
        self.assertNotEqual(migrated.path, reopened.path)
        self.assertEqual(reopened.path.read_bytes(), original)
        self.assertTrue(migrated.get_call(cid)['historical'])
        self.assertEqual(migrated.contacts()[0]['permission'], 'pending')
        self.assertEqual(migrated.contacts()[0]['evidence'], '待复核')
        self.assertIsNone(migrated.get_call(cid)['gemini_consent_at'])
        with self.assertRaises(ValueError):
            migrated.set_recording_consent(cid, gemini_authorized=True, article_authorized=True)
        self.assertTrue(Store(self.store.root).get_call(cid)['historical'])

    def test_v3_marked_workspace_restores_receipt_fields_without_inventing_playback(self):
        self.add_numbers(2)
        notice = self.book.publish('到店提示', '请您携带预约凭证。', 'notice')
        tasks = article_tasks(self.store,[1,2],book=self.book,runs=self.runs,article=notice)
        cid = self.begin(tasks[0])
        self.store.finish_call(cid,'no_answer')
        with self.store._db(write=True) as db:
            for field in ('played_at','manual_delivery_at','delivery_mode'):
                db.execute(f'ALTER TABLE article_receipts DROP COLUMN {field}')
            db.execute('UPDATE article_receipts SET follow_up=1 WHERE call_id=?',(cid,))
        for _ in range(2):
            reopened = Store(self.store.root)
            self.assertEqual(reopened.path,self.store.path)
            with reopened._db() as db:
                details = ArticleRuns(reopened,ArticleBook(reopened)).detail(db,cid)
                self.assertEqual(details['delivery_mode'],'legacy')
                self.assertEqual(details['follow_up'],1)
                self.assertIsNone(details['played_at'])
                self.assertIsNone(details['manual_delivery_at'])
        self.assertGreater(self.begin(tasks[1],reopened),cid)

    def test_gemini_only_uses_its_own_voice_and_local_audio(self):
        self.add_numbers(1)
        task, = self.tasks([1])
        qid, contact, number, purpose, revision = task
        for provider, transport, voice in [('gemini_live','rtc','gemini_live'), ('gemini_live','local','fish'),
                                           ('gemini_live','local','local'), ('ark','local','gemini_live')]:
            with self.subTest(provider=provider, transport=transport, voice=voice), self.assertRaises(ValueError):
                self.store.start_call(qid, scope_checked=True, revision=revision, expected_target=(contact,number,purpose),
                                      inference_provider=provider, audio_transport=transport, voice=('test',voice,''))
        self.assertEqual(self.store.calls(), [])
        cid = self.begin(task)
        self.store.mark_phone(cid, 'active')
        with self.assertRaises(ValueError):
            self.store.set_recording_consent(cid, article_authorized=True, gemini_authorized=True)
        self.store.set_recording_consent(cid, article_authorized=True)
        self.assertTrue(self.store.can_stream(cid, contact))
        self.assertIsNone(self.store.get_call(cid)['gemini_consent_at'])

    def test_gemini_requires_distinct_voice_and_article_consent_and_revokes_both(self):
        self.add_numbers(1)
        (qid, contact, number, purpose, revision), = self.tasks([1])
        cid = self.store.start_call(qid, scope_checked=True, revision=revision, expected_target=(contact,number,purpose),
                                    inference_provider='gemini_live', audio_transport='local',
                                    voice=('test','gemini_live','test-voice'))
        grant = dict(article_authorized=True, gemini_authorized=True)
        with self.assertRaises(ValueError):
            self.store.set_recording_consent(cid, **grant)
        self.store.mark_phone(cid, 'active')
        verbal = ('本通说明', '我同意上述安排', True, False)
        for invalid in ({}, {'article_authorized': True}, {'gemini_authorized': True},
                        {**grant, 'gemini_authorized': 'true'}, {**grant, 'fish_authorized': True}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.store.set_recording_consent(cid, verbal=verbal, **invalid)
            self.assertFalse(self.store.can_stream(cid, contact))
            self.assertIsNone(self.store.get_call(cid)['automated_consent_quote'])
        self.store.set_recording_consent(cid, **grant, verbal=verbal)
        self.assertTrue(self.store.can_stream(cid, contact))
        self.assertIsNone(self.store.get_call(cid)['ark_analysis_consent_at'])
        self.store.set_recording_consent(cid, ark_analysis_authorized=True)
        self.assertTrue(self.store.get_call(cid)['ark_analysis_consent_at'])
        for field in ('article_consent_at', 'gemini_consent_at'):
            with self.store._db(write=True) as db:
                db.execute(f'UPDATE calls SET {field}=NULL WHERE id=?', (cid,))
            self.assertFalse(self.store.can_stream(cid, contact))
            self.store.set_recording_consent(cid, **grant)
        self.store.revoke_recording_consent(cid)
        self.assertFalse(self.store.can_stream(cid, contact))
        call = self.store.get_call(cid)
        for field in ('article_consent_at', 'gemini_consent_at', 'ark_analysis_consent_at'):
            self.assertIsNone(call[field])

    def test_import_defaults_to_pending_and_reimport_respects_dnc(self):
        path = self.root / "input.csv"
        path.write_bytes(("手机号,姓名,同意\n+86 138-1234-5678,王,是\n"
                          "１３８１２３４５６７８,其他名字,是\n1e10,异常,是\n").encode("gb18030"))
        self.assertEqual(self.store.import_file(path), {"added":1,"duplicate":1,"invalid":1})
        c, = self.store.contacts()
        self.assertEqual((c["name"], c["permission"]), ("王","pending"))
        self.assertIsNone(self.runs.check(self.article['id'], [dict(contact_id=c['id'],params={})])['token'])
        self.store.set_permission(c['id'],'allowed','受测营销许可','product')
        self.assertIsNotNone(self.runs.check(self.article['id'], [dict(contact_id=c['id'],params={})])['token'])
        task, = self.tasks([c['id']])
        self.store.set_permission(c["id"], "blocked", "客户撤回")
        self.store.import_file(path)
        self.assertEqual(self.store.contacts()[0]["permission"], "blocked")
        self.assertEqual(self.store.queue(), [])
        with self.assertRaises(ValueError):
            self.begin(task)
        self.assertEqual(normalize_phone("0086 (138) 1234-5678"), "13812345678")
        self.assertIsNone(normalize_phone("0123"))

    def test_daily_limit_single_line_and_restart(self):
        self.add_numbers(302)
        selected = range(1,301)
        first, second, *others = self.tasks(selected)
        self.assertEqual(len(others), 298)
        extra = self.runs.check(self.article['id'], [dict(contact_id=301,params={})])
        self.assertIsNone(extra['token'])
        self.assertTrue(any('300' in issue['message'] for issue in extra['issues']))
        cid = self.begin(first)
        reopened = Store(self.store.root)
        self.assertEqual(reopened.get_call(cid)["outcome"], "active")
        with self.assertRaises(ValueError):
            self.begin(second,reopened)
        reopened.finish_call(cid, "no_answer")
        with self.assertRaises(ValueError):
            self.begin(first)
        two = self.begin(second)
        self.assertEqual(self.store.recover_interrupted(), 1)
        self.assertEqual(self.store.get_call(two)["outcome"], "dispatch_pending")

    def test_contact_date_search_preserves_roster_history_and_never_enqueues(self):
        self.add_numbers(4)
        self.store.set_permission(4, 'pending')
        today = date.today().isoformat()
        past = (date.today()-timedelta(days=1)).isoformat()
        first, second = self.tasks([1,2])
        self.store.finish_call(self.begin(first), 'no_answer')
        with self.store._db(write=True) as db:
            db.execute('UPDATE daily_queue SET day=?', (past,))
        self.assertEqual(self.store.search_contacts(day=today), [])
        self.assertEqual(self.store.queue(), [])
        next_tasks = self.tasks([2,3])
        roster = self.store.search_contacts(day=today)
        self.assertEqual([r["queue_id"] for r in roster], [task[0] for task in next_tasks])
        self.assertTrue(all(r["scheduled_day"] == today and r["queue_status"] == "queued" for r in roster))
        history = self.store.search_contacts(day=past)
        self.assertEqual([r["queue_status"] for r in history], ["done", "queued"])
        self.assertEqual(history[0]["queue_id"], first[0])
        self.assertEqual(history[1]["id"], roster[0]["id"])
        self.assertNotEqual(history[1]["queue_id"], roster[0]["queue_id"])
        self.assertEqual(self.store.search_contacts("客户1", today, "allowed", "queued"), [roster[0]])
        self.assertEqual(self.store.search_contacts("客户1", past, "blocked"), [])
        with self.assertRaises(ValueError):
            self.begin(second)
        all_rows = self.store.search_contacts()
        self.assertEqual({r["id"] for r in all_rows}, {1,2,3,4})
        self.assertIsNone(next(r for r in all_rows if r['id']==4)['scheduled_day'])
        with self.assertRaises(ValueError):
            self.store.search_contacts(day="2026-02-31")

    def test_data_consistency_and_deletion(self):
        self.add_numbers(1)
        task, = self.tasks([1])
        call_id = self.begin(task)
        recording = self.root / "synthetic.wav"
        recording.write_bytes(b"RIFF")
        with self.assertRaises(ValueError):
            self.store.attach_recording(call_id, recording)
        self.store.set_recording_consent(call_id)
        self.store.attach_recording(call_id, recording)
        self.store.save_transcript(call_id, "客户明确拒绝继续联系。")
        self.store.save_analysis(call_id, {"customer_intent": "拒绝", "evidence": ["拒绝继续联系"]})
        with closing(sqlite3.connect(self.store.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM call_facts WHERE call_id=?", (call_id,)).fetchone()[0],2)
        self.store.save_transcript(call_id, "更正转写")
        self.assertEqual(self.store.get_call(call_id)["analysis"], {})
        self.store.save_analysis(call_id, {"summary":"新摘要"})
        self.store.finish_call(call_id, "declined")
        self.assertEqual(self.store.contacts()[0]["permission"], "blocked")
        self.assertEqual(self.store.delete_call_data(call_id), str(recording.resolve()))
        c = self.store.get_call(call_id)
        self.assertEqual((c["transcript"],c["recording"],c["analysis"],c["outcome"]), ("","",{},"declined"))


if __name__ == "__main__":
    unittest.main()
