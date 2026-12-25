"""Tests for the required channel subscription check (no network, no aiogram needed)."""

from __future__ import annotations

import asyncio
import os
import unittest
from unittest import mock

from config import load_settings
from i18n import LANGS, t
from subscription import (
    SubscriptionChecker,
    SubscriptionSettings,
    channel_link,
    normalize_channel,
    status_is_member,
)


class FakeTelegram:
    """Stands in for bot.get_chat_member: a status per user, or an error for every call."""

    def __init__(self, statuses: dict[int, tuple[str, bool | None]] | None = None, error: Exception | None = None):
        self.statuses = statuses or {}
        self.error = error
        self.calls: list[tuple[object, int]] = []

    async def __call__(self, channel: str | int, user_id: int) -> tuple[str, bool | None]:
        self.calls.append((channel, user_id))
        if self.error is not None:
            raise self.error
        return self.statuses.get(user_id, ("left", None))


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


class NormalizeTests(unittest.TestCase):
    def test_forms(self) -> None:
        for raw in ("@khissabiddin", "khissabiddin", "t.me/khissabiddin", "https://t.me/khissabiddin/"):
            self.assertEqual(normalize_channel(raw), "@khissabiddin")
        self.assertEqual(normalize_channel("-1001234567890"), -1001234567890)
        self.assertIsNone(normalize_channel(""))
        self.assertIsNone(normalize_channel("   "))
        self.assertIsNone(normalize_channel(None))
        with self.assertRaises(ValueError):
            normalize_channel("not a channel!")

    def test_link(self) -> None:
        self.assertEqual(channel_link("@khissabiddin"), "https://t.me/khissabiddin")
        self.assertEqual(channel_link(-1001, "https://t.me/+abc"), "https://t.me/+abc")
        self.assertEqual(channel_link(-1001), "")

    def test_statuses(self) -> None:
        for status in ("creator", "administrator", "member", "MEMBER"):
            self.assertTrue(status_is_member(status, None))
        self.assertTrue(status_is_member("restricted", True))
        self.assertFalse(status_is_member("restricted", False))
        self.assertFalse(status_is_member("left", None))
        self.assertFalse(status_is_member("kicked", None))


class CheckerTests(unittest.TestCase):
    def make(self, fake: FakeTelegram, **kw):  # type: ignore[no-untyped-def]
        self.alerts: list[str] = []

        async def notify(text: str) -> None:
            self.alerts.append(text)

        self.clock = Clock()
        settings = SubscriptionSettings(channel="@khissabiddin", cache_sec=600, alert_cooldown_sec=3600)
        return SubscriptionChecker(settings, fake, notify=notify, clock=self.clock, **kw)

    def test_off_when_no_channel(self) -> None:
        fake = FakeTelegram()
        checker = SubscriptionChecker(SubscriptionSettings(), fake)
        self.assertFalse(checker.enabled)
        self.assertTrue(run(checker.is_allowed(1)))
        self.assertEqual(fake.calls, [])

    def test_member_allowed_and_cached(self) -> None:
        fake = FakeTelegram({1: ("member", None)})
        checker = self.make(fake)
        self.assertTrue(run(checker.is_allowed(1)))
        self.assertTrue(run(checker.is_allowed(1)))
        self.assertEqual(len(fake.calls), 1)  # second answer came from the cache
        self.clock.now += 601
        self.assertTrue(run(checker.is_allowed(1)))
        self.assertEqual(len(fake.calls), 2)  # cache expired, asked Telegram again

    def test_non_member_blocked_and_never_cached(self) -> None:
        fake = FakeTelegram({2: ("left", None)})
        checker = self.make(fake)
        self.assertFalse(run(checker.is_allowed(2)))
        fake.statuses[2] = ("member", None)  # user subscribes, then presses Check
        self.assertTrue(run(checker.is_allowed(2, fresh=True)))

    def test_fresh_check_sees_unsubscribe(self) -> None:
        fake = FakeTelegram({3: ("member", None)})
        checker = self.make(fake)
        self.assertTrue(run(checker.is_allowed(3)))
        fake.statuses[3] = ("left", None)
        self.assertTrue(run(checker.is_allowed(3)))  # still cached
        self.assertFalse(run(checker.is_allowed(3, fresh=True)))
        self.assertFalse(run(checker.is_allowed(3)))  # cache entry dropped

    def test_admins_exempt(self) -> None:
        fake = FakeTelegram()
        checker = self.make(fake, exempt_ids={42})
        self.assertTrue(run(checker.is_allowed(42)))
        self.assertEqual(fake.calls, [])

    def test_error_fails_open_and_alerts_once_per_cooldown(self) -> None:
        fake = FakeTelegram(error=RuntimeError("Bad Request: member list is inaccessible"))
        checker = self.make(fake)
        self.assertTrue(run(checker.is_allowed(5)))
        self.assertTrue(run(checker.is_allowed(6)))
        self.assertEqual(len(self.alerts), 1)
        self.assertIn("admin", self.alerts[0])
        self.clock.now += 3601
        self.assertTrue(run(checker.is_allowed(7)))
        self.assertEqual(len(self.alerts), 2)

    def test_errors_are_not_cached_as_members(self) -> None:
        fake = FakeTelegram(error=RuntimeError("timeout"))
        checker = self.make(fake)
        self.assertTrue(run(checker.is_allowed(8)))
        fake.error = None
        self.assertFalse(run(checker.is_allowed(8)))  # Telegram works again: user is not subscribed

    def test_failing_notifier_does_not_break_check(self) -> None:
        async def broken(_text: str) -> None:
            raise RuntimeError("chat not found")

        fake = FakeTelegram(error=RuntimeError("boom"))
        checker = SubscriptionChecker(SubscriptionSettings(channel="@khissabiddin"), fake, notify=broken)
        self.assertTrue(run(checker.is_allowed(9)))

    def test_bot_access(self) -> None:
        fake = FakeTelegram({100: ("administrator", None)})
        self.assertTrue(run(self.make(fake).verify_bot_access(100)))
        self.assertEqual(self.alerts, [])

        fake = FakeTelegram({100: ("member", None)})
        self.assertFalse(run(self.make(fake).verify_bot_access(100)))
        self.assertEqual(len(self.alerts), 1)
        self.assertIn("admin emas", self.alerts[0])

        fake = FakeTelegram(error=RuntimeError("chat not found"))
        self.assertFalse(run(self.make(fake).verify_bot_access(100)))
        self.assertEqual(len(self.alerts), 1)


class ConfigAndTextTests(unittest.TestCase):
    def test_env(self) -> None:
        env = {"BOT_TOKEN": "x", "REQUIRED_CHANNEL": "https://t.me/khissabiddin", "REQUIRED_CHANNEL_CACHE_SEC": "60"}
        with mock.patch.dict(os.environ, env, clear=True):
            settings = load_settings(env_file=None)
        self.assertEqual(settings.subscription.channel, "@khissabiddin")
        self.assertEqual(settings.subscription.cache_sec, 60.0)
        self.assertTrue(settings.subscription.enabled)

        with mock.patch.dict(os.environ, {"BOT_TOKEN": "x"}, clear=True):
            self.assertFalse(load_settings(env_file=None).subscription.enabled)

    def test_texts_in_every_language(self) -> None:
        for lang in LANGS:
            self.assertIn("@khissabiddin", t(lang, "sub.free_need", channel="@khissabiddin", daily=1))
            for key in ("sub.btn_join", "sub.btn_check", "sub.not_yet", "sub.ok"):
                self.assertTrue(t(lang, key))
            self.assertLessEqual(len(t(lang, "sub.not_yet")), 200)  # Telegram's alert limit


if __name__ == "__main__":
    unittest.main()
