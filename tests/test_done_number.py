"""The number a user sees on a finished video is its place among all finished videos (#90),
not the job id, which failed, cancelled and preview jobs use up too."""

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

    def test_number_counts_only_finished_videos(self) -> None:
        async def go() -> None:
            # Old data: 3 finished videos, 1 failed, 1 preview -> job ids 1..5.
            now = time.time()
            raw = sqlite3.connect(self.path)
            raw.executescript(OLD_SCHEMA)
            for status, style in [("done", "reels_dynamic"), ("failed", "reels_dynamic"), ("done", "preview"),
                                  ("done", "reels_dynamic"), ("done", "reels_dynamic")]:
                raw.execute(
                    "INSERT INTO jobs (user_id, chat_id, file_id, file_size_bytes, duration_sec, style, status, "
                    "created_at) VALUES (1, 1, 'f', 10, 5, ?, ?, ?);", (style, status, now - 3600),
                )
            raw.commit()
            raw.close()

            db = await self._open()
            try:
                failed = await self._job(db)
                await db.mark_failed(failed, "cancelled by user")
                preview = await self._job(db, style="preview")
                self.assertIsNone(await db.mark_done(preview))

                job = await self._job(db)
                self.assertEqual(job, 8)  # the job id runs ahead of the finished count
                self.assertEqual(await db.mark_done(job), 4)
                # Marking it again keeps its number.
                self.assertEqual(await db.mark_done(job), 4)

                nxt = await self._job(db)
                self.assertEqual(await db.mark_done(nxt), 5)

                # Same count as /stats shows for all time.
                report = await collect(db, 7)
                self.assertEqual(report.all_time_done, 5)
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
