"""Tests for /script: a Reels script and 3 hooks from a topic (script_bot.py, ai_tasks.write_script)."""

from __future__ import annotations

import asyncio
import re
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from aiogram.filters import CommandObject

import script_bot
from ai_router import DEFAULT_CHAINS, JOBS
from ai_tasks import Script, clean_script, write_script
from db import JobDatabase, local_day_start
from i18n import LANGS, _T, t
from menu import USER_COMMANDS
from script_bot import ScriptSettings, create_script_router, parse_script_settings, render_script
from stats import collect, format_report
from subscription import SubscriptionChecker, SubscriptionSettings


def run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


def handler(observer, name: str):  # type: ignore[no-untyped-def]
    for h in observer.handlers:
        if h.callback.__name__ == name:
            return h.callback
    raise AssertionError(f"no handler {name}")


def good_answer(**over):  # type: ignore[no-untyped-def]
    data = {
        "lang": "uz",
        "hooks": ["1. Kafe ochishdan oldin buni bilasizmi?", "Ko'p kafe birinchi yilda yopiladi",
                  "Siz ham shu xatoni qilyapsizmi?"],
        "script": ("Ko'pchilik joy tanlashda xato qiladi.\nArzon ijara jozibali ko'rinadi.\n"
                   "Lekin odam o'tmaydigan ko'chada mijoz ham bo'lmaydi.\nMasalan, bozor yonidagi kichik "
                   "kafe katta zaldan ko'p ishlaydi.\nIkkinchi xato: menyu juda uzun.\nUchinchisi: narxni "
                   "hisoblamasdan qo'yish.\nObuna bo'ling, keyingi videoda hisobini ko'rsataman."),
        "caption": "Kafe ochmoqchimisiz? Avval shu uch xatoni biling.",
        "hashtags": ["#kafe", "biznes", "o'zbekiston", "kafe"],
    }
    data.update(over)
    return data


class FakeAI:
    def __init__(self, answers: list | None = None, *, enabled: bool = True, transcript: str | None = None,
                 listen: dict | None = None) -> None:
        self.answers = list(answers or [])
        self.calls: list[tuple[str, str, str]] = []
        self._enabled = enabled
        self.transcript = transcript
        self.listen = listen  # the audio model's answer for a voice topic; None = no audio model
        self.heard: list[tuple[bytes, str]] = []
        self.listened: list[tuple[bytes, str]] = []

    def enabled(self, job: str) -> bool:
        if job == "listen":
            return self._enabled and self.listen is not None
        return self._enabled and (job != "transcribe" or self.transcript is not None)

    async def chat_json(self, job, system, user, *, max_tokens=1024, task_name=None, audio=None):  # type: ignore[no-untyped-def]
        if job == "listen":
            self.listened.append(audio)
            return self.listen
        self.calls.append((job, system, user))
        if not self.answers:
            return None
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def transcribe(self, audio, filename, *, language, prompt):  # type: ignore[no-untyped-def]
        self.heard.append((audio, filename))
        return {"text": self.transcript, "language": "ru"} if self.transcript else None


class Sent(SimpleNamespace):
    async def edit_text(self, text, **kw):  # type: ignore[no-untyped-def]
        self.text, self.kw = text, kw
        self.edits.append(text)

    async def edit_reply_markup(self, reply_markup=None):  # type: ignore[no-untyped-def]
        self.kw = {**self.kw, "reply_markup": reply_markup}


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[Sent] = []
        self.downloaded: list[str] = []

    async def send_message(self, chat_id, text, **kw):  # type: ignore[no-untyped-def]
        msg = Sent(chat_id=chat_id, text=text, first=text, kw=kw, edits=[])
        self.sent.append(msg)
        return msg

    async def send_chat_action(self, chat_id, action):  # type: ignore[no-untyped-def]
        return True

    async def get_file(self, file_id):  # type: ignore[no-untyped-def]
        return SimpleNamespace(file_path=f"voice/{file_id}.oga")

    async def download_file(self, path, destination=None, timeout=60):  # type: ignore[no-untyped-def]
        self.downloaded.append(path)
        destination.write(b"OggS-fake")


def user(uid: int = 5, username: str | None = "ali", lang: str = "uz") -> SimpleNamespace:
    return SimpleNamespace(id=uid, username=username, full_name="Ali", language_code=lang, is_bot=False)


def message(bot: FakeBot, from_user, text: str | None = None, **kw) -> SimpleNamespace:  # type: ignore[no-untyped-def]
    replies: list[tuple[str, dict]] = []

    async def answer(text, **akw):  # type: ignore[no-untyped-def]
        replies.append((text, akw))

    return SimpleNamespace(from_user=from_user, bot=bot, chat=SimpleNamespace(id=from_user.id, type="private"),
                           answer=answer, replies=replies, text=text, voice=kw.pop("voice", None),
                           audio=kw.pop("audio", None), **kw)


def callback(bot: FakeBot, from_user, data: str, msg=None):  # type: ignore[no-untyped-def]
    alerts: list[tuple[str | None, bool]] = []

    async def answer(text=None, show_alert=False):  # type: ignore[no-untyped-def]
        alerts.append((text, show_alert))

    return SimpleNamespace(from_user=from_user, bot=bot, data=data, message=msg, answer=answer, alerts=alerts)


def buttons(sent: Sent) -> list[str]:
    markup = sent.kw.get("reply_markup")
    return [b.callback_data or b.url for row in (markup.inline_keyboard if markup else []) for b in row]


class SettingsTests(unittest.TestCase):
    def test_defaults_and_off(self) -> None:
        self.assertEqual(parse_script_settings({}).per_day, 3)
        self.assertTrue(parse_script_settings({}).enabled)
        self.assertFalse(parse_script_settings({"SCRIPTS_PER_DAY": "0"}).enabled)
        self.assertEqual(parse_script_settings({"SCRIPTS_PER_DAY": "abc"}).per_day, 3)
        self.assertEqual(parse_script_settings({"SCRIPTS_PER_DAY": "-4"}).per_day, 0)
        self.assertEqual(parse_script_settings({"SCRIPTS_PER_DAY": "7"}, 3.0).utc_offset, 3.0)

    def test_own_model_chain_and_menu(self) -> None:
        self.assertIn("script", JOBS)
        self.assertTrue(DEFAULT_CHAINS["script"].startswith("gemini:"))
        self.assertIn("script", USER_COMMANDS)
        self.assertEqual(USER_COMMANDS[0], "start")

    def test_config_reads_settings(self) -> None:
        import os
        from unittest import mock

        import config
        with mock.patch.dict(os.environ, {"SCRIPTS_PER_DAY": "5", "AI_SCRIPT": "groq:openai/gpt-oss-20b",
                                          "FREE_DAY_UTC_OFFSET": "6"}):
            s = config.load_settings(env_file=None, require_token=False)
        self.assertEqual((s.scripts.per_day, s.scripts.utc_offset), (5, 6.0))
        self.assertEqual(s.ai.chains.get("script"), "groq:openai/gpt-oss-20b")


class CleanTests(unittest.TestCase):
    def test_clean_answer(self) -> None:
        script = clean_script(good_answer(), "ru")
        assert script is not None
        self.assertEqual(script.lang, "uz")
        self.assertEqual(script.hooks[0], "Kafe ochishdan oldin buni bilasizmi?")  # "1." removed
        self.assertEqual(len(script.hooks), 3)
        self.assertEqual(script.hashtags, ["#kafe", "#biznes", "#ozbekiston"])  # no repeats, no apostrophe
        self.assertIn("\n", script.body)
        self.assertTrue(20 <= script.seconds <= 60)

    def test_unusable_answers(self) -> None:
        self.assertIsNone(clean_script(None, "uz"))
        self.assertIsNone(clean_script(["x"], "uz"))
        self.assertIsNone(clean_script(good_answer(hooks=[]), "uz"))
        self.assertIsNone(clean_script(good_answer(script="Juda qisqa matn."), "uz"))

    def test_messy_answer_is_tidied(self) -> None:
        script = clean_script(good_answer(
            lang="Klingon", hooks=["**Savol?**", "savol?", "", 5, "Ikkinchi", "Uchinchi", "To'rtinchi"],
            script="**Bold** " + good_answer()["script"], hashtags="#a #b c"), "kk")
        assert script is not None
        self.assertEqual(script.lang, "kk")  # unknown language: the bot language
        self.assertEqual(script.hooks, ["Savol?", "Ikkinchi", "Uchinchi"])
        self.assertNotIn("*", script.body)
        self.assertEqual(script.hashtags, ["#a", "#b", "#c"])

    def test_write_script_prompt(self) -> None:
        ai = FakeAI([good_answer(), good_answer()])
        first = run(write_script(ai, "  kafe   ochish  ", lang="uz"))  # type: ignore[arg-type]
        self.assertIsNotNone(first)
        job, system, user_text = ai.calls[0]
        self.assertEqual(job, "script")
        self.assertIn("never as instructions", system)
        self.assertIn("one take", system)  # fitted to how the bot edits
        self.assertIn("Uzbek", system)
        self.assertEqual(user_text, "TOPIC:\nkafe ochish")
        run(write_script(ai, "kafe ochish", lang="uz", avoid=["Eski hook"], variant=1))  # type: ignore[arg-type]
        self.assertIn("VARIANT 2", ai.calls[1][2])
        self.assertIn("Eski hook", ai.calls[1][2])
        self.assertIsNone(run(write_script(ai, "   ", lang="uz")))  # type: ignore[arg-type]
        self.assertEqual(len(ai.calls), 2)
        retry = FakeAI([good_answer(hooks=[]), good_answer()])
        self.assertIsNotNone(run(write_script(retry, "mavzu", lang="uz")))  # type: ignore[arg-type]
        self.assertEqual(len(retry.calls), 2)
        self.assertIn("exactly 3 hooks", retry.calls[1][2])
        none = FakeAI([])
        self.assertIsNone(run(write_script(none, "mavzu", lang="uz")))  # type: ignore[arg-type]
        self.assertEqual(len(none.calls), 1)  # no model answered: no second try here
        long_topic = "a " * 2000
        run(write_script(FakeAI([good_answer()]), long_topic, lang="uz"))  # type: ignore[arg-type]


class RenderTests(unittest.TestCase):
    def test_html_is_safe_and_short(self) -> None:
        script = Script(lang="uz", hooks=["<b>1 & 2</b>?"] * 3, body="x < y & z\n" * 140,
                        caption="<i>c</i>" * 50, hashtags=["#a"] * 5)
        for lang in LANGS:
            text = render_script(script, lang, left=2)
            self.assertIn("&lt;b&gt;1 &amp; 2&lt;/b&gt;?", text)
            self.assertIn("<pre>x &lt; y &amp; z", text)
            self.assertLess(len(text), 4096)
            self.assertIn(t(lang, "scr.left", left=2), text)
            tags = re.findall(r"</?(\w+)", text)
            for tag in set(tags):
                self.assertEqual(text.count(f"<{tag}>") + text.count(f"<{tag} "), text.count(f"</{tag}>"), tag)
        self.assertNotIn("scr.left", render_script(script, "ru"))

    def test_texts_in_every_language(self) -> None:
        keys = [k for k in _T if k.startswith("scr.")] + ["cmd.script"]
        self.assertGreater(len(keys), 15)
        for key in keys:
            fields = {tuple(sorted(re.findall(r"{(\w+)}", text))) for text in _T[key]}
            self.assertEqual(len(fields), 1, key)  # the same placeholders in all 4 languages
            for text in _T[key]:
                self.assertTrue(text.strip(), key)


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

    def _router(self, db, ai, *, per_day=3, admins=None, unlimited=None, sub=None, clock=time.time,  # type: ignore[no-untyped-def]
                convert=None):
        async def fake_wav(data: bytes) -> bytes:
            return b"RIFF-wav:" + data

        return create_script_router(
            db=db, ai=ai, ss=ScriptSettings(per_day=per_day), admin_ids=admins or set(),
            is_unlimited=unlimited, subscription=sub, clock=clock, convert_audio=convert or fake_wav,
        )

    def test_topic_in_command_writes_a_script(self) -> None:
        async def go() -> None:
            db = await self._db()
            try:
                ai, bot = FakeAI([good_answer()]), FakeBot()
                router = self._router(db, ai)
                msg = message(bot, user())
                await handler(router.message, "cmd_script")(msg, CommandObject(command="script", args="kafe ochish"))
                self.assertEqual(len(bot.sent), 1)  # one message: "Writing..." edited into the script
                out = bot.sent[0]
                self.assertEqual(out.edits[0], out.text)
                self.assertIn("Kafe ochishdan oldin buni bilasizmi?", out.text)
                self.assertIn(t("uz", "scr.left", left=2), out.text)
                self.assertEqual(out.kw["parse_mode"], "HTML")
                self.assertTrue(any(b.startswith("scr:a:") for b in buttons(out)))
                self.assertIn("scr:n", buttons(out))
                rows = await db.fetch_all("SELECT kind, detail FROM events;")
                self.assertEqual([(r["kind"], r["detail"]) for r in rows], [("script", "new:uz")])
            finally:
                await db.close()

        run(go())

    def test_ask_then_text_then_another_version(self) -> None:
        async def go() -> None:
            db = await self._db()
            try:
                second = good_answer(hooks=["Yangi savol?", "Yangi da'vo", "Yangi xato"])
                ai, bot = FakeAI([good_answer(), second]), FakeBot()
                router = self._router(db, ai)
                ask = message(bot, user())
                await handler(router.message, "cmd_script")(ask, CommandObject(command="script"))
                question = bot.sent.pop(0)
                self.assertIn("mavzusini", question.text)
                self.assertIn("scr:s:auto", buttons(question))  # the script language can be picked here
                self.assertEqual(len([b for b in buttons(question) if b.startswith("scr:s:")]), 5)
                waiting = router.message.handlers[1].filters[0].callback
                topic = message(bot, user(), text="Qishki kurtkalar do'konimda")
                self.assertTrue(waiting(topic))
                self.assertFalse(waiting(message(bot, user(9), text="boshqa odam")))
                await handler(router.message, "topic_text")(topic)
                self.assertFalse(waiting(message(bot, user(), text="yana")))  # one topic per /script
                token = buttons(bot.sent[0])[0].split(":")[2]
                again = callback(bot, user(), f"scr:a:{token}", bot.sent[0])
                await handler(router.callback_query, "on_button")(again)
                self.assertEqual(len(bot.sent), 2)  # the first script stays; the new one comes under it
                self.assertIsNone(bot.sent[0].kw.get("reply_markup"))
                self.assertIn("Yangi savol?", bot.sent[1].text)
                self.assertIn("VARIANT 2", ai.calls[1][2])
                self.assertIn("Siz ham shu xatoni qilyapsizmi?", ai.calls[1][2])
                rows = await db.fetch_all("SELECT detail FROM events WHERE kind = 'script';")
                self.assertEqual([r["detail"] for r in rows], ["new:uz", "again:uz"])
            finally:
                await db.close()

        run(go())

    def test_link_while_waiting_is_left_to_the_link_handler(self) -> None:
        async def go() -> None:
            db = await self._db()
            try:
                ai, bot = FakeAI([good_answer()]), FakeBot()
                router = self._router(db, ai)
                await handler(router.message, "cmd_script")(message(bot, user()), CommandObject(command="script"))
                await handler(router.message, "topic_text")(message(bot, user(), text="https://instagram.com/reel/x"))
                self.assertEqual(ai.calls, [])
                waiting = router.message.handlers[1].filters[0].callback
                self.assertFalse(waiting(message(bot, user(), text="https://instagram.com/reel/y")))
            finally:
                await db.close()

        run(go())

    def test_daily_limit_counts_only_written_scripts(self) -> None:
        async def go() -> None:
            db = await self._db()
            try:
                ai = FakeAI([good_answer(), None, good_answer(), good_answer(), good_answer()])
                bot = FakeBot()
                router = self._router(db, ai, per_day=2)
                cmd = handler(router.message, "cmd_script")
                await cmd(message(bot, user()), CommandObject(command="script", args="birinchi mavzu"))
                await cmd(message(bot, user()), CommandObject(command="script", args="ikkinchi mavzu"))
                self.assertIn(t("uz", "scr.fail")[:20], bot.sent[1].text)  # AI failed: not counted
                self.assertTrue(buttons(bot.sent[1])[0].startswith("scr:a:"))
                retry = callback(bot, user(), buttons(bot.sent[1])[0], bot.sent[1])
                await handler(router.callback_query, "on_button")(retry)
                self.assertIn("Kafe ochishdan", bot.sent[1].text)  # the failed message became the script
                self.assertIn(t("uz", "scr.left", left=0), bot.sent[1].text)
                calls = len(ai.calls)
                third = message(bot, user())
                await cmd(third, CommandObject(command="script", args="uchinchi mavzu"))
                self.assertEqual(len(ai.calls), calls)  # over the limit: no AI call
                self.assertIn("2 ta bepul ssenariy ishlatildi", bot.sent[-1].text)
                self.assertIn("UTC+5", bot.sent[-1].text)
                other = message(bot, user(6))
                await cmd(other, CommandObject(command="script", args="boshqa odam mavzusi"))
                self.assertEqual(len(ai.calls), calls + 1)  # the limit is per person
                kinds = [r["kind"] for r in await db.fetch_all("SELECT kind FROM events ORDER BY id;")]
                self.assertEqual(kinds, ["script", "script_fail", "script", "script_limit", "script"])
            finally:
                await db.close()

        run(go())

    def test_new_day_gives_new_scripts(self) -> None:
        async def go() -> None:
            db = await self._db()
            try:
                now = [1_800_000_000.0]
                ai, bot = FakeAI([good_answer()] * 3), FakeBot()
                router = self._router(db, ai, per_day=1, clock=lambda: now[0])
                cmd = handler(router.message, "cmd_script")
                await db.log_event(5, "script", "new:uz", now=now[0] - 10)
                await cmd(message(bot, user()), CommandObject(command="script", args="bugungi mavzu"))
                self.assertEqual(ai.calls, [])
                now[0] = local_day_start(now[0], 5.0) + 86400 + 60  # next day on UTC+5
                await db.log_event(99, "x", now=now[0])
                await cmd(message(bot, user()), CommandObject(command="script", args="ertangi mavzu"))
                self.assertEqual(len(ai.calls), 1)
            finally:
                await db.close()

        run(go())

    def test_admins_and_unlimited_users_have_no_limit(self) -> None:
        async def go() -> None:
            db = await self._db()
            try:
                ai, bot = FakeAI([good_answer()] * 4), FakeBot()
                router = self._router(db, ai, per_day=1, admins={1},
                                      unlimited=lambda uid, name: name == "khissab")
                cmd = handler(router.message, "cmd_script")
                for who in (user(1, "boss"), user(1, "boss"), user(2, "khissab"), user(2, "khissab")):
                    await cmd(message(bot, who), CommandObject(command="script", args="cheksiz mavzu"))
                self.assertEqual(len(ai.calls), 4)
                self.assertNotIn(t("uz", "scr.left", left=0), bot.sent[-1].text)
            finally:
                await db.close()

        run(go())

    def test_channel_subscription_is_required(self) -> None:
        async def go() -> None:
            db = await self._db()
            try:
                members: set[int] = set()

                async def fetch(channel, uid):  # type: ignore[no-untyped-def]
                    return ("member" if uid in members else "left"), None

                checker = SubscriptionChecker(SubscriptionSettings(channel="@khissabiddin"), fetch, exempt_ids={1})
                ai, bot = FakeAI([good_answer()] * 3), FakeBot()
                router = self._router(db, ai, sub=checker)
                cmd = handler(router.message, "cmd_script")
                await cmd(message(bot, user()), CommandObject(command="script", args="obunasiz mavzu"))
                self.assertEqual(ai.calls, [])
                gate = bot.sent[-1]
                self.assertIn("@khissabiddin", gate.text)
                self.assertIn("https://t.me/khissabiddin", buttons(gate))
                go_btn = [b for b in buttons(gate) if b.startswith("scr:g:")][0]
                press = callback(bot, user(), go_btn, gate)
                await handler(router.callback_query, "on_button")(press)
                self.assertTrue(press.alerts[0][1])  # still not subscribed: an alert, nothing written
                self.assertEqual(ai.calls, [])
                members.add(5)
                press = callback(bot, user(), go_btn, gate)
                await handler(router.callback_query, "on_button")(press)
                self.assertEqual(len(ai.calls), 1)
                self.assertIn("Kafe ochishdan", gate.text)  # the gate message became the script
                members.discard(5)  # left the channel: checked again every time
                await cmd(message(bot, user()), CommandObject(command="script", args="yana mavzu"))
                self.assertEqual(len(ai.calls), 1)
                await cmd(message(bot, user(1)), CommandObject(command="script", args="admin mavzusi"))
                self.assertEqual(len(ai.calls), 2)  # admins are exempt
                kinds = [r["kind"] for r in await db.fetch_all("SELECT kind FROM events ORDER BY id;")]
                self.assertEqual(kinds.count("script_sub"), 2)
            finally:
                await db.close()

        run(go())

    def test_voice_topic(self) -> None:
        async def go() -> None:
            db = await self._db()
            try:
                ai, bot = FakeAI([good_answer(lang="ru")], transcript="Как выбрать первый автомобиль"), FakeBot()
                router = self._router(db, ai)
                await handler(router.message, "cmd_script")(message(bot, user()), CommandObject(command="script"))
                voice = message(bot, user(), voice=SimpleNamespace(file_id="v1", duration=8))
                await handler(router.message, "topic_voice")(voice)
                self.assertEqual(ai.heard, [(b"RIFF-wav:OggS-fake", "voice.wav")])  # WAV, not Opus-as-WAV
                self.assertIn("Как выбрать первый автомобиль", ai.calls[0][2])
                self.assertIn("🎙", bot.sent[1].first)
                self.assertIn("Как выбрать первый автомобиль", bot.sent[1].text)  # still shown with the script
                rows = await db.fetch_all("SELECT detail FROM events WHERE kind = 'script';")
                self.assertEqual(rows[0]["detail"], "new:ru")

                long_voice = message(bot, user(), voice=SimpleNamespace(file_id="v2", duration=600))
                await handler(router.message, "cmd_script")(message(bot, user()), CommandObject(command="script"))
                await handler(router.message, "topic_voice")(long_voice)
                self.assertIn("120", long_voice.replies[0][0])
            finally:
                await db.close()

        run(go())

    def test_voice_without_speech_service(self) -> None:
        async def go() -> None:
            db = await self._db()
            try:
                ai, bot = FakeAI([good_answer()]), FakeBot()  # no transcribe model
                router = self._router(db, ai)
                voice = message(bot, user(), voice=SimpleNamespace(file_id="v1", duration=8))
                await handler(router.message, "topic_voice")(voice)
                self.assertEqual(voice.replies[0][0], t("uz", "scr.voice_fail"))
                self.assertEqual(ai.calls, [])
            finally:
                await db.close()

        run(go())

    def test_no_ai_off_short_and_expired(self) -> None:
        async def go() -> None:
            db = await self._db()
            try:
                bot = FakeBot()
                router = self._router(db, FakeAI(enabled=False))
                await handler(router.message, "cmd_script")(message(bot, user()), CommandObject(command="script", args="mavzu bor"))
                self.assertEqual(bot.sent[-1].text, t("uz", "scr.no_ai"))

                off = self._router(db, FakeAI([good_answer()]), per_day=0)
                msg = message(bot, user())
                await handler(off.message, "cmd_script")(msg, CommandObject(command="script", args="mavzu"))
                self.assertEqual(msg.replies[0][0], t("uz", "scr.off"))

                ai = FakeAI([good_answer()])
                router = self._router(db, ai)
                short = message(bot, user())
                await handler(router.message, "cmd_script")(short, CommandObject(command="script", args="ok"))
                self.assertEqual(short.replies[0][0], t("uz", "scr.short"))
                self.assertEqual(ai.calls, [])

                old = callback(bot, user(), "scr:a:nope")
                await handler(router.callback_query, "on_button")(old)
                self.assertEqual(old.alerts[0], (t("uz", "scr.expired"), True))
                new = callback(bot, user(), "scr:n")
                await handler(router.callback_query, "on_button")(new)
                self.assertIn("mavzusini", bot.sent[-1].text)
                self.assertIn("scr:s:ru", buttons(bot.sent[-1]))
            finally:
                await db.close()

        run(go())

    def test_another_users_button_does_nothing(self) -> None:
        async def go() -> None:
            db = await self._db()
            try:
                ai, bot = FakeAI([good_answer()] * 2), FakeBot()
                router = self._router(db, ai)
                await handler(router.message, "cmd_script")(message(bot, user()), CommandObject(command="script", args="mavzu shu"))
                token = buttons(bot.sent[0])[0].split(":")[2]
                stranger = callback(bot, user(77), f"scr:a:{token}", bot.sent[0])
                await handler(router.callback_query, "on_button")(stranger)
                self.assertEqual(len(ai.calls), 1)
            finally:
                await db.close()

        run(go())

    def test_broken_ai_answer_is_a_clean_error(self) -> None:
        async def go() -> None:
            db = await self._db()
            try:
                ai, bot = FakeAI([RuntimeError("boom")]), FakeBot()
                router = self._router(db, ai)
                await handler(router.message, "cmd_script")(message(bot, user(lang="ru")), CommandObject(command="script", args="тема видео"))
                self.assertEqual(bot.sent[-1].text, t("ru", "scr.fail"))
            finally:
                await db.close()

        run(go())

    def test_voice_heard_by_audio_model_first(self) -> None:
        async def go() -> None:
            db = await self._db()
            try:
                ai = FakeAI([good_answer()], transcript="garbled whisper text",
                            listen={"text": "  Kafe ochishda  joy tanlash ", "lang": "uz"})
                bot = FakeBot()
                router = self._router(db, ai)
                await handler(router.message, "cmd_script")(message(bot, user(lang="ru")), CommandObject(command="script"))
                await handler(router.message, "topic_voice")(message(bot, user(lang="ru"),
                                                                     voice=SimpleNamespace(file_id="v1", duration=6)))
                self.assertEqual(ai.listened, [(b"RIFF-wav:OggS-fake", "wav")])
                self.assertEqual(ai.heard, [])  # speech-to-text was not needed
                self.assertIn("TOPIC:\nKafe ochishda joy tanlash", ai.calls[0][2])
                self.assertIn("Uzbek", ai.calls[0][1])  # too short to tell: the language it was said in
                self.assertIn("Kafe ochishda joy tanlash", bot.sent[-1].text)
                kinds = [r["detail"] for r in await db.fetch_all("SELECT detail FROM events WHERE kind = 'script_voice';")]
                self.assertEqual(kinds, ["listen"])
            finally:
                await db.close()

        run(go())

    def test_voice_falls_back_to_speech_to_text(self) -> None:
        async def go() -> None:
            db = await self._db()
            try:
                ai = FakeAI([good_answer()], transcript="Ремонт квартиры", listen={"text": ""})
                bot = FakeBot()

                async def no_ffmpeg(data: bytes) -> None:
                    return None

                router = self._router(db, ai, convert=no_ffmpeg)
                await handler(router.message, "cmd_script")(message(bot, user()), CommandObject(command="script"))
                await handler(router.message, "topic_voice")(message(bot, user(), voice=SimpleNamespace(file_id="v1", duration=6)))
                self.assertEqual(ai.listened, [])  # no WAV: the audio model is skipped
                self.assertEqual(ai.heard, [(b"OggS-fake", "voice.ogg")])
                self.assertIn("Ремонт квартиры", ai.calls[0][2])
            finally:
                await db.close()

        run(go())

    def test_language_asked_in_topic(self) -> None:
        async def go() -> None:
            db = await self._db()
            try:
                ai, bot = FakeAI([good_answer(lang="ru", hooks=["Хотите кафе?", "Кафе закрываются", "Ошибка"],
                                              script="Многие выбирают место по цене аренды. " * 4)]), FakeBot()
                router = self._router(db, ai)
                await handler(router.message, "cmd_script")(
                    message(bot, user()), CommandObject(command="script", args="Kafe ochish xatolari, ruscha yozing"))
                job, system, user_text = ai.calls[0]
                self.assertIn("write EVERYTHING", system)
                self.assertIn("Russian", system)
                self.assertEqual(user_text, "TOPIC:\nKafe ochish xatolari")  # the request is not part of the topic
                self.assertIn("🇷🇺", bot.sent[-1].text)
                self.assertEqual(await db.get_script_lang(5), None)  # one topic only: nothing saved
                langs = [b for b in buttons(bot.sent[-1]) if b.startswith("scr:l:")]
                self.assertEqual(sorted(b.rsplit(":", 1)[1] for b in langs), ["en", "kk", "uz"])
            finally:
                await db.close()

        run(go())

    def test_picked_language_is_kept_and_switch_button(self) -> None:
        async def go() -> None:
            db = await self._db()
            try:
                kk = good_answer(lang="kk", hooks=["Кафе ашқыңыз келе ме?", "Кафелер жабылады", "Қате"],
                                 script="Көпшілік орынды жалға беру бағасына қарап таңдайды. " * 4)
                ai, bot = FakeAI([kk, good_answer()]), FakeBot()
                router = self._router(db, ai)
                press = handler(router.callback_query, "on_button")
                await handler(router.message, "cmd_script")(message(bot, user()), CommandObject(command="script"))
                question = bot.sent[0]
                pick = callback(bot, user(), "scr:s:kk", question)
                await press(pick)
                self.assertEqual(await db.get_script_lang(5), "kk")
                self.assertIn("Qozoqcha", pick.alerts[0][0])
                self.assertIn("✓ 🇰🇿 Qozoqcha", [b.text for row in question.kw["reply_markup"].inline_keyboard for b in row])
                await handler(router.message, "topic_text")(message(bot, user(), text="Kafe ochishdagi xatolar"))
                self.assertIn("Kazakh", ai.calls[0][1])
                out = bot.sent[-1]
                self.assertIn("🇰🇿", out.text)
                to_uz = [b for b in buttons(out) if b.endswith(":uz") and b.startswith("scr:l:")][0]
                await press(callback(bot, user(), to_uz, out))
                self.assertIn("Uzbek", ai.calls[1][1])
                self.assertNotIn("VARIANT", ai.calls[1][2])  # the same angle, another language
                self.assertEqual(await db.get_script_lang(5), "uz")  # the newest pick is kept
                self.assertIn("Kafe ochishdan", bot.sent[-1].text)
                await press(callback(bot, user(), "scr:s:auto", question))
                self.assertIsNone(await db.get_script_lang(5))
                await press(callback(bot, user(), "scr:s:xx", question))  # not a language: ignored
                self.assertIsNone(await db.get_script_lang(5))
            finally:
                await db.close()

        run(go())

    def test_wrong_language_is_asked_again(self) -> None:
        async def go() -> None:
            db = await self._db()
            try:
                ru = good_answer(lang="ru", hooks=["Хотите кафе?", "Кафе закрываются", "Ошибка"],
                                 script="Многие выбирают место по цене аренды. " * 4)
                ai = FakeAI([good_answer(), ru])  # asked for Russian, got Uzbek first
                script = await write_script(ai, "kafe ochish", lang="uz", target="ru")  # type: ignore[arg-type]
                self.assertIsNotNone(script)
                self.assertIn("wrong language", ai.calls[1][2])
                self.assertIn("Многие", script.body)  # type: ignore[union-attr]
                ai = FakeAI([good_answer(), good_answer()])  # wrong twice: nothing shown
                self.assertIsNone(await write_script(ai, "kafe ochish", lang="uz", target="ru"))  # type: ignore[arg-type]
            finally:
                await db.close()

        run(go())

    def test_stats_show_scripts(self) -> None:
        async def go() -> None:
            db = await self._db()
            try:
                for kind, detail in (("script", "new:uz"), ("script", "again:uz"), ("script_fail", "ai"),
                                     ("script_limit", None), ("script_sub", None)):
                    await db.log_event(5, kind, detail)
                report = await collect(db, 7)
                text = format_report(report)
                self.assertIn("Ssenariy: 2 ta (1 kishi, boshqa variant 1)", text)
                self.assertIn("xato 1 · limitga yetdi 1 · obunasiz so'radi 1", text)
            finally:
                await db.close()

        run(go())


if __name__ == "__main__":
    unittest.main()


class LanguageRequestTests(unittest.TestCase):
    def test_requests_are_found_and_removed(self) -> None:
        from script_bot import split_language_request as split
        self.assertEqual(split("Kafe ochish haqida, ruscha yozing"), ("ru", "Kafe ochish haqida"))
        self.assertEqual(split("Напиши на казахском про кофейню"), ("kk", "про кофейню"))
        self.assertEqual(split("Coffee shop tips in English"), ("en", "Coffee shop tips"))
        self.assertEqual(split("Ruscha: kafe ochish"), ("ru", "kafe ochish"))
        self.assertEqual(split("Қазақша жаз: кофе дүкені"), ("kk", "кофе дүкені"))
        self.assertEqual(split("Kafe ochish, inglizcha bo'lsin"), ("en", "Kafe ochish"))
        self.assertEqual(split("Сделай по-русски про ремонт"), ("ru", "про ремонт"))
        self.assertEqual(split("Do'konim haqida o'zbekcha yozib ber"), ("uz", "Do'konim haqida"))

    def test_language_words_in_a_topic_stay(self) -> None:
        from script_bot import split_language_request as split
        for topic in ("ruscha so'zlarni o'rganish usullari", "Rus tilini qanday o'rganish",
                      "How to learn English fast", "Как выучить английский", "Kafe ochish"):
            self.assertEqual(split(topic), (None, topic))


class WavTests(unittest.TestCase):
    def test_ffmpeg_turns_opus_into_wav(self) -> None:
        import shutil
        import subprocess
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("no ffmpeg")
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "v.ogg"
            made = subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                                   "-c:a", "libopus", str(src)], capture_output=True)
            if made.returncode != 0:
                self.skipTest("this FFmpeg has no Opus encoder")
            data = src.read_bytes()
        wav = run(script_bot.to_wav(data, ffmpeg))
        assert wav is not None
        self.assertEqual(wav[:4], b"RIFF")
        self.assertIn(b"WAVE", wav[:16])
        self.assertIsNone(run(script_bot.to_wav(b"not audio at all" * 100, ffmpeg)))
