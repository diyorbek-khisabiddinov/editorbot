"""Tests for video packs paid with Telegram Stars (payments.py and its database part)."""

from __future__ import annotations

import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiogram.filters import CommandObject

import payments
from db import JobDatabase
from i18n import LANGS, t
from menu import ADMIN_COMMANDS, USER_COMMANDS
from payments import (
    CURRENCY,
    Pack,
    PaymentSettings,
    check_pre_checkout,
    create_payments_router,
    is_payment_message,
    limit_hint,
    make_payload,
    parse_packs,
    parse_payload,
    parse_payment_settings,
)


def run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


def handler(observer, name: str):  # type: ignore[no-untyped-def]
    for h in observer.handlers:
        if h.callback.__name__ == name:
            return h.callback
    raise AssertionError(f"no handler {name}")


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[tuple] = []
        self.invoices: list[dict] = []
        self.refunds: list[tuple[int, str]] = []
        self.refund_error: Exception | None = None

    async def send_message(self, chat_id, text, **kw):  # type: ignore[no-untyped-def]
        self.sent.append((chat_id, text, kw))

    async def send_invoice(self, **kw):  # type: ignore[no-untyped-def]
        self.invoices.append(kw)

    async def refund_star_payment(self, user_id, telegram_payment_charge_id):  # type: ignore[no-untyped-def]
        if self.refund_error:
            raise self.refund_error
        self.refunds.append((user_id, telegram_payment_charge_id))
        return True


def user(uid: int = 5, username: str | None = "ali") -> SimpleNamespace:
    return SimpleNamespace(id=uid, username=username, full_name="Ali", language_code="uz", is_bot=False)


def message(bot: FakeBot, from_user, **kw) -> SimpleNamespace:  # type: ignore[no-untyped-def]
    replies: list[str] = []

    async def answer(text, **_kw):  # type: ignore[no-untyped-def]
        replies.append(text)

    return SimpleNamespace(from_user=from_user, bot=bot, chat=SimpleNamespace(id=from_user.id),
                           answer=answer, replies=replies, **kw)


class SettingsTests(unittest.TestCase):
    def test_default_packs_are_the_chosen_prices(self) -> None:
        ps = parse_payment_settings({})
        self.assertTrue(ps.enabled)
        self.assertEqual(ps.packs, (Pack(4, 100), Pack(12, 250), Pack(30, 500)))
        self.assertEqual(ps.support, "@khissab")
        self.assertEqual(PaymentSettings().packs, ps.packs)

    def test_custom_and_bad_packs(self) -> None:
        self.assertEqual(parse_packs("10:200, 5:120"), (Pack(5, 120), Pack(10, 200)))
        self.assertEqual(parse_packs("5x50; 0:10, 3:0, abc"), (Pack(5, 50),))
        self.assertEqual(parse_packs("nonsense"), parse_packs(payments.DEFAULT_PACKS_RAW))

    def test_off_and_support(self) -> None:
        self.assertFalse(parse_payment_settings({"PAYMENTS": "0"}).enabled)
        self.assertEqual(parse_payment_settings({"PAY_SUPPORT": "helper_bot"}).support, "@helper_bot")
        env = {"STARS_PACKS": "2:50", "PAYMENTS": "1"}
        self.assertEqual(parse_payment_settings(env).packs, (Pack(2, 50),))

    def test_payload_and_pre_checkout(self) -> None:
        ps = PaymentSettings()
        payload = make_payload(Pack(12, 250))
        self.assertEqual(parse_payload(payload), Pack(12, 250))
        self.assertIsNone(parse_payload("pack:12"))
        self.assertTrue(check_pre_checkout(ps, payload, CURRENCY, 250))
        self.assertFalse(check_pre_checkout(ps, payload, CURRENCY, 200))  # wrong amount
        self.assertFalse(check_pre_checkout(ps, payload, "USD", 250))  # only Stars
        self.assertFalse(check_pre_checkout(ps, make_payload(Pack(12, 99)), CURRENCY, 99))  # old price
        self.assertFalse(check_pre_checkout(PaymentSettings(enabled=False), payload, CURRENCY, 250))

    def test_texts_in_every_language(self) -> None:
        for lang in LANGS:
            for key in ("pay.menu", "pay.done", "pay.used", "pay.refunded"):
                self.assertTrue(t(lang, key, left=3, videos=4, stars=100))
            self.assertLessEqual(len(t(lang, "pay.title", videos=30)), 32)  # Telegram's limit
            self.assertLessEqual(len(t(lang, "pay.desc", videos=30)), 255)
            self.assertIn("@khissab", t(lang, "pay.terms", support="@khissab"))
            self.assertIn("/buy", limit_hint(PaymentSettings(), lang))
        self.assertEqual(limit_hint(PaymentSettings(enabled=False), "uz"), "")
        self.assertIn("buy", USER_COMMANDS)
        self.assertIn("payments", ADMIN_COMMANDS)

    def test_payment_messages_pass_the_channel_check(self) -> None:
        self.assertTrue(is_payment_message(SimpleNamespace(successful_payment=object(), text=None)))
        self.assertTrue(is_payment_message(SimpleNamespace(successful_payment=None, text="/paysupport")))
        self.assertTrue(is_payment_message(SimpleNamespace(text="/terms@editor_bot")))
        self.assertFalse(is_payment_message(SimpleNamespace(text="/buy")))
        self.assertFalse(is_payment_message(SimpleNamespace(text="salom")))


class DbCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "bot.db"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    async def open(self) -> JobDatabase:
        db = JobDatabase(self.path)
        await db.connect()
        return db

    @staticmethod
    async def job(db: JobDatabase, uid: int = 5, *, paid: bool = False) -> int:
        job_id, _ = await db.enqueue_job(user_id=uid, chat_id=uid, file_id="f", file_unique_id="u",
                                         file_size_bytes=10, duration_sec=5.0, style="custom", paid=paid)
        return job_id


class DatabaseTests(DbCase):
    def test_payment_stored_once_and_videos_used(self) -> None:
        async def go() -> None:
            db = await self.open()
            try:
                self.assertEqual(await db.add_payment(user_id=5, charge_id="c1", videos=4, stars=100,
                                                      payload="pack:4:100"), 4)
                # Telegram may deliver the same update again: no second gift.
                self.assertIsNone(await db.add_payment(user_id=5, charge_id="c1", videos=4, stars=100,
                                                       payload="pack:4:100"))
                self.assertEqual(await db.spend_paid_video(5), 3)
                await db.return_paid_video(5)
                self.assertEqual(await db.get_paid_videos(5), 4)
                self.assertIsNone(await db.spend_paid_video(99))
                totals = await db.payment_totals()
                self.assertEqual((totals["count"], totals["stars"], totals["buyers"]), (1, 100, 1))
            finally:
                await db.close()

        run(go())

    def test_failed_or_cancelled_paid_job_gives_video_back(self) -> None:
        async def go() -> None:
            db = await self.open()
            try:
                await db.add_payment(user_id=5, charge_id="c1", videos=4, stars=100, payload="pack:4:100")
                await db.spend_paid_video(5)
                failed = await self.job(db, paid=True)
                await db.mark_failed(failed, "boom")
                self.assertEqual(await db.get_paid_videos(5), 4)
                await db.mark_failed(failed, "again")  # only once
                self.assertEqual(await db.get_paid_videos(5), 4)
                await db.spend_paid_video(5)
                await self.job(db, paid=True)
                await self.job(db)  # a free job: nothing to give back
                await db.cancel_pending_jobs(5)
                self.assertEqual(await db.get_paid_videos(5), 4)
            finally:
                await db.close()

        run(go())

    def test_paid_jobs_do_not_take_free_slots(self) -> None:
        async def go() -> None:
            db = await self.open()
            limits = dict(max_queue_size=30, user_max_active_jobs=10, user_hourly_limit=1, user_daily_limit=2)
            try:
                await self.job(db, paid=True)
                await self.job(db, paid=True)
                self.assertTrue((await db.check_enqueue_allowed(5, **limits)).allowed)
                await self.job(db)
                check = await db.check_enqueue_allowed(5, **limits)
                self.assertEqual(check.reason, "hourly_limit")
                self.assertTrue((await db.check_enqueue_allowed(5, skip_rate_limits=True, **limits)).allowed)
                strict = dict(limits, user_max_active_jobs=3)
                check = await db.check_enqueue_allowed(5, skip_rate_limits=True, **strict)
                self.assertEqual(check.reason, "active_limit")  # paid videos still wait their turn
            finally:
                await db.close()

        run(go())

    def test_refund_takes_unused_videos_back_once(self) -> None:
        async def go() -> None:
            db = await self.open()
            try:
                await db.add_payment(user_id=5, charge_id="c1", videos=4, stars=100, payload="pack:4:100")
                await db.spend_paid_video(5)
                await db.spend_paid_video(5)
                self.assertEqual(await db.mark_refunded("c1"), (2, 0))
                self.assertIsNone(await db.mark_refunded("c1"))
                self.assertIsNone(await db.mark_refunded("nope"))
                totals = await db.payment_totals()
                self.assertEqual((totals["count"], totals["refunds"]), (0, 1))
            finally:
                await db.close()

        run(go())

    def test_old_database_gets_new_columns(self) -> None:
        async def go() -> None:
            db = await self.open()
            await db.close()
            db = await self.open()  # migration runs twice without errors
            try:
                await self.job(db, paid=True)
                rows = await db.fetch_all("SELECT paid FROM jobs;")
                self.assertEqual(int(rows[0]["paid"]), 1)
            finally:
                await db.close()

        run(go())


class FreeDayTests(DbCase):
    """One free video per calendar day (UTC+5 by default); an unused one does not pile up."""

    def test_day_start_and_labels(self) -> None:
        from bot import utc_label
        from config import _utc_offset
        from db import local_day_start

        # 2026-12-21 18:59 UTC is 23:59 in Almaty; 19:00 UTC is already the next day there.
        before = time.mktime((2026, 12, 21, 18, 59, 0, 0, 0, 0)) - time.timezone
        self.assertEqual(local_day_start(before, 5) + 86400 - before, 60)
        self.assertEqual(local_day_start(before + 60, 5), before + 60)
        self.assertEqual((utc_label(5), utc_label(-3.5), utc_label(0)), ("UTC+5", "UTC-3:30", "UTC+0"))
        self.assertEqual((_utc_offset("UTC+6", 5), _utc_offset("-2", 5), _utc_offset("x", 5),
                          _utc_offset("20", 5), _utc_offset(None, 5)), (6, -2, 5, 5, 5))

    def test_one_free_video_per_calendar_day(self) -> None:
        async def go() -> None:
            from unittest.mock import patch

            from db import local_day_start

            db = await self.open()
            limits = dict(max_queue_size=30, user_max_active_jobs=5, user_hourly_limit=0, user_daily_limit=1)
            midnight = local_day_start(time.time(), 5) - 2 * 86400
            try:
                async def check(at: float, **kw):  # type: ignore[no-untyped-def]
                    with patch("db.time.time", return_value=at):
                        return await db.check_enqueue_allowed(5, day_start=local_day_start(at, 5), **limits, **kw)

                # Nothing used for days: still only one today.
                with patch("db.time.time", return_value=midnight + 23 * 3600):
                    await self.job(db)
                c = await check(midnight + 23 * 3600 + 60)
                self.assertEqual((c.reason, round(c.retry_after_sec)), ("daily_limit", 3600 - 60))
                # Right after midnight a new one, though the last edit was minutes ago.
                self.assertTrue((await check(midnight + 86400 + 1)).allowed)
                self.assertTrue((await check(midnight + 86400 + 1, skip_rate_limits=True)).allowed)
            finally:
                await db.close()

        run(go())

    def test_two_free_videos_a_day_at_any_hour(self) -> None:
        async def go() -> None:
            from unittest.mock import patch

            from db import local_day_start

            db = await self.open()
            limits = dict(max_queue_size=30, user_max_active_jobs=5, user_hourly_limit=0, user_daily_limit=2)
            midnight = local_day_start(time.time(), 5) - 2 * 86400
            try:
                async def check(at: float):  # type: ignore[no-untyped-def]
                    with patch("db.time.time", return_value=at):
                        return await db.check_enqueue_allowed(5, day_start=local_day_start(at, 5), **limits)

                # Two in the same minute: no wait between them.
                at = midnight + 10 * 3600
                self.assertTrue((await check(at)).allowed)
                with patch("db.time.time", return_value=at):
                    await self.job(db)
                self.assertTrue((await check(at + 30)).allowed)
                with patch("db.time.time", return_value=at + 30):
                    await self.job(db)
                # The third waits for midnight, not for an hour.
                c = await check(at + 60)
                self.assertEqual((c.reason, round(c.retry_after_sec)), ("daily_limit", 14 * 3600 - 60))
                c = await check(midnight + 86400 - 1)
                self.assertEqual(c.reason, "daily_limit")
                # A new day: two again (nothing carried over from an unused day either).
                self.assertTrue((await check(midnight + 86400 + 1)).allowed)
                with patch("db.time.time", return_value=midnight + 86400 + 1):
                    await self.job(db)
                self.assertTrue((await check(midnight + 86400 + 2)).allowed)
                with patch("db.time.time", return_value=midnight + 86400 + 2):
                    await self.job(db)
                self.assertEqual((await check(midnight + 86400 + 3)).reason, "daily_limit")
            finally:
                await db.close()

        run(go())

    def test_free_videos_per_day_setting(self) -> None:
        from config import _free_videos_per_day

        self.assertEqual(
            [_free_videos_per_day(v) for v in (None, "", "2", "3", "0", "-1", "x", "1000", " 1 ")],
            [2, 2, 2, 3, 0, 0, 2, 100, 1],
        )


class RouterTests(DbCase):
    def setUp(self) -> None:
        super().setUp()
        self.admins = {1}

    def router(self, ps: PaymentSettings | None = None, db: JobDatabase | None = None):  # type: ignore[no-untyped-def]
        return create_payments_router(db=db, ps=ps or PaymentSettings(), admin_ids=self.admins)  # type: ignore[arg-type]

    def test_buy_button_sends_stars_invoice(self) -> None:
        async def go() -> None:
            db = await self.open()
            try:
                router = self.router(db=db)
                bot = FakeBot()
                cb = SimpleNamespace(from_user=user(), bot=bot, data="buy:12", answer=AsyncMock(),
                                     message=SimpleNamespace(chat=SimpleNamespace(id=5)))
                await handler(router.callback_query, "handle_buy")(cb)
                inv = bot.invoices[0]
                self.assertEqual(inv["currency"], "XTR")
                self.assertEqual(inv["provider_token"], "")
                self.assertEqual(inv["payload"], "pack:12:250")
                self.assertEqual([p.amount for p in inv["prices"]], [250])
                cb.data = "buy:7"  # not a pack
                await handler(router.callback_query, "handle_buy")(cb)
                self.assertEqual(len(bot.invoices), 1)
                msg = message(bot, user())
                await handler(router.message, "cmd_buy")(msg)
                self.assertIn("250", bot.sent[-1][1])
            finally:
                await db.close()

        run(go())

    def test_pre_checkout_answers(self) -> None:
        async def go() -> None:
            db = await self.open()
            try:
                router = self.router(db=db)
                for payload, total, ok in (("pack:4:100", 100, True), ("pack:4:100", 50, False),
                                           ("hack", 1, False)):
                    query = SimpleNamespace(invoice_payload=payload, currency="XTR", total_amount=total,
                                            from_user=user(), answer=AsyncMock())
                    await handler(router.pre_checkout_query, "handle_pre_checkout")(query)
                    self.assertEqual(query.answer.await_args.kwargs["ok"], ok)
            finally:
                await db.close()

        run(go())

    def test_successful_payment_adds_videos_once_and_admin_refunds(self) -> None:
        async def go() -> None:
            db = await self.open()
            try:
                router = self.router(db=db)
                bot = FakeBot()
                paid = SimpleNamespace(invoice_payload="pack:30:500", currency="XTR", total_amount=500,
                                       telegram_payment_charge_id="ch_1")
                msg = message(bot, user(), successful_payment=paid)
                await handler(router.message, "handle_paid")(msg)
                await handler(router.message, "handle_paid")(msg)
                self.assertEqual(await db.get_paid_videos(5), 30)
                self.assertEqual(len(msg.replies), 1)
                self.assertTrue(any(chat == 1 and "500" in text for chat, text, _ in bot.sent))  # admin told

                listing = message(bot, user(1, "khissab"))
                await handler(router.message, "cmd_payments")(listing, CommandObject(command="payments"))
                self.assertIn("ch_1", listing.replies[-1])
                outsider = message(bot, user(9))
                await handler(router.message, "cmd_refund")(outsider, CommandObject(command="refund", args="ch_1"))
                self.assertEqual(bot.refunds, [])

                admin = message(bot, user(1, "khissab"))
                await handler(router.message, "cmd_refund")(admin, CommandObject(command="refund", args="ch_1"))
                self.assertEqual(bot.refunds, [(5, "ch_1")])
                self.assertEqual(await db.get_paid_videos(5), 0)
                await handler(router.message, "cmd_refund")(admin, CommandObject(command="refund", args="ch_1"))
                self.assertEqual(len(bot.refunds), 1)
            finally:
                await db.close()

        run(go())

    def test_refund_error_changes_nothing(self) -> None:
        async def go() -> None:
            db = await self.open()
            try:
                await db.add_payment(user_id=5, charge_id="c9", videos=4, stars=100, payload="pack:4:100",
                                     now=time.time())
                router = self.router(db=db)
                bot = FakeBot()
                bot.refund_error = RuntimeError("CHARGE_ALREADY_REFUNDED")
                admin = message(bot, user(1))
                await handler(router.message, "cmd_refund")(admin, CommandObject(command="refund", args="c9"))
                self.assertIn("CHARGE_ALREADY_REFUNDED", admin.replies[-1])
                self.assertEqual(await db.get_paid_videos(5), 4)
            finally:
                await db.close()

        run(go())

    def test_support_and_terms(self) -> None:
        async def go() -> None:
            db = await self.open()
            try:
                router = self.router(db=db)
                bot = FakeBot()
                msg = message(bot, user())
                await handler(router.message, "cmd_paysupport")(msg)
                await handler(router.message, "cmd_terms")(msg)
                self.assertIn("@khissab", msg.replies[0])
                self.assertIn("Stars", msg.replies[1])
            finally:
                await db.close()

        run(go())


if __name__ == "__main__":
    unittest.main()
