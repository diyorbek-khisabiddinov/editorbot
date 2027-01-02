"""Tests for the Mini App: the button and the state in it, what the page may send back, and the
page itself (miniapp.py, docs/app/index.html)."""

from __future__ import annotations

import asyncio
import base64
import json
import random
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from bot import PendingSelection, create_router
from config import Settings
from db import JobDatabase
from i18n import LANGS, TOGGLES, _T, t
from menu import USER_COMMANDS
from miniapp import (
    DATA_CLOSE,
    DATA_OPEN,
    FIELDS,
    MARKER,
    MAX_URL,
    PAGE_FILE,
    MiniApp,
    MiniAppSettings,
    answer_with_app,
    apply_changes,
    create_miniapp_router,
    page_data,
    parse_app_data,
    parse_miniapp_settings,
)
from payments import PaymentSettings, create_payments_router, parse_payload
from retention import RetentionSettings
from script_bot import ScriptSettings, create_script_router
from styles import CLASSIC_PRESETS, PRESETS, PRO_STYLES, EditOptions, get_preset
from subscription import SubscriptionSettings
from teleprompter import TeleprompterSettings
from tests.test_script import FakeAI, good_answer
from tests.test_script import FakeBot as ScriptBot

LIVE = f'<html><head><meta {MARKER} content="1"></head></html>'


def run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


def handler(observer, name: str):  # type: ignore[no-untyped-def]
    for h in observer.handlers:
        if h.callback.__name__ == name:
            return h.callback
    raise AssertionError(f"no handler {name}")


def config(**over) -> SimpleNamespace:  # type: ignore[no-untyped-def]
    data = dict(
        miniapp=MiniAppSettings(url="https://app.example/app/"), admin_ids=set(), user_daily_limit=2,
        free_day_utc_offset=5.0, subscription=SubscriptionSettings(), scripts=ScriptSettings(),
        teleprompter=TeleprompterSettings(), payments=PaymentSettings(), retention=RetentionSettings(),
    )
    data.update(over)
    return SimpleNamespace(**data)


class FakeBot:
    def __init__(self, links: bool = True) -> None:
        self.links = links
        self.link_calls: list[dict] = []
        self.invoices: list[dict] = []

    async def me(self):  # type: ignore[no-untyped-def]
        return SimpleNamespace(username="editor_test_bot")

    async def create_invoice_link(self, **kw) -> str:  # type: ignore[no-untyped-def]
        self.link_calls.append(kw)
        if not self.links:
            raise RuntimeError("offline")
        return f"https://t.me/$link{len(self.link_calls)}"

    async def send_invoice(self, **kw):  # type: ignore[no-untyped-def]
        self.invoices.append(kw)


def user(uid: int = 5) -> SimpleNamespace:
    return SimpleNamespace(id=uid, username="ali", full_name="Ali", language_code="uz", is_bot=False)


def message(bot, data: str | None = None, *, chat_type: str = "private", refuse: bool = False):  # type: ignore[no-untyped-def]
    replies: list[tuple[str, dict]] = []

    async def answer(text, **kw):  # type: ignore[no-untyped-def]
        if refuse and kw.get("reply_markup") is not None:
            raise RuntimeError("Bad Request: BUTTON_URL_INVALID")
        replies.append((text, kw))

    return SimpleNamespace(
        from_user=user(), bot=bot, chat=SimpleNamespace(id=5, type=chat_type), answer=answer, replies=replies,
        web_app_data=SimpleNamespace(data=data) if data is not None else None, text=None,
    )


def app_button(kw: dict):  # type: ignore[no-untyped-def]
    markup = kw.get("reply_markup")
    return markup.keyboard[0][0] if markup is not None else None


def state_of(url: str) -> dict:
    raw = url.split("#app=", 1)[1]
    return json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))


async def live(url: str) -> str:
    return LIVE


class SettingsTests(unittest.TestCase):
    def test_env(self) -> None:
        s = parse_miniapp_settings({})
        self.assertTrue(s.enabled and s.check and s.url.startswith("https://"))
        self.assertFalse(parse_miniapp_settings({"MINI_APP": "0"}).enabled)
        self.assertFalse(parse_miniapp_settings({"MINI_APP_URL": "http://x.example/"}).enabled)
        own = parse_miniapp_settings({"MINI_APP_URL": " https://x.example/a/#old ", "MINI_APP_CHECK": "0"})
        self.assertEqual((own.url, own.check), ("https://x.example/a/", False))

    def test_texts_and_menu(self) -> None:
        for key in [k for k in _T if k.startswith("app.")] + ["cmd.app"]:
            self.assertEqual(len(_T[key]), len(LANGS), key)
            self.assertTrue(all(_T[key]), key)
        for lang in LANGS:
            self.assertLessEqual(len(t(lang, "app.field")), 64)  # Telegram's limit for the placeholder
        self.assertIn("app", USER_COMMANDS)


class ParseTests(unittest.TestCase):
    def parse(self, **data):  # type: ignore[no-untyped-def]
        return parse_app_data(json.dumps(data))

    def test_rubbish(self) -> None:
        for raw in (None, "", "abc", "[]", "1", "{}", '{"a":"drop"}', '{"a":["set"]}', "[" * 3000,
                    '{"a":"state","x":"' + "я" * 2100 + '"}'):
            self.assertIsNone(parse_app_data(raw), str(raw)[:30])

    def test_only_known_settings_get_through(self) -> None:
        req = self.parse(a="set", p="nope", ui="de", f={
            "cut": "tight", "captions": "../x", "font": 5, "zoom": False, "srt": "yes", "color": 1,
            "auto_style": True, "to_json": "x", "language": ["uz"]})
        assert req is not None
        self.assertIsNone(req.preset)
        self.assertIsNone(req.ui_lang)
        self.assertEqual(dict(req.fields), {"cut": "tight", "zoom": False})
        self.assertEqual(self.parse(a="set", p=["viral"], f=[1], ui={}).fields, ())
        self.assertEqual(self.parse(a="set", p="viral", ui="ru").preset, "viral")

    def test_script_and_buy(self) -> None:
        req = self.parse(a="script", t="  kafe \n ochish ", l="ru")
        self.assertEqual((req.topic, req.script_lang), ("kafe ochish", "ru"))
        self.assertEqual(len(self.parse(a="script", t="a" * 900, l="xx").topic), 600)
        self.assertIsNone(self.parse(a="script", t="a" * 9, l="xx").script_lang)
        self.assertIsNone(self.parse(a="script", t="  "))
        self.assertIsNone(self.parse(a="script", t=5))
        half = chr(0xD83D)  # half an emoji: Telegram and SQLite refuse it
        self.assertEqual(self.parse(a="script", t=f"kafe {half}ochish").topic, "kafe ochish")
        self.assertIsNone(self.parse(a="script", t=half))
        self.assertEqual(self.parse(a="buy", n=12).videos, 12)
        for bad in (True, "12", -4, 0, 1.5, 10**9, None):
            self.assertIsNone(self.parse(a="buy", n=bad), bad)


class ApplyTests(unittest.TestCase):
    def test_preset_keeps_delivery_choices(self) -> None:
        current = EditOptions(aspect="1:1", language="ru", audio_mode="studio", srt=True, highlight="pink",
                              sfx=False)
        viral = apply_changes(current, "viral", {})
        self.assertEqual((viral.captions, viral.cut, viral.highlight), ("viral", "tight", "lime"))
        self.assertEqual((viral.aspect, viral.language, viral.audio_mode, viral.srt, viral.sfx),
                         ("1:1", "ru", "studio", True, False))
        self.assertEqual(apply_changes(current, "pro", {}).highlight, "pink")

    def test_auto_style_ends_when_the_text_is_changed(self) -> None:
        auto = get_preset("auto").options
        self.assertTrue(apply_changes(auto, None, {"aspect": "4:5", "srt": True}).auto_style)
        self.assertFalse(apply_changes(auto, None, {"aspect": "4:5", "size": "large"}).auto_style)
        self.assertFalse(apply_changes(auto, "viral", {}).auto_style)
        self.assertTrue(apply_changes(EditOptions(), "auto", {}).auto_style)

    def test_nothing_changed(self) -> None:
        current = EditOptions(cut="soft")
        self.assertEqual(apply_changes(current, None, {}), current)


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "bot.db"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def with_db(self, body) -> None:  # type: ignore[no-untyped-def]
        async def go() -> None:
            db = JobDatabase(self.path)
            await db.connect()
            try:
                await body(db)
            finally:
                await db.close()

        run(go())


class ButtonTests(Base):
    async def _video(self, db, status: str = "done", **kw) -> None:  # type: ignore[no-untyped-def]
        job_id, _ = await db.enqueue_job(user_id=5, chat_id=5, file_id="f", file_unique_id="u", file_size_bytes=1,
                                         duration_sec=5.0, style=kw.pop("style", "viral"), status_message_id=1,
                                         options_json=None, **kw)
        await db._require_conn().execute("UPDATE jobs SET status = ? WHERE id = ?;", (status, job_id))
        await db._require_conn().commit()

    def test_state_in_the_address(self) -> None:
        async def body(db) -> None:  # type: ignore[no-untyped-def]
            await db.save_user_prefs(5, EditOptions(captions="vlog", cut="soft").to_json())
            await self._video(db)
            await self._video(db, status="failed")  # these four take no free video
            await self._video(db, style="preview")
            await self._video(db, paid=True)
            await self._video(db, bonus=True)
            await db.add_payment(user_id=5, charge_id="c1", videos=4, stars=100, payload="pack:4:100")
            bot = FakeBot()
            app = MiniApp(config(), db, has_ai=True, fetch=live)
            markup = await app.keyboard(bot, user(), "ru")
            button = markup.keyboard[0][0]
            self.assertEqual(button.text, t("ru", "app.btn"))
            url = button.web_app.url
            self.assertRegex(url, r"^https://app\.example/app/\?v=[0-9a-f]{8}#app=[A-Za-z0-9_-]+$")
            self.assertLess(len(url), MAX_URL)
            state = state_of(url)
            self.assertEqual((state["l"], state["f"], state["d"], state["b"], state["p"]), ("ru", 1, 2, 0, 4))
            self.assertEqual((state["o"]["captions"], state["o"]["cut"]), ("vlog", "soft"))
            self.assertLess(abs(state["t"] - time.time()), 60)
            self.assertEqual([p[:2] for p in state["pk"]], [[4, 100], [12, 250], [30, 500]])
            self.assertTrue(state["pk"][0][2].startswith("https://t.me/"))
            self.assertIn("start%3Dr5", state["iv"])
            self.assertNotIn("ch", state)
            # The invoice links are the same packs and prices, made once.
            self.assertEqual(sorted(parse_payload(c["payload"]).stars for c in bot.link_calls), [100, 250, 500])
            await app.keyboard(bot, user(9), "ru")
            self.assertEqual(len(bot.link_calls), 3)

        self.with_db(body)

    def test_every_language_fits_and_long_ones_shrink(self) -> None:
        async def body(db) -> None:  # type: ignore[no-untyped-def]
            app = MiniApp(config(subscription=SubscriptionSettings(channel="@khissabiddin")), db, has_ai=True, fetch=live)
            for lang in LANGS:
                state = await app.state(FakeBot(), user(), lang)
                self.assertEqual(state["ch"], "@khissabiddin")
                url = app.url_for(state)
                self.assertLessEqual(len(url), MAX_URL)
                self.assertIn("iv", state_of(url), lang)
            state["iv"] = "https://t.me/share/url?text=" + "x" * 4000
            small = state_of(app.url_for(state))
            self.assertNotIn("iv", small)
            self.assertEqual(small["o"], state["o"])

        self.with_db(body)

    def test_no_invoice_links_still_shows_the_packs(self) -> None:
        async def body(db) -> None:  # type: ignore[no-untyped-def]
            app = MiniApp(config(), db, fetch=live)
            state = await app.state(FakeBot(links=False), user(), "uz")
            self.assertEqual([p[2] for p in state["pk"]], ["", "", ""])
            self.assertNotIn("sc", state)  # no AI: no scripts

        self.with_db(body)

    def test_owner_has_no_limit(self) -> None:
        async def body(db) -> None:  # type: ignore[no-untyped-def]
            await db.pin_admin("khissab", 5)
            state = await MiniApp(config(admin_ids={5}), db, fetch=live).state(FakeBot(), user(), "uz")
            self.assertIsNone(state["f"])

        self.with_db(body)

    def test_page_not_live_or_refused(self) -> None:
        async def gone(url: str) -> str:
            raise OSError("404")

        async def body(db) -> None:  # type: ignore[no-untyped-def]
            down = MiniApp(config(), db, fetch=gone)
            msg = message(FakeBot())
            await answer_with_app(down, msg, user(), "uz", "salom")
            self.assertEqual(msg.replies, [("salom", {"parse_mode": "HTML"})])
            await handler(create_miniapp_router(app=down).message, "cmd_app")(msg)
            self.assertEqual(msg.replies[-1][0], t("uz", "app.off"))
            down.cfg.admin_ids.add(5)
            await handler(create_miniapp_router(app=down).message, "cmd_app")(msg)
            self.assertIn("Settings", msg.replies[-1][0])

            up = MiniApp(config(), db, fetch=live)
            refused = message(FakeBot(), refuse=True)
            await answer_with_app(up, refused, user(), "uz", "salom")
            self.assertEqual(refused.replies, [("salom", {"parse_mode": "HTML"})])
            group = message(FakeBot(), chat_type="group")  # such buttons work only in private chats
            await answer_with_app(up, group, user(), "uz", "salom")
            self.assertIsNone(app_button(group.replies[0][1]))
            off = MiniApp(config(miniapp=MiniAppSettings(enabled=False)), db, fetch=live)
            self.assertIsNone(await off.keyboard(FakeBot(), user(), "uz"))

        self.with_db(body)


class RouterTests(Base):
    def _go(self, db, data, bot=None, **kw):  # type: ignore[no-untyped-def]
        app = MiniApp(config(**kw.pop("cfg", {})), db, has_ai=True, fetch=live)
        app.start_script, app.send_invite = kw.pop("start_script", None), kw.pop("send_invite", None)
        msg = message(bot or FakeBot(), data if isinstance(data, str) else json.dumps(data))
        return msg, handler(create_miniapp_router(app=app, **kw).message, "on_app_data")(msg)

    def test_settings_are_saved_and_shown_again(self) -> None:
        async def body(db) -> None:  # type: ignore[no-untyped-def]
            # Changed with /settings after the button was made: the page's change must not undo it.
            await db.save_user_prefs(5, EditOptions(aspect="1:1", cut="off").to_json())
            menu = SimpleNamespace(ensure=AsyncMock())
            msg, call = self._go(db, {"a": "set", "f": {"highlight": "pink"}, "ui": "ru"}, menu=menu)
            await call
            saved = EditOptions.from_json(await db.get_user_prefs(5))
            self.assertEqual((saved.highlight, saved.aspect, saved.cut), ("pink", "1:1", "off"))
            self.assertEqual(await db.get_ui_lang(5), "ru")
            menu.ensure.assert_awaited_once()
            text, kw = msg.replies[0]
            self.assertIn(t("ru", "saved"), text)
            self.assertEqual(app_button(kw).text, t("ru", "app.btn"))
            self.assertEqual(state_of(app_button(kw).web_app.url)["o"]["highlight"], "pink")

        self.with_db(body)

    def test_bad_data_changes_nothing(self) -> None:
        async def body(db) -> None:  # type: ignore[no-untyped-def]
            msg, call = self._go(db, '{"a":"give","videos":100}')
            await call
            self.assertEqual(msg.replies[0][0], t("uz", "app.bad"))
            self.assertIsNone(await db.get_user_prefs(5))
            self.assertEqual(await db.get_paid_videos(5), 0)

        self.with_db(body)

    def test_script_goes_through_the_usual_way(self) -> None:
        async def body(db) -> None:  # type: ignore[no-untyped-def]
            start = AsyncMock()
            await db.touch_user(5)
            msg, call = self._go(db, {"a": "script", "t": "kafe ochish", "l": "kk"}, start_script=start)
            await call
            start.assert_awaited_once_with(msg, "kafe ochish")
            self.assertEqual(await db.get_script_lang(5), "kk")
            _msg, call = self._go(db, {"a": "script", "t": "kafe ochish", "l": "auto"}, start_script=start)
            await call
            self.assertIsNone(await db.get_script_lang(5))

        self.with_db(body)

    def test_buy_uses_the_bots_own_price(self) -> None:
        async def body(db) -> None:  # type: ignore[no-untyped-def]
            bot = FakeBot()
            _msg, call = self._go(db, {"a": "buy", "n": 12, "stars": 1}, bot)
            await call
            self.assertEqual((bot.invoices[0]["chat_id"], bot.invoices[0]["prices"][0].amount), (5, 250))
            msg, call = self._go(db, {"a": "buy", "n": 13}, bot)
            await call
            self.assertEqual(msg.replies[0][0], t("uz", "pay.gone"))
            msg, call = self._go(db, {"a": "buy", "n": 12}, bot, cfg={"payments": PaymentSettings(enabled=False)})
            await call
            self.assertEqual(len(bot.invoices), 1)

        self.with_db(body)

    def test_invite_and_refresh(self) -> None:
        async def body(db) -> None:  # type: ignore[no-untyped-def]
            invite = AsyncMock()
            msg, call = self._go(db, {"a": "invite"}, send_invite=invite)
            await call
            invite.assert_awaited_once()
            msg, call = self._go(db, {"a": "state"})
            await call
            self.assertIsNotNone(app_button(msg.replies[0][1]))
            rows = await db.fetch_all("SELECT detail FROM events WHERE kind = 'app' ORDER BY id;")
            self.assertEqual([r["detail"] for r in rows], ["invite", "state"])

        self.with_db(body)


class WholeBotTests(Base):
    """The places outside miniapp.py that hand out a fresh button or take the page's requests."""

    def test_start_settings_and_payment_bring_a_fresh_button(self) -> None:
        async def body(db) -> None:  # type: ignore[no-untyped-def]
            settings = Settings(bot_token="x", miniapp=MiniAppSettings(url="https://app.example/app/"))
            app = MiniApp(settings, db, fetch=live)
            await db.set_ui_lang(5, "uz")
            item = PendingSelection(user_id=5, chat_id=5, file_id=None, file_unique_id=None, file_size_bytes=0,
                                    duration_sec=0.0, created_at=time.monotonic(), options=EditOptions(cut="off"))
            router = create_router(db=db, settings=settings, pending={"k": item}, app=app)
            msg = message(FakeBot())
            msg.text = "/start"
            await handler(router.message, "cmd_start")(msg)
            self.assertIsNotNone(app_button(msg.replies[0][1]))

            panel = message(FakeBot())
            panel.delete = AsyncMock()
            panel.edit_text = AsyncMock()
            press = SimpleNamespace(data="go:k", from_user=user(), message=panel, answer=AsyncMock())
            await handler(router.callback_query, "handle_go")(press)
            self.assertEqual(state_of(app_button(panel.replies[0][1]).web_app.url)["o"]["cut"], "off")
            panel.delete.assert_awaited_once()
            panel.edit_text.assert_not_awaited()

            async def reply(message, user, lang, text):  # type: ignore[no-untyped-def]
                await answer_with_app(app, message, user, lang, text)

            pay = create_payments_router(db=db, ps=settings.payments, admin_ids=set(), reply=reply)
            paid = message(FakeBot())
            paid.successful_payment = SimpleNamespace(
                invoice_payload="pack:4:100", currency="XTR", total_amount=100, telegram_payment_charge_id="c9")
            await handler(pay.message, "handle_paid")(paid)
            self.assertEqual(state_of(app_button(paid.replies[0][1]).web_app.url)["p"], 4)

        self.with_db(body)

    def test_topic_from_the_app_keeps_the_daily_limit(self) -> None:
        async def body(db) -> None:  # type: ignore[no-untyped-def]
            ai, bot = FakeAI([good_answer(), good_answer()]), ScriptBot()
            app = MiniApp(config(), db, has_ai=True, fetch=live)
            create_script_router(db=db, ai=ai, ss=ScriptSettings(per_day=1), admin_ids=set(), app=app)
            await app.start_script(message(bot), "kafe ochish xatolari")
            await app.start_script(message(bot), "kafe ochish xatolari")
            self.assertEqual(len(ai.calls), 1)
            create_script_router(db=db, ai=ai, ss=ScriptSettings(per_day=0), admin_ids=set(), app=app)
            msg = message(bot)
            await app.start_script(msg, "kafe ochish xatolari")
            self.assertEqual(msg.replies[0][0], t("uz", "scr.off"))

        self.with_db(body)


class PageTests(unittest.TestCase):
    page = PAGE_FILE.read_text(encoding="utf-8")

    def test_marker_and_nothing_loaded_from_elsewhere(self) -> None:
        self.assertIn(MARKER, self.page)
        self.assertEqual(re.findall(r'(?:src|href)="(https?:[^"]+)"', self.page),
                         ["https://telegram.org/js/telegram-web-app.js"])
        for name in re.findall(r"url\((fonts/[^)]+)\)", self.page):
            self.assertTrue((PAGE_FILE.parent / name).is_file(), name)
        for key in (*PRO_STYLES, *CLASSIC_PRESETS):
            self.assertTrue((PAGE_FILE.parent / "previews" / f"{key}.mp4").is_file(), key)

    def test_style_tables_match_the_bot(self) -> None:
        start = self.page.index(DATA_OPEN) + len(DATA_OPEN)
        data = json.loads(self.page[start:self.page.index(DATA_CLOSE, start)])
        self.assertEqual(data, json.loads(json.dumps(page_data())), "run: python miniapp.py")

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_page_logic_equals_the_bots(self) -> None:
        """The page shows what the bot will save: the same changes give the same options and style name."""
        from bot import matching_preset

        rng = random.Random(7)
        cases, expected = [], []
        choices = {**FIELDS, **{k: (True, False) for k in TOGGLES}}
        for _ in range(400):
            current = apply_changes(EditOptions(), rng.choice([None, *PRESETS]),
                                    {k: rng.choice(choices[k]) for k in rng.sample(sorted(choices), rng.randint(0, 3))})
            preset = rng.choice([None, *PRESETS])
            fields = {k: rng.choice(choices[k]) for k in rng.sample(sorted(choices), rng.randint(0, 3))}
            result = apply_changes(current, preset, fields)
            cases.append([json.loads(current.to_json()), preset, fields])
            expected.append([json.loads(result.to_json()), matching_preset(result)])
        harness = Path(__file__).with_name("miniapp_page.js")
        done = subprocess.run([shutil.which("node"), str(harness), str(PAGE_FILE)], input=json.dumps(cases),
                              capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        out = json.loads(done.stdout)
        self.assertEqual(out["results"], expected)
        self.assertEqual(out["problems"], [])
        for field, values in FIELDS.items():  # the page swaps a choice it doesn't know for the default
            self.assertEqual(sorted(out["choices"][field]), sorted(values), field)


if __name__ == "__main__":
    unittest.main()
