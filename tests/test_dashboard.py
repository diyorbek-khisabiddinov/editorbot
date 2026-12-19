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

    async def test_pairing_restart_encrypted_upload_and_revocation(self):
        import base64
        import gzip
        import secrets
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        key = secrets.token_urlsafe(32)
        code = secrets.token_urlsafe(24)
        token = secrets.token_urlsafe(24)
        sync = dashboard.DashboardSync(self.db, {9}, lambda: False)
        handler = dashboard.dashboard_router(self.db, {9}, sync).message.handlers[0].callback
        msg = self.message(9)
        msg.delete = AsyncMock()
        msg.text = f"/dashboard {code}.{key}"
        with patch.object(dashboard, "_post", return_value=SimpleNamespace(status_code=200, text=token)) as post:
            await handler(msg)
            msg.delete.assert_awaited_once()
            post.assert_called_once_with("/connect", code)
            self.assertNotIn(code, sync.file.read_text())
            self.assertNotIn(key, msg.answer.await_args.args[0])

        resumed = dashboard.DashboardSync(self.db, {9}, lambda: False)
        resumed._restore()
        with patch.object(dashboard, "_post", return_value=SimpleNamespace(status_code=204)) as post:
            await resumed.tick()
            route, credential, sealed = post.call_args.args
            self.assertEqual((route, credential), ("/ingest", token))
            self.assertNotIn(b"demo", sealed)
            raw = AESGCM(base64.urlsafe_b64decode(key + "=")).decrypt(sealed[:12], sealed[12:], b"editorbot-1")
            self.assertEqual(json.loads(gzip.decompress(raw))["users"][0][1], "demo")
            with patch.object(dashboard, "export_report") as export:
                await resumed.tick()
                export.assert_not_called()
            self.assertEqual(post.call_count, 1)
            resumed.last_sent = None  # as if never sent: the unchanged database goes again
            post.return_value.status_code = 403
            await resumed.tick()
            self.assertFalse(sync.file.exists())
            self.assertIsNone(resumed.credentials)

    async def test_no_sync_without_permission_or_when_worker_busy(self):
        sync = dashboard.DashboardSync(self.db, {9}, lambda: True)
        sync.credentials = (9, "x" * 32, "A" * 43)
        with patch.object(dashboard, "_post") as post:
            with patch.object(dashboard, "export_report") as export:
                self.assertEqual(await sync.tick(), 30)
                sync.busy = lambda: False
                sync.admin_ids.clear()
                await sync.tick()
                export.assert_not_called()
            sync.admin_ids.add(9)
            await self.db.enqueue_job(user_id=1, chat_id=1, file_id="x", file_unique_id="y",
                                      file_size_bytes=512, duration_sec=2, style="auto", media_kind="video")
            self.assertEqual(await sync.tick(), 30)
            post.assert_not_called()
            self.assertEqual((await self.db.get_stats())["pending"], 1)
            await sync.configure(9, "off")
            self.assertIsNone(sync.credentials)

    async def test_network_failure_isolated_from_bot(self):
        sync = dashboard.DashboardSync(self.db, {9}, lambda: False)
        sync.credentials = (9, "x" * 32, "A" * 43)
        sync.wake.set()
        attempted = asyncio.Event()

        def broken(*args):
            attempted_loop.call_soon_threadsafe(attempted.set)
            raise TimeoutError

        attempted_loop = asyncio.get_running_loop()
        with patch.object(dashboard, "_post", side_effect=broken), self.assertLogs("dashboard", level="WARNING"):
            task = asyncio.create_task(sync.run())
            try:
                await asyncio.wait_for(attempted.wait(), 5)
                async with sync.lock:
                    self.assertFalse(task.done())
                    await self.db.touch_user(5)
                    self.assertTrue(await self.db.fetch_all("SELECT user_id FROM users WHERE user_id=5"))
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
