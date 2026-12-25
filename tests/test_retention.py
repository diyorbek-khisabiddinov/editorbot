"""Tests for bringing people back: reminders, opt-out, invites with bonus videos, broadcasts."""

from __future__ import annotations

import asyncio
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import quote

from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter

import retention
from db import JobDatabase
from i18n import LANGS, t
from retention import (
    OFF_CALLBACK,
    RetentionSettings,
    after_video_keyboard,
    invite_link,
    parse_referral,
    parse_retention_settings,
    reward_inviter,
    run_broadcast,
    send_reminders,
)
from stats import collect, format_report

DAY = 86400.0
NOW = time.mktime((2026, 12, 17, 12, 0, 0, 0, 0, -1))  # noon: inside the default 10-20 window


def run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


async def no_sleep(_sec: float) -> None:
    return None


class FakeBot:
    """Records what the bot sends; some users can be set to have blocked it."""

    def __init__(self, blocked: set[int] | None = None, retry_for: set[int] | None = None) -> None:
        self.sent: list[tuple] = []
        self.copied: list[tuple] = []
        self.blocked = blocked or set()
        self.retry_for = retry_for or set()

    async def send_message(self, chat_id, text, **kw):  # type: ignore[no-untyped-def]
        if chat_id in self.blocked:
            raise TelegramForbiddenError(None, "Forbidden: bot was blocked by the user")
        if chat_id in self.retry_for:
            self.retry_for.discard(chat_id)
            raise TelegramRetryAfter(None, "Too Many Requests", retry_after=1)
        self.sent.append((chat_id, text, kw))
        return SimpleNamespace(message_id=len(self.sent))

    async def copy_message(self, chat_id, from_chat_id, message_id, **kw):  # type: ignore[no-untyped-def]
        if chat_id in self.blocked:
            raise TelegramForbiddenError(None, "Forbidden: bot was blocked by the user")
        self.copied.append((chat_id, from_chat_id, message_id, kw))

    async def get_me(self):  # type: ignore[no-untyped-def]
        return SimpleNamespace(username="editor_test_bot")


class RetentionTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "bot.db"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    async def open(self) -> JobDatabase:
        db = JobDatabase(self.path)
        await db.connect()
        return db

    async def user(self, db: JobDatabase, uid: int, first: float, last: float | None = None) -> None:
        await db.touch_user(uid, first)
        if last is not None and last != first:
            await db.touch_user(uid, last)

    async def job(self, db: JobDatabase, uid: int, created: float, status: str = "done") -> int:
        job_id, _ = await db.enqueue_job(
            user_id=uid, chat_id=uid, file_id=f"file{uid}", file_unique_id=f"u{uid}",
            file_size_bytes=1000, duration_sec=30.0, style="reels_dynamic", media_kind="video",
        )
        conn = sqlite3.connect(self.path)
        conn.execute("UPDATE jobs SET created_at = ?, status = ? WHERE id = ?;", (created, status, job_id))
        conn.commit()
        conn.close()
        return job_id


class SettingsTests(unittest.TestCase):
    def test_defaults(self) -> None:
        rs = parse_retention_settings({})
        self.assertEqual(rs, RetentionSettings())
        self.assertTrue(rs.reminders)
        self.assertEqual((rs.idle_days, rs.gap_days, rs.max_unanswered, rs.hours, rs.referral_bonus),
                         (7.0, 14.0, 3, (10, 20), 3))
        self.assertEqual(rs.max_bonus, 30)

    def test_env(self) -> None:
        rs = parse_retention_settings({
            "REMINDERS": "0", "REMINDER_IDLE_DAYS": "10", "REMINDER_GAP_DAYS": "30", "REMINDER_MAX": "1",
            "REMINDER_HOURS": "9-21", "REFERRAL_BONUS": "5", "AFTER_VIDEO_BUTTONS": "off",
            "REMINDER_BATCH": "junk",
        })
        self.assertFalse(rs.reminders)
        self.assertEqual((rs.idle_days, rs.gap_days, rs.max_unanswered, rs.hours, rs.referral_bonus),
                         (10.0, 30.0, 1, (9, 21), 5))
        self.assertFalse(rs.after_video_buttons)
        self.assertEqual(rs.batch, 30)
        for bad in ("21-9", "25-26", "x", "10"):
            self.assertEqual(parse_retention_settings({"REMINDER_HOURS": bad}).hours, (10, 20))
        self.assertIsNone(rs.utc_offset)
        self.assertEqual(parse_retention_settings({"REMINDER_UTC_OFFSET": "5"}).utc_offset, 5.0)
        self.assertEqual(parse_retention_settings({"REMINDER_UTC_OFFSET": "UTC+5:00"}).utc_offset, None)
        self.assertEqual(parse_retention_settings({"REMINDER_UTC_OFFSET": "+5.5"}).utc_offset, 5.5)
        self.assertIsNone(parse_retention_settings({"REMINDER_UTC_OFFSET": "99"}).utc_offset)

    def test_share_text_tempts_in_every_language(self) -> None:
        rs = RetentionSettings()
        words = {"uz": ("BEPUL", "Ulgur", "montaj qil"), "ru": ("БЕСПЛАТН", "Успей", "смонтируй"),
                 "kk": ("ТЕГІН", "Үлгер", "монтаждат"), "en": ("FREE", "Hurry", "edited")}
        for lang in LANGS:
            text = retention.share_text(rs, lang)
            self.assertIn("3", text)
            for word in words[lang]:
                self.assertIn(word, text)
            self.assertNotIn("3", retention.share_text(RetentionSettings(referral_bonus=0), lang))
        self.assertIn("5", retention.share_text(RetentionSettings(referral_bonus=5), "uz"))

    def test_referral_bonus_env(self) -> None:
        self.assertEqual(parse_retention_settings({"REFERRAL_BONUS": "0"}).referral_bonus, 0)
        self.assertEqual(parse_retention_settings({"REFERRAL_BONUS": "junk"}).referral_bonus, 3)
        self.assertEqual(parse_retention_settings({"REFERRAL_BONUS": "-4"}).referral_bonus, 0)
        rs = parse_retention_settings({"REFERRAL_BONUS": "50", "REFERRAL_MAX_BONUS": "10"})
        self.assertEqual((rs.referral_bonus, rs.max_bonus), (10, 10))  # never more than the ceiling
        self.assertEqual(retention.invite_hint(RetentionSettings(referral_bonus=0), "uz"), "")
        for lang in LANGS:
            self.assertIn("+3", retention.invite_hint(RetentionSettings(), lang))
            self.assertIn("/invite", retention.invite_hint(RetentionSettings(), lang))

    def test_hours_window_with_utc_offset(self) -> None:
        noon_utc = 1797681600.0  # 2026-12-19 12:00 UTC
        self.assertEqual(time.gmtime(noon_utc).tm_hour, 12)
        self.assertTrue(retention.in_hours((10, 20), noon_utc, 0))
        self.assertTrue(retention.in_hours((10, 20), noon_utc, 5))  # 17:00 in Tashkent
        self.assertFalse(retention.in_hours((10, 20), noon_utc, 9))  # 21:00
        self.assertFalse(retention.in_hours((10, 20), noon_utc, -3))  # 09:00

    def test_config_loads_it(self) -> None:
        import os

        from config import load_settings

        old = dict(os.environ)
        try:
            os.environ["REFERRAL_BONUS"] = "3"
            os.environ["USER_HOURLY_LIMIT"] = "10"
            settings = load_settings(env_file=None, require_token=False)
            self.assertEqual(settings.retention.referral_bonus, 3)
            # Free edits: 2 a calendar day by default, no hourly limit; USER_HOURLY_LIMIT is ignored.
            os.environ.pop("FREE_VIDEOS_PER_DAY", None)
            settings = load_settings(env_file=None, require_token=False)
            self.assertEqual((settings.user_hourly_limit, settings.user_daily_limit), (0, 2))
            os.environ["FREE_VIDEOS_PER_DAY"] = "3"
            self.assertEqual(load_settings(env_file=None, require_token=False).user_daily_limit, 3)
            self.assertEqual(settings.free_day_utc_offset, 5.0)
        finally:
            os.environ.clear()
            os.environ.update(old)

    def test_referral_payload(self) -> None:
        self.assertEqual(parse_referral("r12345"), 12345)
        self.assertEqual(parse_referral(" r7 "), 7)
        for bad in (None, "", "r", "rabc", "x123", "r1234567890123456", "reels_dynamic"):
            self.assertIsNone(parse_referral(bad))
        self.assertEqual(invite_link("my_bot", 42), "https://t.me/my_bot?start=r42")

    def test_texts_and_buttons(self) -> None:
        for lang in LANGS:
            for key in ("rm.first", "rm.idle", "rm.off", "rm.on", "rm.btn_off", "btn.reedit", "btn.invite",
                        "inv.share_plain", "inv.btn_share", "cmd.invite"):
                self.assertTrue(t(lang, key))
            self.assertIn("https://t.me/x", t(lang, "inv.text", bonus=3, link="https://t.me/x", joined=1,
                                              done=0, left=2))
            self.assertIn("5", t(lang, "inv.reward", bonus=3, total=5))
            for key in ("bonus.used", "bonus.start_left"):
                self.assertIn("4", t(lang, key, left=4))
            self.assertIn("3", t(lang, "inv.gift", bonus=3))
            tip = retention.pick_tip(lang, 1, 0, 3, NOW)
            self.assertTrue(tip)
        markup = after_video_keyboard("uz", 123456789)
        datas = [b.callback_data for b in markup.inline_keyboard[0]]
        self.assertEqual(datas, ["re:123456789", "inv"])
        self.assertTrue(all(len(d.encode()) <= 64 for d in datas))
        # No invite tip when invites give no bonus.
        for i in range(10):
            self.assertNotIn("/invite", retention.pick_tip("uz", i, 0, 0, NOW))


class ReminderTests(RetentionTestCase):
    def test_who_gets_a_reminder(self) -> None:
        async def go() -> None:
            db = await self.open()
            await self.user(db, 1, NOW - 2 * DAY)  # came 2 days ago, never edited: first nudge
            await self.user(db, 2, NOW - 3 * 3600)  # came 3 hours ago: too early
            await self.user(db, 3, NOW - 30 * DAY, NOW - 8 * DAY)  # done video, quiet 8 days: idle
            await self.job(db, 3, NOW - 8 * DAY)
            await self.user(db, 4, NOW - 30 * DAY, NOW - 2 * DAY)  # done video, quiet 2 days: no
            await self.job(db, 4, NOW - 2 * DAY)
            await self.user(db, 5, NOW - 200 * DAY, NOW - 120 * DAY)  # quiet 120 days: left alone
            await self.job(db, 5, NOW - 120 * DAY)
            await self.user(db, 6, NOW - 30 * DAY, NOW - 10 * DAY)  # turned reminders off
            await self.job(db, 6, NOW - 10 * DAY)
            await db.set_notify_off(6, True)
            await self.user(db, 7, NOW - 30 * DAY, NOW - 10 * DAY)  # blocked the bot
            await self.job(db, 7, NOW - 10 * DAY)
            await db.mark_blocked(7)
            await self.user(db, 8, NOW - 30 * DAY, NOW - 10 * DAY)  # has a video in the queue
            await self.job(db, 8, NOW - 10 * DAY)
            await self.job(db, 8, NOW - 10 * DAY, status="pending")
            await self.user(db, 9, NOW - 60 * DAY)  # came 60 days ago, never edited: too old for a first nudge
            await self.user(db, 10, NOW - 30 * DAY, NOW - 9 * DAY)  # reminded 3 days ago
            await self.job(db, 10, NOW - 9 * DAY)
            await db.mark_reminded(10, NOW - 3 * DAY)

            rs = RetentionSettings()
            bot = FakeBot()
            counts = await send_reminders(db, bot, rs, now=NOW, sleep=no_sleep)
            self.assertEqual(counts, {"sent": 2, "blocked": 0, "error": 0})
            self.assertEqual(sorted(c[0] for c in bot.sent), [1, 3])
            by_user = {c[0]: c for c in bot.sent}
            self.assertEqual(by_user[1][1], t("uz", "rm.first"))
            self.assertTrue(by_user[3][1].startswith(t("uz", "rm.idle")))
            markup = by_user[3][2]["reply_markup"]
            self.assertEqual(markup.inline_keyboard[0][0].callback_data, OFF_CALLBACK)

            # Right after: nobody is due again (gap), and the first nudge is never repeated.
            again = FakeBot()
            await send_reminders(db, again, rs, now=NOW + 3600, sleep=no_sleep)
            self.assertEqual(again.sent, [])
            later = FakeBot()
            await send_reminders(db, later, rs, now=NOW + 15 * DAY, sleep=no_sleep)
            # Two weeks on: user 3 gets a second one; 4 and 10 are now quiet long enough too.
            self.assertEqual(sorted(c[0] for c in later.sent), [3, 4, 10])

            events = await db.fetch_all("SELECT user_id, detail FROM events WHERE kind = 'remind';")
            self.assertEqual(sorted((r["user_id"], r["detail"]) for r in events),
                             [(1, "first"), (3, "idle"), (3, "idle"), (4, "idle"), (10, "idle")])
            await db.close()

        run(go())

    def test_stops_after_unanswered_reminders_and_starts_again_after_a_return(self) -> None:
        async def go() -> None:
            db = await self.open()
            await self.user(db, 3, NOW - 100 * DAY, NOW - 8 * DAY)
            await self.job(db, 3, NOW - 8 * DAY)
            rs = RetentionSettings(max_unanswered=2, max_idle_days=365)
            sent = []
            for i in range(4):
                bot = FakeBot()
                await send_reminders(db, bot, rs, now=NOW + i * 15 * DAY, sleep=no_sleep)
                sent.append(len(bot.sent))
            self.assertEqual(sent, [1, 1, 0, 0])

            # The user comes back: counted as a comeback once, and reminders may start again later.
            back = NOW + 50 * DAY
            self.assertFalse(await db.note_return(3, back))  # last reminder was >7 days ago: no comeback
            await db.touch_user(3, back)
            bot = FakeBot()
            await send_reminders(db, bot, rs, now=back + 8 * DAY, sleep=no_sleep)
            self.assertEqual(len(bot.sent), 1)
            self.assertTrue(await db.note_return(3, back + 9 * DAY))  # answered within a week
            await db.touch_user(3, back + 9 * DAY)
            self.assertFalse(await db.note_return(3, back + 9 * DAY + 120))  # only the first action
            rows = await db.fetch_all("SELECT COUNT(*) AS n FROM events WHERE kind = 'comeback';")
            self.assertEqual(rows[0]["n"], 1)
            rows = await db.fetch_all("SELECT reminder_count FROM users WHERE user_id = 3;")
            self.assertEqual(rows[0]["reminder_count"], 0)
            await db.close()

        run(go())

    def test_blocked_users_hours_and_switch(self) -> None:
        async def go() -> None:
            db = await self.open()
            for uid in (1, 2):
                await self.user(db, uid, NOW - 2 * DAY)
            bot = FakeBot(blocked={1})
            counts = await send_reminders(db, bot, RetentionSettings(), now=NOW, sleep=no_sleep)
            self.assertEqual(counts, {"sent": 1, "blocked": 1, "error": 0})
            rows = await db.fetch_all("SELECT user_id FROM users WHERE blocked_at IS NOT NULL;")
            self.assertEqual([r["user_id"] for r in rows], [1])
            # Writing to the bot again means it is not blocked any more.
            await db.touch_user(1, NOW + 10, username="a", update_profile=True)
            rows = await db.fetch_all("SELECT COUNT(*) AS n FROM users WHERE blocked_at IS NOT NULL;")
            self.assertEqual(rows[0]["n"], 0)

            await self.user(db, 3, NOW - 2 * DAY)
            night = time.mktime((2026, 12, 17, 23, 30, 0, 0, 0, -1))
            bot = FakeBot()
            self.assertEqual((await send_reminders(db, bot, RetentionSettings(), now=night,
                                                   sleep=no_sleep))["sent"], 0)
            await send_reminders(db, bot, RetentionSettings(reminders=False), now=NOW, sleep=no_sleep)
            await send_reminders(db, bot, RetentionSettings(max_unanswered=0), now=NOW, sleep=no_sleep)
            self.assertEqual(bot.sent, [])
            await db.close()

        run(go())

    def test_slow_down_stops_the_run(self) -> None:
        async def go() -> None:
            db = await self.open()
            for uid in (1, 2, 3):
                await self.user(db, uid, NOW - 2 * DAY + uid)
            waits: list[float] = []

            async def sleep(sec: float) -> None:
                waits.append(sec)

            bot = FakeBot(retry_for={3})  # most recent first: user 3 is tried first
            counts = await send_reminders(db, bot, RetentionSettings(), now=NOW, sleep=sleep)
            self.assertEqual(counts["sent"], 0)
            self.assertIn(2.0, waits)
            rows = await db.fetch_all("SELECT COUNT(*) AS n FROM users WHERE reminded_at IS NOT NULL;")
            self.assertEqual(rows[0]["n"], 0)  # nobody marked: they get it next run
            await db.close()

        run(go())


class ReferralTests(RetentionTestCase):
    def test_referrer_rules_and_one_reward(self) -> None:
        async def go() -> None:
            db = await self.open()
            await self.user(db, 100, NOW - 50 * DAY)  # inviter
            await self.user(db, 1, time.time())  # brand new friend
            self.assertFalse(await db.set_referrer(1, 1))  # not yourself
            self.assertFalse(await db.set_referrer(1, 999))  # unknown inviter
            self.assertTrue(await db.set_referrer(1, 100))
            self.assertFalse(await db.set_referrer(1, 100))  # only once
            await self.user(db, 2, time.time() - 5 * DAY)  # pressed /start long ago, no videos: counts
            self.assertTrue(await db.set_referrer(2, 100))
            self.assertFalse(await db.set_referrer(100, 2))  # two people can't invite each other
            await self.user(db, 3, time.time())
            await self.job(db, 3, time.time())
            self.assertFalse(await db.set_referrer(3, 100))  # already sent a video
            self.assertEqual(await db.referral_counts(100), (2, 0))

            bot = FakeBot()
            rs = RetentionSettings(referral_bonus=3)
            self.assertEqual(await reward_inviter(db, bot, rs, 1), 100)
            self.assertIsNone(await reward_inviter(db, bot, rs, 1))  # only the first video
            self.assertIsNone(await reward_inviter(db, bot, rs, 3))  # nobody invited them
            self.assertEqual(await db.get_bonus_videos(100), 3)
            self.assertEqual(await db.referral_counts(100), (2, 1))
            self.assertEqual(len(bot.sent), 1)
            self.assertEqual(bot.sent[0][0], 100)
            self.assertIn("+3", bot.sent[0][1])
            self.assertIsNone(await reward_inviter(db, bot, RetentionSettings(referral_bonus=0), 1))
            await db.close()

        run(go())

    def test_bonus_has_a_ceiling(self) -> None:
        async def go() -> None:
            db = await self.open()
            await self.user(db, 100, time.time() - 50 * DAY)
            rs = RetentionSettings(referral_bonus=3, max_bonus=7)
            bot = FakeBot()
            for uid in (1, 2, 3, 4):
                await self.user(db, uid, time.time())
                self.assertTrue(await db.set_referrer(uid, 100))
                await reward_inviter(db, bot, rs, uid)
            self.assertEqual(await db.get_bonus_videos(100), 7)  # 3 + 3 + 1, then nothing
            self.assertEqual(len(bot.sent), 3)
            self.assertIn("+1", bot.sent[2][1])
            self.assertEqual(await db.referral_counts(100), (4, 4))
            await db.close()

        run(go())

    def test_invited_friend_gets_bonus_at_once(self) -> None:
        async def go() -> None:
            db = await self.open()
            await self.user(db, 100, NOW - 50 * DAY)
            await self.user(db, 1, time.time())
            rs = RetentionSettings()
            self.assertTrue(await db.set_referrer(1, 100))
            self.assertEqual(await retention.welcome_invited(db, rs, 1), 3)
            self.assertEqual(await db.get_bonus_videos(1), 3)
            self.assertEqual(await db.get_bonus_videos(100), 0)  # the inviter waits for a video
            # The friend's first finished video: the inviter gets theirs, the friend nothing more.
            bot = FakeBot()
            self.assertEqual(await reward_inviter(db, bot, rs, 1), 100)
            self.assertEqual((await db.get_bonus_videos(100), await db.get_bonus_videos(1)), (3, 3))
            self.assertIsNone(await reward_inviter(db, bot, rs, 1))
            self.assertEqual(await db.get_bonus_videos(100), 3)
            # Bonuses off: no gift.
            await self.user(db, 2, time.time())
            self.assertTrue(await db.set_referrer(2, 100))
            self.assertEqual(await retention.welcome_invited(db, RetentionSettings(referral_bonus=0), 2), 0)
            self.assertEqual(await db.get_bonus_videos(2), 0)
            # Never above the ceiling.
            self.assertEqual(await db.give_bonus_videos(1, 50, cap=5), (2, 5))
            await db.close()

        run(go())

    def test_bonus_videos_are_spent_and_given_back(self) -> None:
        async def go() -> None:
            db = await self.open()
            await self.user(db, 1, NOW - DAY)
            await db.give_bonus_videos(1, 3)
            limits = dict(max_queue_size=30, user_max_active_jobs=10, user_hourly_limit=1, user_daily_limit=1)
            self.assertEqual(await db.spend_bonus_video(1), 2)
            failed, _ = await db.enqueue_job(user_id=1, chat_id=1, file_id="f", file_unique_id="u",
                                             file_size_bytes=10, duration_sec=5.0, style="custom", bonus=True)
            # A bonus job does not take the free slot.
            self.assertTrue((await db.check_enqueue_allowed(1, **limits)).allowed)
            await db.mark_failed(failed, "boom")
            self.assertEqual(await db.get_bonus_videos(1), 3)  # came back
            await db.mark_failed(failed, "again")
            self.assertEqual(await db.get_bonus_videos(1), 3)  # only once
            await db.spend_bonus_video(1)
            await db.enqueue_job(user_id=1, chat_id=1, file_id="f", file_unique_id="u",
                                 file_size_bytes=10, duration_sec=5.0, style="custom", bonus=True)
            await db.cancel_pending_jobs(1)
            self.assertEqual(await db.get_bonus_videos(1), 3)
            for left in (2, 1, 0):
                self.assertEqual(await db.spend_bonus_video(1), left)
            self.assertIsNone(await db.spend_bonus_video(1))
            await db.return_bonus_video(1)
            self.assertEqual(await db.get_bonus_videos(1), 1)
            await db.close()

        run(go())

    def test_rolling_limits_apply_even_with_old_bonuses(self) -> None:
        async def go() -> None:
            db = await self.open()
            await self.user(db, 100, NOW - DAY)
            conn = sqlite3.connect(self.path)
            conn.execute("UPDATE users SET bonus_videos = 2 WHERE user_id = 100;")
            conn.commit()
            conn.close()
            limits = dict(max_queue_size=25, user_max_active_jobs=1, user_hourly_limit=1, user_daily_limit=2)

            await self.job(db, 100, NOW)
            with patch("db.time.time", return_value=NOW + 600):
                check = await db.check_enqueue_allowed(100, **limits)
                self.assertEqual((check.reason, check.retry_after_sec), ("hourly_limit", 3000))
                self.assertTrue((await db.check_enqueue_allowed(200, **limits)).allowed)
            with patch("db.time.time", return_value=NOW + 3600):
                self.assertTrue((await db.check_enqueue_allowed(100, **limits)).allowed)
            await self.job(db, 100, NOW + 3600)
            await self.job(db, 100, NOW + 7200, status="failed")
            for elapsed in (3601, 7200, DAY - 1):
                with patch("db.time.time", return_value=NOW + elapsed):
                    check = await db.check_enqueue_allowed(100, **limits)
                    self.assertEqual((check.reason, check.retry_after_sec), ("daily_limit", DAY - elapsed))
            with patch("db.time.time", return_value=NOW + DAY):
                self.assertTrue((await db.check_enqueue_allowed(100, **limits)).allowed)
            self.assertEqual(await db.get_bonus_videos(100), 2)

            # The daily slot frees up first, but the last edit still blocks the next hour.
            await self.job(db, 200, NOW)
            await self.job(db, 200, NOW + DAY - 600)
            with patch("db.time.time", return_value=NOW + DAY - 300):
                check = await db.check_enqueue_allowed(200, **limits)
                self.assertEqual((check.reason, check.retry_after_sec), ("hourly_limit", 3300))
            await db.close()

        run(go())

    def test_old_database_gets_the_new_columns(self) -> None:
        conn = sqlite3.connect(self.path)
        conn.executescript(
            "CREATE TABLE users (user_id INTEGER PRIMARY KEY, first_seen REAL NOT NULL, last_seen REAL NOT NULL);"
            "INSERT INTO users VALUES (5, 1, 2);"
        )
        conn.close()

        async def go() -> None:
            db = await self.open()
            rows = await db.fetch_all(
                "SELECT notify_off, blocked_at, reminder_count, bonus_videos, referred_by FROM users;"
            )
            self.assertEqual(tuple(rows[0]), (0, None, 0, 0, None))
            await db.close()

        run(go())


class BroadcastTests(RetentionTestCase):
    def test_targets_and_counts(self) -> None:
        async def go() -> None:
            db = await self.open()
            for uid in (1, 2, 3, 4):
                await self.user(db, uid, NOW - uid)
            await db.set_notify_off(2, True)
            await db.mark_blocked(3)
            self.assertEqual(await db.broadcast_targets(), [1, 4])
            bot = FakeBot(blocked={4})
            item = retention.PendingBroadcast(admin_id=1, created=NOW, texts={"uz": "Yangi funksiya <b>!</b>"})
            counts = await run_broadcast(db, bot, item, sleep=no_sleep)
            self.assertEqual(counts, {"sent": 1, "blocked": 1, "error": 0})
            self.assertEqual(bot.sent[0][1], "Yangi funksiya <b>!</b>")
            self.assertNotIn("parse_mode", bot.sent[0][2])  # plain text: never breaks on "<"
            self.assertEqual(await db.broadcast_targets(), [1])

            copy = retention.PendingBroadcast(admin_id=1, created=NOW, from_chat_id=1, message_id=77)
            bot = FakeBot()
            await run_broadcast(db, bot, copy, sleep=no_sleep)
            self.assertEqual([(c[0], c[1], c[2]) for c in bot.copied], [(1, 1, 77)])
            self.assertEqual(bot.copied[0][3]["reply_markup"].inline_keyboard[0][0].callback_data, OFF_CALLBACK)
            await db.close()

        run(go())


def handler(router, kind: str, name: str):  # type: ignore[no-untyped-def]
    for h in getattr(router, kind).handlers:
        if h.callback.__name__ == name:
            return h.callback
    raise KeyError(name)


class FakeMessage:
    def __init__(self, uid: int, text: str = "", bot: FakeBot | None = None, reply_to=None) -> None:  # type: ignore[no-untyped-def]
        self.from_user = SimpleNamespace(id=uid, username=None, language_code="ru", is_bot=False)
        self.chat = SimpleNamespace(id=uid)
        self.text = text
        self.bot = bot or FakeBot()
        self.reply_to_message = reply_to
        self.answers: list[tuple] = []
        self.message_id = 1

    async def answer(self, text, **kw):  # type: ignore[no-untyped-def]
        self.answers.append((text, kw))
        return SimpleNamespace(message_id=len(self.answers), edit_text=self._noop)

    reply = answer

    async def _noop(self, *a, **k):  # type: ignore[no-untyped-def]
        return None


class RouterTests(RetentionTestCase):
    def test_notify_invite_and_broadcast_commands(self) -> None:
        async def go() -> None:
            db = await self.open()
            await self.user(db, 1, time.time())
            await self.user(db, 2, time.time())
            await db.set_ui_lang(2, "ru")
            ai = SimpleNamespace(enabled=lambda job: True, chat_json=AsyncMock(return_value={
                "source": "uz", "ru": "Привет всем", "kk": "Баршаңызға сәлем", "en": "Hello everyone",
            }))
            router = retention.create_retention_router(db=db, rs=RetentionSettings(), admin_ids={9}, ai=ai)

            msg = FakeMessage(1)
            await handler(router, "message", "cmd_notify")(msg)
            self.assertTrue(await db.get_notify_off(1))
            self.assertEqual(msg.answers[-1][0], t("ru", "rm.off"))
            await handler(router, "message", "cmd_notify")(msg)
            self.assertFalse(await db.get_notify_off(1))

            bot = FakeBot()
            await handler(router, "message", "cmd_invite")(FakeMessage(1, bot=bot))
            text, kw = bot.sent[0][1], bot.sent[0][2]
            self.assertIn("https://t.me/editor_test_bot?start=r1", text)
            url = kw["reply_markup"].inline_keyboard[0][0].url
            self.assertIn("t.me/share/url", url)
            # The text a friend gets is in the inviter's bot language (here: Telegram app = ru).
            self.assertIn(quote(retention.share_text(RetentionSettings(), "ru"), safe=""), url)
            await db.set_ui_lang(3, "kk")  # the language chosen in the bot wins over the app's
            await handler(router, "message", "cmd_invite")(FakeMessage(3, bot=bot))
            self.assertIn(quote(retention.share_text(RetentionSettings(), "kk"), safe=""),
                          bot.sent[-1][2]["reply_markup"].inline_keyboard[0][0].url)

            # /broadcast from a non-admin: no answer at all.
            stranger = FakeMessage(2, "/broadcast hi")
            await handler(router, "message", "cmd_broadcast")(stranger)
            self.assertEqual(stranger.answers, [])
            ai.chat_json.assert_not_awaited()
            admin = FakeMessage(9, "/broadcast Salom hammaga")
            await handler(router, "message", "cmd_broadcast")(admin)
            ai.chat_json.assert_awaited_once()
            for body in ("Salom hammaga", "Привет всем", "Баршаңызға сәлем", "Hello everyone"):
                self.assertIn(body, admin.answers[0][0])
            self.assertIn("<b>2</b>", admin.answers[0][0])
            buttons = admin.answers[0][1]["reply_markup"].inline_keyboard[0]
            self.assertTrue(buttons[0].callback_data.startswith("bc:go:"))

            # Confirm sends in the background; a second broadcast waits until the first ends.
            admin2 = FakeMessage(9, "/broadcast update")
            await handler(router, "message", "cmd_broadcast")(admin2)
            token2 = admin2.answers[0][1]["reply_markup"].inline_keyboard[0][0].callback_data
            answers: list = []
            gate = asyncio.Event()
            finished = asyncio.Event()

            class SlowBot(FakeBot):
                async def send_message(self, chat_id, text, **kw):  # type: ignore[no-untyped-def]
                    if chat_id != 9:
                        await gate.wait()
                    result = await super().send_message(chat_id, text, **kw)
                    if chat_id == 9 and "Tayyor" in text:
                        finished.set()
                    return result

            slow = SlowBot()

            async def answer(text=None, **kw):  # type: ignore[no-untyped-def]
                answers.append(text)

            def press(data):  # type: ignore[no-untyped-def]
                return SimpleNamespace(data=data, from_user=SimpleNamespace(id=9), message=None,
                                       answer=answer, bot=slow)

            press_cb = handler(router, "callback_query", "handle_broadcast")
            await press_cb(press(buttons[0].callback_data))
            await asyncio.sleep(0)
            await press_cb(press(token2))
            self.assertIn("hali yuborilyapti", answers[-1])
            gate.set()
            await asyncio.wait_for(finished.wait(), 3.)
            finished.clear()
            self.assertEqual(sorted(c[:2] for c in slow.sent if c[0] != 9), [(1, "Salom hammaga"), (2, "Привет всем")])
            await db.set_ui_lang(2, "kk")  # changed after preview, before sending
            await press_cb(press(token2))  # the kept second one can go now
            self.assertEqual(answers[-1], "Yuborilyapti…")
            await asyncio.wait_for(finished.wait(), 3.)
            ai.chat_json.assert_awaited_once()
            self.assertEqual([c[1] for c in slow.sent if c[0] == 2], ["Привет всем", t("kk", "broadcast.update")])
            self.assertEqual([c[1] for c in slow.sent if c[0] == 1], ["Salom hammaga", t("uz", "broadcast.update")])
            await db.close()

        run(go())

    def test_localized_media_and_manual_translations(self) -> None:
        async def go() -> None:
            db = await self.open()
            try:
                router = retention.create_retention_router(db=db, rs=RetentionSettings(), admin_ids={9})
                for uid, lang in enumerate(LANGS, 1):
                    await self.user(db, uid, NOW)
                    await db.set_ui_lang(uid, lang)
                texts = {"uz": "Salom!\n<3", "ru": "Привет!", "kk": "Сәлем!", "en": "Hello!"}
                caption = "\n".join(f"{lang}: {body}" for lang, body in texts.items())
                replied = SimpleNamespace(text=None, caption=caption, message_id=78)
                msg = FakeMessage(9, "/broadcast", reply_to=replied)
                await handler(router, "message", "cmd_broadcast")(msg)
                preview, kw = msg.answers[-1]
                self.assertIn("Salom!\n&lt;3", preview)
                self.assertIn("Сәлем!", preview)
                finished = asyncio.Event()

                class ReportBot(FakeBot):
                    async def send_message(self, chat_id, text, **kw):
                        await super().send_message(chat_id, text, **kw)
                        finished.set()

                bot = ReportBot()
                data = kw["reply_markup"].inline_keyboard[0][0].callback_data
                cb = SimpleNamespace(data=data, from_user=msg.from_user, message=None, answer=AsyncMock(), bot=bot)
                await handler(router, "callback_query", "handle_broadcast")(cb)
                await asyncio.wait_for(finished.wait(), 3.)
                self.assertIn("4 yuborildi", bot.sent[0][1])
                self.assertEqual(len(bot.copied), 4)
                for uid, chat, mid, options in bot.copied:
                    lang = LANGS[uid - 1]
                    self.assertEqual((chat, mid, options["caption"]), (9, 78, texts[lang]))
                    self.assertEqual(options["reply_markup"].inline_keyboard[0][0].text, t(lang, "rm.btn_off"))
            finally:
                await db.close()

        run(go())

    def test_incomplete_or_oversized_translations_do_not_offer_send(self) -> None:
        async def go() -> None:
            db = await self.open()
            try:
                ai = SimpleNamespace(enabled=lambda job: True, chat_json=AsyncMock(return_value={
                    "uz": "Salom", "ru": "Привет", "kk": " ", "en": "Hello",
                }))
                router = retention.create_retention_router(db=db, rs=RetentionSettings(), admin_ids={9}, ai=ai)
                for msg in (
                    FakeMessage(9, "/broadcast Salom"),
                    FakeMessage(9, "/broadcast uz: Salom\nru: Привет"),
                    FakeMessage(9, "/broadcast uz: a\nuz: b\nru: c\nkk: d\nen: e"),
                    FakeMessage(9, "/broadcast uz: a\nru: b\nkk: c\nen: " + "x" * 1025,
                                reply_to=SimpleNamespace(text=None, message_id=42)),
                ):
                    await handler(router, "message", "cmd_broadcast")(msg)
                    self.assertIn("⚠️", msg.answers[-1][0])
                    self.assertNotIn("reply_markup", msg.answers[-1][1])
                ai.chat_json.assert_awaited_once()
            finally:
                await db.close()

        run(go())

    def test_off_button(self) -> None:
        async def go() -> None:
            db = await self.open()
            await self.user(db, 1, time.time())
            router = retention.create_retention_router(db=db, rs=RetentionSettings(), admin_ids=set())
            answered = []

            async def answer(text=None, **kw):  # type: ignore[no-untyped-def]
                answered.append(text)

            cb = SimpleNamespace(data=OFF_CALLBACK, from_user=SimpleNamespace(id=1, language_code="uz"),
                                 message=None, answer=answer)
            await handler(router, "callback_query", "handle_off")(cb)
            self.assertTrue(await db.get_notify_off(1))
            self.assertEqual(answered, [t("uz", "rm.off")])
            await db.close()

        run(go())

    def test_start_with_invite_link_and_reedit(self) -> None:
        import bot as botmod
        from config import Settings

        async def go() -> None:
            db = await self.open()
            await self.user(db, 100, time.time() - 30 * DAY)
            await self.user(db, 1, time.time())
            await db.set_ui_lang(1, "uz")
            settings = Settings(bot_token="x")
            router = botmod.create_router(db=db, settings=settings, pending={})
            await handler(router, "message", "cmd_start")(FakeMessage(1, "/start r100"))
            rows = await db.fetch_all("SELECT referred_by FROM users WHERE user_id = 1;")
            self.assertEqual(rows[0]["referred_by"], 100)

            # "🔁 Another style" opens the settings panel for the same upload.
            job_id = await self.job(db, 1, time.time() - 2 * DAY)  # an earlier day: today's free video is unused
            replies: list = []

            async def reply(text, **kw):  # type: ignore[no-untyped-def]
                replies.append((text, kw))

            cb_answers: list = []

            async def answer(text=None, **kw):  # type: ignore[no-untyped-def]
                cb_answers.append(text)

            msg = SimpleNamespace(chat=SimpleNamespace(id=1), reply=reply)
            user = SimpleNamespace(id=1, username=None, language_code="uz")
            cb = SimpleNamespace(data=f"re:{job_id}", from_user=user, message=msg, answer=answer)
            await handler(router, "callback_query", "handle_reedit")(cb)
            self.assertEqual(len(replies), 1)
            self.assertIn("reply_markup", replies[0][1])
            # Someone else's job, or an unknown one: "expired".
            cb2 = SimpleNamespace(data=f"re:{job_id}", from_user=SimpleNamespace(id=2, username=None,
                                  language_code="uz"), message=msg, answer=answer)
            await handler(router, "callback_query", "handle_reedit")(cb2)
            self.assertEqual(len(replies), 1)
            self.assertEqual(cb_answers[-1], t("uz", "err.expired"))
            # A message too old for the bot to answer (no reply()): "expired", no crash.
            cb3 = SimpleNamespace(data=f"re:{job_id}", from_user=user, answer=answer,
                                  message=SimpleNamespace(chat=SimpleNamespace(id=1), date=0))
            await handler(router, "callback_query", "handle_reedit")(cb3)
            self.assertEqual(len(replies), 1)
            await db.close()

        run(go())

    def test_only_khissab_has_unlimited_edits(self) -> None:
        from bot import create_router
        from config import Settings

        async def go() -> None:
            db = await self.open()
            try:
                settings = Settings(bot_token="x", admin_ids={1, 2}, max_queue_size=4)
                pending = {}
                router = create_router(db=db, settings=settings, pending=pending)
                upload = handler(router, "message", "handle_video")
                start = handler(router, "message", "cmd_start")
                submit = handler(router, "callback_query", "handle_go")
                msg = FakeMessage(1, "/start")
                msg.from_user.username = "Khissab"
                await db.set_ui_lang(1, "uz")
                await start(msg)
                self.assertIn("cheksiz", msg.answers[-1][0])
                await db.pin_admin("khissab", 1)
                msg.video = SimpleNamespace(file_id="f", file_unique_id="u", file_size=100, duration=10)
                msg.caption = "reels_dynamic"
                for _ in range(3):
                    await upload(msg)
                self.assertEqual((await db.get_stats())["pending"], 3)

                msg.caption = None
                await upload(msg)
                callback = SimpleNamespace(
                    data="go:" + next(iter(pending)), from_user=msg.from_user, answer=AsyncMock(),
                    message=SimpleNamespace(message_id=42, edit_text=AsyncMock()),
                )
                await submit(callback)
                self.assertEqual((await db.get_stats())["pending"], 4)
                await upload(msg)
                self.assertEqual(msg.answers[-1][0], t("uz", "rej.queue_full"))

                await db.cancel_pending_jobs(1)
                other = FakeMessage(2, "/start")
                other.from_user.username = "khissab"
                await db.set_ui_lang(2, "uz")
                await start(other)
                self.assertIn("kuniga 2 ta bepul video", other.answers[-1][0])
                other.video, other.caption = msg.video, "reels_dynamic"
                for _ in range(2):  # two free videos, one after the other, with no wait
                    await upload(other)
                    conn = sqlite3.connect(self.path)
                    conn.execute("UPDATE jobs SET status = 'done' WHERE status = 'pending';")
                    conn.commit()
                    conn.close()
                await upload(other)
                self.assertIn("Bugungi bepul videolar", other.answers[-1][0])
                self.assertIn("/buy", other.answers[-1][0])
            finally:
                await db.close()

        run(go())

    def test_simultaneous_preset_uploads_by_admin(self) -> None:
        from bot import create_router
        from config import Settings

        async def go() -> None:
            db = await self.open()
            try:
                settings = Settings(bot_token="x", admin_ids={1})
                router = create_router(db=db, settings=settings, pending={})
                handle = handler(router, "message", "handle_video")
                user = SimpleNamespace(id=1, username="khissabcom", language_code="uz")
                status = SimpleNamespace(message_id=42, edit_text=AsyncMock())
                message = SimpleNamespace(
                    from_user=user, chat=SimpleNamespace(id=1), caption="reels_dynamic",
                    video=SimpleNamespace(file_id="f", file_unique_id="u", file_size=100, duration=10),
                    reply=AsyncMock(return_value=status),
                )
                def finish_pending() -> None:
                    conn = sqlite3.connect(self.path)
                    conn.execute("UPDATE jobs SET status = 'done' WHERE status = 'pending';")
                    conn.commit()
                    conn.close()

                await asyncio.gather(handle(message), handle(message))
                self.assertEqual((await db.get_stats())["pending"], 1)
                await db.cancel_pending_jobs(1)  # a cancelled edit gives its free video back
                await handle(message)
                self.assertEqual((await db.get_stats())["pending"], 1)
                finish_pending()
                await handle(message)  # the second free video of the day
                self.assertEqual((await db.get_stats())["pending"], 1)
                finish_pending()
                await handle(message)
                self.assertIn("Bugungi bepul videolar", message.reply.await_args.args[0])
                self.assertIn("/invite", message.reply.await_args.args[0])  # both get bonus videos
                self.assertEqual((await db.get_stats())["pending"], 0)
            finally:
                await db.close()

        run(go())

    def test_old_starter_without_videos_accepts_an_invite(self) -> None:
        from bot import create_router
        from config import Settings

        async def go() -> None:
            db = await self.open()
            try:
                await self.user(db, 100, time.time() - 60 * DAY)
                await self.user(db, 8, time.time() - 30 * DAY)  # pressed /start a month ago
                await db.set_ui_lang(8, "ru")
                await self.user(db, 9, time.time() - 30 * DAY)
                await self.job(db, 9, time.time() - 20 * DAY, status="failed")  # already sent a video
                router = create_router(db=db, settings=Settings(bot_token="x"), pending={})
                start = handler(router, "message", "cmd_start")
                old = FakeMessage(8, "/start r100")
                await start(old)
                self.assertEqual(await db.get_bonus_videos(8), 3)
                self.assertTrue(old.answers[-1][0].startswith(t("ru", "inv.gift", bonus=3)))
                tried = FakeMessage(9, "/start r100")
                await db.set_ui_lang(9, "uz")
                await start(tried)
                self.assertEqual(await db.get_bonus_videos(9), 0)
                self.assertNotIn(t("uz", "inv.gift", bonus=3), tried.answers[-1][0])
                # The inviter still waits for the friend's first finished video.
                self.assertEqual(await db.get_bonus_videos(100), 0)
            finally:
                await db.close()

        run(go())

    def test_invited_friend_spends_bonus_before_bought_videos(self) -> None:
        from bot import create_router
        from config import Settings

        async def go() -> None:
            db = await self.open()
            try:
                await self.user(db, 100, time.time() - 30 * DAY)
                await self.user(db, 7, time.time())
                await db.set_ui_lang(7, "uz")
                router = create_router(db=db, settings=Settings(bot_token="x"), pending={})
                start = handler(router, "message", "cmd_start")
                hello = FakeMessage(7, "/start r100")
                await start(hello)
                self.assertEqual(await db.get_bonus_videos(7), 3)
                self.assertTrue(hello.answers[-1][0].startswith(t("uz", "inv.gift", bonus=3)))
                again = FakeMessage(7, "/start r100")
                await start(again)  # the same link again: no second gift
                self.assertEqual(await db.get_bonus_videos(7), 3)
                await db.add_payment(user_id=7, charge_id="c1", videos=4, stars=100, payload="pack:4:100")

                upload = handler(router, "message", "handle_video")
                status = SimpleNamespace(message_id=42, edit_text=AsyncMock())
                message = SimpleNamespace(
                    from_user=SimpleNamespace(id=7, username=None, language_code="uz"),
                    chat=SimpleNamespace(id=7), caption="reels_dynamic",
                    video=SimpleNamespace(file_id="f", file_unique_id="u", file_size=100, duration=10),
                    reply=AsyncMock(return_value=status),
                )
                def finish_pending() -> None:
                    conn = sqlite3.connect(self.path)
                    conn.execute("UPDATE jobs SET status = 'done' WHERE status = 'pending';")
                    conn.commit()
                    conn.close()

                for _ in range(2):  # today's two free videos
                    await upload(message)
                    self.assertNotIn("bonus", status.edit_text.await_args.args[0])
                    finish_pending()
                await upload(message)  # free videos used: a bonus one goes first
                self.assertIn(t("uz", "bonus.used", left=2), status.edit_text.await_args.args[0])
                self.assertEqual((await db.get_bonus_videos(7), await db.get_paid_videos(7)), (2, 4))
                await db.cancel_pending_jobs(7)  # cancelled: the bonus video comes back
                self.assertEqual(await db.get_bonus_videos(7), 3)
                for left in (2, 1, 0):
                    await upload(message)
                    self.assertIn(t("uz", "bonus.used", left=left), status.edit_text.await_args.args[0])
                    finish_pending()
                await upload(message)  # no bonus left: a bought video
                self.assertIn(t("uz", "pay.used", left=3), status.edit_text.await_args.args[0])
            finally:
                await db.close()

        run(go())

    def test_opt_out_passes_the_subscription_gate(self) -> None:
        import bot as botmod

        self.assertTrue(botmod.is_opt_out(SimpleNamespace(data=OFF_CALLBACK)))
        self.assertFalse(botmod.is_opt_out(SimpleNamespace(data="go:abc")))
        self.assertTrue(botmod.is_opt_out(SimpleNamespace(text="/notify")))
        self.assertFalse(botmod.is_opt_out(SimpleNamespace(text="/start")))


class StatsTests(RetentionTestCase):
    def test_report_has_comeback_numbers(self) -> None:
        async def go() -> None:
            db = await self.open()
            now = time.time()
            await self.user(db, 1, now - 20 * DAY)
            await self.job(db, 1, now - 10 * DAY)
            await self.job(db, 1, now - DAY)
            await db.log_event(1, "remind", "idle", now - 2 * DAY)
            await db.log_event(1, "comeback", None, now - DAY)
            await db.log_event(2, "ref_join", None, now - DAY)
            await db.set_notify_off(1, True)
            report = await collect(db, 7, now=now)
            self.assertEqual((report.returning, report.with_videos, report.repeat), (1, 1, 1))
            self.assertEqual(report.comebacks, 1)
            text = format_report(report, now=now)
            self.assertIn("🔁 <b>Qaytish</b>", text)
            self.assertIn("eslatmadan keyin qaytdi: 1", text)
            self.assertIn("Taklif bilan keldi: 1", text)
            self.assertIn("Eslatmani o'chirgan: 1", text)
            await db.close()

        run(go())


if __name__ == "__main__":
    unittest.main()
