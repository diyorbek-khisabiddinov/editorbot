"""/start while the app is connected: the clip, the words for each person, and what goes out when the
clip can't; the words above the Start button."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

from app_buttons import AppButtons
from db import JobDatabase
from i18n import LANGS, t
from miniapp import MiniApp
from start_view import CLIPS, StartView, describe
from tests.test_miniapp import FakeBot, config, live

ADDRESS = "https://one.trycloudflare.com"


class Telegram(FakeBot):
    def __init__(self, *errors: str) -> None:
        super().__init__()
        self.errors, self.out = list(errors), []

    async def send_animation(self, chat_id, animation, **kw):  # type: ignore[no-untyped-def]
        self.out.append(("clip", animation, kw["caption"], kw["reply_markup"]))
        if self.errors and (error := self.errors.pop(0)):
            raise RuntimeError(error)
        return SimpleNamespace(message_id=1, animation=SimpleNamespace(file_id="ID" + str(len(self.out))))

    async def send_message(self, chat_id, text, **kw):  # type: ignore[no-untyped-def]
        self.out.append(("text", None, text, kw.get("reply_markup")))
        if self.errors and (error := self.errors.pop(0)):
            raise RuntimeError(error)
        return SimpleNamespace(message_id=2)


class StartTests(unittest.TestCase):
    def go(self, body, *, address: str | None = ADDRESS, **cfg) -> None:  # type: ignore[no-untyped-def]
        async def run(tmp: str) -> None:
            db = JobDatabase(Path(tmp) / "b.db")
            await db.connect()
            try:
                app = MiniApp(config(**cfg), db, fetch=live)
                app.address = lambda: address
                await body(SimpleNamespace(db=db, app=app, view=StartView(app), user=SimpleNamespace(id=5, username="ali")))
            finally:
                await db.close()

        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(run(tmp))

    @staticmethod
    async def videos(db, n: int) -> None:  # type: ignore[no-untyped-def]
        for i in range(n):
            await db.enqueue_job(user_id=5, chat_id=5, file_id="f", file_unique_id=f"u{i}", file_size_bytes=1, duration_sec=9.0,
                                 style="viral", status_message_id=1, options_json="{}")

    def test_the_clip_goes_up_once(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            bot = Telegram()
            for _ in range(2):
                self.assertTrue(await env.view.send(bot, 5, env.user, "uz"))
            (_, first, text, markup), (_, second, *_rest) = bot.out
            self.assertEqual(Path(first.path), CLIPS / "start_uz.mp4")
            self.assertEqual(second, "ID1")
            self.assertEqual(text, t("uz", "chat.start") + "\n\n" + t("uz", "chat.free", daily=2))
            [[button]] = markup.inline_keyboard
            self.assertEqual((button.text, button.style), (t("uz", "chat.first_btn"), "success"))
            self.assertIn("#up=", button.web_app.url)
            await env.view.send(bot, 5, env.user, "ru")  # each language has its own
            self.assertEqual(Path(bot.out[-1][1].path).name, "start_ru.mp4")

        self.go(body)

    def test_the_text_goes_out_whatever_happens_to_the_clip(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            await env.view.send(Telegram(), 5, env.user, "uz")
            forgot = Telegram("Bad Request: wrong file identifier")
            await env.view.send(forgot, 5, env.user, "uz")
            self.assertEqual([k for k, *_ in forgot.out], ["clip", "clip"])  # by its id, then it goes up again
            slow = Telegram("Request timeout error")
            self.assertTrue(await env.view.send(slow, 5, env.user, "uz"))
            self.assertEqual([k for k, *_ in slow.out], ["clip", "text"])
            self.assertEqual(slow.out[0][2:], slow.out[1][2:])  # the same words, the same button
            lost = StartView(env.app, clips=Path("/no/such/folder"))
            bot = Telegram()
            self.assertTrue(await lost.send(bot, 5, env.user, "uz"))
            self.assertEqual([k for k, *_ in bot.out], ["text"])
            refused = Telegram("Bad Request: BUTTON_URL_INVALID", "Bad Request: BUTTON_URL_INVALID", "Bad Request: BUTTON_URL_INVALID")
            self.assertFalse(await env.view.send(refused, 5, env.user, "uz"))  # the caller sends its own

        self.go(body)

    def test_the_old_bottom_button_goes_first(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            await env.db.log_event(5, "app_kb_on")
            bot = Telegram()
            for _ in range(2):
                await env.view.send(bot, 5, env.user, "uz")
            self.assertEqual([(kind, text) for kind, _, text, _ in bot.out if kind == "text"], [("text", "👋")])
            self.assertEqual([kind for kind, *_ in bot.out], ["text", "clip", "clip"])

        self.go(body)

    def test_not_connected_sends_nothing(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            bot = Telegram()
            self.assertFalse(await env.view.send(bot, 5, env.user, "uz"))
            self.assertEqual(bot.out, [])

        self.go(body, address=None)

    def test_words_for_each_person(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            async def last() -> tuple[str, str, str]:
                text, button, go = await env.view.words(env.user, "uz")
                return text.split("\n\n")[-1], button, go

            await env.db.touch_user(5)
            edit = t("uz", "chat.start_btn")
            self.assertEqual(await last(), (t("uz", "chat.free", daily=2), t("uz", "chat.first_btn"), ""))
            await self.videos(env.db, 1)
            self.assertEqual(await last(), (t("uz", "chat.left", left=1), edit, ""))
            await self.videos(env.db, 1)
            line, button, go = await last()
            self.assertTrue(line.startswith(t("uz", "chat.none", daily=2)))
            self.assertIn(t("uz", "chat.none_invite", n=3), line)
            self.assertEqual((button, go), (t("uz", "chat.invite_btn", n=3), "inv"))
            await env.db.add_payment(user_id=5, charge_id="c", videos=4, stars=100, payload="p")
            self.assertEqual(await last(), (t("uz", "chat.left", left=4), edit, ""))

        self.go(body)

    def test_a_friend_s_gift_goes_first(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            await env.db.touch_user(9)
            await env.db.touch_user(5)
            await env.db.set_referrer(5, 9)
            await env.db.give_bonus_videos(5, 3, cap=30, reason="x")
            text, button, _ = await env.view.words(env.user, "uz")
            self.assertTrue(text.startswith(t("uz", "chat.gift", bonus=3)))
            self.assertEqual(button, t("uz", "chat.first_btn"))

        self.go(body)

    def test_an_admin_reads_no_count(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            owner = SimpleNamespace(id=5, username="khissab")
            self.assertEqual((await env.view.words(owner, "uz"))[0], t("uz", "chat.start"))

        self.go(body)

    def test_every_language_has_a_small_clip_and_short_words(self) -> None:
        self.assertEqual(len({(CLIPS / f"start_{x}.mp4").read_bytes() for x in LANGS}), len(LANGS))  # each its own
        for lang in LANGS:
            clip = CLIPS / f"start_{lang}.mp4"
            self.assertIn(b"ftyp", clip.read_bytes()[:16])
            self.assertLess(clip.stat().st_size, 1_200_000)  # sent once, then by its file id
            self.assertLess(len(t(lang, "chat.start")), 160)
            self.assertLessEqual(len(t(lang, "about.long")), 512)  # Telegram's limits
            self.assertLessEqual(len(t(lang, "about.short")), 120)

    def test_a_renewed_button_keeps_its_color(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            buttons, edited = AppButtons(env.db, pause=0), []

            async def edit(**kw):  # type: ignore[no-untyped-def]
                edited.append(kw["reply_markup"].inline_keyboard[0][0])

            button = InlineKeyboardButton(text="x", web_app=WebAppInfo(url=env.app.live_url(ADDRESS)), style="success")
            await buttons.note(SimpleNamespace(chat_id=5, reply_markup=InlineKeyboardMarkup(inline_keyboard=[[button]])),
                               SimpleNamespace(message_id=1, chat=SimpleNamespace(id=5)))
            await buttons.refresh(SimpleNamespace(edit_message_reply_markup=edit), "https://two.trycloudflare.com")
            self.assertEqual([b.style for b in edited], ["success"])

        self.go(body)


class DescribeTests(unittest.TestCase):
    def test_only_where_the_owner_wrote_nothing(self) -> None:
        long, short = {"ru": "Мой текст"}, {}

        def pair(store: dict, field: str):  # type: ignore[no-untyped-def]
            async def get(language_code: str = ""):  # type: ignore[no-untyped-def]
                return SimpleNamespace(**{field: store.get(language_code, "")})

            async def put(language_code: str = "", **kw) -> None:  # type: ignore[no-untyped-def]
                store[language_code] = kw[field]
            return get, put

        (a, b), (c, d) = pair(long, "description"), pair(short, "short_description")
        bot = SimpleNamespace(get_my_description=a, set_my_description=b, get_my_short_description=c, set_my_short_description=d)
        self.assertEqual(asyncio.run(describe(bot)), 7)
        self.assertEqual(long["ru"], "Мой текст")
        self.assertEqual((long[""], short["en"]), (t("uz", "about.long"), t("en", "about.short")))
        self.assertEqual(asyncio.run(describe(bot)), 0)

        async def broken(**kw):  # type: ignore[no-untyped-def]
            raise RuntimeError("offline")

        bot.get_my_description = broken
        self.assertEqual(asyncio.run(describe(bot)), 0)


if __name__ == "__main__":
    unittest.main()
