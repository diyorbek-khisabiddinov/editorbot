"""Tests for the live side of the Mini App: who may ask, what the page gets and does (app_api.py)."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import quote, urlencode

from app_api import LINK_SECONDS, MAX_ERRORS_A_DAY, LiveApi, out_video_id
from app_upload import CALLS_PER_MINUTE, PASS_SECONDS, AppUploads
from bot import create_router
from config import Settings
from db import JobDatabase
from downloader import find_kept, keep_for_a_day
from i18n import LANGS, t
from menu import ADMIN_COMMANDS, APP_COMMANDS, USER_COMMANDS, CommandMenu, menu_commands
from miniapp import PAGE_FILE, MiniApp
from stats import recent_failures
from script_bot import ScriptSettings, create_script_router
from styles import PRESETS, EditOptions
from subscription import SubscriptionSettings
from tests.test_miniapp import FakeBot, config, live
from tests.test_script import FakeAI, good_answer

TOKEN = "123:secret-part"


def init_data(user_id: int = 5, *, token: str = TOKEN, at: float | None = None, **over: str) -> str:
    """What Telegram puts into WebApp.initData, signed the way its docs describe."""
    fields = {"auth_date": str(int(time.time() if at is None else at)), "query_id": "AAE",
              "user": json.dumps({"id": user_id, "first_name": "Ali & Vali", "language_code": "uz"}), "signature": "x_y-z"}
    key = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    text = "\n".join(f"{k}={fields[k]}" for k in sorted(fields))
    fields["hash"] = hmac.new(key, text.encode(), hashlib.sha256).hexdigest()
    fields.update(over)
    return urlencode(fields, quote_via=quote)


class Base(unittest.TestCase):
    def go(self, body, *, script_answers=(), per_day: int = 3, cfg: dict | None = None, clock=time.time) -> None:  # type: ignore[no-untyped-def]
        async def run(tmp: Path) -> None:
            db = JobDatabase(tmp / "b.db")
            await db.connect()
            sent: list[tuple[str, dict]] = []
            edited: list[dict] = []

            async def send_message(chat_id, text, **kw):  # type: ignore[no-untyped-def]
                sent.append((text, kw))

                async def edit_text(text, **kw):  # type: ignore[no-untyped-def]
                    pass

                return SimpleNamespace(message_id=len(sent), edit_text=edit_text)

            async def edit_message_text(**kw):  # type: ignore[no-untyped-def]
                edited.append(kw)

            bot = FakeBot()
            bot.send_message, bot.edit_message_text = send_message, edit_message_text  # type: ignore[attr-defined]
            app = MiniApp(config(tmp_dir=tmp, scripts=ScriptSettings(per_day=per_day), **(cfg or {})), db, has_ai=True, fetch=live)
            ai = FakeAI(list(script_answers))
            create_script_router(db=db, ai=ai, ss=ScriptSettings(per_day=per_day), admin_ids=set(), app=app,
                                 subscription=getattr(self, "sub", None))
            settings = Settings(bot_token=TOKEN, tmp_dir=tmp, user_daily_limit=2, user_max_active_jobs=5, user_hourly_limit=9)
            create_router(db=db, settings=settings, pending={}, app=app)
            await db.set_ui_lang(5, "uz")
            progress: dict[int, tuple[str, float]] = {}
            reasons: dict[int, str] = {}
            api = LiveApi(app=app, bot=bot, secret=TOKEN, progress=lambda: progress, reasons=lambda: reasons, clock=clock)

            async def nothing(*a):  # type: ignore[no-untyped-def]
                raise AssertionError("no video here")

            up = AppUploads(secret=TOKEN, tmp_dir=tmp, max_mb=10, on_video=nothing, clean=nothing, origins=[], clock=clock)
            up.api, up.video = api.handle, api.video

            async def ask(method: str, path: str, body: dict | bytes | None = None, *, who: str | None = None):  # type: ignore[no-untyped-def]
                raw = body if isinstance(body, bytes) else json.dumps(body).encode() if body is not None else b""

                async def read(limit: int) -> bytes:
                    return raw

                return await up.handle(method, path, upload_pass=up.make_pass(5) if who is None else who,
                                       offset="", length=len(raw), read=read)

            try:
                await body(SimpleNamespace(db=db, app=app, api=api, up=up, ask=ask, bot=bot, sent=sent, edited=edited, ai=ai,
                                           tmp=tmp, progress=progress, reasons=reasons))
            finally:
                await db.close()

        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(run(Path(tmp)))

    @staticmethod
    async def job(env, status: str = "done", user_id: int = 5, **kw) -> int:  # type: ignore[no-untyped-def]
        job_id, _ = await env.db.enqueue_job(user_id=user_id, chat_id=user_id, file_id="f", file_unique_id="u", file_size_bytes=1,
                                             duration_sec=21.4, style="viral", status_message_id=9,
                                             options_json=PRESETS["viral"].options.to_json(), **kw)
        await env.db._require_conn().execute("UPDATE jobs SET status = ?, finished_at = ? WHERE id = ?;",
                                             (status, time.time() if status == "done" else None, job_id))
        await env.db._require_conn().commit()
        return job_id


class WhoTests(Base):
    def test_telegrams_own_signature(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            status, state = await env.ask("GET", "/app/state", who="tma " + init_data())
            self.assertEqual((status, state["v"], state["l"], state["jobs"]), (200, 1, "uz", []))
            good = init_data()
            for bad in ("", "tma ", "tma x", "tma hash=é", "tma " + init_data(token="123:other"), "tma " + good.replace("Ali", "Eve"),
                        "tma " + init_data(user="{}"), "tma " + init_data(at=time.time() - PASS_SECONDS - 5), good, "tma " + good[:-1]):
                self.assertEqual((await env.ask("GET", "/app/state", who=bad))[0], 401, bad)
            # The signature is made with the bot's token, never sent or logged with it.
            self.assertEqual(env.up.read_pass("tma " + init_data(6)), 6)

        self.go(body)

    def test_unknown_calls_and_bodies(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            for method, path in (("GET", "/app/"), ("GET", "/app/other"), ("GET", "/app/set"), ("POST", "/app/state")):
                self.assertEqual((await env.ask(method, path))[0], 404, path)
            for raw in (b"{", b"[]", b"5", b"\xff", b"[" * 5000):
                self.assertEqual((await env.ask("POST", "/app/set", raw))[0], 400, raw[:5])
            for path, data in (("/app/start", {}), ("/app/start", {"v": "../../etc"}), ("/app/again", {"job": "1"}),
                               ("/app/again", {"job": True}), ("/app/script", {"t": 5}), ("/app/script", {"t": ""})):
                self.assertEqual((await env.ask("POST", path, data))[0], 400, (path, data))

        self.go(body)

    def test_too_many_calls(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            answers = [(await env.ask("GET", "/app/jobs"))[0] for _ in range(CALLS_PER_MINUTE + 1)]
            self.assertEqual((set(answers[:-1]), answers[-1]), ({200}, 429))
            self.assertEqual((await env.ask("GET", "/app/jobs", who=env.up.make_pass(6)))[0], 200)

        self.go(body)


class SettingsTests(Base):
    def test_saved_at_once(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            status, state = await env.ask("POST", "/app/set", {"p": "vlog", "f": {"cut": "soft", "nonsense": 1}, "ui": "ru"})
            self.assertEqual((status, state["l"], state["o"]["captions"], state["o"]["cut"]), (200, "ru", "vlog", "soft"))
            saved = EditOptions.from_json(await env.db.get_user_prefs(5))
            self.assertEqual((saved.captions, saved.cut), ("vlog", "soft"))
            self.assertEqual(await env.db.get_ui_lang(5), "ru")
            self.assertEqual(env.sent, [])  # nothing goes to the chat

        self.go(body)


class ScriptTests(Base):
    def test_written_inside_with_the_same_limit(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            status, first = await env.ask("POST", "/app/script", {"t": "kafe ochish xatolari", "l": "uz"})
            self.assertEqual((status, first["ok"], first["left"], len(first["hooks"])), (200, 1, 1, 3))
            self.assertTrue(first["body"] and first["topic"] == "kafe ochish xatolari")
            # The phone slept meanwhile: the answer is still there, and only for this user.
            self.assertEqual((await env.ask("GET", "/app/script"))[1], first)
            self.assertEqual((await env.ask("GET", "/app/script", who=env.up.make_pass(6)))[1], {})
            _, other = await env.ask("POST", "/app/script", {"id": first["id"], "t": "kafe ochish xatolari"})
            self.assertEqual((other["ok"], other["left"], other["id"]), (1, 0, first["id"]))
            _, no = await env.ask("POST", "/app/script", {"t": "yana bir mavzu", "l": "uz"})
            self.assertEqual(no["e"], "limit")
            self.assertNotIn("<", no["text"])
            self.assertEqual((len(env.ai.calls), env.sent), (2, []))

        self.go(body, script_answers=[good_answer(), good_answer(hooks=["Yangi savol?", "Yangi da'vo", "Yangi xato"])], per_day=2)

    def test_someone_elses_script_is_not_continued(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            _, first = await env.ask("POST", "/app/script", {"t": "kafe ochish xatolari"})
            _, theirs = await env.ask("POST", "/app/script", {"id": first["id"]}, who=env.up.make_pass(6))
            self.assertEqual(theirs["e"], "short")
            # After a restart the bot no longer knows the script: the page sends the topic too.
            _, again = await env.ask("POST", "/app/script", {"id": "gone", "t": "kafe ochish xatolari", "l": "uz"})
            self.assertEqual(again["ok"], 1)

        self.go(body, script_answers=[good_answer(), good_answer()])

    def test_two_at_once_count_once(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            write = env.app.script_in_app

            async def slowly(*a, **kw):  # type: ignore[no-untyped-def]
                await asyncio.sleep(0.05)
                return await write(*a, **kw)

            env.app.script_in_app = slowly
            one, two = await asyncio.gather(*(env.ask("POST", "/app/script", {"t": "kafe ochish xatolari"}) for _ in range(2)))
            self.assertEqual((one[1].get("ok"), two[1].get("e")), (1, "busy"))
            self.assertEqual((await env.ask("GET", "/app/script"))[1], one[1])
            self.assertEqual(len(env.ai.calls), 1)

        self.go(body, script_answers=[good_answer(), good_answer()])

    def test_the_same_press_sent_twice_by_the_browser(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            _, one = await env.ask("POST", "/app/script", {"t": "kafe ochish xatolari", "r": "press1"})
            self.assertEqual((await env.ask("POST", "/app/script", {"t": "kafe ochish xatolari", "r": "press1"}))[1], one)
            self.assertEqual(len(env.ai.calls), 1)
            self.assertEqual((await env.ask("POST", "/app/script", {"t": "kafe ochish xatolari", "r": "press2"}))[1]["ok"], 1)

        self.go(body, script_answers=[good_answer(), good_answer()])

    def test_ai_down_is_not_counted(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            _, bad = await env.ask("POST", "/app/script", {"t": "kafe ochish xatolari"})
            self.assertEqual(bad["e"], "fail")
            self.assertEqual(await env.db.count_events(5, "script", 0), 0)

        self.go(body)


class JobTests(Base):
    def test_states(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            done, running = await self.job(env), await self.job(env, "processing")
            waiting, failed = await self.job(env, "pending"), await self.job(env, "failed")
            await self.job(env, user_id=6)
            env.progress[running] = ("transcribe", 31.7)
            _, answer = await env.ask("GET", "/app/jobs")
            jobs = {j["id"]: j for j in answer["jobs"]}
            self.assertEqual(set(jobs), {done, running, waiting, failed})
            self.assertEqual((jobs[done]["st"], jobs[done]["d"], "v" in jobs[done]), ("done", 21, False))
            self.assertEqual((jobs[running]["st"], jobs[running]["p"], jobs[running]["w"]), ("run", 32, t("uz", "st.transcribe")))
            self.assertEqual((jobs[waiting]["st"], jobs[waiting]["n"]), ("wait", 2))  # one is being edited
            self.assertEqual((jobs[failed]["st"], "y" in jobs[failed]), ("fail", False))
            env.reasons[failed] = "❌ Videoda <b>ovoz</b> yo&#x27;q"
            _, answer = await env.ask("GET", "/app/jobs")
            self.assertEqual([j["y"] for j in answer["jobs"] if j["id"] == failed], ["❌ Videoda ovoz yo'q"])

        self.go(body)

    def test_finished_video_only_with_our_signature(self) -> None:
        now = [time.time()]

        async def body(env) -> None:  # type: ignore[no-untyped-def]
            job_id = await self.job(env)
            path = env.tmp / "result.mp4"
            path.write_bytes(b"finished")
            keep_for_a_day(env.tmp, out_video_id(job_id), path)
            signed = (await env.ask("GET", "/app/jobs"))[1]["jobs"][0]["v"]
            found = env.up.video(signed)
            assert found is not None
            self.assertEqual((found[0].read_bytes(), found[1]), (b"finished", f"video-{job_id}.mp4"))
            uid, jid, until, sign = signed.split(".")
            for bad in ("", "x", "...", signed[:-1], f"{uid}.{int(jid) + 1}.{until}.{sign}", f"6.{jid}.{until}.{sign}",
                        f"{uid}.{jid}.{int(until) + 3600}.{sign}", "../../b.db", f"{uid}.{jid}.{until}.é"):
                self.assertIsNone(env.up.video(bad), bad)
            # The pass can't open a video, and a video's address can't open anything else.
            self.assertIsNone(env.up.video(env.up.make_pass(5)))
            self.assertEqual((await env.ask("GET", "/app/state", who=signed))[0], 401)
            now[0] += LINK_SECONDS + 1
            self.assertIsNone(env.up.video(signed))

        self.go(body, clock=lambda: now[0])

    def test_waiting_video_starts_from_the_app(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            def video(name: str) -> Path:
                path = env.tmp / name
                path.write_bytes(b"video")
                return path

            for name in ("a", "b"):  # both free videos of the day
                self.assertEqual(await env.app.receive_video(env.bot, 5, video(name), 5.0), {"ok": 1})
            self.assertEqual(await env.app.receive_video(env.bot, 5, video("c"), 6.0), {"ok": 1, "wait": 1})
            need = (await env.ask("GET", "/app/jobs"))[1]["jobs"][0]
            self.assertEqual((need["st"], need["d"]), ("need", 6))
            other = env.up.make_pass(6)
            self.assertEqual((await env.ask("GET", "/app/jobs", who=other))[1], {"jobs": []})
            self.assertEqual((await env.ask("POST", "/app/start", {"v": need["v"]}, who=other))[1]["ok"], 0)
            before = len(env.sent)
            _, no = await env.ask("POST", "/app/start", {"v": need["v"]})  # still no credit
            self.assertEqual((no["ok"], len(env.sent)), (0, before))  # why is said in the app, not in the chat
            self.assertTrue(no["text"])
            self.assertNotIn("<", no["text"])
            self.assertNotIn("/", no["text"].replace("UTC", ""))  # no commands: the page has buttons
            await env.db.add_payment(user_id=5, charge_id="c", videos=4, stars=100, payload="p")
            both = await asyncio.gather(*(env.ask("POST", "/app/start", {"v": need["v"]}) for _ in range(2)))
            self.assertEqual(sorted(a[1]["ok"] for a in both), [0, 1])  # a double tap takes one credit
            self.assertEqual(await env.db.get_paid_videos(5), 3)
            jobs = (await env.ask("GET", "/app/jobs"))[1]["jobs"]
            self.assertEqual([j["st"] for j in jobs], ["wait"] * 3)

            _, answer = await env.ask("POST", "/app/cancel", {})
            self.assertEqual((answer["ok"], answer["jobs"]), (1, []))
            self.assertEqual(len(env.edited), 3)  # the chat says so too

        self.go(body)

    def test_again_in_the_style_saved_now(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            mine, theirs = await self.job(env), await self.job(env, user_id=6)
            unfinished = await self.job(env, "failed")
            await env.db.save_user_prefs(5, PRESETS["vlog"].options.to_json())
            for wrong in (theirs, unfinished, 999):
                self.assertEqual((await env.ask("POST", "/app/again", {"job": wrong}))[1]["ok"], 0, wrong)
            self.assertEqual((await env.ask("POST", "/app/again", {"job": mine}))[1]["ok"], 1)
            job = await env.db.claim_next_job()
            self.assertEqual((job.file_id, job.user_id, job.style), ("f", 5, "vlog"))

        self.go(body)

    def test_a_kept_video_that_is_gone_is_not_offered(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            env.app.waiting["ab" * 8] = (5, 5.0, time.time())
            self.assertEqual((await env.ask("GET", "/app/jobs"))[1], {"jobs": []})
            self.assertIsNone(find_kept(env.tmp, out_video_id(1)))

        self.go(body)


class ErrorTests(Base):
    def test_page_errors_reach_the_admins(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            self.assertIn("Xato bo'lgan video yo'q", await recent_failures(env.db))
            with self.assertLogs("app_api", "WARNING") as log:
                for _ in range(2):
                    self.assertEqual((await env.ask("POST", "/app/error", {"e": ["app:0 Script <b>error</b>.\n"], "on": "android 9.0"}))[0], 200)
            self.assertIn("app:0 Script", log.output[0])
            text = await recent_failures(env.db)
            self.assertIn("2 marta · <code>android 9.0 | app:0 Script &lt;b&gt;error&lt;/b&gt;.</code>", text)
            self.assertEqual((await env.ask("POST", "/app/error", {"e": "x"}))[0], 400)
            with self.assertLogs("app_api", "WARNING"):
                for i in range(12):
                    await env.ask("POST", "/app/error", {"e": [f"app:{i} {n}" for n in range(9)]})
            self.assertEqual(await env.db.count_events(5, "app_error", 0), MAX_ERRORS_A_DAY)

        self.go(body)

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_telegram_may_call_before_its_script_is_here(self) -> None:
        """Telegram's apps call window.Telegram.WebView.receiveEvent from outside as soon as the page asks for
        something. Without a stand-in that was "Script error." on the user's screen."""
        import re

        for page in (PAGE_FILE, PAGE_FILE.parent.parent / "teleprompter" / "index.html"):
            text = page.read_text(encoding="utf-8")
            head = re.search(r"<script>\n([\s\S]*?)</script>", text)
            assert head is not None
            self.assertLess(head.start(), text.index('id="tgjs"'))
            self.assertIn('<script async id="tgjs" onload="tgReplay()"', text)
            code = """
              const vm = require("vm"), store = {}, on = {}, got = [];
              const w = { addEventListener: (n, f) => { on[n] = f; }, localStorage: { getItem: k => store[k] || null, setItem: (k, v) => { store[k] = v; } },
                TelegramWebviewProxy: { postEvent: n => w.Telegram.WebView.receiveEvent("answer", n) } };
              w.window = w; vm.createContext(w); vm.runInContext(process.argv[1], w);
              w.TelegramGameProxy.receiveEvent("back_button_pressed", null); w.TelegramGameProxy_receiveEvent("late", 1);
              w.tgReplay();                                   // the script is still not here: nothing is lost
              w.Telegram.WebView = { receiveEvent: (t, d) => { got.push([t, d]); if (d === "web_app_expand") throw new Error("one bad event"); } };
              w.tgReplay(); w.tgReplay();
              on.error({ message: "Script error.", lineno: 0 }); on.error({ message: "Script error.", lineno: 0 });
              process.stdout.write(JSON.stringify([got, JSON.parse(store["app.errors"])]));"""
            out = subprocess.run([shutil.which("node"), "-e", code, head[1]], capture_output=True, text=True, encoding="utf-8", timeout=30)
            self.assertEqual(out.stderr, "")
            got, errors = json.loads(out.stdout)
            self.assertEqual(got, [["answer", "web_app_expand"], ["answer", "web_app_set_background_color"],
                                   ["answer", "web_app_set_header_color"], ["back_button_pressed", None], ["late", 1]])
            self.assertEqual(errors, [("app" if page == PAGE_FILE else "tele") + ":0 Script error."])


class InviteTests(Base):
    def test_prepared_for_telegrams_own_window(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            self.assertEqual((await env.ask("POST", "/app/invite", {}))[1], {})  # an older aiogram: the link is offered
            asked: list[dict] = []

            async def save(**kw):  # type: ignore[no-untyped-def]
                asked.append(kw)
                return SimpleNamespace(id="ready-1")

            env.bot.save_prepared_inline_message = save
            self.assertEqual((await env.ask("POST", "/app/invite", {}))[1], {"id": "ready-1"})
            self.assertEqual(asked[0]["user_id"], 5)
            self.assertIn("https://t.me/editor_test_bot?start=r5", asked[0]["result"].input_message_content.message_text)

            async def down(**kw):  # type: ignore[no-untyped-def]
                raise RuntimeError("Bad Request")

            env.bot.save_prepared_inline_message = down
            self.assertEqual(await env.ask("POST", "/app/invite", {}), (200, {}))

        self.go(body)


class MenuTests(unittest.TestCase):
    def test_only_the_way_in_for_people_everything_for_admins(self) -> None:
        for lang in LANGS:
            self.assertEqual([c.command for c in menu_commands(lang, user_commands=APP_COMMANDS)], ["start", "app"])
        admin = [c.command for c in menu_commands("uz", admin=True, user_commands=APP_COMMANDS)]
        self.assertEqual(admin, ["start", "app", *ADMIN_COMMANDS])
        self.assertTrue(set(APP_COMMANDS) < set(USER_COMMANDS))

    def test_old_menus_are_replaced(self) -> None:
        async def go() -> None:
            calls: list[list[str]] = []
            sigs: dict[int, str] = {}

            async def set_commands(commands, scope):  # type: ignore[no-untyped-def]
                calls.append([c.command for c in commands])

            async def lang(uid: int) -> str:
                return "uz"

            async def get_sig(uid: int) -> str | None:
                return sigs.get(uid)

            async def save_sig(uid: int, sig: str) -> None:
                sigs[uid] = sig

            for names in (USER_COMMANDS, APP_COMMANDS):  # two starts of the bot, before and after /update
                menu = CommandMenu(set_commands, lang, get_sig, save_sig, admin_ids=set())
                menu.user_commands = names
                await menu.ensure(7, 7, "private")
            self.assertEqual(calls, [list(USER_COMMANDS), list(APP_COMMANDS)])

        asyncio.run(go())


class AddressTests(unittest.TestCase):
    def test_the_menu_button_follows_the_address(self) -> None:
        from camera_bot import AppCamera

        async def go(tmp: str) -> None:
            told: list[str] = []

            class Tunnel:
                url, on_url, accepted = "", None, False

                def __init__(self, *a, **kw) -> None:  # type: ignore[no-untyped-def]
                    pass

                def last_port(self) -> int:
                    return 0

                def start(self) -> None:
                    pass

                async def stop(self, *, keep: bool = False) -> None:
                    pass

            async def on_address(address: str) -> None:
                told.append(address)
                if address.endswith("bad"):
                    await asyncio.sleep(60)  # still trying when the next address comes: given up
                    told.append("late")

            async def nothing(*a):  # type: ignore[no-untyped-def]
                return {}

            async def fake_serve(uploads, port=0):  # type: ignore[no-untyped-def]
                return SimpleNamespace(cleanup=nothing), 1

            with mock.patch("camera_bot.serve", fake_serve):
                camera = AppCamera(Settings(bot_token="x", tmp_dir=Path(tmp)), data_dir=Path(tmp), on_video=nothing,
                                   tunnel=Tunnel)
                camera.on_address = on_address
                await camera.start()
                await asyncio.sleep(0)
                for url in ("https://one.trycloudflare.com", "https://bad", "https://two.trycloudflare.com"):
                    camera.tunnel.on_url(url)  # type: ignore[union-attr, misc]
                    await asyncio.sleep(0)
                await camera.stop()
            self.assertEqual(told, ["", "https://one.trycloudflare.com", "https://bad", "https://two.trycloudflare.com"])

        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(go(tmp))

    def test_the_menu_buttons_page_carries_only_the_address(self) -> None:
        import base64

        app = MiniApp(config(), None, fetch=live, clock=lambda: 1000.5)  # type: ignore[arg-type]
        self.assertTrue(app.live_url("", "bal").endswith("&go=bal"))
        self.assertNotIn("go=", app.live_url("", "evil"))
        url = app.live_url("https://one.trycloudflare.com")
        raw = url.split("#up=", 1)[1]
        self.assertEqual(json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))), {"u": "https://one.trycloudflare.com", "t": 1000})


class SubscribedTests(Base):
    """The page may say it before a video is chosen; only the bot decides."""

    def state(self, check, **cfg) -> dict:  # type: ignore[no-untyped-def]
        got: dict = {}

        async def body(env) -> None:  # type: ignore[no-untyped-def]
            env.api._subscribed = check
            status, answer = await env.ask("GET", "/app/state")
            self.assertEqual(status, 200)
            got.update(answer)

        self.go(body, cfg=cfg)
        return got

    def test_said_to_the_page(self) -> None:
        asked = []

        def says(value: bool):  # type: ignore[no-untyped-def]
            async def check(user_id: int) -> bool:
                asked.append(user_id)
                return value
            return check

        channel = {"subscription": SubscriptionSettings(channel="@khissabiddin")}
        self.assertEqual(self.state(says(True), **channel)["sm"], 1)
        self.assertEqual(self.state(says(False), **channel)["sm"], 0)
        self.assertEqual(asked, [5, 5])
        self.assertNotIn("sm", self.state(says(False)), "no channel is asked for")
        self.assertNotIn("sm", self.state(None, **channel))
        self.assertEqual(asked, [5, 5])

    def test_a_slow_or_failing_check_holds_nothing_up(self) -> None:
        async def fails(user_id: int) -> bool:
            raise RuntimeError("Telegram")

        async def hangs(user_id: int) -> bool:
            await asyncio.sleep(30)
            return False

        channel = {"subscription": SubscriptionSettings(channel="@khissabiddin")}
        with mock.patch("app_api.SUBSCRIBED_WAIT", 0.05):
            for check in (fails, hangs):
                state = self.state(check, **channel)
                self.assertNotIn("sm", state)
                self.assertEqual(state["ch"], "@khissabiddin")


class PageTests(unittest.TestCase):
    def test_both_pages_send_a_video_the_same_way(self) -> None:
        """A page is one file, so the sending code is in both: a fix in one must reach the other."""
        pages = [(PAGE_FILE.parents[1] / d / "index.html").read_text(encoding="utf-8") for d in ("app", "teleprompter")]
        first, second = (p.split("// <sending>")[1].split("// </sending>")[0] for p in pages)
        self.assertGreater(len(first), 2000)
        self.assertEqual(first, second)

    def test_the_first_screen_is_light_and_knows_the_language(self) -> None:
        page = PAGE_FILE.read_text(encoding="utf-8")
        top = page.split("function drawTop()", 1)[1].split("function gate(", 1)[0]
        self.assertIn("previews/before.jpg", top)
        weight = sum((PAGE_FILE.parent / "previews" / f).stat().st_size for f in ("before.jpg", "after.jpg", "after.mp4"))
        self.assertLess(weight, 150_000)
        self.assertLess(page.index('id="boot"'), page.index('<main id="app">'))  # seen before the script has run
        self.assertIn('$("boot").hidden = true', page)
        app = MiniApp(config(), None)
        self.assertIn("&l=kk&go=bal", app.live_url("", "bal", "kk"))
        self.assertNotIn("&l=", app.live_url("", "bal", "xx"))

    def test_both_pages_ask_for_the_whole_screen_the_same_way(self) -> None:
        pages = [(PAGE_FILE.parents[1] / d / "index.html").read_text(encoding="utf-8") for d in ("app", "teleprompter")]
        first, second = (p.split("function tgKeep(", 1)[1].split("if (!window.Telegram)", 1)[0] for p in pages)
        self.assertEqual(first, second)
        for page in pages:
            self.assertIn("if (tgWhole()) {", page)
            self.assertIn("web_app_request_fullscreen", page)

    def test_the_page_asks_what_the_bot_answers(self) -> None:
        import re

        page = PAGE_FILE.read_text(encoding="utf-8")
        asked = {f"{m} {p}" for m, p in re.findall(r'api\("(GET|POST)", "(/app/\w+)"', page)}
        api = LiveApi(app=SimpleNamespace(db=None, cfg=None), bot=None, secret="x")  # type: ignore[arg-type]
        self.assertEqual(asked, set(api._calls))
        self.assertIn('"tma " + tg.initData', page)
        self.assertIn('"/app/video/"', page)

    def test_nothing_leaves_the_app_by_itself(self) -> None:
        """sendData and close() shut the page and openLink opens a browser: only where the button says so."""
        page = PAGE_FILE.read_text(encoding="utf-8")
        script = page.split('"use strict";', 1)[1]
        start = script.index("function throughChat()")
        chat = script[start:script.index("\n}\n", start)]
        prompter = (PAGE_FILE.parent.parent / "teleprompter" / "index.html").read_text(encoding="utf-8")
        for call in ("tg.sendData(", "tg.close("):
            self.assertEqual((script.count(call), chat.count(call)), (1, 1), call)
        for text in (page, prompter):
            for call in ("openLink(", "window.open("):
                self.assertNotIn(call, text)
        self.assertNotIn("tg.close(", prompter)
        self.assertEqual(prompter.count("tg.sendData("), 1)
        line = next(x for x in prompter.splitlines() if "tg.sendData(" in x)
        self.assertIn("T.viaChatS", line)  # "Refresh through the chat (closes the app)"


if __name__ == "__main__":
    unittest.main()
