"""App buttons in older messages get the bot's new address (app_buttons.py), and what they look like."""

from __future__ import annotations

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

from app_buttons import AppButtons, address_in, decode, encode, rows_of, with_address
from db import JobDatabase
from i18n import t
from miniapp import MiniApp, answer_with_app
from tests.test_miniapp import FakeBot, config, live, message, user

try:
    REAL_AIOGRAM = importlib.util.find_spec("aiogram.client.session.base") is not None
except (ImportError, ValueError):
    REAL_AIOGRAM = False
ONE, TWO = "https://one.trycloudflare.com", "https://two.trycloudflare.com"


def markup(url: str, *more: InlineKeyboardButton) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="App", web_app=WebAppInfo(url=url))], list(more)])


def app_url(address: str = ONE, rest: str = "") -> str:
    return f"https://page.example/app/?v=1#up={encode({'u': address, 't': 5, 'k': 'old pass'})}{rest}"


class AddressTests(unittest.TestCase):
    def test_only_the_address_changes(self) -> None:
        url = "https://page.example/t/#tp=pABC&up=" + encode({"u": ONE, "k": "p.a.ss", "s": 120, "m": 400}) + "&go=bal"
        new = with_address(url, TWO, 99.7)
        self.assertEqual(address_in(new), TWO)
        self.assertTrue(new.startswith("https://page.example/t/#tp=pABC&up="))
        self.assertTrue(new.endswith("&go=bal"))
        self.assertEqual(decode(new.split("&up=")[1].split("&")[0]), {"u": TWO, "s": 120, "m": 400, "t": 99})
        for other in ("https://t.me/x", "https://page.example/app/#go=bal"):
            self.assertIsNone(address_in(other))
            self.assertIsNone(rows_of(markup(other)))
        self.assertEqual(address_in("https://x.example/#up=%%%"), "")
        self.assertIsNone(rows_of(None))


class RefreshTests(unittest.TestCase):
    def _run(self, body) -> None:  # type: ignore[no-untyped-def]
        async def go(tmp: str) -> None:
            db = JobDatabase(Path(tmp) / "b.db")
            await db.connect()
            try:
                await body(db)
            finally:
                await db.close()

        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(go(tmp))

    def test_remembered_renewed_and_forgotten(self) -> None:
        async def body(db: JobDatabase) -> None:
            now = [1000.0]
            buttons = AppButtons(db, clock=lambda: now[0], pause=0)
            edits: list[tuple[int, int, str]] = []
            next_id = [0]

            async def telegram(_bot, method):  # type: ignore[no-untyped-def]
                next_id[0] += 1
                return SimpleNamespace(message_id=getattr(method, "message_id", None) or next_id[0],
                                       chat=SimpleNamespace(id=method.chat_id))

            async def send(chat: int, reply_markup=None, **kw) -> None:  # type: ignore[no-untyped-def]
                await buttons.middleware(telegram, None, SimpleNamespace(chat_id=chat, reply_markup=reply_markup, **kw))

            class Bot:
                async def edit_message_reply_markup(self, **kw) -> None:  # type: ignore[no-untyped-def]
                    if kw["chat_id"] == 8:
                        raise RuntimeError("Bad Request: message to edit not found")
                    edits.append((kw["chat_id"], kw["message_id"], kw["reply_markup"].inline_keyboard[0][0].web_app.url))
                    await buttons.note(SimpleNamespace(**kw), True)

            extra = InlineKeyboardButton(text="More", callback_data="x")
            for _ in range(7):
                await send(5, markup(app_url(), extra))  # messages 1-7
            await send(5)  # 8: an ordinary message
            await send(8, markup(app_url()))  # 9: will be gone
            await send(6, markup(app_url(TWO)))  # 10: has the new address already
            await send(5, None, message_id=7)  # edited, the button is gone
            await send(5, markup(app_url(rest="&go=bal")), message_id=6)
            self.assertEqual(len(await db.app_button_keys()), 8)

            self.assertEqual(await buttons.refresh(Bot(), TWO), 5)
            self.assertEqual([(c, m) for c, m, _ in edits], [(5, m) for m in (6, 5, 4, 3, 2)])  # the newest five
            self.assertEqual({address_in(url) for _, _, url in edits}, {TWO})
            self.assertTrue(edits[0][2].endswith("&go=bal"))
            self.assertNotIn((8, 9), await db.app_button_keys())
            rows = await db.fetch_all("SELECT markup FROM app_buttons WHERE message_id = 5;", ())
            self.assertIn('"callback_data": "x"', rows[0]["markup"])  # the other buttons stay
            self.assertEqual(await buttons.refresh(Bot(), TWO), 0)
            now[0] += 31 * 86400
            await buttons.refresh(Bot(), ONE)
            self.assertEqual(await db.app_button_keys(), set())

        self._run(body)

    @unittest.skipUnless(REAL_AIOGRAM, "needs aiogram itself")
    def test_sees_what_a_real_bot_sends(self) -> None:
        async def body(db: JobDatabase) -> None:
            from datetime import datetime, timezone

            from aiogram import Bot
            from aiogram.client.session.base import BaseSession
            from aiogram.types import Chat, Message

            class Session(BaseSession):
                async def close(self) -> None:
                    pass

                async def make_request(self, bot, method, timeout=None):  # type: ignore[no-untyped-def]
                    return Message(message_id=getattr(method, "message_id", None) or 41, date=datetime.now(timezone.utc),
                                   chat=Chat(id=method.chat_id, type="private"))

                async def stream_content(self, *a, **kw):  # type: ignore[no-untyped-def]
                    yield b""

            bot = Bot("42:TEST", session=Session())
            buttons = AppButtons(db, pause=0)
            bot.session.middleware(buttons.middleware)
            sent = await bot.send_message(5, "hi", reply_markup=markup(app_url()))
            self.assertEqual((sent.message_id, await db.app_button_keys()), (41, {(5, 41)}))
            self.assertEqual(await buttons.refresh(bot, TWO), 1)
            self.assertEqual(await buttons.refresh(bot, TWO), 0)
            await bot.edit_message_text("done", chat_id=5, message_id=41)
            self.assertEqual(await db.app_button_keys(), set())

        self._run(body)

    def test_a_failure_never_loses_the_message(self) -> None:
        async def body(db: JobDatabase) -> None:
            async def broken() -> set:
                raise RuntimeError("database")

            buttons = AppButtons(SimpleNamespace(app_button_keys=broken))  # type: ignore[arg-type]

            async def telegram(_bot, _method) -> str:  # type: ignore[no-untyped-def]
                return "sent"

            self.assertEqual(await buttons.middleware(telegram, None, SimpleNamespace(chat_id=5)), "sent")

        self._run(body)

    def test_under_the_message_once_the_live_side_is_on(self) -> None:
        async def body(db: JobDatabase) -> None:
            app = MiniApp(config(), db, fetch=live)
            bot, sent = FakeBot(), []

            async def send_message(chat_id, text, **kw):  # type: ignore[no-untyped-def]
                sent.append((text, type(kw["reply_markup"]).__name__))
                return SimpleNamespace(message_id=77)

            async def delete_message(*a, **kw):  # type: ignore[no-untyped-def]
                raise AssertionError("with that message gone a phone shows the old button again")

            bot.send_message, bot.delete_message = send_message, delete_message  # type: ignore[attr-defined]
            once = [(t("uz", "app.kb_gone"), "ReplyKeyboardRemove")]
            old = message(bot)
            await answer_with_app(app, old, user(), "uz", "hi")  # switched off: under the text field
            self.assertTrue(old.replies[0][1]["reply_markup"].keyboard)
            app.address = lambda: ONE
            for _ in range(2):
                msg = message(bot)
                await answer_with_app(app, msg, user(), "uz", "hi")
                button = msg.replies[0][1]["reply_markup"].inline_keyboard[0][0]
                self.assertEqual(address_in(button.web_app.url), ONE)
                self.assertNotIn("app=", button.web_app.url)  # nothing of the person's in the address
            self.assertEqual(sent, once)  # the old button goes, once
            app.address = lambda: None  # a restart put it there again: it goes again
            await answer_with_app(app, message(bot), user(), "uz", "hi")
            app.address = lambda: ONE
            for _ in range(2):
                await answer_with_app(app, message(bot), user(), "uz", "hi")
            self.assertEqual(sent, once * 2)
            app.address = lambda: ""  # the tunnel is still opening: the button gets its address later
            button = await app.open_button("uz", "bal")
            assert button is not None
            self.assertEqual(address_in(button.web_app.url), "")

        self._run(body)

    def test_a_button_that_came_back_goes_for_good(self) -> None:
        """What the first versions left behind: they deleted the message that took the button away."""
        async def body(db: JobDatabase) -> None:
            app = MiniApp(config(), db, fetch=live)
            app.address = lambda: ONE
            bot, sent = FakeBot(), []

            async def send_message(chat_id, text, **kw):  # type: ignore[no-untyped-def]
                sent.append((text, type(kw["reply_markup"]).__name__))

            bot.send_message = send_message  # type: ignore[attr-defined]
            for kind in ("app_btn", "app_kb_off", "app_btn", "app_kb_on", "app_kb_gone", "app_btn"):
                await db.log_event(5, kind)
            for _ in range(2):
                await app.drop_keyboard(bot, 5, "x")
                await db.log_event(5, "app_btn")
            self.assertEqual(sent, [("x", "ReplyKeyboardRemove")])
            for _ in range(2):  # someone new never had it and reads nothing about it
                await app.drop_keyboard(bot, 6, "x")
                await db.log_event(6, "app_btn")
            self.assertEqual(len(sent), 1)

        self._run(body)

    def test_a_failed_removal_is_tried_again(self) -> None:
        async def body(db: JobDatabase) -> None:
            app = MiniApp(config(), db, fetch=live)
            bot, tries = FakeBot(), []

            async def send_message(*a, **kw):  # type: ignore[no-untyped-def]
                tries.append(1)
                if len(tries) == 1:
                    raise RuntimeError("offline")

            bot.send_message = send_message  # type: ignore[attr-defined]
            await db.log_event(5, "app_kb_on")
            for _ in range(3):
                await app.drop_keyboard(bot, 5, "x")
            self.assertEqual(len(tries), 2)

        self._run(body)


if __name__ == "__main__":
    unittest.main()
