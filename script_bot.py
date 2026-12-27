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

import contextlib
import html
import io
import logging
import math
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
from ai_tasks import Script, write_script
from db import JobDatabase, local_day_start
from i18n import guess_lang, norm_lang, t
from subscription import SubscriptionChecker
from teleprompter import Teleprompter, make_payload

logger = logging.getLogger(__name__)

PREFIX = "scr:"
AGAIN, NEW, GO = "a", "n", "g"  # scr:a:<token> another version, scr:n new topic, scr:g:<token> after subscribing
PROMPT = "p"  # scr:p:<token>:<version> the teleprompter as an .html file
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
    lang: str
    hooks: list[str] = field(default_factory=list)  # every hook shown so far, so a new version differs
    versions: int = 0
    scripts: list[Script] = field(default_factory=list)  # every version, for its teleprompter button
    created: float = field(default_factory=time.monotonic)


def utc_label(offset: float) -> str:
    sign = "-" if offset < 0 else "+"
    hours, rest = divmod(abs(offset), 1)
    return f"UTC{sign}{int(hours)}" + (f":{round(rest * 60):02d}" if rest else "")


def render_script(script: Script, lang: str, *, left: int | None = None, teleprompter: bool = False) -> str:
    """The answer as Telegram HTML. The script and the post text are <pre> blocks (a Copy button)."""
    esc = lambda s: html.escape(s, quote=False)  # noqa: E731
    parts = [t(lang, "scr.title", sec=script.seconds)]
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


def result_keyboard(token: str, lang: str, prompter: InlineKeyboardButton | None = None) -> InlineKeyboardMarkup:
    rows = [[
        InlineKeyboardButton(text=t(lang, "scr.btn_again"), callback_data=f"{PREFIX}{AGAIN}:{token}"),
        InlineKeyboardButton(text=t(lang, "scr.btn_new"), callback_data=f"{PREFIX}{NEW}"),
    ]]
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
            url = await prompter.url_for(make_payload(script.body, lang, script.hooks))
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

    async def _write(bot: Any, user: User, token: str, *, edit: Message | None = None, note: str = "") -> None:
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
            started = time.monotonic()
            try:
                script = await write_script(ai, job.topic, lang=job.lang, avoid=job.hooks, variant=job.versions)
            except Exception:  # noqa: BLE001 - a broken answer must not kill the handler
                logger.warning("Script writing failed.", exc_info=True)
                script = None
            if script is None:
                await _log(user.id, "script_fail", "ai")
                await _send(bot, job.chat_id, t(lang, "scr.fail"), edit=placeholder, markup=retry_keyboard(token, lang))
                return
            await _log(user.id, "script", f"{'again' if job.versions else 'new'}:{script.lang}")
            logger.info("Script %s for user %s written in %.1fs.", token, user.id, time.monotonic() - started)
            job.versions += 1
            job.hooks += script.hooks
            job.scripts.append(script)
            left = None
            if not _unlimited(user):
                used = await db.count_events(user.id, "script", local_day_start(clock(), ss.utc_offset))
                left = max(0, ss.per_day - used)
            shown, file_btn = await _prompter_buttons(job, token, len(job.scripts) - 1, lang)
            await _send(bot, job.chat_id, render_script(script, lang, left=left, teleprompter=shown is not None),
                        edit=placeholder, markup=result_keyboard(token, lang, shown),
                        fallback=result_keyboard(token, lang, file_btn) if file_btn is not None else None)
        finally:
            busy.discard(user.id)

    async def _start(message: Message, topic: str, *, note: str = "") -> None:
        user = message.from_user
        assert user is not None
        lang = await _lang(user)
        asking.pop(user.id, None)
        prompting.pop(user.id, None)
        topic = " ".join(topic.split())
        if len(topic) < MIN_TOPIC_CHARS:
            asking[user.id] = time.monotonic()
            await message.answer(t(lang, "scr.short"))
            return
        _prune()
        token = secrets.token_urlsafe(6)
        # The topic's own language wins (the model decides); the bot language when it can't tell.
        jobs[token] = ScriptJob(user_id=user.id, chat_id=message.chat.id, topic=topic, lang=lang)
        await _write(message.bot, user, token, note=note)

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
        _prune()
        prompting.pop(user.id, None)
        asking[user.id] = time.monotonic()
        await message.answer(t(lang, "scr.ask"), parse_mode="HTML")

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
        text = await _transcribe(message, media, lang)
        if not text:
            await _log(user.id, "script_fail", "voice")
            await message.answer(t(lang, "scr.voice_fail"))
            return
        short = text if len(text) <= 300 else text[:297] + "..."
        await _start(message, text, note=t(lang, "scr.heard", topic=html.escape(short, quote=False)))

    async def _transcribe(message: Message, media: Any, lang: str) -> str:
        if not ai.enabled("transcribe"):
            return ""
        try:
            data = await _download(message, media.file_id)
            payload = await ai.transcribe(data, "voice.ogg" if message.voice else "audio.mp3",
                                          language=None, prompt=None)
        except Exception:  # noqa: BLE001 - say we didn't understand; the user can type it
            logger.warning("Could not transcribe a voice topic.", exc_info=True)
            return ""
        if not payload:
            return ""
        text = str(payload.get("text") or "").strip()
        if not text:
            text = " ".join(str(s.get("text") or "").strip() for s in payload.get("segments") or []).strip()
        return " ".join(text.split())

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
            await callback.bot.send_message(user.id, t(lang, "scr.ask"), parse_mode="HTML")  # type: ignore[union-attr]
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
        page = prompter.html(data)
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
                url = await prompter.url_for(data)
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
