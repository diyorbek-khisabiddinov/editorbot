"""/script: a 30-60 second talking-head script and 3 hooks written from a topic.

The user sends /script with a topic, or /script and then the topic as text or a voice message.
The bot answers in the topic's language (the bot language when the topic is too short to tell):
3 hooks for the first 3 seconds, the words to say after the hook, a post caption with hashtags,
and how to film it so the bot's own edit works best. "🔄 Another version" writes a new one with
other hooks.

Free, no video credits: SCRIPTS_PER_DAY scripts per person per day (default 3, each new
version counts; a failed try does not), on the FREE_DAY_UTC_OFFSET clock, for subscribers of
REQUIRED_CHANNEL only (checked fresh each time, like free videos). Admins and UNLIMITED_USERS
have no limit. Every script is an event "script" for /stats.

"📜 Teleprompter" under each script opens the words scrolling on the screen (teleprompter.py):
a Telegram Mini App when its page is live, otherwise the page as an .html file. /teleprompter
does the same for any text the user sends (free, no limit, no AI).
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import io
import logging
import math
import re
import secrets
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    User,
    WebAppInfo,
)

from ai_router import AiRouter
from ai_tasks import Script, hear_topic, write_script
from db import JobDatabase, local_day_start
from i18n import LANGS, guess_lang, norm_lang, t
from subscription import SubscriptionChecker
from teleprompter import Teleprompter, make_payload

logger = logging.getLogger(__name__)

PREFIX = "scr:"
AGAIN, NEW, GO = "a", "n", "g"  # scr:a:<token> another version, scr:n new topic, scr:g:<token> after subscribing
PROMPT = "p"  # scr:p:<token>:<version> the teleprompter as an .html file
SET_LANG = "s"  # scr:s:<uz|ru|kk|en|auto> the script language picked under the /script question
IN_LANG = "l"  # scr:l:<token>:<code> the same topic again in another language
AUTO = "auto"
FLAGS = {"uz": "🇺🇿", "ru": "🇷🇺", "kk": "🇰🇿", "en": "🇬🇧"}
ASK_TTL_SEC = 15 * 60  # after /script, the next text or voice is the topic for this long
TOPIC_TTL_SEC = 2 * 86400  # "Another version" works this long (and until a restart)
MIN_TOPIC_CHARS = 4
MAX_VOICE_SEC = 120
LOCAL_API_WORKDIR = Path("/var/lib/telegram-bot-api")
_MAX_TOPICS = 5000


@dataclass
class ScriptSettings:
    per_day: int = 3  # SCRIPTS_PER_DAY; 0 = /script is off
    utc_offset: float = 5.0  # the free day's clock (FREE_DAY_UTC_OFFSET)

    @property
    def enabled(self) -> bool:
        return self.per_day > 0


def parse_script_settings(env: Mapping[str, str], utc_offset: float = 5.0) -> ScriptSettings:
    raw = (env.get("SCRIPTS_PER_DAY") or "").strip()
    try:
        per_day = int(float(raw)) if raw else 3
    except ValueError:
        per_day = 3
    return ScriptSettings(per_day=max(0, min(1000, per_day)), utc_offset=utc_offset)


@dataclass
class ScriptJob:
    user_id: int
    chat_id: int
    topic: str
    lang: str  # the bot language: labels, and the script language when the topic can't tell
    target: str | None = None  # the language picked or asked for; None = the topic's own language
    heard: str | None = None  # a voice topic as it was understood, shown so the user can correct it
    hooks: list[str] = field(default_factory=list)  # every hook shown so far, so a new version differs
    versions: int = 0
    scripts: list[Script] = field(default_factory=list)  # every version, for its teleprompter button
    created: float = field(default_factory=time.monotonic)


# "Write it in Russian" inside a topic, in the four languages people write to the bot in.
_LANG_WORDS: dict[str, tuple[str, ...]] = {
    "uz": (r"o[ʻ'‘’`]?zbek(?:cha| tilida| tilda)", r"uzbek(?:cha| tilida)", r"на узбекском(?: языке)?",
           r"по[- ]узбекски", r"өзбекше", r"өзбек тілінде", r"in uzbek"),
    "ru": (r"ruscha", r"rus tilida", r"rus tilda", r"на русском(?: языке)?", r"по[- ]русски", r"орысша",
           r"орыс тілінде", r"in russian"),
    "kk": (r"qozoqcha", r"qozoq tilida", r"qazaqsha", r"kazakhcha", r"на казахском(?: языке)?", r"по[- ]казахски",
           r"қазақша", r"қазақ тілінде", r"in kazakh"),
    "en": (r"inglizcha", r"ingliz tilida", r"на английском(?: языке)?", r"по[- ]английски", r"ағылшынша",
           r"ағылшын тілінде", r"in english"),
}
_ASK_VERBS = (r"(?:yoz\w*|qil\w*|bo['ʻ‘’`]?lsin|kerak|tayyorla\w*|напиши\w*|написать|сделай\w*|нужно|надо|"
              r"жаз\w*|жаса\w*|керек|write|make|please)(?:\s+(?:ber\w*|беріңіз|бер|please))?")
_EDGE = r"[\s,.;:!?()\-–—«»\"']*"


def split_language_request(topic: str) -> tuple[str | None, str]:
    """(language asked for, topic without that request). A language name counts only when it is
    asked for ("ruscha yozing", "напиши на казахском"), opens the topic with a colon or dash
    ("Ruscha: ...") or ends it ("..., in English"), so "ruscha so'zlarni o'rganish" stays a topic."""
    text = " ".join(topic.split())
    for code, words in _LANG_WORDS.items():
        for word in words:
            w = rf"(?<!\w){word}(?!\w)"
            for pattern in (
                rf"(?:{_ASK_VERBS})\s+{w}",  # напиши на русском, write in english
                rf"{w}\s+(?:{_ASK_VERBS})(?!\w)",  # ruscha yozing, қазақша жаз
                rf"^{_EDGE}{w}\s*[:,;\-–—]+\s*",  # Ruscha: ...  (not "Ruscha so'zlar...")
                rf"{_EDGE}{w}{_EDGE}$",  # ..., in English
            ):
                m = re.search(pattern, text, flags=re.IGNORECASE)
                if m:
                    rest = (text[: m.start()] + " " + text[m.end():]).strip(" ,.;:-–—")
                    return code, " ".join(rest.split())
    return None, text


def lang_label(code: str, ui: str) -> str:
    return f"{FLAGS.get(code, '🌐')} {t(ui, f'scr.lang.{code}')}"


def language_keyboard(current: str | None, ui: str) -> InlineKeyboardMarkup:
    """Under the /script question: which language the next scripts are written in."""
    def btn(code: str) -> InlineKeyboardButton:
        mark = "✓ " if (current or AUTO) == code else ""
        text = mark + (t(ui, "scr.lang.auto") if code == AUTO else lang_label(code, ui))
        return InlineKeyboardButton(text=text, callback_data=f"{PREFIX}{SET_LANG}:{code}")
    return InlineKeyboardMarkup(inline_keyboard=[[btn(AUTO)], [btn(c) for c in LANGS[:2]], [btn(c) for c in LANGS[2:]]])


async def to_wav(data: bytes, ffmpeg_bin: str = "ffmpeg") -> bytes | None:
    """Telegram voice (Opus/OGG) or audio as 16 kHz mono WAV; None if FFmpeg can't."""
    try:
        proc = await asyncio.create_subprocess_exec(
            ffmpeg_bin, "-hide_banner", "-v", "error", "-i", "pipe:0", "-vn", "-ac", "1", "-ar", "16000",
            "-f", "wav", "pipe:1",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        out, err = await asyncio.wait_for(proc.communicate(data), timeout=60)
    except Exception:  # noqa: BLE001 - the original file goes to speech-to-text instead
        logger.warning("FFmpeg could not convert a voice topic.", exc_info=True)
        return None
    if proc.returncode != 0 or len(out) < 1000:
        logger.warning("FFmpeg could not convert a voice topic: %s", err.decode("utf-8", "replace")[:200])
        return None
    return out


def utc_label(offset: float) -> str:
    sign = "-" if offset < 0 else "+"
    hours, rest = divmod(abs(offset), 1)
    return f"UTC{sign}{int(hours)}" + (f":{round(rest * 60):02d}" if rest else "")


def render_script(script: Script, lang: str, *, left: int | None = None, teleprompter: bool = False,
                  heard: str | None = None) -> str:
    """The answer as Telegram HTML. The script and the post text are <pre> blocks (a Copy button)."""
    esc = lambda s: html.escape(s, quote=False)  # noqa: E731
    parts = [t(lang, "scr.title", sec=script.seconds, language=lang_label(script.lang, lang))]
    if heard:
        short = heard if len(heard) <= 300 else heard[:297] + "..."
        parts.append(t(lang, "scr.heard_fix", topic=esc(short)))
    hooks = "\n".join(f"{i}. {esc(h)}" for i, h in enumerate(script.hooks, 1))
    parts.append(t(lang, "scr.hooks") + "\n" + hooks)
    parts.append(t(lang, "scr.body") + "\n<pre>" + esc(script.body) + "</pre>")
    post = "\n\n".join(x for x in (script.caption, " ".join(script.hashtags or [])) if x)
    if post:
        parts.append(t(lang, "scr.post") + "\n<pre>" + esc(post) + "</pre>")
    parts.append(t(lang, "scr.film"))
    if teleprompter:
        parts.append(t(lang, "tp.hint"))
    if left is not None:
        parts.append(t(lang, "scr.left", left=left))
    return "\n\n".join(parts)


def result_keyboard(token: str, lang: str, prompter: InlineKeyboardButton | None = None,
                    written: str | None = None) -> InlineKeyboardMarkup:
    rows = [[
        InlineKeyboardButton(text=t(lang, "scr.btn_again"), callback_data=f"{PREFIX}{AGAIN}:{token}"),
        InlineKeyboardButton(text=t(lang, "scr.btn_new"), callback_data=f"{PREFIX}{NEW}"),
    ]]
    if written:
        # The same topic in another language, one tap (a new version: it counts like one).
        rows.append([
            InlineKeyboardButton(text=lang_label(code, lang), callback_data=f"{PREFIX}{IN_LANG}:{token}:{code}")
            for code in LANGS if code != written
        ])
    if prompter is not None:
        rows.append([prompter])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def prompter_button(lang: str, *, url: str | None = None, callback: str | None = None) -> InlineKeyboardButton:
    """The Mini App button when there is an address, else a button that sends the .html file."""
    if url:
        return InlineKeyboardButton(text=t(lang, "tp.btn"), web_app=WebAppInfo(url=url))
    return InlineKeyboardButton(text=t(lang, "tp.btn"), callback_data=callback)


def retry_keyboard(token: str, lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=t(lang, "scr.btn_retry"), callback_data=f"{PREFIX}{AGAIN}:{token}"),
    ]])


def subscribe_keyboard(link: str, token: str, lang: str) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if link:
        rows.append([InlineKeyboardButton(text=t(lang, "sub.btn_join"), url=link)])
    rows.append([InlineKeyboardButton(text=t(lang, "scr.btn_subscribed"), callback_data=f"{PREFIX}{GO}:{token}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _has_link(text: str) -> bool:
    low = text.lower()
    return "http://" in low or "https://" in low or "www." in low


def create_script_router(
    *,
    db: JobDatabase,
    ai: AiRouter,
    ss: ScriptSettings,
    admin_ids: set[int],
    is_unlimited: Any = None,  # (user_id, username) -> bool: UNLIMITED_USERS
    subscription: SubscriptionChecker | None = None,
    bot_api_url: str = "",
    bot_api_files_dir: Path | None = None,
    clock: Any = time.time,
    prompter: Teleprompter | None = None,
    ffmpeg_bin: str = "ffmpeg",
    convert_audio: Any = None,  # async (bytes) -> bytes | None: tests replace the FFmpeg step
    app: Any = None,  # miniapp.MiniApp: topics typed there are written here
) -> Router:
    router = Router()
    asking: dict[int, float] = {}  # user id -> monotonic time /script asked for a topic
    prompting: dict[int, float] = {}  # user id -> monotonic time /teleprompter asked for a text
    use_prompter = prompter is not None and prompter.enabled
    jobs: dict[str, ScriptJob] = {}
    busy: set[int] = set()

    async def _lang(user: User) -> str:
        return norm_lang(await db.get_ui_lang(user.id) or guess_lang(getattr(user, "language_code", None)))

    async def _log(user_id: int, kind: str, detail: str | None = None) -> None:
        try:
            await db.log_event(user_id, kind, detail)
        except Exception:  # noqa: BLE001 - statistics must never break the bot
            logger.debug("Could not log %s event.", kind, exc_info=True)

    def _unlimited(user: User) -> bool:
        if user.id in admin_ids:
            return True
        return bool(is_unlimited and is_unlimited(user.id, getattr(user, "username", None)))

    def _prune() -> None:
        now = time.monotonic()
        for waits in (asking, prompting):
            for uid in [u for u, at in waits.items() if now - at > ASK_TTL_SEC]:
                waits.pop(uid, None)
        old = [k for k, j in jobs.items() if now - j.created > TOPIC_TTL_SEC]
        if len(jobs) - len(old) > _MAX_TOPICS:
            old += sorted((k for k in jobs if k not in old), key=lambda k: jobs[k].created)[: len(jobs) - _MAX_TOPICS]
        for k in old:
            jobs.pop(k, None)

    def _waiting(message: Message) -> bool:
        user = message.from_user
        if user is None or message.chat.type != "private":
            return False
        at = asking.get(user.id)
        return at is not None and time.monotonic() - at <= ASK_TTL_SEC

    async def _send(bot: Any, chat_id: int, text: str, *, edit: Message | None = None,
                    markup: InlineKeyboardMarkup | None = None,
                    fallback: InlineKeyboardMarkup | None = None) -> None:
        """Edit the "Writing..." message in place; send a new one when that is not possible.
        `fallback`: the same buttons without the Mini App one, for when Telegram refuses it."""
        if edit is not None:
            try:
                await edit.edit_text(text, parse_mode="HTML", reply_markup=markup, disable_web_page_preview=True)
                return
            except Exception:  # noqa: BLE001 - deleted, too old, or the same text
                logger.debug("Could not edit the script message; sending a new one.", exc_info=True)
        try:
            await bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=markup, disable_web_page_preview=True)
        except Exception:
            if fallback is None:
                raise
            logger.warning("Telegram refused the teleprompter button; sending without it.", exc_info=True)
            await bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=fallback,
                                   disable_web_page_preview=True)

    async def _prompter_buttons(job: ScriptJob, token: str, index: int, lang: str
                                ) -> tuple[InlineKeyboardButton | None, InlineKeyboardButton | None]:
        """(button to show, file button to fall back on) for one version of a script."""
        if not use_prompter:
            return None, None
        assert prompter is not None
        file_btn = prompter_button(lang, callback=f"{PREFIX}{PROMPT}:{token}:{index}")
        if job.chat_id != job.user_id:  # Mini App buttons work only in a private chat
            return file_btn, None
        script = job.scripts[index]
        try:
            url = await prompter.url_for(make_payload(script.body, lang, script.hooks), job.user_id)
        except Exception:  # noqa: BLE001 - the file always works
            logger.warning("Teleprompter address failed.", exc_info=True)
            url = None
        if not url:
            return file_btn, None
        return prompter_button(lang, url=url), file_btn

    async def _gate(user: User, lang: str, token: str) -> tuple[str, InlineKeyboardMarkup | None] | None:
        """Why this user can't get a script now (text and buttons), or None when they can."""
        if _unlimited(user):
            return None
        if subscription is not None and subscription.enabled and not await subscription.is_allowed(user.id, fresh=True):
            await _log(user.id, "script_sub")
            text = t(lang, "scr.sub_need", channel=html.escape(str(subscription.settings.channel)), limit=ss.per_day)
            return text, subscribe_keyboard(subscription.link, token, lang)
        now = clock()
        start = local_day_start(now, ss.utc_offset)
        if await db.count_events(user.id, "script", start) >= ss.per_day:
            await _log(user.id, "script_limit")
            hours, minutes = divmod(max(1, math.ceil((start + 86400.0 - now) / 60)), 60)
            text = t(lang, "scr.limit", limit=ss.per_day, hours=hours, minutes=minutes, zone=utc_label(ss.utc_offset))
            return text, None
        return None

    async def _compose(user: User, token: str, job: ScriptJob, *, fresh: bool) -> tuple[Script | None, int | None]:
        """The next version of a script and how many are left today (None = no limit), counted."""
        started = time.monotonic()
        try:
            script = await write_script(ai, job.topic, lang=job.lang, target=job.target,
                                        avoid=None if fresh else job.hooks, variant=job.versions)
        except Exception:  # noqa: BLE001 - a broken answer must not kill the handler
            logger.warning("Script writing failed.", exc_info=True)
            script = None
        if script is None:
            await _log(user.id, "script_fail", "ai")
            return None, None
        await _log(user.id, "script", f"{'again' if job.versions else 'new'}:{script.lang}")
        logger.info("Script %s for user %s written in %.1fs.", token, user.id, time.monotonic() - started)
        job.versions += 1
        job.hooks += script.hooks
        job.scripts.append(script)
        if _unlimited(user):
            return script, None
        used = await db.count_events(user.id, "script", local_day_start(clock(), ss.utc_offset))
        return script, max(0, ss.per_day - used)

    async def _write(bot: Any, user: User, token: str, *, edit: Message | None = None, note: str = "",
                     fresh: bool = False) -> None:
        """Write the next version. `fresh` = another language: same angle, no "avoid these hooks"."""
        job = jobs.get(token)
        lang = await _lang(user)
        if job is None or job.user_id != user.id:
            await _send(bot, user.id, t(lang, "scr.expired"), edit=None)
            return
        if not ai.enabled("script"):
            await _send(bot, job.chat_id, t(lang, "scr.no_ai"), edit=edit)
            await _log(user.id, "script_fail", "no_ai")
            return
        if user.id in busy:
            await _send(bot, job.chat_id, t(lang, "scr.busy"))
            return
        blocked = await _gate(user, lang, token)
        if blocked is not None:
            await _send(bot, job.chat_id, blocked[0], edit=edit, markup=blocked[1])
            return
        busy.add(user.id)
        try:
            waiting = (note + "\n\n" if note else "") + t(lang, "scr.writing")
            placeholder: Message | None = edit
            if placeholder is not None:
                with contextlib.suppress(Exception):
                    await placeholder.edit_text(waiting, parse_mode="HTML", reply_markup=None)
            else:
                with contextlib.suppress(Exception):
                    placeholder = await bot.send_message(job.chat_id, waiting, parse_mode="HTML")
            with contextlib.suppress(Exception):
                await bot.send_chat_action(job.chat_id, "typing")
            script, left = await _compose(user, token, job, fresh=fresh)
            if script is None:
                await _send(bot, job.chat_id, t(lang, "scr.fail"), edit=placeholder, markup=retry_keyboard(token, lang))
                return
            shown, file_btn = await _prompter_buttons(job, token, len(job.scripts) - 1, lang)
            text = render_script(script, lang, left=left, teleprompter=shown is not None, heard=job.heard)
            await _send(bot, job.chat_id, text, edit=placeholder, markup=result_keyboard(token, lang, shown, script.lang),
                        fallback=result_keyboard(token, lang, file_btn, script.lang) if file_btn is not None else None)
        finally:
            busy.discard(user.id)

    async def _start(message: Message, topic: str, *, note: str = "", heard: str | None = None,
                     spoken: str | None = None) -> None:
        """`heard` = a voice topic as understood; `spoken` = the language it was said in."""
        user = message.from_user
        assert user is not None
        lang = await _lang(user)
        asking.pop(user.id, None)
        prompting.pop(user.id, None)
        # Which language: one asked for in the topic ("ruscha yozing"), else the one picked with
        # the buttons, else the topic's own (the model sees it; a voice topic's spoken language
        # or the bot language when the topic is too short to tell).
        asked, topic = split_language_request(topic)
        if len(topic) < MIN_TOPIC_CHARS:
            asking[user.id] = time.monotonic()
            await message.answer(t(lang, "scr.short"))
            return
        target = asked or await db.get_script_lang(user.id)
        _prune()
        token = secrets.token_urlsafe(6)
        jobs[token] = ScriptJob(user_id=user.id, chat_id=message.chat.id, topic=topic, lang=spoken or lang,
                                target=target if target in LANGS else None, heard=heard)
        await _write(message.bot, user, token, note=note)

    async def start_topic(message: Message, topic: str) -> None:
        """A topic typed in the Mini App (miniapp.py): the same checks and limits as /script."""
        user = message.from_user
        if user is None or user.is_bot:
            return
        if not ss.enabled:
            await message.answer(t(await _lang(user), "scr.off"))
            return
        await _start(message, topic)

    async def script_in_app(user: User, *, topic: str = "", token: str = "", target: str | None = None) -> dict:
        """A script shown inside the Mini App (app_api.py): the same limits, nothing in the chat.
        `token` = another version of that script, `target` = in this language.
        {"ok": 1, ...} or {"e": why, "text": the same words as in the chat}."""
        lang = await _lang(user)

        def no(why: str, text: str) -> dict:
            return {"e": why, "text": html.unescape(re.sub(r"<[^>]+>", "", text))}

        if not ss.enabled or not ai.enabled("script"):
            return no("off", t(lang, "scr.off" if not ss.enabled else "scr.no_ai"))
        _prune()
        job = jobs.get(token)
        if job is not None and job.user_id != user.id:
            job = None
        if job is None:
            asked, topic = split_language_request(topic)
            if len(topic) < MIN_TOPIC_CHARS:
                return no("short", t(lang, "scr.short"))
            want = target or asked or await db.get_script_lang(user.id)
            token = secrets.token_urlsafe(6)
            job = ScriptJob(user_id=user.id, chat_id=user.id, topic=topic, lang=lang, target=want if want in LANGS else None)
        elif target in LANGS:
            job.target = target
        if user.id in busy:
            return no("busy", t(lang, "scr.busy"))
        busy.add(user.id)
        try:
            blocked = await _gate(user, lang, token)
            if blocked is not None:
                return no("sub" if blocked[1] is not None else "limit", blocked[0])
            jobs[token] = job
            script, left = await _compose(user, token, job, fresh=target in LANGS)
        finally:
            busy.discard(user.id)
        if script is None:
            return no("fail", t(lang, "scr.fail"))
        return {"ok": 1, "id": token, "topic": job.topic, "hooks": script.hooks, "body": script.body, "sec": script.seconds,
                "post": "\n\n".join(x for x in (script.caption, " ".join(script.hashtags or [])) if x),
                "lang": script.lang, "left": left}

    def expect_topic(user_id: int) -> None:
        _prune()
        prompting.pop(user_id, None)
        asking[user_id] = time.monotonic()

    if app is not None:
        app.start_script = start_topic
        app.script_in_app = script_in_app
        if ss.enabled:
            app.expect_topic = expect_topic

    @router.message(Command("script", "ssenariy", "scenario", "hook", "hooks"))
    async def cmd_script(message: Message, command: CommandObject) -> None:
        user = message.from_user
        if user is None or user.is_bot:
            return
        lang = await _lang(user)
        if not ss.enabled:
            await message.answer(t(lang, "scr.off"))
            return
        topic = (command.args or "").strip()
        if topic:
            await _start(message, topic)
            return
        expect_topic(user.id)
        await _ask(message.bot, message.chat.id, user.id, lang)

    async def _ask(bot: Any, chat_id: int, user_id: int, lang: str) -> None:
        current = await db.get_script_lang(user_id)
        await bot.send_message(chat_id, t(lang, "scr.ask"), parse_mode="HTML",
                               reply_markup=language_keyboard(current, lang))

    @router.message(_waiting, F.text, ~F.text.startswith("/"))
    async def topic_text(message: Message) -> None:
        text = message.text or ""
        if _has_link(text):
            # A link is a download request, not a topic: let the link handler take it next time.
            asking.pop(message.from_user.id, None)  # type: ignore[union-attr]
            return
        await _start(message, text)

    @router.message(_waiting, F.voice | F.audio)
    async def topic_voice(message: Message) -> None:
        user = message.from_user
        assert user is not None
        lang = await _lang(user)
        media = message.voice or message.audio
        if (getattr(media, "duration", 0) or 0) > MAX_VOICE_SEC:
            await message.answer(t(lang, "scr.voice_long", max=MAX_VOICE_SEC))
            return
        with contextlib.suppress(Exception):
            await message.bot.send_chat_action(message.chat.id, "typing")  # type: ignore[union-attr]
        text, spoken, how = await _understand(message, media)
        if not text:
            await _log(user.id, "script_fail", "voice")
            await message.answer(t(lang, "scr.voice_fail"))
            return
        await _log(user.id, "script_voice", how)
        short = text if len(text) <= 300 else text[:297] + "..."
        await _start(message, text, note=t(lang, "scr.heard", topic=html.escape(short, quote=False)),
                     heard=text, spoken=spoken)

    async def _understand(message: Message, media: Any) -> tuple[str, str | None, str]:
        """(what was said, spoken language, which service heard it) for a voice topic.

        Telegram sends Opus in an .ogg file. It is turned into 16 kHz mono WAV first, the format
        the speech services get from videos. An audio model (Gemini, "listen" chain) hears it
        first: on a few seconds of Uzbek or Kazakh it is far better than speech-to-text, which
        guesses the language from those seconds. Speech-to-text is the fallback.
        """
        try:
            raw = await _download(message, media.file_id)
        except Exception:  # noqa: BLE001 - say we didn't understand; the user can type it
            logger.warning("Could not download a voice topic.", exc_info=True)
            return "", None, ""
        wav = await (convert_audio or _to_wav)(raw)
        if wav:
            try:
                heard = await hear_topic(ai, wav, "wav")
            except Exception:  # noqa: BLE001 - speech-to-text is next
                logger.warning("Audio model could not hear a voice topic.", exc_info=True)
                heard = None
            if heard and heard[0]:
                return heard[0], heard[1], "listen"
        if not ai.enabled("transcribe"):
            return "", None, ""
        audio, name = (wav, "voice.wav") if wav else (raw, "voice.ogg" if message.voice else "audio.mp3")
        try:
            payload = await ai.transcribe(audio, name, language=None, prompt=None)
        except Exception:  # noqa: BLE001
            logger.warning("Could not transcribe a voice topic.", exc_info=True)
            return "", None, ""
        if not payload:
            return "", None, ""
        text = str(payload.get("text") or "").strip()
        if not text:
            text = " ".join(str(s.get("text") or "").strip() for s in payload.get("segments") or []).strip()
        spoken = payload.get("language")
        return " ".join(text.split()), (spoken if spoken in LANGS else None), "stt"

    async def _to_wav(data: bytes) -> bytes | None:
        return await to_wav(data, ffmpeg_bin)

    async def _download(message: Message, file_id: str) -> bytes:
        bot = message.bot
        assert bot is not None
        tg_file = await bot.get_file(file_id)
        local = Path(tg_file.file_path or "")
        if bot_api_url and bot_api_files_dir and local.is_absolute():
            with contextlib.suppress(ValueError):
                local = bot_api_files_dir / local.relative_to(LOCAL_API_WORKDIR)
        if bot_api_url and local.is_absolute() and local.exists():
            return local.read_bytes()  # a local Bot API server gives a path on this machine
        buf = io.BytesIO()
        await bot.download_file(tg_file.file_path, destination=buf, timeout=60)
        return buf.getvalue()

    @router.callback_query(F.data.startswith(PREFIX))
    async def on_button(callback: CallbackQuery) -> None:
        user = callback.from_user
        lang = await _lang(user)
        parts = (callback.data or "").split(":")
        action = parts[1] if len(parts) > 1 else ""
        # A real message (not one too old for Telegram to show): it can be edited in place.
        message = callback.message if callable(getattr(callback.message, "edit_text", None)) else None
        if action == NEW:
            await callback.answer()
            _prune()
            asking[user.id] = time.monotonic()
            await _ask(callback.bot, user.id, user.id, lang)
            return
        if action == SET_LANG:
            code = parts[2] if len(parts) > 2 else ""
            if code not in (*LANGS, AUTO):
                await callback.answer()
                return
            await db.set_script_lang(user.id, None if code == AUTO else code)
            await _log(user.id, "script_lang", code)
            await callback.answer(t(lang, "scr.lang_set", language=t(lang, "scr.lang.auto") if code == AUTO
                                    else lang_label(code, lang)))
            _prune()
            asking[user.id] = time.monotonic()  # the topic may come next
            if message is not None:
                with contextlib.suppress(Exception):
                    await message.edit_reply_markup(reply_markup=language_keyboard(None if code == AUTO else code, lang))
            return
        token = parts[2] if len(parts) > 2 else ""
        job = jobs.get(token)
        if job is None or job.user_id != user.id:
            await callback.answer(t(lang, "scr.expired"), show_alert=True)
            return
        if action == GO and subscription is not None and subscription.enabled and not _unlimited(user) \
                and not await subscription.is_allowed(user.id, fresh=True):
            await callback.answer(t(lang, "scr.sub_not_yet"), show_alert=True)
            return
        if user.id in busy:
            await callback.answer(t(lang, "scr.busy"))
            return
        await callback.answer()
        if action == PROMPT:
            await _send_file(callback.bot, job.chat_id, user.id, job, parts[3] if len(parts) > 3 else "", lang)
            return
        if action == IN_LANG:
            code = parts[3] if len(parts) > 3 else ""
            if code not in LANGS:
                return
            job.target = code
            await db.set_script_lang(user.id, code)  # the next topics in this language too
            if message is not None:
                keep = None
                if job.scripts:
                    shown, _ = await _prompter_buttons(job, token, len(job.scripts) - 1, lang)
                    keep = InlineKeyboardMarkup(inline_keyboard=[[shown]]) if shown is not None else None
                with contextlib.suppress(Exception):
                    await message.edit_reply_markup(reply_markup=keep)
            await _write(callback.bot, user, token, fresh=True)
            return
        if action == AGAIN and message is not None and job.versions:
            # Keep the shown script (with its own teleprompter button); the new version comes under it.
            keep = None
            if job.scripts:
                shown, _ = await _prompter_buttons(job, token, len(job.scripts) - 1, lang)
                keep = InlineKeyboardMarkup(inline_keyboard=[[shown]]) if shown is not None else None
            with contextlib.suppress(Exception):
                await message.edit_reply_markup(reply_markup=keep)
            await _write(callback.bot, user, token)
            return
        await _write(callback.bot, user, token, edit=message)

    # --- Teleprompter as a file, and /teleprompter for the user's own text ------------------

    async def _send_html(bot: Any, chat_id: int, user_id: int, data: dict, lang: str, how: str) -> None:
        assert prompter is not None
        page = prompter.html(data, notice=t(lang, "tp.file_nojs"))
        if page is None:
            await bot.send_message(chat_id, t(lang, "tp.no_page"))
            return
        await bot.send_document(chat_id, BufferedInputFile(page, filename="teleprompter.html"),
                                caption=t(lang, "tp.file"))
        await _log(user_id, "teleprompter", how)

    async def _send_file(bot: Any, chat_id: int, user_id: int, job: ScriptJob, raw_index: str, lang: str) -> None:
        if not use_prompter:
            return
        try:
            script = job.scripts[int(raw_index)]
        except (ValueError, IndexError):
            script = job.scripts[-1] if job.scripts else None
        if script is None:
            return
        await _send_html(bot, chat_id, user_id, make_payload(script.body, lang, script.hooks), lang, "file")

    async def _prompt_text(message: Message, text: str) -> None:
        user = message.from_user
        assert user is not None
        lang = await _lang(user)
        prompting.pop(user.id, None)
        asking.pop(user.id, None)
        text = text.strip()
        if len(text) < MIN_TOPIC_CHARS:
            prompting[user.id] = time.monotonic()
            await message.answer(t(lang, "tp.ask"), parse_mode="HTML")
            return
        assert prompter is not None
        data = make_payload(text, lang)
        url = None
        if message.chat.type == "private":
            try:
                url = await prompter.url_for(data, user.id)
            except Exception:  # noqa: BLE001 - the file always works
                logger.warning("Teleprompter address failed.", exc_info=True)
        if url:
            markup = InlineKeyboardMarkup(inline_keyboard=[[prompter_button(lang, url=url)]])
            try:
                await message.answer(t(lang, "tp.ready"), parse_mode="HTML", reply_markup=markup)
                await _log(user.id, "teleprompter", "own")
                return
            except Exception:  # noqa: BLE001 - Telegram refused the button: the file instead
                logger.warning("Telegram refused the teleprompter button; sending the file.", exc_info=True)
        await _send_html(message.bot, message.chat.id, user.id, data, lang, "own_file")

    def _waiting_text(message: Message) -> bool:
        user = message.from_user
        if user is None or message.chat.type != "private":
            return False
        at = prompting.get(user.id)
        return at is not None and time.monotonic() - at <= ASK_TTL_SEC

    @router.message(Command("teleprompter", "prompter", "suflyor", "suflor"))
    async def cmd_teleprompter(message: Message, command: CommandObject) -> None:
        user = message.from_user
        if user is None or user.is_bot:
            return
        lang = await _lang(user)
        if not use_prompter:
            await message.answer(t(lang, "tp.off"))
            return
        text = (command.args or "").strip()
        reply = getattr(message, "reply_to_message", None)
        if not text and reply is not None:
            text = (getattr(reply, "text", None) or getattr(reply, "caption", None) or "").strip()
        if text:
            await _prompt_text(message, text)
            return
        _prune()
        asking.pop(user.id, None)
        prompting[user.id] = time.monotonic()
        await message.answer(t(lang, "tp.ask"), parse_mode="HTML")

    @router.message(_waiting_text, F.text, ~F.text.startswith("/"))
    async def prompter_text(message: Message) -> None:
        await _prompt_text(message, message.text or "")

    return router
