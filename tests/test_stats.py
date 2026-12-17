"""Tests for admin statistics (/stats, /fails), usage logging and admin usernames."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from admins import AdminRegistry
from config import load_settings
from db import JobDatabase
from stats import classify_failure, collect, fmt_secs, format_report, parse_days, recent_failures
from subscription import SubscriptionChecker, SubscriptionSettings

OLD_SCHEMA = """
CREATE TABLE jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, chat_id INTEGER NOT NULL,
    status_message_id INTEGER, file_id TEXT NOT NULL, file_unique_id TEXT,
    file_size_bytes INTEGER NOT NULL, duration_sec REAL NOT NULL, style TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', error_message TEXT, created_at REAL NOT NULL,
    started_at REAL, finished_at REAL, options TEXT, attempts INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE user_prefs (user_id INTEGER PRIMARY KEY, options TEXT NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE user_lang (user_id INTEGER PRIMARY KEY, lang TEXT NOT NULL, updated_at REAL NOT NULL);
"""


def run(coro):
    return asyncio.run(coro)


class DbTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "bot.db"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    async def open(self) -> JobDatabase:
        db = JobDatabase(self.path)
        await db.connect()
        return db


class MigrationTests(DbTestCase):
    def test_old_database_gets_new_tables_and_keeps_its_users(self) -> None:
        now = time.time()
        raw = sqlite3.connect(self.path)
        raw.executescript(OLD_SCHEMA)
        raw.execute(
            "INSERT INTO jobs (user_id, chat_id, file_id, file_size_bytes, duration_sec, style, status, "
            "created_at) VALUES (1, 1, 'f', 10, 5, 'reels_dynamic', 'done', ?);", (now - 40 * 86400,)
        )
        raw.execute("INSERT INTO user_lang VALUES (2, 'ru', ?);", (now - 2 * 86400,))
        raw.execute("INSERT INTO user_prefs VALUES (1, '{}', ?);", (now - 86400,))
        raw.commit()
        raw.close()

        async def go() -> None:
            db = await self.open()
            rows = await db.fetch_all("SELECT user_id, first_seen, last_seen FROM users ORDER BY user_id;")
            self.assertEqual([r["user_id"] for r in rows], [1, 2])
            self.assertAlmostEqual(rows[0]["first_seen"], now - 40 * 86400, delta=1)
            self.assertAlmostEqual(rows[0]["last_seen"], now - 86400, delta=1)
            cols = {r["name"] for r in await db.fetch_all("PRAGMA table_info(jobs);")}
            self.assertTrue({"media_kind", "fail_stage"} <= cols)
            await db.close()
            # A second start must not fill users again or fail.
            db = await self.open()
            await db.touch_user(3)
            await db.close()
            db = await self.open()
            rows = await db.fetch_all("SELECT COUNT(*) AS n FROM users;")
            self.assertEqual(rows[0]["n"], 3)
            await db.close()

        run(go())

    def test_touch_user_keeps_first_seen(self) -> None:
        async def go() -> None:
            db = await self.open()
            await db.touch_user(5, now=100.0)
            await db.touch_user(5, now=200.0)
            await db.touch_user(5, now=150.0)
            row = (await db.fetch_all("SELECT first_seen, last_seen FROM users WHERE user_id = 5;"))[0]
            self.assertEqual((row["first_seen"], row["last_seen"]), (100.0, 200.0))
            await db.close()

        run(go())


class ClassifyTests(unittest.TestCase):
    def test_groups(self) -> None:
        self.assertEqual(classify_failure("cancelled by user"), "cancelled")
        self.assertEqual(classify_failure("Job timed out after 600s.", "render"), "timeout")
        self.assertEqual(classify_failure("stopped the bot on every attempt"), "crash")
        self.assertEqual(classify_failure("RuntimeError: FFmpeg render failed: x"), "render")
        self.assertEqual(classify_failure("TelegramBadRequest: file is too big"), "too_big")
        self.assertEqual(classify_failure("RuntimeError: No video stream found"), "no_video")
        self.assertEqual(classify_failure("KeyError: 'x'", "transcribe"), "transcribe")
        self.assertEqual(classify_failure("boom", "analyze"), "ai")
        self.assertEqual(classify_failure(None, None), "other")

    def test_helpers(self) -> None:
        self.assertEqual(fmt_secs(42), "42 s")
        self.assertEqual(fmt_secs(130), "2 daq 10 s")
        self.assertEqual(parse_days("30"), 30)
        self.assertEqual(parse_days("abc"), 7)
        self.assertEqual(parse_days("9999"), 365)
        self.assertEqual(parse_days(None), 7)


class ReportTests(DbTestCase):
    async def seed(self, db: JobDatabase) -> None:
        opts = json.dumps({"captions": "karaoke", "aspect": "9:16", "language": "uz"})
        jobs = [
            (1, "video", "done", None, None, 30.0),
            (1, "video_note", "failed", "RuntimeError: FFmpeg render failed: rc=1", "render", 5.0),
            (2, "video", "failed", "cancelled by user", None, 20.0),
            (3, "document", "failed", "Job timed out after 600s.", "transcribe", 110.0),
        ]
        for user, kind, status, err, stage, dur in jobs:
            job_id, _ = await db.enqueue_job(
                user_id=user, chat_id=user, file_id="f", file_unique_id=None, file_size_bytes=3 * 1048576,
                duration_sec=dur, style="reels_dynamic", options_json=opts, media_kind=kind,
            )
            if status == "done":
                await db.claim_next_job()
                await db.mark_done(job_id)
            elif err:
                await db.mark_failed(job_id, err, stage)
        for user in (1, 2, 3, 4):
            await db.touch_user(user)
        await db.log_event(1, "cmd", "start")
        await db.log_event(4, "cmd", "start")
        await db.log_event(4, "msg", "text")
        await db.log_event(4, "reject", "too_big")
        await db.log_event(5, "sub_block")
        await db.set_ui_lang(1, "uz")
        # An old event so the "counted from the update" note is not shown.
        await db.log_event(1, "cmd", "help", now=time.time() - 40 * 86400)

    def test_report_numbers(self) -> None:
        async def go() -> None:
            db = await self.open()
            await self.seed(db)
            report = await collect(db, 7)
            self.assertEqual(report.users_total, 4)
            self.assertEqual(report.active["1"], 4)
            self.assertEqual(report.jobs["done"], 1)
            self.assertEqual(report.jobs["failed"], 2)
            self.assertEqual(report.jobs["cancelled"], 1)
            self.assertEqual(report.reasons["render"], 1)
            self.assertEqual(report.reasons["timeout"], 1)
            self.assertEqual(report.kinds["video_note"], 1)
            self.assertEqual(report.commands["/start"], 2)
            self.assertNotIn("/help", report.commands)  # outside the 7 days
            self.assertEqual(report.sub_blocked_users, 1)
            text = format_report(report)
            self.assertIn("Foydalanuvchilar: 4", text)
            self.assertIn("Muvaffaqiyat: 33%", text)
            self.assertIn("Montaj (FFmpeg render) — 1", text)
            self.assertIn("/start 2", text)
            self.assertIn("matn 1", text)
            self.assertIn("juda katta 1", text)
            self.assertIn("krug 1", text)
            self.assertNotIn("yangilanishdan beri", text)
            self.assertLess(len(text), 4000)
            await db.close()

        run(go())

    def test_empty_database(self) -> None:
        async def go() -> None:
            db = await self.open()
            text = format_report(await collect(db, 7))
            self.assertIn("Foydalanuvchilar: 0", text)
            self.assertIn("Xato yo'q", text)
            self.assertIn("yangilanishdan beri", text)
            self.assertIn("Xato bo'lgan video yo'q", await recent_failures(db))
            await db.close()

        run(go())

    def test_recent_failures_skip_cancelled(self) -> None:
        async def go() -> None:
            db = await self.open()
            await self.seed(db)
            text = await recent_failures(db)
            self.assertIn("2 ta xato", text)
            self.assertIn("krug", text)
            self.assertIn("bosqich: render", text)
            self.assertNotIn("cancelled", text)
            await db.close()

        run(go())

    def test_html_is_escaped(self) -> None:
        async def go() -> None:
            db = await self.open()
            job_id, _ = await db.enqueue_job(
                user_id=1, chat_id=1, file_id="f", file_unique_id=None, file_size_bytes=1,
                duration_sec=1, style="<b>x", media_kind="video",
            )
            await db.mark_failed(job_id, "ValueError: <script>&", "render")
            self.assertIn("&lt;script&gt;&amp;", await recent_failures(db))
            self.assertIn("&lt;b&gt;x", format_report(await collect(db, 7)))
            await db.close()

        run(go())


class AdminTests(DbTestCase):
    def test_username_is_pinned_to_first_account(self) -> None:
        async def go() -> None:
            db = await self.open()
            ids: set[int] = {111}
            reg = AdminRegistry(ids, ["@KhissabCom"], db.pin_admin, await db.get_pinned_admins())
            self.assertTrue(await reg.check(111, None))
            self.assertFalse(await reg.check(222, "someone"))
            self.assertTrue(await reg.check(333, "khissabcom"))
            self.assertIn(333, ids)
            self.assertFalse(await reg.check(444, "KHISSABCOM"))  # username passed to someone else
            self.assertTrue(await reg.check(333, "new_name"))  # same account, renamed
            await db.close()

            db = await self.open()  # after a restart the pinned id is an admin straight away
            ids2: set[int] = set()
            AdminRegistry(ids2, ["khissabcom"], db.pin_admin, await db.get_pinned_admins())
            self.assertEqual(ids2, {333})
            ids3: set[int] = set()  # username removed from .env: no longer an admin
            AdminRegistry(ids3, [], db.pin_admin, await db.get_pinned_admins())
            self.assertEqual(ids3, set())
            await db.close()

        run(go())

    def test_subscription_sees_admins_added_later(self) -> None:
        ids: set[int] = set()

        async def fetch(_channel, _user):
            return ("left", None)

        checker = SubscriptionChecker(SubscriptionSettings(channel="@c"), fetch, exempt_ids=ids)
        self.assertFalse(run(checker.is_allowed(9)))
        ids.add(9)
        self.assertTrue(run(checker.is_allowed(9)))

    def test_config_default_and_override(self) -> None:
        env = {"BOT_TOKEN": "x"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(load_settings().admin_usernames, frozenset({"khissabcom", "khissab"}))
            self.assertEqual(load_settings().stats_daily_hour, -1)
        with mock.patch.dict(os.environ, {**env, "ADMIN_USERNAMES": "@A, b", "STATS_DAILY_HOUR": "21"}, clear=True):
            s = load_settings()
            self.assertEqual(s.admin_usernames, frozenset({"a", "b"}))
            self.assertEqual(s.stats_daily_hour, 21)
        with mock.patch.dict(os.environ, {**env, "ADMIN_USERNAMES": ""}, clear=True):
            self.assertEqual(load_settings().admin_usernames, frozenset())


class ActivityTests(DbTestCase):
    def test_middleware_logs_types_not_content(self) -> None:
        import bot

        async def go() -> None:
            db = await self.open()
            ids: set[int] = set()
            reg = AdminRegistry(ids, ["khissabcom"], db.pin_admin, {})
            mw = bot.ActivityMiddleware(db, reg)
            calls = []

            async def handler(event, data):
                calls.append(event)
                return "ok"

            def msg(**kw):
                base = dict(from_user=SimpleNamespace(id=7, is_bot=False, username="khissabcom"),
                            text=None, video=None, video_note=None, document=None, content_type="text")
                base.update(kw)
                return SimpleNamespace(**base)

            self.assertEqual(await mw(handler, msg(text="/stats@editor_bot 30"), {}), "ok")
            await mw(handler, msg(text="secret words here"), {})
            await mw(handler, msg(content_type="photo"), {})
            await mw(handler, msg(video=object(), content_type="video"), {})
            self.assertEqual(len(calls), 4)
            self.assertIn(7, ids)
            rows = await db.fetch_all("SELECT kind, detail FROM events ORDER BY id;")
            self.assertEqual([(r["kind"], r["detail"]) for r in rows],
                             [("cmd", "stats"), ("msg", "text"), ("msg", "photo")])
            users = await db.fetch_all("SELECT COUNT(*) AS n FROM users;")
            self.assertEqual(users[0]["n"], 1)

            # A database error must never stop the message from being handled.
            await db.close()
            self.assertEqual(await mw(handler, msg(text="/start"), {}), "ok")

        run(go())

    def test_admin_commands_stay_silent_for_others(self) -> None:
        import bot

        answers = []

        class Msg:
            def __init__(self, uid):
                self.from_user = SimpleNamespace(id=uid)

            async def answer(self, *a, **k):  # must never be called for a non-admin
                answers.append(a)

        self.assertTrue(bot.is_admin_message(Msg(1), {1}))
        self.assertFalse(bot.is_admin_message(Msg(2), {1}))
        self.assertFalse(bot.is_admin_message(SimpleNamespace(from_user=None), {1}))
        self.assertFalse(bot.is_admin_message(Msg(2), set()))
        self.assertEqual(answers, [])

    def test_helpers(self) -> None:
        import bot

        self.assertEqual(bot.command_name("/Start"), "start")
        self.assertEqual(bot.command_name("/stats@my_bot 30"), "stats")
        self.assertIsNone(bot.command_name("hello /start"))
        wait = bot.seconds_until_hour(21, now=time.mktime((2026, 12, 15, 20, 30, 0, 0, 0, -1)))
        self.assertAlmostEqual(wait, 1800, delta=1)
        wait = bot.seconds_until_hour(21, now=time.mktime((2026, 12, 15, 21, 30, 0, 0, 0, -1)))
        self.assertAlmostEqual(wait, 23.5 * 3600, delta=3601)


if __name__ == "__main__":
    unittest.main()
