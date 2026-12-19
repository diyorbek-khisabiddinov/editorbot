import asyncio
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import dashboard
from db import JobDatabase


class DashboardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = JobDatabase(Path(tmp.name) / "test #1.db")
        await self.db.connect()
        self.addAsyncCleanup(self.db.close)
        await self.db.touch_user(1, 100, username="demo", first_name="Ali", update_profile=True)
        await self.db.set_ui_lang(1, "ru")
        await self.db.pin_admin("khissab", 9)
        self.command = dashboard.dashboard_router(self.db, {9, 8}).message.handlers[0].callback

    def message(self, uid, chat_type="private"):
        return SimpleNamespace(from_user=SimpleNamespace(id=uid, username="khissab"),
                               chat=SimpleNamespace(id=uid, type=chat_type),
                               answer=AsyncMock(), answer_document=AsyncMock())

    async def test_owner_only(self):
        for msg in (self.message(1), self.message(8), self.message(9, "group"), self.message(9, "supergroup")):
            await self.command(msg)
            msg.answer.assert_not_awaited()
            msg.answer_document.assert_not_awaited()
        msg = self.message(9)
        msg.from_user.username = "renamed"
        await self.command(msg)
        payload = msg.answer_document.await_args.args[0].data
        self.assertEqual(json.loads(payload)["users"], [[1, "demo", "Ali", "ru", 100, 100, 0, 0, None]])

    async def test_snapshot(self):
        for ts in (68399, 68400, 68401):
            await self.db.log_event(1, "cmd", "start", ts)
        await self.db.log_event(1, "private", "SECRET")
        conn = sqlite3.connect(self.db.db_path)
        self.addCleanup(conn.close)
        for style, status, error in (("preview", "done", None), ("pro", "failed", "cancelled by user"),
                                     ("auto", "failed", "timed out SECRET"), ("vlog", "done", None)):
            conn.execute("""INSERT INTO jobs(user_id,chat_id,file_id,file_size_bytes,duration_sec,
                style,status,error_message,created_at,started_at,finished_at,options)
                VALUES(1,1,'SECRET',10,45,?,?,?,100,110,120,?)""",
                         (style, status, error, '{"captions":"bold","transcript":"SECRET"}'))
        conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        data = await asyncio.to_thread(dashboard.export_report, self.db.db_path)
        self.assertNotIn(b"SECRET", data)
        result = json.loads(data)
        self.assertEqual(result["format"], "editorbot-1")
        self.assertEqual(result["events"], [[1, "1970-01-01", "cmd", "start", 1],
                                             [1, "1970-01-02", "cmd", "start", 2]])
        self.assertCountEqual([r[2] for r in result["jobs"]], ["done", "cancelled", "failed"])
        self.assertTrue(all(r[6] == 10 and r[9] == "bold" for r in result["jobs"]))
        self.assertEqual(conn.execute("select count(*) from jobs").fetchone()[0], 4)

    async def test_export_limit_and_missing_db(self):
        with patch.object(dashboard, "MAX_BYTES", 10):
            msg = self.message(9)
            await self.command(msg)
            msg.answer_document.assert_not_awaited()
            self.assertIn("12 MB", msg.answer.await_args.args[0])
        missing = self.db.db_path.with_name("doesnotexist.db")
        with self.assertRaises(sqlite3.OperationalError):
            dashboard.export_report(missing)
        self.assertFalse(missing.exists())
