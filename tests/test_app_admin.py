"""Tests for the admins' section of the Mini App (app_admin.py, docs/app/admin.js). Invented people only."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiogram.exceptions import TelegramForbiddenError

from app_admin import AdminApi
from app_api import LiveApi
from app_upload import ADMIN_PATH, AppUploads
from bonus_bot import PREVIEW_TTL_SEC, Gifts
from db import JobDatabase, local_day_start
from i18n import LANGS
from miniapp import ADMIN_FILE, PAGE_FILE, MiniApp, admin_version
from retention import Broadcasts
from stats import DAY, REASON_TITLES, collect
from tests.test_app_api import TOKEN, init_data
from tests.test_miniapp import FakeBot, config, live

ADMIN, OTHER_ADMIN, ALI, VERA, DANA = 9, 10, 101, 102, 103
TEXTS = {"uz": "Salom!", "ru": "Привет!", "kk": "Сәлем!", "en": "Hello!"}


class Base(unittest.TestCase):
    def go(self, body, *, ai=None) -> None:  # type: ignore[no-untyped-def]
        async def run(tmp: Path) -> None:
            db = JobDatabase(tmp / "b.db")
            await db.connect()
            for uid, name, first, lang in ((ALI, "ali_demo", "Ali", "uz"), (VERA, None, "Вера", "ru"), (DANA, "dana_demo", "Dana", "kk")):
                await db.touch_user(uid, username=name, first_name=first, update_profile=True)
                await db.set_ui_lang(uid, lang)
            bot, sent, blocked = FakeBot(), [], set()

            async def send_message(chat_id, text, **_kw):  # type: ignore[no-untyped-def]
                if chat_id in blocked:
                    raise TelegramForbiddenError(None, "Forbidden: bot was blocked by the user")
                sent.append((chat_id, text))

            async def get_chat(_uid):  # type: ignore[no-untyped-def]
                raise OSError("no network in tests")

            bot.send_message, bot.get_chat = send_message, get_chat  # type: ignore[attr-defined]
            cfg = config(tmp_dir=tmp, admin_ids={ADMIN, OTHER_ADMIN})
            api = LiveApi(app=MiniApp(cfg, db, fetch=live), bot=bot, secret=TOKEN)
            gifts, casts = Gifts(db), Broadcasts(db)
            api.admin = AdminApi(db=db, cfg=cfg, bot=bot, gifts=gifts, casts=casts, ai=ai)

            async def nothing(*_a):  # type: ignore[no-untyped-def]
                raise AssertionError("no video here")

            up = AppUploads(secret=TOKEN, tmp_dir=tmp, max_mb=10, on_video=nothing, clean=nothing)
            up.api = api.handle

            async def ask(name: str, data: dict | None = None, *, uid: int = ADMIN, who: str | None = None, method: str = "POST"):  # type: ignore[no-untyped-def]
                raw = json.dumps(data or {}).encode()

                async def read(limit: int) -> bytes:
                    self.assertLessEqual(len(raw), limit)
                    return raw

                return await up.handle(method, ADMIN_PATH + name, upload_pass="tma " + init_data(uid) if who is None else who,
                                       length=len(raw), read=read)

            async def ok(name: str, data: dict | None = None, **kw) -> dict:  # type: ignore[no-untyped-def]
                status, answer = await ask(name, data, **kw)
                self.assertEqual(status, 200, answer)
                return answer

            try:
                await body(SimpleNamespace(db=db, bot=bot, cfg=cfg, up=up, api=api, gifts=gifts, casts=casts, ask=ask, ok=ok,
                                           sent=sent, blocked=blocked))
            finally:
                await asyncio.gather(*gifts.tasks, *casts._tasks, return_exceptions=True)
                await db.close()

        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(run(Path(tmp)))

    @staticmethod
    async def job(env, user_id: int, status: str, at: float, error: str | None = None, stage: str | None = None,  # type: ignore[no-untyped-def]
                  style: str = "viral") -> None:
        job_id, _ = await env.db.enqueue_job(user_id=user_id, chat_id=user_id, file_id="f", file_unique_id="u", file_size_bytes=1,
                                             duration_sec=20, style=style, status_message_id=1, options_json="{}")
        conn = env.db._require_conn()
        await conn.execute("UPDATE jobs SET status = ?, created_at = ?, finished_at = ?, error_message = ?, fail_stage = ? WHERE id = ?;",
                           (status, at, at + 60, error, stage, job_id))
        await conn.commit()


class WhoTests(Base):
    def test_only_admins_signed_by_telegram_at_every_call(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            names = list(env.api.admin.calls)
            self.assertIn("castgo", names)
            for name in names:
                # Someone else, signed by Telegram; the admin's own button pass; no pass; a broken signature.
                self.assertEqual(await env.ask(name, uid=ALI), (403, {"e": "admin"}), name)
                self.assertEqual(await env.ask(name, who=env.up.make_pass(ADMIN)), (401, {"e": "sign"}), name)
                self.assertEqual((await env.ask(name, who=""))[0], 401, name)
                self.assertEqual((await env.ask(name, who="tma " + init_data(ADMIN, token="1:other")))[0], 401, name)
                env.up._calls.clear()
            self.assertEqual((await env.ask("stats"))[0], 200)
            env.cfg.admin_ids.discard(ADMIN)  # no longer an admin: out at once
            self.assertEqual((await env.ask("stats"))[0], 403)
            self.assertEqual(env.sent, [])

        self.go(body)

    def test_unknown_calls_and_bodies(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            self.assertEqual((await env.ask("other"))[0], 404)
            self.assertEqual((await env.ask("stats", method="GET"))[0], 404)
            for name, data in (("stats", {"d": 5}), ("stats", {"d": True}), ("stats", {"d": "7"}), ("users", {"q": 5}), ("users", {"o": "x"}),
                               ("user", {}), ("user", {"id": "101"}), ("user", {"id": -1}), ("bonusgo", {}), ("castgo", {"k": ""}),
                               ("bonus", {"id": ALI, "n": 0, "why": "x"}), ("bonus", {"id": ALI, "n": 101, "why": "x"}),
                               ("bonus", {"id": ALI, "n": 1, "why": " "}), ("bonus", {"id": ALI, "n": 1, "why": "x" * 301}),
                               ("bonus", {"n": 1, "why": "x"}), ("bonus", {"all": True, "n": "1", "why": "x"}),
                               ("cast", {}), ("cast", {"texts": {**TEXTS, "kk": " "}}), ("cast", {"texts": {**TEXTS, "en": "x" * 4001}}),
                               ("words", {"t": ""})):
                self.assertEqual((await env.ask(name, data))[0], 400, (name, str(data)[:60]))
            self.assertEqual(await env.ask("user", {"id": 999}), (404, {"e": "nobody"}))
            env.api.admin = None  # the bot did not switch it on
            self.assertEqual((await env.ask("stats"))[0], 404)

        self.go(body)


class FigureTests(Base):
    def test_the_same_numbers_as_stats(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            now = time.time()
            today = local_day_start(now, 5.0)
            await self.job(env, ALI, "done", today + 1)
            await self.job(env, ALI, "done", today - 2 * DAY + 5)
            await self.job(env, VERA, "failed", today - DAY + 5, "FFmpeg render failed: demo", "render")
            await self.job(env, VERA, "failed", today - DAY + 9, "cancelled by user")
            await self.job(env, VERA, "done", today + 2, style="preview")
            await self.job(env, DANA, "done", today - 7 * DAY + 1)  # in the 7 days before these
            await env.db.add_payment(user_id=ALI, charge_id="c1", videos=4, stars=100, payload="p")
            await env.db.set_referrer(DANA, ALI)

            week = await env.ok("stats", {"d": 7})
            self.assertEqual((week["done"], week["was"], week["fail"], week["off"]), (2, 1, 1, 1))
            self.assertEqual(json.loads(json.dumps(week["why"])), [["render", 1]])
            self.assertEqual([b[1:] for b in week["bars"]], [[0, 0]] * 4 + [[1, 0], [0, 1], [1, 0]])
            self.assertEqual(week["bars"][-1][0], int(today))
            self.assertEqual((week["all"], week["new"], week["act"]), (3, 3, 3))
            self.assertEqual(week["pay"], [1, 100, 1])
            report = await collect(env.db, 7, now, today - 6 * DAY)
            self.assertEqual((report.jobs["done"], report.jobs["failed"]), (week["done"], week["fail"]))

            day = await env.ok("stats", {"d": 1})
            self.assertEqual((day["done"], day["fail"], len(day["bars"]), sum(b[1] for b in day["bars"])), (1, 0, 8, 1))
            self.assertEqual(len((await env.ok("stats", {"d": 30}))["bars"]), 30)

            fails = await env.ok("fails", {"d": 7})
            self.assertEqual([(r["id"], r["name"], r["why"]) for r in fails["rows"]], [(VERA, "Вера", "render")])
            self.assertEqual((await env.ok("fails", {"d": 1}))["rows"], [])
            pays = await env.ok("pays", {"d": 7})
            self.assertEqual((pays["stars"], pays["ever"], [(r["u"], r["v"], r["stars"], r["back"]) for r in pays["rows"]]),
                             (100, 100, [("ali_demo", 4, 100, 0)]))
            # A refund needs the payment's own number: it stays in the chat and never comes to the page.
            self.assertNotIn("c1", json.dumps(pays))

        self.go(body)

    def test_invites_and_an_empty_bot(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            self.assertEqual((await env.ok("invites", {"d": 7}))["rows"], [])
            self.assertTrue(await env.db.set_referrer(DANA, ALI))
            invites = await env.ok("invites", {"d": 7})
            self.assertEqual((invites["n"], [(r["id"], r["name"], r["n"]) for r in invites["rows"]]), (1, [(ALI, "Ali", 1)]))
            stats = await env.ok("stats", {"d": 7})
            self.assertEqual((stats["done"], stats["inv"], stats["pay"]), (0, [1, 0], [0, 0, 0]))

        self.go(body)


class PeopleTests(Base):
    def test_finding_someone(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            async def found(q: str) -> set[int]:
                return {r["id"] for r in (await env.ok("users", {"q": q}))["rows"]}

            self.assertEqual(await found(""), {ALI, VERA, DANA})
            self.assertEqual(await found("@ALI_demo"), {ALI})
            self.assertEqual(await found("вера"), {VERA})  # SQLite alone does not match Cyrillic letters this way
            self.assertEqual(await found(str(DANA)), {DANA})
            self.assertEqual(await found("nobody here"), set())
            page = await env.ok("users", {"n": 2})
            self.assertEqual((len(page["rows"]), page["more"], page["all"]), (2, 1, 3))
            await self.job(env, VERA, "done", time.time())
            vera = await env.ok("user", {"id": VERA})
            self.assertEqual((vera["name"], vera["l"], vera["done"], vera["bonus"], vera["blocked"]), ("Вера", "ru", 1, 0, 0))

        self.go(body)


class BonusTests(Base):
    def test_looked_at_first_and_given_once(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            plan = await env.ok("bonus", {"id": ALI, "n": 3, "why": "Sinab <b>ko'rganingiz</b> uchun"})
            self.assertEqual((plan["n"], plan["have"], plan["who"]["name"], plan["msg"][0][:2]), (1, 0, "Ali", ["uz", 1]))
            self.assertIn("Sinab <b>ko'rganingiz</b> uchun", plan["msg"][0][2])  # plain text: the page escapes it
            self.assertEqual((await env.db.get_bonus_videos(ALI), env.sent), (0, []))

            # Another admin can't confirm it, and doesn't use it up by trying.
            self.assertEqual(await env.ask("bonusgo", {"k": plan["k"]}, uid=OTHER_ADMIN), (404, {"e": "old"}))
            self.assertEqual((await env.ok("bonusgo", {"k": plan["k"]}))["n"], 1)
            self.assertEqual((await env.ok("bonusgo", {"k": plan["k"]}))["n"], 1)  # the same press, sent twice
            await asyncio.gather(*env.gifts.tasks)
            self.assertEqual(await env.db.get_bonus_videos(ALI), 3)
            # Only the person gets a message; the admin sees the result in the app.
            self.assertEqual([uid for uid, _text in env.sent], [ALI])
            self.assertIn("&lt;b&gt;", env.sent[0][1])
            now = await env.ok("bonusnow", {"k": plan["k"]})
            self.assertEqual((now["sent"], now["wait"]), (1, 0))

        self.go(body)

    def test_everyone_and_those_it_does_not_reach(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            env.blocked.add(VERA)
            plan = await env.ok("bonus", {"all": 1, "n": 1, "why": "Bayram bilan"})
            self.assertEqual((plan["n"], plan["raw"], [m[:2] for m in plan["msg"]]), (3, 1, [["uz", 1], ["ru", 1], ["kk", 1]]))
            await env.ok("bonusgo", {"k": plan["k"]})
            await asyncio.gather(*env.gifts.tasks)
            now = await env.ok("bonusnow", {"k": plan["k"]})
            self.assertEqual((now["n"], now["sent"], now["blocked"], now["wait"]), (3, 2, 1, 0))
            self.assertEqual(await env.db.get_bonus_videos(VERA), 1)

        self.go(body)

    def test_an_old_window_gives_nothing(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            plan = await env.ok("bonus", {"id": ALI, "n": 3, "why": "Sinov"})
            env.gifts._pending[plan["k"]].created -= PREVIEW_TTL_SEC + 1
            self.assertEqual(await env.ask("bonusgo", {"k": plan["k"]}), (404, {"e": "old"}))
            self.assertEqual((await env.db.get_bonus_videos(ALI), env.sent), (0, []))

        self.go(body)


class CastTests(Base):
    def test_checked_then_sent_once_in_everyones_language(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            await env.db.set_notify_off(DANA, True)
            self.assertEqual(await env.ok("castnow"), {"st": ""})
            ready = await env.ok("cast", {"texts": TEXTS})
            self.assertEqual((ready["n"], ready["by"]), (2, {"uz": 1, "ru": 1}))
            self.assertEqual(env.sent, [])
            self.assertEqual(await env.ask("castgo", {"k": ready["k"]}, uid=OTHER_ADMIN), (404, {"e": "old"}))

            gate, send = asyncio.Event(), env.bot.send_message

            async def slow(*a, **kw):  # type: ignore[no-untyped-def]
                await gate.wait()
                await send(*a, **kw)

            env.bot.send_message = slow
            self.assertEqual((await env.ok("castgo", {"k": ready["k"]}))["st"], "run")
            self.assertEqual((await env.ok("castgo", {"k": ready["k"]}))["st"], "run")  # the same press, sent twice
            second = await env.ok("cast", {"texts": TEXTS})
            self.assertEqual(await env.ask("castgo", {"k": second["k"]}), (409, {"e": "busy"}))
            gate.set()
            await asyncio.gather(*env.casts._tasks)
            # Nothing but the message itself: the admin sees the result in the app.
            self.assertEqual(sorted(env.sent), [(ALI, "Salom!"), (VERA, "Привет!")])
            now = await env.ok("castnow")
            self.assertEqual((now["st"], now["n"], now["sent"], now["blocked"]), ("done", 2, 2, 0))
            self.assertEqual((await env.ok("castgo", {"k": second["k"]}))["st"], "run")  # it waited for its turn

        self.go(body)

    def test_an_old_window_sends_nothing(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            ready = await env.ok("cast", {"texts": TEXTS})
            env.casts._drafts[ready["k"]].created -= env.casts.KEEP_SEC + 1
            self.assertEqual(await env.ask("castgo", {"k": ready["k"]}), (404, {"e": "old"}))
            self.assertEqual((env.sent, env.casts.last), ([], None))

        self.go(body)

    def test_a_restart_in_the_middle_is_told(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            await env.db.log_event(ADMIN, "broadcast_on", "40")
            now = await env.ok("castnow")
            self.assertEqual((now["st"], now["n"]), ("cut", 40))
            await env.db.log_event(ADMIN, "broadcast", "40")
            self.assertEqual(await env.ok("castnow"), {"st": ""})

        self.go(body)

    def test_translation_and_without_ai(self) -> None:
        async def no_ai(env) -> None:  # type: ignore[no-untyped-def]
            self.assertEqual(await env.ok("words", {"t": "Salom!"}), {"texts": None})

        async def with_ai(env) -> None:  # type: ignore[no-untyped-def]
            self.assertEqual(await env.ok("words", {"t": "Salom!"}), {"texts": TEXTS})
            self.assertEqual(env.sent, [])

        self.go(no_ai)
        answer = {"source": "uz", **{k: v for k, v in TEXTS.items() if k != "uz"}}
        self.go(with_ai, ai=SimpleNamespace(enabled=lambda job: True, chat_json=AsyncMock(return_value=answer)))
        self.go(no_ai, ai=SimpleNamespace(enabled=lambda job: True, chat_json=AsyncMock(side_effect=RuntimeError("down"))))


class PageTests(unittest.TestCase):
    page, script = PAGE_FILE.read_text(encoding="utf-8"), ADMIN_FILE.read_text(encoding="utf-8")

    def test_asks_what_the_bot_answers(self) -> None:
        api = AdminApi(db=None, cfg=None, bot=None, gifts=None, casts=None)  # type: ignore[arg-type]
        self.assertEqual(set(re.findall(r'\bcall\("(\w+)"', self.script)), set(api.calls))

    def test_fetched_only_by_admins_and_always_the_newest(self) -> None:
        self.assertIn(f'js.src = "admin.js?v={admin_version()}"', self.page, "run: python miniapp.py")
        self.assertEqual(self.page.count("admin.js?v="), 1)
        self.assertIn('$("adm").hidden = !st.ad;', self.page)
        # Our own pass never opens it, so the page sends Telegram's signature there.
        self.assertIn("const pass = at && (forAdmin ? signed : at.k || signed);", self.page)

    def test_nothing_leaves_the_app_and_no_names_stay_on_the_phone(self) -> None:
        for call in ("sendData(", "close(", "openLink(", "openTelegramLink(", "window.open(", "location"):
            self.assertNotIn(call, self.script)
        self.assertEqual(set(re.findall(r'localStorage\.\w+\("([\w.]+)"', self.script)), {"adm.cast"})  # the admin's own draft

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_every_text_in_every_language(self) -> None:
        done = subprocess.run([shutil.which("node"), str(Path(__file__).with_name("admin_page.js")), str(ADMIN_FILE)],
                              capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        out = json.loads(done.stdout)
        self.assertEqual(out["problems"], [])
        self.assertEqual(set(out["why"]), set(REASON_TITLES))
        self.assertEqual(set(LANGS), {"uz", "ru", "kk", "en"})


if __name__ == "__main__":
    unittest.main()
