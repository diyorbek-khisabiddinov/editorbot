"""Tests for the admin /bonus command: giving bonus videos with a message that says why."""

from __future__ import annotations

import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter

import bonus_bot
from bonus_bot import MAX_REASON, MAX_TARGETS, MAX_VIDEOS, BonusRequest, create_bonus_router, gift_text, parse_bonus, resume_gifts
from db import JobDatabase
from i18n import LANGS, t
from menu import ADMIN_COMMANDS, APP_COMMANDS, USER_COMMANDS
from stats import InvitesQuery, collect_invites

ADMIN = 9


def run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


async def no_sleep(_sec: float) -> None:
    return None


def handler(router, kind: str, name: str):  # type: ignore[no-untyped-def]
    for h in getattr(router, kind).handlers:
        if h.callback.__name__ == name:
            return h.callback
    raise KeyError(name)


class FakeBot:
    """Telegram as it is now: `names` = who holds which username today."""

    def __init__(self, names: dict[int, str | None] | None = None, blocked: set[int] | None = None,
                 broken: set[int] | None = None, retry_for: set[int] | None = None) -> None:
        self.names = names or {}
        self.blocked = blocked or set()
        self.broken = broken or set()
        self.retry_for = retry_for or set()
        self.sent: list[tuple[int, str]] = []

    async def get_chat(self, user_id):  # type: ignore[no-untyped-def]
        if user_id not in self.names:
            raise RuntimeError("chat not found")
        return SimpleNamespace(username=self.names[user_id], first_name="Ism", last_name=None)

    async def send_message(self, chat_id, text, **_kw):  # type: ignore[no-untyped-def]
        if chat_id in self.blocked:
            raise TelegramForbiddenError(None, "Forbidden: bot was blocked by the user")
        if chat_id in self.broken:
            raise OSError("network")
        if chat_id in self.retry_for:
            self.retry_for.discard(chat_id)
            raise TelegramRetryAfter(None, "Too Many Requests", retry_after=0)
        self.sent.append((chat_id, text))

    def to(self, user_id: int) -> list[str]:
        return [text for uid, text in self.sent if uid == user_id]


class BonusCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "bot.db"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    async def open(self, people: dict[int, tuple[str | None, str]] | None = None) -> JobDatabase:
        """people: user id -> (username, bot language)."""
        db = JobDatabase(self.path)
        await db.connect()
        for uid, (username, lang) in (people or {}).items():
            await db.touch_user(uid, username=username, first_name="Ism", update_profile=True)
            await db.set_ui_lang(uid, lang)
        return db

    async def ask(self, router, bot, text: str, uid: int = ADMIN) -> list[tuple[str, dict]]:  # type: ignore[no-untyped-def]
        answers: list[tuple[str, dict]] = []

        async def answer(body, **kw):  # type: ignore[no-untyped-def]
            answers.append((body, kw))

        await handler(router, "message", "cmd_bonus")(SimpleNamespace(
            from_user=SimpleNamespace(id=uid), chat=SimpleNamespace(id=uid), text=text, bot=bot, answer=answer))
        return answers

    async def press(self, router, bot, data: str, uid: int = ADMIN) -> tuple[str | None, list[str]]:  # type: ignore[no-untyped-def]
        """Presses a button; returns the pop-up text and what the preview was changed to."""
        toasts: list[str | None] = []
        edits: list[str] = []

        async def answer(text=None, **_kw):  # type: ignore[no-untyped-def]
            toasts.append(text)

        async def edit_text(text, **_kw):  # type: ignore[no-untyped-def]
            edits.append(text)

        await handler(router, "callback_query", "handle_bonus")(SimpleNamespace(
            data=data, from_user=SimpleNamespace(id=uid), bot=bot, answer=answer,
            message=SimpleNamespace(chat=SimpleNamespace(id=uid), edit_text=edit_text)))
        await asyncio.gather(*router.bonus_tasks)
        return toasts[-1], edits


def buttons(answer: tuple[str, dict]) -> list[str]:
    return [b.callback_data for b in answer[1]["reply_markup"].inline_keyboard[0]]


class ParseTests(unittest.TestCase):
    def test_who_how_many_why(self) -> None:
        self.assertEqual(parse_bonus("@Ali 5 Konkursda yutdingiz"),
                         BonusRequest(False, ("ali",), 5, "Konkursda yutdingiz"))
        self.assertEqual(parse_bonus("@ali, vali_1 @ALI 123456789 +3 1-o'rin\nuchun"),
                         BonusRequest(False, ("ali", "vali_1", "123456789"), 3, "1-o'rin\nuchun"))
        self.assertEqual(parse_bonus("Hammaga 1 ta Yangi yil"), BonusRequest(True, (), 1, "Yangi yil"))
        self.assertEqual(parse_bonus("@ali 5ta 2 oy birga").reason, "2 oy birga")
        self.assertEqual(parse_bonus("@ali 2 taklif uchun").reason, "taklif uchun")

    def test_mistakes_are_explained(self) -> None:
        for args, part in (
            ("5 sabab", "Kimga"), ("@ali sabab", "Nechta"), ("@ali 5", "Nima uchun"), ("@ali 0 a", str(MAX_VIDEOS)),
            (f"@ali {MAX_VIDEOS + 1} a", str(MAX_VIDEOS)), ("@ali 1000 a", str(MAX_VIDEOS)), ("@ali -5 a", "«-5»"),
            ("hammaga @ali 1 a", "ikkalasi"), ("@ali 1 " + "a" * (MAX_REASON + 1), str(MAX_REASON)),
            (" ".join(f"@user{i}" for i in range(MAX_TARGETS + 1)) + " 1 a", str(MAX_TARGETS)),
        ):
            with self.subTest(args=args[:30]), self.assertRaises(ValueError) as caught:
                parse_bonus(args)
            self.assertIn(part, str(caught.exception))

    def test_texts_and_menu(self) -> None:
        for lang in LANGS:
            text = gift_text(lang, 5, "<b>1</b> & {x}", 8)
            self.assertIn("&lt;b&gt;1&lt;/b&gt; &amp; {x}", text)
            self.assertIn("5", text)
            self.assertIn("8", text)
            self.assertTrue(t(lang, "cmd.bonus"))
        self.assertIn("bonus", ADMIN_COMMANDS)
        self.assertNotIn("bonus", USER_COMMANDS + APP_COMMANDS)


class CommandTests(BonusCase):
    def test_preview_then_videos_and_message(self) -> None:
        async def go() -> None:
            db = await self.open({1: ("ali", "uz"), 2: ("vali", "uz")})
            router = create_bonus_router(db=db, admin_ids={ADMIN})
            bot = FakeBot({1: "ali", 2: "vali"})
            answers = await self.ask(router, bot, "/bonus @ali 5 Konkurs <1-o'rin>")
            self.assertIn("@ali", answers[0][0])
            self.assertIn("0 → 5", answers[0][0])
            self.assertIn(gift_text("uz", 5, "Konkurs <1-o'rin>", 5), answers[0][0])
            self.assertEqual((await db.get_bonus_videos(1), bot.sent), (0, []))  # nothing before the button

            toast, edits = await self.press(router, bot, buttons(answers[0])[0])
            self.assertIn("Berildi", toast)
            self.assertIn("1 kishiga 5 tadan", edits[0])
            self.assertEqual((await db.get_bonus_videos(1), await db.get_bonus_videos(2)), (5, 0))
            self.assertEqual(bot.to(1), [gift_text("uz", 5, "Konkurs <1-o'rin>", 5)])
            self.assertIn("Xabar bordi: 1", bot.to(ADMIN)[0])
            await db.close()

        run(go())

    def test_double_press_gives_once_and_cancel_gives_nothing(self) -> None:
        async def go() -> None:
            db = await self.open({1: ("ali", "uz")})
            router = create_bonus_router(db=db, admin_ids={ADMIN})
            bot = FakeBot({1: "ali"})
            yes, _ = buttons((await self.ask(router, bot, "/bonus @ali 5 a"))[0])
            await asyncio.gather(self.press(router, bot, yes), self.press(router, bot, yes))
            toast, _ = await self.press(router, bot, yes)
            self.assertIn("allaqachon berilgan", toast)
            # After a restart the old button knows it too.
            toast, _ = await self.press(create_bonus_router(db=db, admin_ids={ADMIN}), bot, yes)
            self.assertIn("allaqachon berilgan", toast)
            self.assertEqual((await db.get_bonus_videos(1), len(bot.to(1))), (5, 1))
            self.assertEqual(await db.give_gifts(yes.split(":")[2], ADMIN, 5, {1: "a"}), 0)

            yes, no = buttons((await self.ask(router, bot, "/bonus @ali 5 a"))[0])
            _, edits = await self.press(router, bot, no)
            self.assertIn("berilmadi", edits[0])
            toast, _ = await self.press(router, bot, yes)
            self.assertIn("Eskirgan", toast)
            self.assertEqual((await db.get_bonus_videos(1), len(bot.to(1))), (5, 1))
            await db.close()

        run(go())

    def test_failed_write_gives_nothing_and_keeps_the_button(self) -> None:
        async def go() -> None:
            db = await self.open({1: ("ali", "uz")})
            router = create_bonus_router(db=db, admin_ids={ADMIN})
            bot = FakeBot({1: "ali"})
            yes, _ = buttons((await self.ask(router, bot, "/bonus @ali 5 a"))[0])
            real, db.give_gifts = db.give_gifts, AsyncMock(side_effect=RuntimeError("disk full"))
            toast, edits = await self.press(router, bot, yes)
            self.assertIn("Xatolik", toast)
            self.assertEqual((edits, bot.sent), ([], []))
            db.give_gifts = real
            await self.press(router, bot, yes)
            self.assertEqual(await db.get_bonus_videos(1), 5)
            await db.close()

        run(go())

    def test_only_admins(self) -> None:
        async def go() -> None:
            db = await self.open({1: ("ali", "uz")})
            router = create_bonus_router(db=db, admin_ids={ADMIN})
            bot = FakeBot({1: "ali"})
            self.assertEqual(await self.ask(router, bot, "/bonus @ali 5 a", uid=1), [])
            yes, _ = buttons((await self.ask(router, bot, "/bonus @ali 5 a"))[0])
            await self.press(router, bot, yes, uid=1)
            self.assertEqual((await db.get_bonus_videos(1), bot.sent), (0, []))
            await self.press(router, bot, yes)  # a stranger's press did not use the button up
            self.assertEqual(await db.get_bonus_videos(1), 5)
            self.assertIn("/bonus @ali", (await self.ask(router, bot, "/bonus"))[0][0])
            self.assertIn("Nechta", (await self.ask(router, bot, "/bonus @ali"))[0][0])
            await db.close()

        run(go())

    def test_everyone_in_their_own_language(self) -> None:
        async def go() -> None:
            db = await self.open({1: ("ali", "uz"), 2: ("vera", "ru"), 3: (None, "kk"), 4: ("gone", "uz")})
            await db.mark_blocked(4)
            await db.set_notify_off(2, True)  # reminders off: a gift still arrives
            words = {"uz": "Yangi yil", "ru": "Новый год", "kk": "Жаңа жыл", "en": "New year"}
            ai = SimpleNamespace(enabled=lambda job: True, chat_json=AsyncMock(return_value={"source": "uz", **words}))
            router = create_bonus_router(db=db, admin_ids={ADMIN}, ai=ai)
            bot = FakeBot(retry_for={2})
            answers = await self.ask(router, bot, "/bonus hammaga 2 Yangi yil")
            self.assertIn("3 kishiga 2 tadan", answers[0][0])
            for lang in ("uz", "ru", "kk"):
                self.assertIn(words[lang], answers[0][0])
            self.assertNotIn(words["en"], answers[0][0])  # nobody here uses it
            await self.press(router, bot, buttons(answers[0])[0])
            for uid, lang in ((1, "uz"), (2, "ru"), (3, "kk")):
                self.assertEqual(bot.to(uid), [gift_text(lang, 2, words[lang], 2)])
            self.assertEqual(await db.get_bonus_videos(4), 0)
            await db.close()

        run(go())

    def test_reason_goes_as_written_without_ai(self) -> None:
        async def go() -> None:
            db = await self.open({2: ("vera", "ru")})
            bot = FakeBot({2: "vera"})
            broken = SimpleNamespace(enabled=lambda job: True, chat_json=AsyncMock(side_effect=RuntimeError("503")))
            for ai in (None, broken):
                router = create_bonus_router(db=db, admin_ids={ADMIN}, ai=ai)
                answers = await self.ask(router, bot, "/bonus @vera 1 Rahmat")
                self.assertIn("tarjima qilib bo'lmadi", answers[0][0])
                await self.press(router, bot, buttons(answers[0])[0])
            self.assertEqual(bot.to(2), [gift_text("ru", 1, "Rahmat", 1), gift_text("ru", 1, "Rahmat", 2)])
            await db.close()

        run(go())

    def test_message_that_cannot_be_delivered(self) -> None:
        async def go() -> None:
            db = await self.open({1: ("ali", "uz"), 2: ("vali", "uz"), 3: ("gani", "uz")})
            router = create_bonus_router(db=db, admin_ids={ADMIN})
            bot = FakeBot({1: "ali"}, blocked={2}, broken={3})
            answers = await self.ask(router, bot, "/bonus @ali @vali @gani 4 a")
            await self.press(router, bot, buttons(answers[0])[0])
            report = bot.to(ADMIN)[0]
            self.assertIn("Xabar bordi: 1", report)
            self.assertIn("bloklagan, xabar bormadi: 1\n• @vali", report)
            self.assertIn("Xatolik, xabar bormadi: 1\n• @gani", report)
            self.assertEqual([await db.get_bonus_videos(u) for u in (1, 2, 3)], [4, 4, 4])
            # Known as blocked now: the next preview says so before anything is given.
            self.assertIn("botni bloklagan", (await self.ask(router, bot, "/bonus @vali 1 a"))[0][0])
            await db.close()

        run(go())

    def test_long_lists_fit_in_one_message(self) -> None:
        async def go() -> None:
            people = {10**14 + i: (f"u{i:02d}" + "x" * 28, LANGS[i % 4]) for i in range(MAX_TARGETS)}
            db = await self.open(people)
            long = {lang: "я" * bonus_bot.MAX_TRANSLATED for lang in LANGS}
            ai = SimpleNamespace(enabled=lambda job: True, chat_json=AsyncMock(return_value={"source": "uz", **long}))
            router = create_bonus_router(db=db, admin_ids={ADMIN}, ai=ai)
            bot = FakeBot(blocked=set(people))
            names = " ".join(f"@{name}" for name, _ in people.values())
            answers = await self.ask(router, bot, f"/bonus {names} 100 {'я' * MAX_REASON}")
            self.assertLess(len(answers[0][0]), 4096)
            await self.press(router, bot, buttons(answers[0])[0])
            self.assertLess(len(bot.to(ADMIN)[0]), 4096)
            await db.close()

        run(go())


class WhoTests(BonusCase):
    def test_username_that_moved_to_another_account(self) -> None:
        async def go() -> None:
            db = await self.open({1: ("ali", "uz"), 2: ("ali", "uz"), 3: ("vali", "uz")})
            router = create_bonus_router(db=db, admin_ids={ADMIN})
            # Both are stored as @ali, today only 2 is; @vali has renamed.
            answers = await self.ask(router, FakeBot({1: "old_ali", 2: "ali", 3: "vali2"}), "/bonus @ali @vali 5 a")
            self.assertIn("<code>2</code>", answers[0][0])
            self.assertNotIn("<code>1</code>", answers[0][0])
            self.assertIn("❓ @vali", answers[0][0])
            self.assertIn("1 kishiga", answers[0][0])
            await db.close()

        run(go())

    def test_nobody_is_guessed(self) -> None:
        async def go() -> None:
            db = await self.open({100001: ("ali", "uz"), 100002: ("ali", "uz"), 100003: (None, "uz")})
            router = create_bonus_router(db=db, admin_ids={ADMIN})
            bot = FakeBot({100003: None})  # Telegram tells nothing about the two @ali
            for text in ("/bonus @ali 5 a", "/bonus @nobody 5 a", "/bonus 555555 5 a"):
                answers = await self.ask(router, bot, text)
                self.assertIn("Hech kim topilmadi", answers[0][0])
                self.assertNotIn("reply_markup", answers[0][1])
            self.assertIn("1 kishiga", (await self.ask(router, bot, "/bonus 100003 100003 5 a"))[0][0])
            await db.close()

        run(go())


class BalanceTests(BonusCase):
    def test_gifts_leave_invite_cap_and_statistics_alone(self) -> None:
        async def go() -> None:
            db = await self.open({1: ("ali", "uz"), 2: ("vali", "uz")})
            await db.give_gifts("b1", ADMIN, 40, {1: "a"})
            # 40 gifts do not use up the 30 a person can hold from invites.
            self.assertEqual(await db.give_bonus_videos(1, 3, cap=30, reason="invite", other_id=2), (3, 43))
            self.assertEqual(await db.give_bonus_videos(1, 50, cap=30, reason="invite", other_id=2), (27, 70))
            self.assertEqual(await db.give_bonus_videos(1, 3, cap=30, reason="invite", other_id=2), (0, 70))
            # Invite videos are used first, so the next invite counts again.
            self.assertEqual(await db.spend_bonus_video(1), 69)
            self.assertEqual(await db.give_bonus_videos(1, 3, cap=30, reason="invite", other_id=2), (1, 70))
            for _ in range(70):
                await db.spend_bonus_video(1)
            self.assertEqual((await db.get_bonus_videos(1), await db.spend_bonus_video(1)), (0, None))
            row = (await db.fetch_all("SELECT gift_videos FROM users WHERE user_id = 1;"))[0]
            self.assertEqual(row["gift_videos"], 0)
            await db.give_gifts("b2", ADMIN, 7, {2: "a"})
            report = await collect_invites(db, InvitesQuery())
            self.assertEqual(report.bonus_to_inviters, 31)
            self.assertEqual([r.user_id for r in report.rows], [1])
            await db.close()

        run(go())

    def test_messages_cut_off_by_a_restart_go_out_once(self) -> None:
        async def go() -> None:
            db = await self.open({1: ("ali", "uz"), 2: ("vali", "ru")})
            await db.give_gifts("b1", ADMIN, 2, {1: "a", 2: "b"})
            await db.set_gift_status(1, "ok")  # the first one was sent before the bot stopped
            await db.close()

            db = await self.open()
            bot = FakeBot()
            await resume_gifts(db, bot, await db.unsent_gift_batches(), sleep=no_sleep)
            self.assertEqual((bot.to(1), bot.to(2)), ([], [gift_text("ru", 2, "b", 2)]))
            self.assertIn("Xabar bordi: 2", bot.to(ADMIN)[0])
            self.assertEqual(await db.unsent_gift_batches(), [])
            self.assertEqual(await db.get_bonus_videos(2), 2)
            await db.close()

        run(go())

    def test_old_database_gets_the_new_parts(self) -> None:
        async def go() -> None:
            db = await self.open({1: ("ali", "uz")})
            conn = db._require_conn()
            await conn.execute("UPDATE users SET bonus_videos = 6;")
            await conn.execute("ALTER TABLE users DROP COLUMN gift_videos;")
            await conn.execute("DROP TABLE bonus_gifts;")
            await conn.commit()
            await db.close()
            db = await self.open()
            self.assertEqual(await db.get_bonus_videos(1), 6)
            self.assertEqual(await db.give_gifts("b1", ADMIN, 2, {1: "a", 777: "never wrote to the bot"}), 1)
            self.assertEqual(await db.get_bonus_videos(1), 8)
            await db.close()

        run(go())


if __name__ == "__main__":
    unittest.main()
