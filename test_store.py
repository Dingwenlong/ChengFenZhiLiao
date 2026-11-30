import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from store import Store, normalize_phone


class CallStoreTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.store = Store(self.root / "workspace")

    def add_numbers(self, count):
        path = self.root / "contacts.csv"
        path.write_text("姓名,手机号\n" + "".join(f"客户{i},138{i:08}\n" for i in range(count)), encoding="utf-8-sig")
        self.store.import_file(path)
        for c in self.store.contacts():
            self.store.set_permission(c["id"], "allowed", "客户于测试预约表中明确选择产品营销回电")

    def test_import_is_not_consent_and_reimport_respects_dnc(self):
        path = self.root / "input.csv"
        path.write_bytes(("手机号,姓名,同意\n+86 138-1234-5678,王,是\n"
                          "１３８１２３４５６７８,其他名字,是\n1e10,异常,是\n").encode("gb18030"))
        self.assertEqual(self.store.import_file(path), {"added":1,"duplicate":1,"invalid":1})
        c, = self.store.contacts()
        self.assertEqual((c["name"], c["permission"]), ("王","pending"))
        self.assertEqual(self.store.make_queue(), 0)
        with self.assertRaises(ValueError):
            self.store.set_permission(c["id"], "allowed", "  ")
        self.store.set_permission(c["id"], "allowed", "客户主动勾选产品介绍回电")
        self.assertEqual(self.store.make_queue(), 1)
        q, = self.store.queue()
        self.store.set_permission(c["id"], "blocked", "客户撤回")
        self.store.import_file(path)
        self.assertEqual(self.store.contacts()[0]["permission"], "blocked")
        self.assertEqual(self.store.queue(), [])
        with self.assertRaises(ValueError):
            self.store.start_call(q["id"])
        self.assertEqual(normalize_phone("0086 (138) 1234-5678"), "13812345678")
        self.assertIsNone(normalize_phone("0123"))

    def test_daily_limit_single_line_and_restart(self):
        self.add_numbers(302)
        with patch("store._today", return_value="2026-11-18"):
            self.assertEqual(self.store.make_queue(10000), 300)
            self.assertEqual(self.store.make_queue(), 0)
            first, second = self.store.queue()[:2]
            cid = self.store.start_call(first["id"])
            reopened = Store(self.store.root)
            self.assertEqual(reopened.get_call(cid)["outcome"], "active")
            with self.assertRaises(ValueError):
                reopened.start_call(second["id"])
            reopened.finish_call(cid, "no_answer")
            with self.assertRaises(ValueError):
                self.store.start_call(first["id"])
            two = self.store.start_call(second["id"])
            self.assertEqual(self.store.recover_interrupted(), 1)
            self.assertEqual(self.store.get_call(two)["outcome"], "interrupted")
        with patch("store._today", return_value="2026-11-19"):
            self.assertEqual(self.store.make_queue(),300)
            self.assertFalse(any(r["contact_id"] in (first["contact_id"],second["contact_id"]) for r in self.store.queue()))

    def test_contact_date_search_preserves_roster_history_and_never_enqueues(self):
        self.add_numbers(4)
        contacts = self.store.contacts()
        self.store.set_permission(contacts[3]["id"], "pending")
        previous, today = "2026-11-29", "2026-11-30"
        with patch("store._today", return_value=previous):
            self.assertEqual(self.store.make_queue(2), 2)
            first_queue_id = self.store.queue()[0]["id"]
            self.store.finish_call(self.store.start_call(first_queue_id), "no_answer")
        with patch("store._today", return_value=today):
            self.assertEqual(self.store.search_contacts(day=today), [])
            self.assertEqual(self.store.queue(), [])
            self.assertEqual(self.store.make_queue(), 2)
            roster = self.store.search_contacts(day=today)
            self.assertEqual([r["queue_id"] for r in roster], [r["id"] for r in self.store.queue()])
            self.assertTrue(all(r["scheduled_day"] == today and r["queue_status"] == "queued" for r in roster))
            history = self.store.search_contacts(day=previous)
            self.assertEqual([r["queue_status"] for r in history], ["done", "queued"])
            self.assertEqual(history[0]["queue_id"], first_queue_id)
            self.assertEqual(history[1]["id"], roster[0]["id"])
            self.assertNotEqual(history[1]["queue_id"], roster[0]["queue_id"])
            self.assertEqual(self.store.search_contacts("客户1", today, "allowed", "queued"), [roster[0]])
            self.assertEqual(self.store.search_contacts("客户1", previous, "blocked"), [])
            with self.assertRaises(ValueError):
                self.store.start_call(history[1]["queue_id"])
            all_rows = self.store.search_contacts()
            self.assertEqual([r["id"] for r in all_rows], [r["id"] for r in contacts])
            self.assertEqual([r["scheduled_day"] for r in all_rows], [previous,today,today,None])
            with self.assertRaises(ValueError):
                self.store.search_contacts(day="2026-02-31")

    def test_data_consistency_and_deletion(self):
        self.add_numbers(1)
        self.store.make_queue()
        call_id = self.store.start_call(self.store.queue()[0]["id"])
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
