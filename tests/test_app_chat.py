"""While the Mini App is connected, the chat leads to its screens; otherwise the old chat answers."""

from __future__ import annotations

import asyncio
import re
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app_chat import SCREEN_OF, after_video, create_chat_routers, limit_markup
from bot import PendingSelection, create_router
from config import Settings
from db import JobDatabase
from i18n import _T as STRINGS
from i18n import LANGS, t
from miniapp import SCREENS, MiniApp
from retention import RetentionSettings, send_reminders
from styles import PRESETS
from tests.test_miniapp import FakeBot, config, live
from worker import JobWorker

LINK = "https://www.tiktok.com/@a/video/1"


def urls(markup) -> list[str]:  # type: ignore[no-untyped-def]
    return [b.web_app.url.split("&go=")[-1] if b.web_app else b.callback_data or b.url
            for row in (markup.inline_keyboard if markup else []) for b in row]


def call_of(handler):  # type: ignore[no-untyped-def]
    return getattr(handler, "callback")


class Chat(unittest.TestCase):
    def go(self, body, *, address: str | None = "https://one.trycloudflare.com", daily: int = 2) -> None:  # type: ignore[no-untyped-def]
        async def run(tmp: Path) -> None:
            db = JobDatabase(tmp / "b.db")
            await db.connect()
            app = MiniApp(config(tmp_dir=tmp), db, has_ai=True, fetch=live)
            app.address = lambda: address
            first, last = create_chat_routers(app)
            pending: dict[str, PendingSelection] = {}
            router = create_router(db=db, settings=Settings(bot_token="1:x", tmp_dir=tmp, user_daily_limit=daily, user_max_active_jobs=5,
                                                            user_hourly_limit=9), pending=pending, app=app)
            await db.set_ui_lang(5, "uz")
            sent: list[tuple[str, object]] = []

            def message(text: str | None = None, *, kind: str = "private", **kw):  # type: ignore[no-untyped-def]
                async def answer(text, **kw):  # type: ignore[no-untyped-def]
                    sent.append((text, kw.get("reply_markup")))
                    return SimpleNamespace(message_id=len(sent), edit_text=answer)

                user = SimpleNamespace(id=5, username=None, first_name="Ali", full_name="Ali", language_code="uz", is_bot=False)
                bot = FakeBot()
                bot.send_message = lambda chat, text, **k: answer(text, **k)  # type: ignore[attr-defined]
                return SimpleNamespace(text=text, chat=SimpleNamespace(id=5 if kind == "private" else -7, type=kind), from_user=user,
                                       answer=answer, reply=answer, bot=bot, reply_to_message=None, video=None, video_note=None,
                                       document=None, caption=None, message_id=1, **kw)

            def handler(r, name: str):  # type: ignore[no-untyped-def]
                return next(h for h in [*r.message.handlers, *r.callback_query.handlers] if call_of(h).__name__ == name)

            try:
                await body(SimpleNamespace(db=db, app=app, first=first, last=last, router=router, message=message, handler=handler,
                                           sent=sent, pending=pending))
            finally:
                await db.close()

        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(run(Path(tmp)))

    @staticmethod
    async def takes(handler, message, args: str | None = "") -> bool:  # type: ignore[no-untyped-def]
        """Our own filters of a handler (aiogram's Command and F are aiogram's to test)."""
        for f in handler.filters:
            f = getattr(f, "callback", f)
            name = getattr(f, "__name__", "")
            if name == "bare":
                ok = await f(message, SimpleNamespace(args=args))
            elif name in ("connected", "has_video_link"):
                ok = await f(message)
            else:
                continue
            if not ok:
                return False
        return True


class LeadTests(Chat):
    def test_commands_open_their_screens(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            leads = [h for h in env.first.message.handlers if call_of(h).__name__ == "lead"]
            self.assertEqual(len(leads), len(SCREEN_OF))
            for handler, (go, key) in zip(leads, SCREEN_OF.values()):
                message = env.message("/x")
                self.assertTrue(await self.takes(handler, message))
                self.assertFalse(await self.takes(handler, message, "with words"))
                self.assertFalse(await self.takes(handler, env.message("/x", kind="supergroup")))
                await call_of(handler)(message)
                self.assertEqual((env.sent[-1][0], urls(env.sent[-1][1])), (t("uz", key), [go]))
                self.assertIn(go, SCREENS)

        self.go(body)

    def test_everything_steps_aside_without_the_app(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            for handler in [*env.first.message.handlers, *env.last.message.handlers]:
                self.assertFalse(await self.takes(handler, env.message(LINK)), call_of(handler).__name__)
            await call_of(env.handler(env.router, "cmd_start"))(env.message("/start"))
            self.assertIn("1️⃣", env.sent[-1][0])
            await call_of(env.handler(env.router, "handle_video"))(self.video(env))
            self.assertGreater(len(env.sent[1][1].inline_keyboard), 3)  # the whole panel

        self.go(body, address=None)

    @staticmethod
    def video(env, seconds: float = 34, size: int = 1000):  # type: ignore[no-untyped-def]
        message = env.message()
        message.video = SimpleNamespace(file_id="f", file_unique_id="u", file_size=size, duration=seconds)
        return message

    def test_script_still_takes_a_voice(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            asked: list[int] = []
            await call_of(env.handler(env.first, "script"))(env.message("/script"))
            self.assertEqual(env.sent[-1][0], t("uz", "chat.script"))
            env.app.expect_topic = asked.append
            await call_of(env.handler(env.first, "script"))(env.message("/script"))
            self.assertEqual((env.sent[-1][0], urls(env.sent[-1][1]), asked), (t("uz", "chat.script_voice"), ["script"], [5]))

        self.go(body)

    def test_links_and_other_words(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            link = env.handler(env.first, "link")
            self.assertFalse(await self.takes(link, env.message(LINK)))  # link downloads are off
            asked: list[tuple] = []

            async def start(user_id, text, lang, *, unlimited):  # type: ignore[no-untyped-def]
                asked.append((user_id, text, unlimited))
                return "keyinroq" if len(asked) > 1 else None

            env.app.links = SimpleNamespace(available=True, start=start)
            self.assertTrue(await self.takes(link, env.message(LINK)))
            for text in ("salom", "https://example.com/x"):  # no site we know: the link router explains
                self.assertFalse(await self.takes(link, env.message(text)))
            await call_of(link)(env.message(LINK))
            self.assertEqual((env.sent[-1][0], urls(env.sent[-1][1])), (t("uz", "chat.link"), ["vids"]))
            await call_of(link)(env.message(LINK))
            self.assertEqual((env.sent[-1], asked[0]), (("keyinroq", None), (5, LINK, False)))

            other = env.handler(env.last, "anything_else")
            self.assertTrue(await self.takes(other, env.message("salom")))
            self.assertFalse(await self.takes(other, env.message("salom", kind="group")))
            await call_of(other)(env.message("salom"))
            self.assertEqual(env.sent[-1][0], t("uz", "chat.text"))
            self.assertIn("#up=", env.sent[-1][1].inline_keyboard[0][0].web_app.url)

        self.go(body)

    def test_start_is_short(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            start = call_of(env.handler(env.router, "cmd_start"))
            await start(env.message("/start"))
            text, markup = env.sent[-1]
            self.assertEqual(text, t("uz", "chat.start", limits=t("uz", "chat.free", daily=2)))
            self.assertEqual(len(markup.inline_keyboard), 1)
            await env.db.touch_user(5)
            await env.db.give_bonus_videos(5, 3, cap=30, reason="x")
            await start(env.message("/start"))
            self.assertIn("3", env.sent[-1][0].splitlines()[-1])
            await start(env.message("/start", kind="supergroup"))
            self.assertIn("1️⃣", env.sent[-1][0])  # no app buttons in groups

        self.go(body)

    def test_a_video_starts_in_the_style_saved_at_the_tap(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            await call_of(env.handler(env.router, "handle_video"))(self.video(env))
            self.assertEqual(len(env.sent), 1)
            text, markup = env.sent[0]
            token = next(iter(env.pending))
            self.assertEqual(urls(markup), [f"go:{token}", "style", f"clip:{token}"])
            self.assertIn("0:34", text)
            # The style is changed in the app after the video was sent.
            await env.db.save_user_prefs(5, PRESETS["vlog"].options.to_json())
            message = env.message()

            async def ok(*a, **k):  # type: ignore[no-untyped-def]
                pass

            message.edit_text = ok
            user = SimpleNamespace(id=5, username=None, first_name="A", full_name="A", language_code="uz")
            await call_of(env.handler(env.router, "handle_go"))(SimpleNamespace(data=f"go:{token}", from_user=user, message=message, answer=ok))
            row = (await env.db.fetch_all("SELECT style, options, status FROM jobs;"))[0]
            self.assertEqual((row["style"], row["status"]), ("vlog", "pending"))
            self.assertEqual(await env.db.get_user_prefs(5), PRESETS["vlog"].options.to_json())
            # A short one has no 10 second sample.
            await call_of(env.handler(env.router, "handle_video"))(self.video(env, 6))
            self.assertEqual(len(env.sent[-1][1].inline_keyboard), 2)

        self.go(body)

    def test_a_limit_leads_to_the_packs(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            await env.db.enqueue_job(user_id=5, chat_id=5, file_id="f", file_unique_id="u", file_size_bytes=1, duration_sec=5,
                                     style="x", options_json="{}")
            await call_of(env.handler(env.router, "handle_video"))(self.video(env))
            self.assertEqual((urls(env.sent[-1][1]), env.pending), (["bal"], {}))

        self.go(body, daily=1)


    def test_a_limit_that_packs_do_not_lift(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            for n in range(5):  # as many as may wait at once
                await env.db.enqueue_job(user_id=5, chat_id=5, file_id="f", file_unique_id=str(n), file_size_bytes=1, duration_sec=5,
                                         style="x", options_json="{}")
            await call_of(env.handler(env.router, "handle_video"))(self.video(env))
            self.assertEqual((env.sent[-1][1], env.pending), (None, {}))

        self.go(body, daily=99)


class MarkupTests(Chat):
    def test_reminders_and_gifts_open_the_app(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            sent: list[dict] = []

            async def send_message(chat_id, text, **kw):  # type: ignore[no-untyped-def]
                sent.append(kw)

            async def no_sleep(_sec: float) -> None:
                pass

            bot = SimpleNamespace(send_message=send_message)
            now = time.time()
            await env.db.touch_user(5, now - 2 * 86400)
            for app, count in ((env.app, 2), (None, 1)):
                await env.db._require_conn().execute("UPDATE users SET reminded_at = NULL, reminder_count = 0;")
                got = await send_reminders(env.db, bot, RetentionSettings(), now=now, sleep=no_sleep, check_hours=False, app=app)
                self.assertEqual((got["sent"], len(sent[-1]["reply_markup"].inline_keyboard)), (1, count))
            self.assertIn("#up=", sent[0]["reply_markup"].inline_keyboard[0][0].web_app.url)

        self.go(body)

    def test_the_worker_falls_back_to_its_own_buttons(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            worker = JobWorker.__new__(JobWorker)
            worker.settings = Settings(bot_token="1:x")
            job = SimpleNamespace(id=12, chat_id=5, user_id=5)

            async def ours(lang, job_id, private):  # type: ignore[no-untyped-def]
                return await after_video(env.app, lang, job_id, private=private)

            async def broken(*_a):  # type: ignore[no-untyped-def]
                raise RuntimeError

            for markup, app in ((ours, True), (broken, False), (None, False)):
                worker.app_markup = markup
                self.assertEqual("v12" in urls(await worker._after_video(job, "uz", True)), app)
            worker.app_markup = ours
            job.chat_id = -7
            self.assertNotIn("v12", urls(await worker._after_video(job, "uz", True)))

        self.go(body)

    def test_limit_and_finished_video(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            gate = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="kanal", url="https://t.me/x")], [InlineKeyboardButton(text="tekshir", callback_data="sub:check")],
                [InlineKeyboardButton(text="4 ta", callback_data="buy:4")]])
            self.assertEqual(urls(await limit_markup(env.app, gate, "uz")), ["https://t.me/x", "sub:check", "bal"])
            self.assertEqual(len(gate.inline_keyboard), 3)
            self.assertEqual(urls(await after_video(env.app, "uz", 12, private=True)), ["v12", "inv"])
            self.assertIsNone(await after_video(env.app, "uz", 12, private=False))
            env.app.address = lambda: None
            self.assertIs(await limit_markup(env.app, gate, "uz"), gate)
            self.assertIsNone(await after_video(env.app, "uz", 12, private=True))
            self.assertIsNone(await after_video(None, "uz", 12, private=True))
            for bad in ("v0", "v", "v1x", "v1&go=bal", "x"):
                self.assertNotIn("go=", env.app.live_url("", bad))

        self.go(body)

    def test_the_page_knows_every_screen(self) -> None:
        page = (Path(__file__).parent.parent / "docs" / "app" / "index.html").read_text(encoding="utf-8")
        known = set(re.findall(r'\["vids", "style", "script", "bal"\]|want === "set"|inv\|cam', page))
        self.assertEqual(len(known), 3)

    def test_texts(self) -> None:
        for key in [k for k in STRINGS if k.startswith("chat.")]:
            self.assertEqual(len(STRINGS[key]), len(LANGS), key)
            for text in STRINGS[key]:
                self.assertNotRegex(text, r"/[a-z]{3}", key)  # no commands: there is a button


if __name__ == "__main__":
    unittest.main()
