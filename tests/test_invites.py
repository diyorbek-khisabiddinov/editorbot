"""Tests for the admin /invites leaderboard: friends who came, what they made, bonus given."""

from __future__ import annotations

import asyncio
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

import retention
from db import JobDatabase
from menu import ADMIN_COMMANDS, menu_commands
from retention import RetentionSettings, reward_inviter
from stats import INVITES_MAX, collect_invites, format_invites, parse_invites_args

DAY = 86400.0


def run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[tuple] = []

    async def send_message(self, chat_id, text, **kw):  # type: ignore[no-untyped-def]
        self.sent.append((chat_id, text))
        return SimpleNamespace(message_id=len(self.sent))


class InvitesTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "bot.db"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    async def open(self) -> JobDatabase:
        db = JobDatabase(self.path)
        await db.connect()
        return db

    async def job(self, db: JobDatabase, uid: int, status: str = "done", style: str = "reels_dynamic",
                  created: float | None = None, error: str | None = None) -> int:
        job_id, _ = await db.enqueue_job(
            user_id=uid, chat_id=uid, file_id=f"f{uid}", file_unique_id=None,
            file_size_bytes=1000, duration_sec=30.0, style=style, media_kind="video",
        )
        conn = db._require_conn()
        await conn.execute(
            "UPDATE jobs SET status = ?, error_message = ?, created_at = COALESCE(?, created_at) WHERE id = ?;",
            (status, error, created, job_id),
        )
        await conn.commit()
        return job_id

    async def invite(self, db: JobDatabase, rs: RetentionSettings, friend: int, inviter: int,
                     username: str | None = None) -> None:
        """A brand-new friend opens the inviter's link (as /start r<id> does)."""
        await db.touch_user(friend, time.time())
        if username:
            await db.set_user_profile(friend, username=username, first_name=None, last_name=None)
        self.assertTrue(await db.set_referrer(friend, inviter))
        await retention.welcome_invited(db, rs, friend)

    async def finish_first_video(self, db: JobDatabase, bot: FakeBot, rs: RetentionSettings, friend: int) -> None:
        await self.job(db, friend)
        await reward_inviter(db, bot, rs, friend)


class LeaderboardTests(InvitesTestCase):
    def test_counts_match_what_really_happened(self) -> None:
        async def go() -> None:
            db = await self.open()
            rs = RetentionSettings(referral_bonus=3, max_bonus=30)
            bot = FakeBot()
            now = time.time()
            await db.touch_user(100, now - 50 * DAY)
            await db.set_user_profile(100, username="ali", first_name="Ali", last_name=None)
            await db.touch_user(200, now - 40 * DAY)
            await db.set_user_profile(200, username=None, first_name="Vali", last_name="Karimov")
            await db.touch_user(300, now - 40 * DAY)  # invited nobody

            # Ali: 3 friends come. Friend 1 makes 2 videos (+1 preview, +1 failed), friend 2 only a
            # failed and a cancelled one, friend 3 nothing yet.
            for friend in (1, 2, 3):
                await self.invite(db, rs, friend, 100)
            await self.finish_first_video(db, bot, rs, 1)
            await self.job(db, 1)
            await self.job(db, 1, style="preview")
            await self.job(db, 1, status="failed", error="FFmpeg render failed")
            await self.job(db, 2, status="failed", error="FFmpeg render failed")
            await self.job(db, 2, status="failed", error="cancelled by user")
            # Vali: 1 friend with 1 video.
            await self.invite(db, rs, 4, 200)
            await self.finish_first_video(db, bot, rs, 4)

            r = await collect_invites(db, parse_invites_args(None))
            self.assertEqual((r.joined, r.made_video, r.videos, r.inviters), (4, 2, 3, 2))
            self.assertEqual(r.bonus_to_inviters, 6)  # Ali 3 (only friend 1 finished), Vali 3
            self.assertEqual(r.bonus_to_friends, 12)  # every friend got 3 on arrival
            self.assertEqual(r.total_users, 7)
            first, second = r.rows
            self.assertEqual(
                (first.user_id, first.label, first.joined, first.made_video, first.videos, first.bonus_earned),
                (100, "@ali", 3, 1, 2, 3),
            )
            self.assertEqual(
                (second.user_id, second.label, second.joined, second.made_video, second.videos,
                 second.bonus_earned, second.bonus_left),
                (200, "Vali Karimov", 1, 1, 1, 3, 3),
            )
            # Spending a bonus video does not change what was earned, only what is left.
            self.assertEqual(await db.spend_bonus_video(100), 2)
            r = await collect_invites(db, parse_invites_args(None))
            self.assertEqual((r.rows[0].bonus_earned, r.rows[0].bonus_left), (3, 2))
            # Same "finished video" count as /stats: done, previews not counted.
            done = await db.fetch_all(
                "SELECT COUNT(*) AS n FROM jobs WHERE status = 'done' AND style != 'preview' "
                "AND user_id IN (1, 2, 3, 4);"
            )
            self.assertEqual(int(done[0]["n"]), r.videos)

            text = "\n".join(format_invites(r))
            self.assertIn("🥇 <b>@ali</b>", text)
            self.assertIn("👥 3 keldi", text)
            self.assertIn("+3 bonus oldi, 2 qoldi", text)
            self.assertIn("Taklif bilan kelganlar: <b>4</b> (57% foydalanuvchilar)", text)
            self.assertNotIn("300", text)
            await db.close()

        run(go())

    def test_bonus_counts_only_what_the_cap_allowed(self) -> None:
        async def go() -> None:
            db = await self.open()
            rs = RetentionSettings(referral_bonus=3, max_bonus=7)
            bot = FakeBot()
            await db.touch_user(100, time.time() - 50 * DAY)
            for friend in (1, 2, 3, 4):
                await self.invite(db, rs, friend, 100)
                await self.finish_first_video(db, bot, rs, friend)
            r = await collect_invites(db, parse_invites_args(None))
            self.assertEqual(r.rows[0].bonus_earned, 7)  # 3 + 3 + 1, then the cap
            self.assertEqual(r.rows[0].joined, 4)
            self.assertEqual(r.bonus_to_friends, 12)
            # Bonuses off: friends still count, no bonus.
            await self.invite(db, RetentionSettings(referral_bonus=0), 5, 100)
            await self.job(db, 5)
            await reward_inviter(db, bot, RetentionSettings(referral_bonus=0), 5)
            r = await collect_invites(db, parse_invites_args(None))
            self.assertEqual((r.rows[0].joined, r.rows[0].made_video, r.rows[0].videos), (5, 5, 5))
            self.assertEqual((r.rows[0].bonus_earned, r.bonus_to_friends), (7, 12))
            await db.close()

        run(go())

    def test_period_and_top(self) -> None:
        async def go() -> None:
            db = await self.open()
            rs = RetentionSettings()
            bot = FakeBot()
            now = time.time()
            for inviter in (100, 200, 300):
                await db.touch_user(inviter, now - 90 * DAY)
            await self.invite(db, rs, 1, 100)
            await self.finish_first_video(db, bot, rs, 1)
            await self.invite(db, rs, 2, 100)
            await self.invite(db, rs, 3, 200)
            # An older invite: friend 4 came 40 days ago and made a video then.
            await self.invite(db, rs, 4, 300)
            await self.finish_first_video(db, bot, rs, 4)
            conn = db._require_conn()
            old = now - 40 * DAY
            await conn.execute("UPDATE users SET first_seen = ?, referred_at = ? WHERE user_id = 4;", (old, old))
            await conn.execute("UPDATE jobs SET created_at = ? WHERE user_id = 4;", (old,))
            await conn.execute("UPDATE referral_bonuses SET ts = ? WHERE user_id = 300 OR user_id = 4;", (old,))
            await conn.commit()

            all_time = await collect_invites(db, parse_invites_args(None))
            self.assertEqual((all_time.joined, all_time.videos, all_time.bonus_to_inviters), (4, 2, 6))
            month = await collect_invites(db, parse_invites_args("30"))
            self.assertEqual((month.joined, month.videos, month.bonus_to_inviters), (3, 1, 3))
            self.assertEqual(month.bonus_to_friends, 9)
            self.assertEqual([row.user_id for row in month.rows], [100, 200])
            text = "\n".join(format_invites(month))
            self.assertIn("oxirgi 30 kun", text)
            self.assertNotIn("foydalanuvchilar)", text)
            top1 = await collect_invites(db, parse_invites_args("top 1"))
            self.assertEqual([row.user_id for row in top1.rows], [100])
            self.assertEqual(top1.joined, 4)  # totals still count everyone
            await db.close()

        run(go())

    def test_old_starter_counts_when_the_invite_was_accepted(self) -> None:
        async def go() -> None:
            db = await self.open()
            rs = RetentionSettings()
            now = time.time()
            await db.touch_user(100, now - 90 * DAY)
            await db.touch_user(5, now - 60 * DAY)  # pressed /start 60 days ago, never sent a video
            self.assertTrue(await db.set_referrer(5, 100))
            await retention.welcome_invited(db, rs, 5)
            month = await collect_invites(db, parse_invites_args("30"))
            self.assertEqual((month.joined, month.bonus_to_friends), (1, 3))
            self.assertEqual([row.user_id for row in month.rows], [100])
            await db.close()

        run(go())

    def test_empty(self) -> None:
        async def go() -> None:
            db = await self.open()
            r = await collect_invites(db, parse_invites_args(None))
            self.assertEqual((r.joined, r.rows), (0, []))
            self.assertIn("Hali hech kim", format_invites(r)[0])
            await db.close()

        run(go())

    def test_long_list_is_split_under_the_telegram_limit(self) -> None:
        async def go() -> None:
            db = await self.open()
            rs = RetentionSettings()
            for inviter in range(1000, 1100):
                await db.touch_user(inviter, time.time() - 9 * DAY)
                await db.set_user_profile(inviter, username=f"user_{inviter}_long_name", first_name="A", last_name="B")
                await self.invite(db, rs, inviter + 5000, inviter)
            r = await collect_invites(db, parse_invites_args("top 100"))
            msgs = format_invites(r)
            self.assertGreater(len(msgs), 1)
            self.assertTrue(all(len(m) < 4096 for m in msgs))
            self.assertEqual(sum(m.count("keldi") for m in msgs), 100)
            await db.close()

        run(go())


class ArgsAndMenuTests(unittest.TestCase):
    def test_args(self) -> None:
        self.assertEqual((parse_invites_args(None).days, parse_invites_args(None).limit), (None, 20))
        self.assertEqual(parse_invites_args("30").days, 30)
        q = parse_invites_args("7 top 10")
        self.assertEqual((q.days, q.limit), (7, 10))
        self.assertEqual(parse_invites_args("top 9999").limit, INVITES_MAX)
        self.assertEqual(parse_invites_args("999").days, 365)

    def test_admin_menu_only(self) -> None:
        self.assertIn("invites", ADMIN_COMMANDS)
        self.assertNotIn("invites", [c.command for c in menu_commands("uz")])
        admin = {c.command: c.description for c in menu_commands("uz", admin=True)}
        self.assertEqual(admin["invites"], "Takliflar reytingi")


class BackfillTests(InvitesTestCase):
    def test_bonuses_given_before_the_update_are_counted(self) -> None:
        """An older database has no referral_bonuses table; its bonus events fill it once."""
        async def setup() -> None:
            db = await self.open()
            rs = RetentionSettings()
            bot = FakeBot()
            await db.touch_user(100, time.time() - 9 * DAY)
            await self.invite(db, rs, 1, 100)
            await self.finish_first_video(db, bot, rs, 1)
            await self.invite(db, rs, 2, 100)
            await db.close()

        run(setup())
        raw = sqlite3.connect(self.path)
        raw.execute("DROP TABLE referral_bonuses;")  # as before this update
        raw.commit()
        raw.close()

        async def go() -> None:
            db = await self.open()
            r = await collect_invites(db, parse_invites_args(None))
            self.assertEqual((r.rows[0].joined, r.rows[0].made_video, r.rows[0].bonus_earned), (2, 1, 3))
            self.assertEqual(r.bonus_to_friends, 6)
            rows = await db.fetch_all("SELECT other_id FROM referral_bonuses WHERE kind = 'welcome' ORDER BY id;")
            self.assertEqual([int(x["other_id"]) for x in rows], [100, 100])
            await db.close()
            # Opening again does not copy the events twice.
            db = await self.open()
            r = await collect_invites(db, parse_invites_args(None))
            self.assertEqual((r.rows[0].bonus_earned, r.bonus_to_friends), (3, 6))
            await db.close()

        run(go())


if __name__ == "__main__":
    unittest.main()
