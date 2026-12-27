"""Tests for the teleprompter: payload in the address, the .html file, the page check, and the
buttons under /script plus /teleprompter (teleprompter.py, script_bot.py, docs/teleprompter)."""

from __future__ import annotations

import asyncio
import base64
import json
import re
import shutil
import subprocess
import tempfile
import time
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace

from aiogram.filters import CommandObject

from db import JobDatabase
from i18n import LANGS, _T, t
from menu import USER_COMMANDS
from script_bot import ScriptSettings, create_script_router
from teleprompter import (
    DATA_SLOT,
    DEFAULT_URL,
    MARKER,
    PAGE_FILE,
    PageCheck,
    Teleprompter,
    TeleprompterSettings,
    decode_payload,
    encode_payload,
    make_payload,
    page_alert,
    parse_teleprompter_settings,
    standalone_html,
    webapp_url,
)
from tests.test_script import FakeAI, FakeBot, Sent, callback, good_answer, handler, message, user

LIVE_PAGE = f'<html><head><meta {MARKER} content="1"></head></html>'
LONG_RU = ("Сегодня я расскажу, почему большинство кафе закрываются в первый год и как этого избежать. " * 12).strip()


def run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


def fetcher(pages: list):  # type: ignore[no-untyped-def]
    calls: list[str] = []

    async def fetch(url: str) -> str:
        calls.append(url)
        item = pages[min(len(calls) - 1, len(pages) - 1)]
        if isinstance(item, Exception):
            raise item
        return item

    fetch.calls = calls  # type: ignore[attr-defined]
    return fetch


def payload_of(url: str) -> dict:
    return decode_payload(url.split("#tp=", 1)[1])


class DocBot(FakeBot):
    """FakeBot that also takes files, and can refuse Mini App buttons like Telegram might."""

    def __init__(self, refuse_webapp: bool = False) -> None:
        super().__init__()
        self.docs: list[tuple[int, object, dict]] = []
        self.refuse_webapp = refuse_webapp

    async def send_message(self, chat_id, text, **kw):  # type: ignore[no-untyped-def]
        if self.refuse_webapp and has_webapp(kw.get("reply_markup")):
            raise RuntimeError("Bad Request: BUTTON_URL_INVALID")
        msg = await super().send_message(chat_id, text, **kw)
        if self.refuse_webapp:
            async def edit_text(text, **ekw):  # type: ignore[no-untyped-def]
                if has_webapp(ekw.get("reply_markup")):
                    raise RuntimeError("Bad Request: BUTTON_URL_INVALID")
                await Sent.edit_text(msg, text, **ekw)
            msg.edit_text = edit_text
        return msg

    async def send_document(self, chat_id, document, **kw):  # type: ignore[no-untyped-def]
        self.docs.append((chat_id, document, kw))


def has_webapp(markup) -> bool:  # type: ignore[no-untyped-def]
    return any(getattr(b, "web_app", None) for row in (markup.inline_keyboard if markup else []) for b in row)


def tp_button(sent: Sent):  # type: ignore[no-untyped-def]
    markup = sent.kw.get("reply_markup")
    for row in markup.inline_keyboard if markup else []:
        for b in row:
            if getattr(b, "web_app", None) or str(getattr(b, "callback_data", "") or "").startswith("scr:p:"):
                return b
    return None


class SettingsTests(unittest.TestCase):
    def test_defaults(self) -> None:
        s = parse_teleprompter_settings({})
        self.assertTrue(s.enabled)
        self.assertEqual(s.url, DEFAULT_URL)
        self.assertTrue(s.check)
        self.assertTrue(DEFAULT_URL.startswith("https://"))

    def test_off_and_bad_values(self) -> None:
        self.assertFalse(parse_teleprompter_settings({"TELEPROMPTER": "0"}).enabled)
        self.assertEqual(parse_teleprompter_settings({"TELEPROMPTER_URL": "off"}).url, "")
        self.assertEqual(parse_teleprompter_settings({"TELEPROMPTER_URL": "http://x.example/tp"}).url, "")
        own = parse_teleprompter_settings({"TELEPROMPTER_URL": " https://tp.example.com/p/#old ", "TELEPROMPTER_CHECK": "0"})
        self.assertEqual(own.url, "https://tp.example.com/p/")
        self.assertFalse(own.check)
        self.assertEqual(parse_teleprompter_settings({"TELEPROMPTER_MAX_URL": "abc"}).max_url, 3500)


class PayloadTests(unittest.TestCase):
    def test_short_text_is_plain_and_round_trips(self) -> None:
        data = make_payload("Salom!\r\n  Bugun 3 ta xato haqida.  ", "uz", ["Hook bir?", " ", "Hook ikki"])
        self.assertEqual(data, {"v": 1, "l": "uz", "b": "Salom!\nBugun 3 ta xato haqida.", "h": ["Hook bir?", "Hook ikki"]})
        token = encode_payload(data)
        self.assertTrue(token.startswith("p"))
        self.assertRegex(token, r"^[A-Za-z0-9_-]+$")  # safe in an address, no "&", "#" or "="
        self.assertEqual(decode_payload(token), data)

    def test_long_cyrillic_text_is_packed(self) -> None:
        data = make_payload(LONG_RU, "ru")
        token = encode_payload(data)
        self.assertTrue(token.startswith("z"))
        self.assertEqual(decode_payload(token), data)
        url = webapp_url(DEFAULT_URL, data)
        self.assertIsNotNone(url)
        self.assertLess(len(url), 3500)  # type: ignore[arg-type]
        self.assertEqual(payload_of(url), data)  # type: ignore[arg-type]

    def test_too_long_for_a_button(self) -> None:
        self.assertIsNone(webapp_url(DEFAULT_URL, make_payload(LONG_RU, "ru"), max_len=100))
        self.assertIsNone(webapp_url("", make_payload("abc", "uz")))

    def test_html_file_holds_the_text_safely(self) -> None:
        data = make_payload('Matn </script><script>alert(1)</script> & "qo\'shtirnoq"', "uz", ["<b>hook</b>"])
        page = standalone_html(data)
        assert page is not None
        html = page.decode("utf-8")
        self.assertNotIn(DATA_SLOT, html)
        block = re.search(r'<script id="tp-data" type="application/json">(.*?)</script>', html, re.S)
        assert block is not None
        self.assertNotIn("<", block.group(1))
        self.assertEqual(json.loads(block.group(1)), data)

    def test_html_file_reads_without_javascript(self) -> None:
        """Telegram on iPhone previews an .html file without running scripts: the text must be in the page."""
        data = make_payload("Birinchi qator <b>\nIkkinchi & oxirgi", "uz", ["Hook <1>", "Hook 2"])
        html = (standalone_html(data, notice="Chrome'da oching") or b"").decode("utf-8")
        self.assertIn('<html lang="uz" class="nojs">', html)
        self.assertIn('document.documentElement.classList.remove("nojs")', html)
        self.assertIn('<div id="text"><p class="hook">Hook &lt;1&gt;</p><p>Birinchi qator &lt;b&gt;</p>'
                      '<p>Ikkinchi &amp; oxirgi</p></div>', html)
        self.assertIn('<p id="nojs">Chrome\'da oching</p>', html)
        self.assertIn("html.nojs #nojs { display: block; }", html)

    def test_missing_page(self) -> None:
        self.assertIsNone(standalone_html(make_payload("abc", "uz"), Path("/no/such/page.html")))


class PageFileTests(unittest.TestCase):
    def test_page_has_marker_slot_and_all_languages(self) -> None:
        page = PAGE_FILE.read_text(encoding="utf-8")
        self.assertIn(MARKER, page)
        self.assertIn(DATA_SLOT, page)
        # Its own inflate: DecompressionStream left the text unread in Telegram on iPhone.
        self.assertIn("function inflateRaw", page)
        self.assertNotIn("new DecompressionStream", page)
        self.assertIn("--tg-content-safe-area-inset-top", page)  # below Telegram's own buttons
        self.assertTrue((PAGE_FILE.parent.parent / ".nojekyll").exists())
        keys = {}
        for lang in LANGS:
            block = re.search(rf"\n    {lang}: \{{(.*?)\}}", page, re.S)
            self.assertIsNotNone(block, lang)
            keys[lang] = set(re.findall(r"(\w+): \"", block.group(1)))  # type: ignore[union-attr]
        self.assertTrue(keys["uz"])
        for lang in LANGS:
            self.assertEqual(keys[lang], keys["uz"], lang)

    def test_texts_in_all_languages(self) -> None:
        for key in ("tp.btn", "tp.hint", "tp.file", "tp.file_nojs", "tp.ask", "tp.ready", "tp.off", "tp.no_page", "tp.start_note",
                    "cmd.teleprompter"):
            self.assertEqual(len(_T[key]), len(LANGS), key)
            self.assertTrue(all(_T[key]), key)
        self.assertIn("teleprompter", USER_COMMANDS)


class PageCheckTests(unittest.TestCase):
    def test_live_cached_and_rechecked(self) -> None:
        now = [100.0]
        fetch = fetcher([LIVE_PAGE])
        check = PageCheck("https://tp.example/", fetch, clock=lambda: now[0])

        async def go() -> None:
            self.assertTrue(await check.live())
            self.assertTrue(await check.live())
            self.assertEqual(len(fetch.calls), 1)  # type: ignore[attr-defined]
            now[0] += 1801
            self.assertTrue(await check.live())
            self.assertEqual(len(fetch.calls), 2)  # type: ignore[attr-defined]

        run(go())

    def test_not_live(self) -> None:
        now = [0.0]
        fetch = fetcher(["<html>404 Not Found</html>", OSError("offline"), LIVE_PAGE])
        check = PageCheck("https://tp.example/", fetch, clock=lambda: now[0])

        async def go() -> None:
            self.assertFalse(await check.live())
            now[0] += 301
            self.assertFalse(await check.live())
            self.assertIn("offline", check.last_error)
            now[0] += 301
            self.assertTrue(await check.live())  # Pages switched on: the button comes back by itself

        run(go())

    def test_admins_hear_when_the_page_goes_down_and_comes_back(self) -> None:
        now = [0.0]
        alerts: list[tuple[bool, str]] = []

        async def on_change(live: bool, error: str) -> None:
            alerts.append((live, error))

        async def go() -> None:
            down = PageCheck("https://tp.example/", fetcher([OSError("404"), OSError("404"), LIVE_PAGE]),
                             clock=lambda: now[0], on_change=on_change)
            self.assertFalse(await down.live())
            now[0] += 301
            self.assertFalse(await down.live())  # still down: no second alert
            now[0] += 301
            self.assertTrue(await down.live())
            self.assertEqual([a[0] for a in alerts], [False, True])
            self.assertIn("404", alerts[0][1])
            alerts.clear()
            up = PageCheck("https://tp.example/", fetcher([LIVE_PAGE]), on_change=on_change)
            self.assertTrue(await up.live())
            self.assertEqual(alerts, [])  # live from the start: nothing to say

        run(go())

    def test_alert_text_tells_how_to_switch_pages_on(self) -> None:
        self.assertIn("Settings → Pages", page_alert(DEFAULT_URL, False, "ConnectError"))
        self.assertIn(DEFAULT_URL, page_alert(DEFAULT_URL, True, ""))

    def test_slow_page_does_not_hold_the_user(self) -> None:
        async def slow(url: str) -> str:
            await asyncio.sleep(0.5)
            return LIVE_PAGE

        async def go() -> None:
            check = PageCheck("https://tp.example/", slow)
            started = time.monotonic()
            self.assertFalse(await check.live(wait=0.05))
            self.assertLess(time.monotonic() - started, 0.4)
            await asyncio.sleep(0.6)
            self.assertTrue(await check.live(wait=0.05))  # the background check finished

        run(go())


class RouterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "bot.db"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    async def _db(self) -> JobDatabase:
        db = JobDatabase(self.path)
        await db.connect()
        return db

    def _router(self, db, ai, prompter):  # type: ignore[no-untyped-def]
        return create_script_router(db=db, ai=ai, ss=ScriptSettings(per_day=3), admin_ids=set(), prompter=prompter)

    @staticmethod
    def _prompter(page=LIVE_PAGE, **kw) -> Teleprompter:  # type: ignore[no-untyped-def]
        return Teleprompter(TeleprompterSettings(url="https://tp.example/app/", **kw), fetch=fetcher([page]))

    def test_script_gets_the_mini_app_button(self) -> None:
        async def go() -> None:
            db = await self._db()
            try:
                ai, bot = FakeAI([good_answer()]), DocBot()
                router = self._router(db, ai, self._prompter())
                msg = message(bot, user())
                await handler(router.message, "cmd_script")(msg, CommandObject(command="script", args="kafe ochish"))
                out = bot.sent[0]
                btn = tp_button(out)
                self.assertIsNotNone(btn)
                self.assertEqual(btn.text, t("uz", "tp.btn"))
                self.assertTrue(btn.web_app.url.startswith("https://tp.example/app/#tp="))
                data = payload_of(btn.web_app.url)
                self.assertEqual(data["l"], "uz")
                self.assertIn("Kafe ochishdan oldin buni bilasizmi?", data["h"][0])
                self.assertTrue(data["b"])
                self.assertIn(t("uz", "tp.hint"), out.text)
                # The usual buttons stay first.
                self.assertTrue(out.kw["reply_markup"].inline_keyboard[0][0].callback_data.startswith("scr:a:"))
            finally:
                await db.close()

        run(go())

    def test_page_not_live_sends_the_file(self) -> None:
        async def go() -> None:
            db = await self._db()
            try:
                ai, bot = FakeAI([good_answer()]), DocBot()
                router = self._router(db, ai, self._prompter(page="<html>404</html>"))
                msg = message(bot, user())
                await handler(router.message, "cmd_script")(msg, CommandObject(command="script", args="kafe ochish"))
                out = bot.sent[0]
                btn = tp_button(out)
                self.assertIsNone(getattr(btn, "web_app", None))
                self.assertRegex(btn.callback_data, r"^scr:p:[\w-]+:0$")
                self.assertIn(t("uz", "tp.hint"), out.text)  # the file button is a teleprompter too
                press = callback(bot, user(), btn.callback_data, out)
                await handler(router.callback_query, "on_button")(press)
                self.assertEqual(len(bot.docs), 1)
                chat_id, doc, kw = bot.docs[0]
                self.assertEqual(chat_id, 5)
                self.assertEqual(doc.filename, "teleprompter.html")
                self.assertIn("Kafe ochishdan oldin buni bilasizmi?", doc.data.decode("utf-8"))
                self.assertEqual(kw["caption"], t("uz", "tp.file"))
                self.assertIn("Bu oynada matn aylanmaydi", doc.data.decode("utf-8"))  # readable without scripts
                # Someone else's button sends nothing.
                other = callback(bot, user(9), btn.callback_data, out)
                await handler(router.callback_query, "on_button")(other)
                self.assertEqual(len(bot.docs), 1)
                rows = await db.fetch_all("SELECT detail FROM events WHERE kind = 'teleprompter';")
                self.assertEqual([r["detail"] for r in rows], ["file"])
            finally:
                await db.close()

        run(go())

    def test_telegram_refuses_the_button(self) -> None:
        async def go() -> None:
            db = await self._db()
            try:
                ai, bot = FakeAI([good_answer()]), DocBot(refuse_webapp=True)
                router = self._router(db, ai, self._prompter())
                msg = message(bot, user())
                await handler(router.message, "cmd_script")(msg, CommandObject(command="script", args="kafe ochish"))
                final = bot.sent[-1]
                self.assertIn("Kafe ochishdan oldin buni bilasizmi?", final.text)
                self.assertFalse(has_webapp(final.kw["reply_markup"]))
                self.assertTrue(tp_button(final).callback_data.startswith("scr:p:"))
            finally:
                await db.close()

        run(go())

    def test_group_chat_uses_the_file_button(self) -> None:
        async def go() -> None:
            db = await self._db()
            try:
                ai, bot = FakeAI([good_answer()]), DocBot()
                router = self._router(db, ai, self._prompter())
                msg = message(bot, user())
                msg.chat = SimpleNamespace(id=-100123, type="supergroup")
                await handler(router.message, "cmd_script")(msg, CommandObject(command="script", args="kafe ochish"))
                self.assertTrue(tp_button(bot.sent[0]).callback_data.startswith("scr:p:"))
            finally:
                await db.close()

        run(go())

    def test_another_version_keeps_the_old_teleprompter(self) -> None:
        async def go() -> None:
            db = await self._db()
            try:
                second = good_answer(hooks=["Yangi savol?", "Yangi da'vo", "Yangi xato"])
                ai, bot = FakeAI([good_answer(), second]), DocBot()
                router = self._router(db, ai, self._prompter())
                msg = message(bot, user())
                await handler(router.message, "cmd_script")(msg, CommandObject(command="script", args="kafe ochish"))
                first = bot.sent[0]
                token = first.kw["reply_markup"].inline_keyboard[0][0].callback_data.split(":")[2]
                await handler(router.callback_query, "on_button")(callback(bot, user(), f"scr:a:{token}", first))
                old_rows = first.kw["reply_markup"].inline_keyboard
                self.assertEqual(len(old_rows), 1)
                self.assertIn("Kafe ochishdan", payload_of(old_rows[0][0].web_app.url)["h"][0])
                new_btn = tp_button(bot.sent[1])
                self.assertEqual(payload_of(new_btn.web_app.url)["h"][0], "Yangi savol?")
            finally:
                await db.close()

        run(go())

    def test_without_prompter_nothing_changes(self) -> None:
        async def go() -> None:
            db = await self._db()
            try:
                ai, bot = FakeAI([good_answer()]), DocBot()
                router = self._router(db, ai, Teleprompter(TeleprompterSettings(enabled=False)))
                msg = message(bot, user())
                await handler(router.message, "cmd_script")(msg, CommandObject(command="script", args="kafe ochish"))
                self.assertIsNone(tp_button(bot.sent[0]))
                rows = bot.sent[0].kw["reply_markup"].inline_keyboard
                self.assertEqual(len(rows), 2)  # versions + other languages, no teleprompter row
                self.assertTrue(all(b.web_app is None for row in rows for b in row))
                ask = message(bot, user())
                await handler(router.message, "cmd_teleprompter")(ask, CommandObject(command="teleprompter"))
                self.assertEqual(ask.replies[0][0], t("uz", "tp.off"))
            finally:
                await db.close()

        run(go())

    def test_own_text_command(self) -> None:
        async def go() -> None:
            db = await self._db()
            try:
                ai, bot = FakeAI([]), DocBot()
                router = self._router(db, ai, self._prompter())
                cmd = handler(router.message, "cmd_teleprompter")
                msg = message(bot, user(lang="ru"))
                await cmd(msg, CommandObject(command="teleprompter", args="Привет! Это мой текст для видео."))
                text, kw = msg.replies[0]
                self.assertEqual(text, t("ru", "tp.ready"))
                url = kw["reply_markup"].inline_keyboard[0][0].web_app.url
                self.assertEqual(payload_of(url), {"v": 1, "l": "ru", "b": "Привет! Это мой текст для видео."})
                self.assertEqual(ai.calls, [])  # no AI, no limit

                # Ask, then the text comes in the next message.
                ask = message(bot, user())
                await cmd(ask, CommandObject(command="teleprompter"))
                self.assertEqual(ask.replies[0][0], t("uz", "tp.ask"))
                waiting = next(h for h in router.message.handlers if h.callback.__name__ == "prompter_text").filters[0].callback
                follow = message(bot, user(), text="Bugun sizga uchta sir aytaman.")
                self.assertTrue(waiting(follow))
                self.assertFalse(waiting(message(bot, user(9), text="boshqa odam")))
                await handler(router.message, "prompter_text")(follow)
                self.assertIn("#tp=", follow.replies[0][1]["reply_markup"].inline_keyboard[0][0].web_app.url)
                self.assertFalse(waiting(message(bot, user(), text="yana")))

                # A reply to a message: its text goes on the teleprompter.
                reply = message(bot, user(), reply_to_message=SimpleNamespace(text="Javob qilingan matn shu."))
                await cmd(reply, CommandObject(command="teleprompter"))
                url = reply.replies[0][1]["reply_markup"].inline_keyboard[0][0].web_app.url
                self.assertEqual(payload_of(url)["b"], "Javob qilingan matn shu.")
                rows = await db.fetch_all("SELECT detail FROM events WHERE kind = 'teleprompter';")
                self.assertEqual([r["detail"] for r in rows], ["own", "own", "own"])
            finally:
                await db.close()

        run(go())

    def test_own_text_too_long_for_a_button_goes_as_file(self) -> None:
        async def go() -> None:
            db = await self._db()
            try:
                bot = DocBot()
                router = self._router(db, FakeAI([]), self._prompter(max_url=100))
                msg = message(bot, user())
                await handler(router.message, "cmd_teleprompter")(msg, CommandObject(command="teleprompter", args=LONG_RU))
                self.assertEqual(msg.replies, [])
                self.assertEqual(len(bot.docs), 1)
                self.assertIn("Сегодня я расскажу", bot.docs[0][1].data.decode("utf-8"))
            finally:
                await db.close()

        run(go())

    def test_script_and_teleprompter_waits_do_not_mix(self) -> None:
        async def go() -> None:
            db = await self._db()
            try:
                bot = DocBot()
                router = self._router(db, FakeAI([]), self._prompter())
                await handler(router.message, "cmd_teleprompter")(message(bot, user()), CommandObject(command="teleprompter"))
                await handler(router.message, "cmd_script")(message(bot, user()), CommandObject(command="script"))
                tp_wait = next(h for h in router.message.handlers if h.callback.__name__ == "prompter_text").filters[0].callback
                scr_wait = next(h for h in router.message.handlers if h.callback.__name__ == "topic_text").filters[0].callback
                probe = message(bot, user(), text="mavzu")
                self.assertFalse(tp_wait(probe))
                self.assertTrue(scr_wait(probe))
            finally:
                await db.close()

        run(go())


if __name__ == "__main__":
    unittest.main()


def _node_ok() -> bool:
    """Node.js 16+ (TextDecoder, atob and btoa like a browser)."""
    node = shutil.which("node")
    if not node:
        return False
    try:
        probe = "process.exit(typeof atob === 'function' && typeof TextDecoder === 'function' ? 0 : 3)"
        return subprocess.run([node, "-e", probe], capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


@unittest.skipUnless(_node_ok(), "Node.js 16+ is not installed (the page's script is checked in CI)")
class PageScriptTests(unittest.TestCase):
    """The page's own JavaScript reads what the bot writes (runs only where Node.js is installed)."""

    HARNESS = Path(__file__).resolve().parent / "teleprompter_page.js"

    def _run(self, page: Path, hash_: str = "", embedded: bool = False) -> dict:
        out = subprocess.run(["node", str(self.HARNESS), str(page), hash_, "1" if embedded else "0"],
                             capture_output=True, text=True, timeout=60, encoding="utf-8")
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_plain_and_packed_with_telegram_params(self) -> None:
        short = make_payload("Salom!\nBugun uchta xato.", "uz", ["Bilasizmi?", "Ko'pchilik xato qiladi"])
        packed = make_payload(LONG_RU, "ru", ["Хук?"])
        self.assertTrue(encode_payload(packed).startswith("z"))
        for data in (short, packed):
            token = encode_payload(data)
            for hash_ in (f"#tp={token}&tgWebAppData=query_id%3D1&tgWebAppVersion=8.0",
                          f"#tgWebAppData=x&tp={token}", f"#tp={token}"):
                got = self._run(PAGE_FILE, hash_)
                self.assertEqual(got["lang"], data["l"])
                self.assertEqual(got["paras"][0], ["hook", data["h"][0]])
                self.assertEqual("\n".join(p[1] for p in got["paras"][1:]), data["b"])
                self.assertEqual(got["msg"], "")
                self.assertEqual(got["toast"], "")  # no script error
                self.assertTrue(got["speed"])  # the controls came to life (the iPhone screen showed none)

    def test_file_with_embedded_text(self) -> None:
        data = make_payload('Fayl </script> & "x"', "kk", ["h1"])
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "teleprompter.html"
            page.write_bytes(standalone_html(data) or b"")
            got = self._run(page, embedded=True)
        self.assertEqual(got["lang"], "kk")
        self.assertEqual(got["paras"], [["hook", "h1"], ["", 'Fayl </script> & "x"']])

    def test_no_text_and_broken_link(self) -> None:
        self.assertTrue(self._run(PAGE_FILE)["editOpen"])
        broken = self._run(PAGE_FILE, "#tp=zAAAA")
        self.assertTrue(broken["msg"])
        self.assertEqual(broken["toast"], "")

    def test_every_kind_of_deflate_block(self) -> None:
        """Stored, fixed and dynamic Huffman blocks, as zlib makes them at different settings."""
        texts = ["", "a", "Salom! " * 3, "Сегодня я расскажу, почему кафе закрываются. " * 40,
                 "".join(chr(0x400 + (i * 37) % 200) for i in range(3000))]
        for level, strategy in ((0, zlib.Z_DEFAULT_STRATEGY), (1, zlib.Z_FIXED), (9, zlib.Z_DEFAULT_STRATEGY),
                                (6, zlib.Z_HUFFMAN_ONLY), (6, zlib.Z_RLE)):
            for text in texts:
                data = {"v": 1, "l": "ru", "b": text or "x", "h": ["h"]}
                raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
                packer = zlib.compressobj(level, zlib.DEFLATED, -15, 9, strategy)
                token = "z" + base64.urlsafe_b64encode(packer.compress(raw) + packer.flush()).decode().rstrip("=")
                got = self._run(PAGE_FILE, f"#tp={token}")
                self.assertEqual(got["toast"], "", (level, strategy))
                self.assertEqual("\n".join(p[1] for p in got["paras"][1:]), data["b"].strip(), (level, strategy))
