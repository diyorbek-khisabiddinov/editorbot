"""The number a user sees on a finished video is its place among all videos the bot worked on
(#90), done or failed, not the job id, which cancelled and preview jobs use up too."""

from __future__ import annotations

import asyncio
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from db import JobDatabase
from i18n import LANGS, t
from stats import collect
from worker import done_status

# A database from before this change: no done_no column yet.
OLD_SCHEMA = """
CREATE TABLE jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, chat_id INTEGER NOT NULL,
    status_message_id INTEGER, file_id TEXT NOT NULL, file_unique_id TEXT,
    file_size_bytes INTEGER NOT NULL, duration_sec REAL NOT NULL, style TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', error_message TEXT, created_at REAL NOT NULL,
    started_at REAL, finished_at REAL, options TEXT, attempts INTEGER NOT NULL DEFAULT 0
);
"""


class DoneNumberTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "bot.db"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    async def _open(self) -> JobDatabase:
        db = JobDatabase(self.path)
        await db.connect()
        return db

    async def _job(self, db: JobDatabase, style: str = "reels_dynamic") -> int:
        job_id, _ = await db.enqueue_job(
            user_id=7, chat_id=7, file_id="f", file_unique_id=None, file_size_bytes=1048576,
            duration_sec=20.0, style=style,
        )
        return job_id

    def test_number_counts_done_and_failed_videos(self) -> None:
        async def go() -> None:
            # Old data: 3 done, 1 failed, 1 cancelled, 1 preview -> job ids 1..6.
            now = time.time()
            raw = sqlite3.connect(self.path)
            raw.executescript(OLD_SCHEMA)
            for status, style, err in [
                ("done", "reels_dynamic", None), ("failed", "reels_dynamic", "RuntimeError: boom"),
                ("failed", "reels_dynamic", "cancelled by user"), ("done", "preview", None),
                ("done", "reels_dynamic", None), ("done", "reels_dynamic", None),
            ]:
                raw.execute(
                    "INSERT INTO jobs (user_id, chat_id, file_id, file_size_bytes, duration_sec, style, status, "
                    "error_message, created_at) VALUES (1, 1, 'f', 10, 5, ?, ?, ?, ?);", (style, status, err, now - 3600),
                )
            raw.commit()
            raw.close()

            db = await self._open()
            try:
                # Cancelled jobs and previews take no number.
                cancelled = await self._job(db)
                self.assertIsNone(await db.mark_failed(cancelled, "cancelled by user"))
                preview = await self._job(db, style="preview")
                self.assertIsNone(await db.mark_done(preview))

                # 4 old videos (3 done + 1 failed) -> the next one is #5, though its job id is 9.
                job = await self._job(db)
                self.assertEqual(job, 9)
                self.assertEqual(await db.mark_done(job), 5)
                self.assertEqual(await db.mark_done(job), 5)  # marking it again keeps its number

                # A video that fails still takes the next number...
                broken = await self._job(db)
                self.assertEqual(await db.mark_failed(broken, "RuntimeError: render failed", "render"), 6)
                # ...so the next finished video is #7, not #6.
                nxt = await self._job(db)
                self.assertEqual(await db.mark_done(nxt), 7)
                # A job that fails after it was done keeps its number.
                self.assertEqual(await db.mark_failed(nxt, "RuntimeError: late"), 7)

                self.assertEqual(await db.counted_videos(), 7)
                report = await collect(db, 7)
                self.assertEqual(report.all_time_counted, 7)
            finally:
                await db.close()

        asyncio.run(go())

    def test_crash_looping_jobs_each_take_a_number(self) -> None:
        async def go() -> None:
            db = await self._open()
            try:
                first = await self._job(db)
                self.assertEqual(await db.mark_done(first), 1)
                stuck = [await self._job(db), await self._job(db)]
                for _ in stuck:
                    await db.claim_next_job()
                await db._require_conn().execute("UPDATE jobs SET attempts = 9 WHERE status = 'processing';")
                await db._require_conn().commit()
                gave_up = await db.fail_crash_looping_jobs(max_attempts=2)
                self.assertEqual(sorted(r[0] for r in gave_up), sorted(stuck))
                rows = await db.fetch_all("SELECT done_no FROM jobs WHERE id IN (?, ?) ORDER BY done_no;", tuple(stuck))
                self.assertEqual([int(r["done_no"]) for r in rows], [2, 3])
                last = await self._job(db)
                self.assertEqual(await db.mark_done(last), 4)
            finally:
                await db.close()

        asyncio.run(go())

    def test_done_message_shows_the_number_not_the_job_id(self) -> None:
        for lang in LANGS:
            text = done_status(lang, 90, "Reels")
            self.assertIn("#90", text)
            self.assertIn("Reels", text)
            self.assertNotIn("#", done_status(lang, None, "Reels"))

    def test_user_messages_carry_no_job_id(self) -> None:
        # Messages before a video is finished can't know its finished number yet,
        # so they show none rather than a job id that won't match the final number.
        for lang in LANGS:
            for key, kw in [
                ("queued", dict(position=2, summary="s")),
                ("clip.wait", dict(position=2)),
                ("cancel.job", {}),
                ("timeout", dict(limit=600)),
                ("e.crashed", {}),
            ]:
                self.assertNotIn("#", t(lang, key, job_id=92, **kw), (lang, key))


if __name__ == "__main__":
    unittest.main()
