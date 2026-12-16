"""Tests for the admin /users list: stored usernames and names, migration, search, paging."""

from __future__ import annotations

import asyncio
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from admins import AdminRegistry
from db import JobDatabase
from stats import (
    USERS_MAX,
    collect,
    format_report,
    format_users,
    list_users,
    parse_users_args,
    user_label,
)

USERS_V1 = """
CREATE TABLE jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, chat_id INTEGER NOT NULL,
    status_message_id INTEGER, file_id TEXT NOT NULL, file_unique_id TEXT,
    file_size_bytes INTEGER NOT NULL, duration_sec REAL NOT NULL, style TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', error_message TEXT, created_at REAL NOT NULL,
    started_at REAL, finished_at REAL, options TEXT, attempts INTEGER NOT NULL DEFAULT 0,
    media_kind TEXT, fail_stage TEXT
);
CREATE TABLE users (user_id INTEGER PRIMARY KEY, first_seen REAL NOT NULL, last_seen REAL NOT NULL);
"""


def run(coro):
    return asyncio.run(coro)


class UsersTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "bot.db"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    async def open(self) -> JobDatabase:
        db = JobDatabase(self.path)
        await db.connect()
        return db

    async def add_job(self, db: JobDatabase, user_id: int, status: str = "done",
                      error: str | None = None, created: float | None = None) -> None:
        job_id, _ = await db.enqueue_job(
            user_id=user_id, chat_id=user_id, file_id="f", file_unique_id=None,
            file_size_bytes=10, duration_sec=5.0, style="reels_dynamic",
        )
        await db.fetch_all("SELECT 1;")
        conn = db._require_conn()
        await conn.execute(
            "UPDATE jobs SET status = ?, error_message = ?, created_at = COALESCE(?, created_at) "
            "WHERE id = ?;", (status, error, created, job_id),
        )
        await conn.commit()


class MigrationTests(UsersTestCase):
    def test_old_users_table_gets_name_columns_and_keeps_rows(self) -> None:
        now = time.time()
        raw = sqlite3.connect(self.path)
        raw.executescript(USERS_V1)
        raw.execute("INSERT INTO users VALUES (5, ?, ?);", (now - 100, now - 50))
        raw.commit()
        raw.close()

        async def go() -> None:
            db = await self.open()
            cols = {r["name"] for r in await db.fetch_all("PRAGMA table_info(users);")}
            self.assertTrue({"username", "first_name", "last_name", "profile_checked"} <= cols)
            rows = await db.fetch_all("SELECT user_id, username FROM users;")
            self.assertEqual([(r["user_id"], r["username"]) for r in rows], [(5, None)])
            await db.close()
            db = await self.open()  # second start must not fail
            await db.close()

        run(go())


class ProfileTests(UsersTestCase):
    def test_touch_user_stores_and_updates_names(self) -> None:
        async def go() -> None:
            db = await self.open()
            await db.touch_user(1, 100.0, username="ali_v", first_name="Ali", last_name=" Valiyev ",
                                update_profile=True)
            await db.touch_user(1, 200.0)  # plain touch keeps names
            rows = await db.fetch_all("SELECT * FROM users;")
            r = rows[0]
            self.assertEqual((r["username"], r["first_name"], r["last_name"]), ("ali_v", "Ali", "Valiyev"))
            self.assertEqual((r["first_seen"], r["last_seen"]), (100.0, 200.0))
            # Username removed in Telegram: it goes away here too.
            await db.touch_user(1, 300.0, username=None, first_name="Ali", last_name=None,
                                update_profile=True)
            r = (await db.fetch_all("SELECT * FROM users;"))[0]
            self.assertIsNone(r["username"])
            self.assertIsNone(r["last_name"])
            self.assertEqual(r["last_seen"], 300.0)
            # An older timestamp never moves last_seen back.
            await db.touch_user(1, 250.0, username="x", update_profile=True)
            r = (await db.fetch_all("SELECT * FROM users;"))[0]
            self.assertEqual(r["last_seen"], 300.0)
            await db.close()

        run(go())

    def test_middleware_saves_username_and_name(self) -> None:
        import bot

        async def go() -> None:
            db = await self.open()
            reg = AdminRegistry(set(), [], db.pin_admin, {})
            mw = bot.ActivityMiddleware(db, reg)

            async def handler(event, data):
                return "ok"

            user = SimpleNamespace(id=9, is_bot=False, username="dilnoza", first_name="Dilnoza",
                                   last_name="K")
            event = SimpleNamespace(from_user=user, text="/start", video=None, video_note=None,
                                    document=None, content_type="text")
            self.assertEqual(await mw(handler, event, {}), "ok")
            r = (await db.fetch_all("SELECT * FROM users WHERE user_id = 9;"))[0]
            self.assertEqual((r["username"], r["first_name"], r["last_name"]), ("dilnoza", "Dilnoza", "K"))
            await db.close()

        run(go())

    def test_fill_missing_profiles_asks_telegram_once(self) -> None:
        import bot

        class FakeBot:
            def __init__(self) -> None:
                self.calls: list[int] = []

            async def get_chat(self, chat_id):
                self.calls.append(chat_id)
                if chat_id == 2:
                    raise RuntimeError("bot was blocked by the user")
                return SimpleNamespace(username="old_user", first_name="Old", last_name=None)

        async def go() -> None:
            db = await self.open()
            await db.touch_user(1)
            await db.touch_user(2)
            await db.touch_user(3, username="known", update_profile=True)
            fake = FakeBot()
            rows = await list_users(db, parse_users_args(None))
            self.assertEqual(await bot.fill_missing_profiles(db, fake, rows), 1)
            self.assertEqual(sorted(fake.calls), [1, 2])
            r1 = (await db.fetch_all("SELECT username FROM users WHERE user_id = 1;"))[0]
            self.assertEqual(r1["username"], "old_user")
            # Blocked user is not asked again on the next /users.
            rows = await list_users(db, parse_users_args(None))
            self.assertEqual(await bot.fill_missing_profiles(db, fake, rows), 0)
            self.assertEqual(sorted(fake.calls), [1, 2])
            await db.close()

        run(go())


class ListTests(UsersTestCase):
    def test_parse_args(self) -> None:
        q = parse_users_args(None)
        self.assertEqual((q.limit, q.order, q.search), (20, "recent", None))
        self.assertEqual(parse_users_args("50").limit, 50)
        self.assertEqual(parse_users_args("999").limit, USERS_MAX)
        self.assertEqual(parse_users_args("top 10").order, "top")
        self.assertEqual(parse_users_args("yangi").order, "new")
        self.assertEqual(parse_users_args("@Ali_V").search, "Ali_V")
        self.assertEqual(parse_users_args("123456789").search, "123456789")

    def test_list_orders_counts_and_search(self) -> None:
        async def go() -> None:
            db = await self.open()
            await db.touch_user(1, 100.0, username="ali", first_name="Ali", update_profile=True)
            await db.touch_user(2, 300.0, first_name="Bobur", last_name="Karimov", update_profile=True)
            await db.touch_user(3, 200.0)
            for _ in range(3):
                await self.add_job(db, 1)
            await self.add_job(db, 1, status="failed", error="FFmpeg render failed")
            await self.add_job(db, 1, status="failed", error="cancelled by user")
            await self.add_job(db, 2)

            rows = await list_users(db, parse_users_args(None))
            self.assertEqual([r["user_id"] for r in rows], [2, 3, 1])  # last seen first
            rows = await list_users(db, parse_users_args("top"))
            self.assertEqual(rows[0]["user_id"], 1)
            self.assertEqual((rows[0]["videos"], rows[0]["done"]), (4, 3))  # cancelled not counted
            rows = await list_users(db, parse_users_args("new"))
            self.assertEqual(rows[0]["user_id"], 2)
            rows = await list_users(db, parse_users_args("karim"))
            self.assertEqual([r["user_id"] for r in rows], [2])
            rows = await list_users(db, parse_users_args("bobur karimov"))
            self.assertEqual([r["user_id"] for r in rows], [2])
            rows = await list_users(db, parse_users_args("@ALI"))
            self.assertEqual([r["user_id"] for r in rows], [1])
            rows = await list_users(db, parse_users_args("2"))
            self.assertEqual(len(rows), 2)
            rows = await list_users(db, parse_users_args("1"))  # small number = how many to show
            self.assertEqual([r["user_id"] for r in rows], [2])
            await db.close()

        run(go())

    def test_format_labels_escape_and_split(self) -> None:
        async def go() -> None:
            db = await self.open()
            await db.touch_user(1, username="ali", first_name="Ali", update_profile=True)
            await db.touch_user(2, first_name="<b>Hack</b>", update_profile=True)
            await db.touch_user(3)
            for uid in range(10, 260):
                await db.touch_user(uid, username=f"user_{uid}", first_name="Ism " * 8,
                                    update_profile=True)
            rows = await list_users(db, parse_users_args("200"))
            msgs = format_users(rows, parse_users_args("200"), 253)
            self.assertGreater(len(msgs), 1)
            self.assertTrue(all(len(m) < 4096 for m in msgs))
            joined = "\n".join(msgs)
            self.assertEqual(joined.count("<code>"), 200)
            self.assertIn("/users top", msgs[-1])

            labels = {r["user_id"]: user_label(r) for r in await db.fetch_all(
                "SELECT * FROM users WHERE user_id IN (1, 2, 3);")}
            self.assertEqual(labels[1], "@ali")
            self.assertEqual(labels[2], "&lt;b&gt;Hack&lt;/b&gt;")
            self.assertEqual(labels[3], "id 3")
            empty = format_users([], parse_users_args("nobody"), 253)
            self.assertIn("topilmadi", empty[0])
            await db.close()

        run(go())

    def test_stats_shows_top_users(self) -> None:
        async def go() -> None:
            db = await self.open()
            await db.touch_user(1, username="ali", update_profile=True)
            await db.touch_user(2)
            await self.add_job(db, 1)
            await self.add_job(db, 1)
            await self.add_job(db, 2)
            await self.add_job(db, 2, created=time.time() - 30 * 86400)  # outside the 7 days
            report = await collect(db, 7)
            self.assertEqual(report.top_users, [("@ali", 2), ("id 2", 1)])
            text = format_report(report)
            self.assertIn("@ali 2", text)
            self.assertIn("/users", text)
            await db.close()

        run(go())


if __name__ == "__main__":
    unittest.main()
