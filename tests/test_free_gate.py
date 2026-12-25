"""REQUIRED_CHANNEL is asked only for free videos.

The bot, /buy and bought (Stars) videos work for everyone; the daily free videos, invite bonus
videos and free preview clips need the channel, checked again for every video.
"""

from __future__ import annotations

import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from bot import create_router, create_subscription_router
from config import Settings
from db import JobDatabase
from i18n import LANGS, t
from payments import PaymentSettings
from subscription import CHECK_CALLBACK, SubscriptionChecker, SubscriptionSettings


def run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


def handler(router, kind: str, name: str):  # type: ignore[no-untyped-def]
    for h in getattr(router, kind).handlers:
        if h.callback.__name__ == name:
            return h.callback
    raise AssertionError(f"no handler {name}")


class FakeTelegram:
    """bot.get_chat_member: a status per user (default: not in the channel)."""

    def __init__(self) -> None:
        self.statuses: dict[int, str] = {}
        self.error: Exception | None = None
        self.calls = 0

    async def __call__(self, channel, user_id: int):  # type: ignore[no-untyped-def]
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.statuses.get(user_id, "left"), None


class Upload:
    """A video message with a preset caption, so a passing check queues the job at once."""

    def __init__(self, uid: int) -> None:
        self.from_user = SimpleNamespace(id=uid, username=None, language_code="uz", is_bot=False)
        self.chat = SimpleNamespace(id=uid)
        self.caption = "reels_dynamic"
        self.video = SimpleNamespace(file_id="f", file_unique_id=f"u{uid}", file_size=100, duration=10)
        self.video_note = None
        self.document = None
        self.text = "/start"
        self.replies: list[tuple[str, dict]] = []

    async def reply(self, text, **kw):  # type: ignore[no-untyped-def]
        self.replies.append((text, kw))
        return SimpleNamespace(message_id=len(self.replies), edit_text=self._edit)

    answer = reply

    async def _edit(self, text, **kw):  # type: ignore[no-untyped-def]
        self.replies.append((text, kw))


def buttons(kw: dict) -> list:
    markup = kw.get("reply_markup")
    return [b for row in markup.inline_keyboard for b in row] if markup else []


class FreeGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "bot.db"
        self.tg = FakeTelegram()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    async def setup(self, *, payments: PaymentSettings | None = None, admins: set[int] | None = None):  # type: ignore[no-untyped-def]
        db = JobDatabase(self.path)
        await db.connect()
        settings = Settings(bot_token="x", admin_ids=admins or set(), user_max_active_jobs=10, user_daily_limit=1,
                            payments=payments or PaymentSettings())
        checker = SubscriptionChecker(SubscriptionSettings(channel="@khissabiddin"), self.tg,
                                      exempt_ids=settings.admin_ids)
        router = create_router(db=db, settings=settings, pending={}, subscription=checker)
        for uid in (5, 6, 7, 1):
            await db.touch_user(uid, time.time())
            await db.set_ui_lang(uid, "uz")
        return db, router, checker

    async def jobs(self, db: JobDatabase, uid: int) -> list:
        return await db.fetch_all("SELECT paid, bonus FROM jobs WHERE user_id = ?;", (uid,))

    def test_non_member_without_bought_videos_gets_both_ways(self) -> None:
        async def go() -> None:
            db, router, _ = await self.setup()
            try:
                msg = Upload(5)
                await handler(router, "message", "handle_video")(msg)
                self.assertEqual(await self.jobs(db, 5), [])
                text, kw = msg.replies[-1]
                self.assertIn("@khissabiddin", text)
                self.assertIn("1 ta video bepul", text)  # the real daily free count
                self.assertIn("4 ta video 100 Stars", text)  # the cheapest pack
                data = [b.callback_data for b in buttons(kw)]
                self.assertIn(CHECK_CALLBACK, data)
                self.assertIn("buy:4", data)
                self.assertTrue(any(b.url == "https://t.me/khissabiddin" for b in buttons(kw)))
                rows = await db.fetch_all("SELECT COUNT(*) AS n FROM events WHERE kind = 'sub_block';")
                self.assertEqual(rows[0]["n"], 1)
            finally:
                await db.close()

        run(go())

    def test_member_gets_free_video_and_keeps_bought_ones(self) -> None:
        async def go() -> None:
            db, router, _ = await self.setup()
            try:
                self.tg.statuses[5] = "member"
                await db.add_payment(user_id=5, charge_id="c1", videos=4, stars=100, payload="pack:4:100")
                await handler(router, "message", "handle_video")(Upload(5))
                self.assertEqual([(r["paid"], r["bonus"]) for r in await self.jobs(db, 5)], [(0, 0)])
                self.assertEqual(await db.get_paid_videos(5), 4)
            finally:
                await db.close()

        run(go())

    def test_non_member_with_bought_videos_uses_one_without_asking(self) -> None:
        async def go() -> None:
            db, router, _ = await self.setup()
            try:
                await db.add_payment(user_id=5, charge_id="c1", videos=4, stars=100, payload="pack:4:100")
                msg = Upload(5)
                await handler(router, "message", "handle_video")(msg)
                self.assertEqual([(r["paid"], r["bonus"]) for r in await self.jobs(db, 5)], [(1, 0)])
                self.assertEqual(await db.get_paid_videos(5), 3)
                self.assertFalse(any(CHECK_CALLBACK in [b.callback_data for b in buttons(kw)]
                                     for _, kw in msg.replies))
                # Free video of today is still unused, so the next one goes the same way.
                await handler(router, "message", "handle_video")(msg)
                self.assertEqual(await db.get_paid_videos(5), 2)
            finally:
                await db.close()

        run(go())

    def test_bonus_videos_wait_for_the_channel(self) -> None:
        async def go() -> None:
            db, router, _ = await self.setup()
            try:
                self.tg.statuses[6] = "member"
                await handler(router, "message", "handle_video")(Upload(6))  # today's free video
                await db.give_bonus_videos(6, 3)
                self.tg.statuses[6] = "left"  # left the channel
                msg = Upload(6)
                await handler(router, "message", "handle_video")(msg)
                self.assertEqual(len(await self.jobs(db, 6)), 1)
                self.assertEqual(await db.get_bonus_videos(6), 3)  # kept, not lost
                self.assertIn(t("uz", "sub.bonus_wait", left=3), msg.replies[-1][0])
                # Back in the channel: the bonus video is used.
                self.tg.statuses[6] = "member"
                await handler(router, "message", "handle_video")(msg)
                self.assertEqual([(r["paid"], r["bonus"]) for r in await self.jobs(db, 6)], [(0, 0), (0, 1)])
                self.assertEqual(await db.get_bonus_videos(6), 2)
            finally:
                await db.close()

        run(go())

    def test_bought_video_after_free_limit_needs_no_check(self) -> None:
        async def go() -> None:
            db, router, _ = await self.setup()
            try:
                self.tg.statuses[7] = "member"
                await handler(router, "message", "handle_video")(Upload(7))
                await db.add_payment(user_id=7, charge_id="c7", videos=4, stars=100, payload="pack:4:100")
                self.tg.statuses[7] = "left"
                calls = self.tg.calls
                await handler(router, "message", "handle_video")(Upload(7))
                self.assertEqual(self.tg.calls, calls)  # no bonus, so Telegram was not asked
                self.assertEqual(await db.get_paid_videos(7), 3)
            finally:
                await db.close()

        run(go())

    def test_check_is_fresh_for_every_video(self) -> None:
        async def go() -> None:
            db, router, checker = await self.setup()
            try:
                self.tg.statuses[5] = "member"
                self.assertTrue(await checker.is_allowed(5))  # now in the 10-minute cache
                self.tg.statuses[5] = "left"
                msg = Upload(5)
                await handler(router, "message", "handle_video")(msg)
                self.assertEqual(await self.jobs(db, 5), [])  # the cache did not let him through
            finally:
                await db.close()

        run(go())

    def test_admins_and_failed_checks_pass(self) -> None:
        async def go() -> None:
            db, router, _ = await self.setup(admins={1})
            try:
                await handler(router, "message", "handle_video")(Upload(1))
                self.assertEqual(len(await self.jobs(db, 1)), 1)
                self.tg.error = RuntimeError("member list is inaccessible")
                await handler(router, "message", "handle_video")(Upload(5))
                self.assertEqual(len(await self.jobs(db, 5)), 1)  # fails open
            finally:
                await db.close()

        run(go())

    def test_payments_off_shows_only_the_channel(self) -> None:
        async def go() -> None:
            db, router, _ = await self.setup(payments=PaymentSettings(enabled=False))
            try:
                msg = Upload(5)
                await handler(router, "message", "handle_video")(msg)
                text, kw = msg.replies[-1]
                self.assertNotIn("Stars", text)
                self.assertFalse(any((b.callback_data or "").startswith("buy:") for b in buttons(kw)))
            finally:
                await db.close()

        run(go())

    def test_start_button_on_panel_sends_gate_as_message(self) -> None:
        async def go() -> None:
            db = JobDatabase(self.path)
            await db.connect()
            try:
                settings = Settings(bot_token="x", user_daily_limit=1)
                checker = SubscriptionChecker(SubscriptionSettings(channel="@khissabiddin"), self.tg)
                pending: dict = {}
                router = create_router(db=db, settings=settings, pending=pending, subscription=checker)
                await db.touch_user(5, time.time())
                await db.set_ui_lang(5, "uz")
                self.tg.statuses[5] = "member"
                msg = Upload(5)
                msg.caption = None
                await handler(router, "message", "handle_video")(msg)  # panel shown
                token = next(iter(pending))
                self.tg.statuses[5] = "left"
                sent: list = []

                async def answer(text, **kw):  # type: ignore[no-untyped-def]
                    sent.append((text, kw))

                cb = SimpleNamespace(data="go:" + token, from_user=msg.from_user, answer=AsyncMock(),
                                     message=SimpleNamespace(message_id=9, edit_text=AsyncMock(), answer=answer))
                await handler(router, "callback_query", "handle_go")(cb)
                self.assertEqual(await self.jobs(db, 5), [])
                self.assertIn("@khissabiddin", sent[-1][0])
                self.assertIn(CHECK_CALLBACK, [b.callback_data for b in buttons(sent[-1][1])])
                self.assertIn(token, pending)  # panel kept: Start works after subscribing
            finally:
                await db.close()

        run(go())

    def test_welcome_says_free_videos_need_the_channel(self) -> None:
        async def go() -> None:
            db, router, _ = await self.setup()
            try:
                msg = Upload(5)
                await handler(router, "message", "cmd_start")(msg)
                self.assertIn(t("uz", "sub.start_note", channel="@khissabiddin"), msg.replies[-1][0])
            finally:
                await db.close()

        run(go())

    def test_check_button(self) -> None:
        async def go() -> None:
            db, _, checker = await self.setup()
            try:
                router = create_subscription_router(db, checker)
                check = handler(router, "callback_query", "handle_check")
                user = SimpleNamespace(id=5, language_code="uz")
                cb = SimpleNamespace(data=CHECK_CALLBACK, from_user=user, answer=AsyncMock(), message=None,
                                     bot=SimpleNamespace(send_message=AsyncMock()))
                await check(cb)
                self.assertEqual(cb.answer.await_args.args[0], t("uz", "sub.not_yet"))
                self.tg.statuses[5] = "member"
                await check(cb)
                cb.bot.send_message.assert_awaited_with(5, t("uz", "sub.ok"))
            finally:
                await db.close()

        run(go())

    def test_texts_in_every_language(self) -> None:
        for lang in LANGS:
            self.assertIn("@x", t(lang, "sub.free_need", channel="@x", daily=2))
            self.assertIn("2", t(lang, "sub.free_need", channel="@x", daily=2))
            self.assertIn("100", t(lang, "sub.or_buy", videos=4, stars=100))
            self.assertIn("3", t(lang, "sub.bonus_wait", left=3))
            self.assertIn("@x", t(lang, "sub.start_note", channel="@x"))
            self.assertTrue(t(lang, "sub.after_join"))


if __name__ == "__main__":
    unittest.main()
