"""Telegram bot entrypoint (`aiogram` v3): language choice, settings panel, upload validation, queueing."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import html
import logging
import math
import os
import re
import secrets
import subprocess
import sys
import time
import traceback
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from sqlite3 import Row
from types import SimpleNamespace

from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError, TelegramRetryAfter, TelegramServerError
from aiogram.filters import Command
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    MenuButtonCommands,
    MenuButtonWebApp,
    Message,
    User,
    WebAppInfo,
)

from config import Settings, load_settings, setup_logging
from dashboard import DashboardSync, dashboard_router
from db import CAPTION_TTL_SEC, EnqueueCheck, JobDatabase, local_day_start
from editor import PREVIEW_SEC, CaptionPlan, VideoEditor, cleanup_stale_tmp, probe_audio_filters
from i18n import (
    LANG_NAMES,
    LANGS,
    TOGGLES,
    fmt_dur,
    guess_lang,
    norm_lang,
    option_title,
    settings_block,
    summary,
    t,
)
from admins import AdminRegistry, has_unlimited_edits
from menu import ADMIN_COMMANDS, APP_COMMANDS, USER_COMMANDS, CommandMenu, menu_commands
from app_buttons import AppButtons
from miniapp import MiniApp, answer_with_app, create_miniapp_router, introduce_app
from app_chat import after_video, create_chat_routers, limit_markup
from app_links import AppLinks
from app_upload import APP_KEEP_HOURS, APP_VIDEO, app_video_id
from app_admin import AdminApi
from app_api import LiveApi
import autostart
from camera_bot import AppCamera, create_camera_router
from home import ELSEWHERE, Home
from server_bot import autostart_hint, create_server_router, jobs_left, pack_for_move
from server_move import Handover
from ai_router import AiRouter
from net_tls import setup_tls
import bot_api_server
from bot_api_client import connect as connect_telegram
from start_view import StartView, describe
from stats import (
    collect,
    collect_invites,
    format_invites,
    format_report,
    format_users,
    list_users,
    parse_days,
    parse_invites_args,
    parse_users_args,
    recent_failures,
)
from subscription import CHECK_CALLBACK, SubscriptionChecker
from styles import (
    AUDIO_MODES,
    CAPTION_STYLES,
    CLASSIC_PRESETS,
    CUT_PROFILES,
    FONT_CHOICES,
    FORMATS,
    HIGHLIGHT_COLORS,
    LANGUAGES,
    MOTION,
    POSITIONS,
    PRESETS,
    PRO_STYLES,
    TEXT_SIZES,
    EditOptions,
    apply_preset,
    get_preset,
)
from worker import JobWorker
from downloader import LinkDownloader, cleanup_stale_link_dirs, find_kept, find_link, keep_for_a_day
from told import Told
from subtitle_edit import MAX_CHARS, MAX_WORDS, SubtitleDraft
from link_bot import EDIT_CALLBACK, create_link_router, link_report, ytdlp_maintenance
from update_bot import create_update_router, report_last_run
from retention import (
    OFF_CALLBACK,
    REEDIT_PREFIX,
    Broadcasts,
    create_retention_router,
    invite_hint,
    parse_referral,
    welcome_invited,
    reminder_loop,
)
from updater import EXIT_RESTART, Updater, is_supervised
from setkey_bot import create_setkey_router
from script_bot import create_script_router
from teleprompter import Teleprompter, page_alert
from bonus_bot import Gifts, create_bonus_router, resume_gifts
from payments import BUY_PREFIX, PaymentSettings, create_payments_router, limit_hint, pack_button_text

logger = logging.getLogger(__name__)

PENDING_TTL_SEC = 1800.0  # 30 minutes to configure and start

# Options chosen from a list on their own screen, in the order they are shown.
PICK_FIELDS: dict[str, list[str]] = {
    "captions": [*PRO_STYLES, *(k for k in CAPTION_STYLES if k not in PRO_STYLES)],
    "font": list(FONT_CHOICES),
    "size": list(TEXT_SIZES),
    "motion": list(MOTION),
    "highlight": list(HIGHLIGHT_COLORS),
    "position": list(POSITIONS),
    "cut": list(CUT_PROFILES),
    "audio_mode": list(AUDIO_MODES),
    "aspect": list(FORMATS),
    "language": list(LANGUAGES),
}
# Fields whose values get a one-line explanation on their screen.
TEXT_FIELDS = {"captions", "font", "size", "motion", "position", "highlight"}
DESCRIBED_FIELDS = {"cut": "cutd", "audio_mode": "audiod"}
APP_VIDEO_CALLBACK = "appv:"  # + token:seconds, under a video from the Mini App that waits
# How many choice buttons per row on a pick screen.
PICK_ROW_WIDTH = {"font": 2, "size": 3, "motion": 2, "highlight": 2, "position": 3, "captions": 2}


@dataclass
class PendingSelection:
    """A video (or a /settings session) waiting for the user to press Start/Save."""

    user_id: int
    chat_id: int
    file_id: str | None
    file_unique_id: str | None
    file_size_bytes: int
    duration_sec: float
    created_at: float
    options: EditOptions
    lang: str = "uz"
    screen: str = "main"  # main | classic | more | text | extras | uilang | pick:<field>
    media_kind: str | None = None  # video | video_note | document
    from_app: bool = False  # no panel: it starts in the style that is saved (in the app) at that moment


def media_of(job: Row) -> SimpleNamespace:
    """The upload behind a finished job, as Telegram described it."""
    return SimpleNamespace(file_id=str(job["file_id"]), file_unique_id=job["file_unique_id"],
                           file_size=int(job["file_size_bytes"] or 0), duration=float(job["duration_sec"] or 0))


def matching_preset(opts: EditOptions) -> str | None:
    if opts.auto_style:
        return "auto"
    if opts.font != "auto" or opts.motion != "auto" or opts.size != "normal":
        return None
    for key, preset in PRESETS.items():
        if key == "auto":
            continue
        p = preset.options
        if key in PRO_STYLES and opts.highlight != p.highlight:
            continue
        if (p.captions, p.cut, p.zoom, p.fillers, p.position, p.smart_cut, p.color) == (
            opts.captions, opts.cut, opts.zoom, opts.fillers, opts.position, opts.smart_cut, opts.color,
        ):
            return key
    return None


def visible_toggles(has_ai: bool) -> list[str]:
    return [f for f in TOGGLES if f != "hook" or has_ai]


def language_keyboard(prefix: str, current: str | None = None) -> list[list[InlineKeyboardButton]]:
    buttons = [
        InlineKeyboardButton(
            text=("✅ " if code == current else "") + LANG_NAMES[code], callback_data=f"{prefix}{code}"
        )
        for code in LANGS
    ]
    return [buttons[0:2], buttons[2:4]]


LANGUAGE_PROMPT = "🌍 Tilni tanlang · Выберите язык\n🌍 Тілді таңдаңыз · Choose your language"


def render_panel(token: str, item: PendingSelection, *, has_ai: bool) -> tuple[str, InlineKeyboardMarkup]:
    """Text and keyboard for the item's current settings screen."""
    lang, opts = item.lang, item.options
    save_mode = item.file_id is None
    action = InlineKeyboardButton(
        text=t(lang, "btn.save" if save_mode else "btn.start"), callback_data=f"go:{token}"
    )
    rows: list[list[InlineKeyboardButton]] = []

    def nav(screen: str, text: str) -> InlineKeyboardButton:
        return InlineKeyboardButton(text=text, callback_data=f"m:{token}:{screen}")

    def field_btn(field: str) -> list[InlineKeyboardButton]:
        value = option_title(lang, field, getattr(opts, field))
        if opts.auto_style and field in (*TEXT_FIELDS, "cut"):
            value = t(lang, "motion.auto")
        return [nav(f"pick:{field}", f"{t(lang, f'f.{field}')} · {value}")]

    screen = item.screen
    if screen == "text":
        text = f"<b>{t(lang, 'btn.text')}</b>\n{t(lang, 'panel.safe')}"
        if opts.captions != "none" and not opts.auto_style:
            text += f"\n\n{t(lang, 'f.font')} · {opts.caption_style.font_name}"
        if opts.auto_style:
            text += f"\n{t(lang, 'panel.manual')}"
        rows.append(field_btn("captions"))
        if opts.captions != "none":
            rows.extend(field_btn(f) for f in ("position", "font", "size", "motion"))
            if opts.caption_style.active != "none":
                rows.append(field_btn("highlight"))
        rows.append([nav("more", t(lang, "btn.back")), action])
    elif screen == "more":
        text = f"{t(lang, 'more.head')}\n{t(lang, 'panel.safe')}\n\n{summary(opts, lang)}"
        if opts.auto_style:
            text += f"\n{t(lang, 'panel.manual')}"
        rows.append([nav("text", t(lang, "btn.text"))])
        rows.append(field_btn("cut"))
        rows.append(field_btn("audio_mode"))
        rows.append(field_btn("aspect"))
        rows.append(field_btn("language"))
        on = sum(1 for f in visible_toggles(has_ai) if getattr(opts, f))
        rows.append([nav("extras", f"{t(lang, 'f.extras')}: {on}/{len(visible_toggles(has_ai))}")])
        rows.append([nav("uilang", f"{t(lang, 'f.ui_lang')}: {LANG_NAMES[lang]}")])
        rows.append([nav("main", t(lang, "btn.back")), action])

    elif screen.startswith("pick:") and screen[5:] in PICK_FIELDS:
        field = screen[5:]
        text = f"<b>{t(lang, f'f.{field}')}</b>\n{t(lang, f'h.{field}')}"
        if field == "captions":
            text += "\n" + t(lang, "panel.safe")
        elif field in DESCRIBED_FIELDS:
            desc = DESCRIBED_FIELDS[field]
            text += "\n\n" + "\n".join(
                f"• <b>{option_title(lang, field, v)}</b> — {t(lang, f'{desc}.{v}')}" for v in PICK_FIELDS[field]
            )
        current = getattr(opts, field)
        buttons = [
            InlineKeyboardButton(
                text=("✅ " if v == current else "") + option_title(lang, field, v),
                callback_data=f"s:{token}:{field}:{v}",
            )
            for v in PICK_FIELDS[field]
        ]
        width = PICK_ROW_WIDTH.get(field, 1)
        rows += [buttons[i : i + width] for i in range(0, len(buttons), width)]
        rows.append([nav("text" if field in TEXT_FIELDS else "more", t(lang, "btn.back"))])

    elif screen == "extras":
        toggles = visible_toggles(has_ai)
        text = f"<b>{t(lang, 'f.extras')}</b>\n{t(lang, 'h.extras')}\n\n" + "\n".join(
            f"• <b>{t(lang, f'tg.{f}')}</b> — {t(lang, f'tgd.{f}')}" for f in toggles
        )
        rows += [
            [
                InlineKeyboardButton(
                    text=("✅ " if getattr(opts, f) else "⬜ ") + t(lang, f"tg.{f}"),
                    callback_data=f"t:{token}:{f}",
                )
            ]
            for f in toggles
        ]
        rows.append([nav("more", t(lang, "btn.back"))])

    elif screen == "uilang":
        text = f"<b>{t(lang, 'f.ui_lang')}</b>\n{t(lang, 'h.ui_lang')}"
        rows += language_keyboard(f"u:{token}:", current=lang)
        rows.append([nav("more", t(lang, "btn.back"))])

    else:  # main
        classic = screen == "classic"
        item.screen = "classic" if classic else "main"
        if save_mode:
            head = t(lang, "panel.settings")
        else:
            dur = f" · {fmt_dur(item.duration_sec)}" if item.duration_sec else ""
            head = t(lang, "panel.video", dur=dur)
        current = matching_preset(opts)
        name = t(lang, f"pr.{current}") if current else t(lang, "custom")
        detail = t(lang, f"prd.{current}") if current else summary(opts, lang)
        spoken = option_title(lang, "language", opts.language)
        text = f"{head}\n\n<b>{name}</b>\n{detail}\n\n🗣 {spoken}"
        if current:
            text += f"  ·  📐 {opts.aspect}  ·  🎧 {option_title(lang, 'audio_mode', opts.audio_mode)}"

        def preset_btn(key: str) -> InlineKeyboardButton:
            return InlineKeyboardButton(text=("✅ " if key == current else "") + t(lang, f"pr.{key}"),
                                        callback_data=f"p:{token}:{key}")

        if not classic:
            rows.append([preset_btn("auto")])
        buttons = [preset_btn(key) for key in (CLASSIC_PRESETS if classic else PRO_STYLES)]
        rows.extend(buttons[i:i + 2] for i in range(0, len(buttons), 2))
        rows.append([nav("main" if classic else "classic", t(lang, "btn.studio" if classic else "btn.classic"))])
        tools = [nav("more", t(lang, "btn.adjust"))]
        if current:
            tools.insert(0, InlineKeyboardButton(text=t(lang, "btn.preview"), callback_data=f"demo:{token}"))
        rows.append(tools)
        rows.append([action, InlineKeyboardButton(text=t(lang, "btn.cancel"), callback_data=f"x:{token}")])

    if not save_mode and item.screen in {"main", "classic", "text", "more"}:
        rows.insert(-1, [InlineKeyboardButton(text=t(lang, "btn.try_clip"), callback_data=f"clip:{token}")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def _format_rejection(check: EnqueueCheck, settings: Settings, lang: str) -> str:
    if check.reason == "active_limit":
        return t(lang, "rej.active")
    if check.reason == "hourly_limit":
        minutes = max(1, math.ceil(check.retry_after_sec / 60))
        return t(lang, "rej.hourly", limit=settings.user_hourly_limit, wait=minutes)
    if check.reason == "daily_limit":
        hours, minutes = divmod(math.ceil(check.retry_after_sec / 60), 60)
        return t(lang, "rej.free_day", limit=settings.user_daily_limit, hours=hours, minutes=minutes,
                 zone=utc_label(settings.free_day_utc_offset))
    if check.reason == "queue_full":
        return t(lang, "rej.queue_full")
    return t(lang, "rej.other")


def utc_label(offset: float) -> str:
    """5 -> "UTC+5", -3.5 -> "UTC-3:30"."""
    sign = "-" if offset < 0 else "+"
    hours, rest = divmod(abs(offset), 1)
    return f"UTC{sign}{int(hours)}" + (f":{round(rest * 60):02d}" if rest else "")


def subscription_keyboard(link: str, lang: str) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if link:
        rows.append([InlineKeyboardButton(text=t(lang, "sub.btn_join"), url=link)])
    rows.append([InlineKeyboardButton(text=t(lang, "sub.btn_check"), callback_data=CHECK_CALLBACK)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


_COMMAND_RE = re.compile(r"^/([A-Za-z0-9_]{1,32})(?:@\w+)?(?:\s|$)")
_SEEN_EVERY_SEC = 60.0  # write a user's "last seen" at most once a minute


def message_kind(message: object) -> str:
    """What a message is (text, photo, voice...), never its content."""
    kind = getattr(message, "content_type", None)
    return str(getattr(kind, "value", kind) or "other")[:24]


def command_name(text: str | None) -> str | None:
    match = _COMMAND_RE.match(text or "")
    return match.group(1).lower() if match else None


def is_admin_message(message: object, admin_ids: set[int]) -> bool:
    """True for admins. Others get no reply at all, so admin commands look like unknown ones."""
    user = getattr(message, "from_user", None)
    if user is not None and user.id in admin_ids:
        return True
    logger.info("Ignored admin command from non-admin user %s.", getattr(user, "id", "?"))
    return False


_PROFILE_RECHECK_SEC = 7 * 86400.0  # ask Telegram again for names it could not give after a week


async def fill_missing_profiles(db: JobDatabase, bot: Bot, rows: list, max_calls: int = 50) -> int:
    """Ask Telegram for the names of listed users the bot saw before it stored names.

    Only for users who never wrote since the update; a user who blocked the bot is skipped for a
    week. Returns how many users got names. Errors are logged and ignored.
    """
    now = time.time()
    filled = 0
    calls = 0
    for row in rows:
        if row["username"] or row["first_name"] or row["last_name"]:
            continue
        checked = row["profile_checked"]
        if checked and now - float(checked) < _PROFILE_RECHECK_SEC:
            continue
        if calls >= max_calls:
            break
        calls += 1
        user_id = int(row["user_id"])
        try:
            chat = await bot.get_chat(user_id)
        except Exception:  # noqa: BLE001 - blocked the bot, deleted account, network...
            logger.debug("Could not fetch names for user %s.", user_id, exc_info=True)
            with contextlib.suppress(Exception):
                await db.mark_profile_checked(user_id, now)
            continue
        await db.set_user_profile(
            user_id,
            username=getattr(chat, "username", None),
            first_name=getattr(chat, "first_name", None),
            last_name=getattr(chat, "last_name", None),
            now=now,
        )
        filled += 1
    return filled


class ActivityMiddleware(BaseMiddleware):
    """Outer middleware for /stats: who writes to the bot and what they ask for.

    Runs first, so it also finds admins by username before any other check. Stores the
    Telegram user id, @username and first/last name (for the admin /users list), the command
    name or the message type; never message text or files.
    Any error here is logged and ignored: statistics must never break the bot.
    """

    def __init__(self, db: JobDatabase, admins: AdminRegistry, menu: CommandMenu | None = None) -> None:
        self.db = db
        self.admins = admins
        self.menu = menu
        self._seen: dict[int, float] = {}

    async def __call__(self, handler, event, data):  # type: ignore[no-untyped-def]
        user = getattr(event, "from_user", None)
        if user is not None and not getattr(user, "is_bot", False):
            try:
                await self._record(event, user)
            except Exception:  # noqa: BLE001
                logger.debug("Could not record activity.", exc_info=True)
        return await handler(event, data)

    async def _record(self, event: object, user: User) -> None:
        await self.admins.check(user.id, getattr(user, "username", None))
        if self.menu is not None:
            chat = event_chat(event)
            await self.menu.ensure(user.id, getattr(chat, "id", None), _chat_type(chat))
        now = time.time()
        if now - self._seen.get(user.id, 0.0) >= _SEEN_EVERY_SEC:
            self._seen[user.id] = now
            if len(self._seen) > 5000:
                self._seen.clear()
            if not (isinstance(event, CallbackQuery) and event.data == OFF_CALLBACK):
                # First action since a reminder: counted as a comeback in /stats.
                await self.db.note_return(user.id, now)
            await self.db.touch_user(
                user.id,
                now,
                username=getattr(user, "username", None),
                first_name=getattr(user, "first_name", None),
                last_name=getattr(user, "last_name", None),
                update_profile=True,
            )
        if isinstance(event, CallbackQuery):
            return
        if getattr(event, "video", None) or getattr(event, "video_note", None):
            return  # counted by the video handler
        name = command_name(getattr(event, "text", None))
        if name:
            await self.db.log_event(user.id, "cmd", name, now)
            return
        kind = message_kind(event)
        doc = getattr(event, "document", None)
        if kind == "document" and str(getattr(doc, "mime_type", "") or "").startswith("video/"):
            return
        await self.db.log_event(user.id, "msg", kind, now)


def event_chat(event: object) -> object | None:
    """The chat of a message or of the message under a pressed button."""
    chat = getattr(event, "chat", None)
    if chat is None:
        chat = getattr(getattr(event, "message", None), "chat", None)
    return chat


def _chat_type(chat: object | None) -> str | None:
    kind = getattr(chat, "type", None)
    return None if kind is None else str(getattr(kind, "value", kind))


def is_opt_out(event: object) -> bool:
    """The "turn off reminders" button or /notify."""
    if getattr(event, "data", None) == OFF_CALLBACK:
        return True
    return command_name(getattr(event, "text", None)) in ("notify", "reminders")


class GateText(str):
    """A rejection text that comes with buttons (the subscribe-or-buy message)."""

    markup: InlineKeyboardMarkup | None = None

    def __new__(cls, text: str, markup: InlineKeyboardMarkup | None = None) -> GateText:
        obj = super().__new__(cls, text)
        obj.markup = markup
        return obj


def reply_markup_of(text: object) -> InlineKeyboardMarkup | None:
    return getattr(text, "markup", None)


def free_gate(
    checker: SubscriptionChecker, ps: PaymentSettings, lang: str, *, daily: int, bonus: int = 0
) -> GateText:
    """The message for someone outside REQUIRED_CHANNEL whose edit would use a free video:
    subscribe for the free daily videos, or buy a pack (the cheapest one is on a button)."""
    lines = [t(lang, "sub.free_need", channel=str(checker.settings.channel), daily=daily)]
    if bonus > 0:
        lines.append(t(lang, "sub.bonus_wait", left=bonus))
    cheapest = ps.packs[0] if ps.enabled and ps.packs else None
    if cheapest is not None:
        lines.append(t(lang, "sub.or_buy", videos=cheapest.videos, stars=cheapest.stars))
    lines.append(t(lang, "sub.after_join"))
    markup = subscription_keyboard(checker.link, lang)
    if cheapest is not None:
        markup.inline_keyboard.append(
            [InlineKeyboardButton(text="⭐ " + pack_button_text(lang, cheapest),
                                  callback_data=f"{BUY_PREFIX}{cheapest.videos}")]
        )
    return GateText("\n\n".join(lines), markup)


def create_subscription_router(db: JobDatabase, checker: SubscriptionChecker) -> Router:
    """The "Check again" button under the subscribe-or-buy message."""
    router = Router()

    @router.callback_query(F.data == CHECK_CALLBACK)
    async def handle_check(callback: CallbackQuery) -> None:
        user = callback.from_user
        lang = norm_lang(await db.get_ui_lang(user.id) or guess_lang(user.language_code))
        if not await checker.is_allowed(user.id, fresh=True):
            await callback.answer(t(lang, "sub.not_yet"), show_alert=True)
            return
        await callback.answer()
        if isinstance(callback.message, Message):
            with contextlib.suppress(Exception):
                await callback.message.edit_text(t(lang, "sub.ok"))
                return
        await callback.bot.send_message(user.id, t(lang, "sub.ok"))

    return router


def create_router(
    *,
    db: JobDatabase,
    settings: Settings,
    pending: dict[str, PendingSelection],
    has_ai: bool = False,
    ai: AiRouter | None = None,
    menu: CommandMenu | None = None,
    subscription: SubscriptionChecker | None = None,
    app: MiniApp | None = None,
) -> Router:
    """Create the main aiogram Router with command, video, and callback handlers.

    subscription: REQUIRED_CHANNEL check. Only free videos (the daily ones, invite bonus videos
    and free preview clips) need it; the rest of the bot and bought videos work for everyone.
    """
    router = Router()

    drafts: dict[tuple[int, int], SubtitleDraft] = {}
    start_view = StartView(app) if app is not None else None

    def _prune_pending() -> None:
        cutoff = time.monotonic() - PENDING_TTL_SEC
        for k in [k for k, v in pending.items() if v.created_at < cutoff]:
            pending.pop(k, None)
        for key in [k for k, draft in drafts.items() if draft.updated < cutoff]:
            drafts.pop(key, None)

    async def _lang(user: User | None) -> str:
        if user is None:
            return norm_lang(None)
        return norm_lang(await db.get_ui_lang(user.id) or guess_lang(user.language_code))

    async def _user_options(user_id: int) -> EditOptions:
        raw = await db.get_user_prefs(user_id)
        return EditOptions.from_json(raw) if raw else get_preset("auto").options

    async def _unlimited_edits(user: User) -> bool:
        return await has_unlimited_edits(db, settings.admin_ids, user)

    async def _subscribed(user: User) -> bool:
        """In REQUIRED_CHANNEL right now (no cache: someone who left gets no more free videos).
        True when the check is off, for admins, and when Telegram can't tell (fails open)."""
        if subscription is None or not subscription.enabled:
            return True
        return await subscription.is_allowed(user.id, fresh=True)

    async def _free_gate(user: User, lang: str, *, bonus: int = 0) -> GateText:
        assert subscription is not None
        await _log(user.id, "sub_block")
        return free_gate(subscription, settings.payments, lang, daily=settings.user_daily_limit, bonus=bonus)

    async def _check_limits(user: User, lang: str, *, preview: bool = False) -> tuple[str | None, str | None]:
        """(rejection text or None, which credit this edit needs: None, "bonus" or "paid").

        The free daily videos go first. After them, a bonus video from an invite, then a video
        bought with Stars (bonus first, so bought videos stay refundable as long as possible).
        """
        # Separate allowance in units of one short clip. Both share normal queue capacity.
        factor = max(1, settings.max_duration_sec // PREVIEW_SEC) if preview else 1
        unlimited = await _unlimited_edits(user)

        async def check_now(skip_rate_limits: bool = False) -> EnqueueCheck:
            return await db.check_enqueue_allowed(
                user.id,
                unlimited=unlimited,
                max_queue_size=settings.max_queue_size,
                user_max_active_jobs=settings.user_max_active_jobs,
                user_hourly_limit=settings.user_hourly_limit * factor,
                user_daily_limit=settings.user_daily_limit * factor,
                preview=preview,
                skip_rate_limits=skip_rate_limits,
                day_start=local_day_start(time.time(), settings.free_day_utc_offset),
            )

        check = await check_now()
        credit: str | None = None
        if check.allowed:
            # A free video (or free clip): only for members of REQUIRED_CHANNEL, checked now.
            if unlimited or await _subscribed(user):
                return None, None
            if preview or await db.get_paid_videos(user.id) <= 0:
                return await _free_gate(user, lang), None
            credit = "paid"
        rate_limited = check.reason in ("hourly_limit", "daily_limit")
        # Free limit reached: a bonus video (invites, needs the channel too) or a video bought
        # with Telegram Stars (payments.py, works without the channel) lets it through.
        if credit is None and rate_limited and not preview:
            bonus_left = await db.get_bonus_videos(user.id)
            if bonus_left > 0 and await _subscribed(user):
                credit = "bonus"
            elif await db.get_paid_videos(user.id) > 0:
                credit = "paid"
            elif bonus_left > 0:
                return await _free_gate(user, lang, bonus=bonus_left), None
        if credit is not None:
            check = await check_now(skip_rate_limits=True)
            if check.allowed:
                return None, credit
            rate_limited = False
        await _log(user.id, "reject", check.reason)
        if preview and rate_limited:
            return t(lang, "clip.limit", wait=math.ceil(check.retry_after_sec / 60)), None
        text = _format_rejection(check, settings, lang)
        hints = [limit_hint(settings.payments, lang), invite_hint(settings.retention, lang)] if rate_limited else []
        hint = "\n".join(h for h in hints if h)
        return (f"{text}\n\n{hint}" if hint else text), None

    # Telegram can deliver two submissions concurrently. Serialize the final check and insert.
    enqueue_lock = asyncio.Lock()

    async def _enqueue(
        user: User, item: PendingSelection, status_message_id: int, plan: CaptionPlan | None = None,
        *, preview: bool = False,
    ) -> tuple[int, int, str] | str:
        """(job id, queue position, extra line for the "queued" message) or a rejection text."""
        assert item.file_id is not None
        async with enqueue_lock:
            rejection, credit = await _check_limits(user, item.lang, preview=preview)
            if rejection:
                return rejection
            paid, bonus = credit == "paid", credit == "bonus"
            left: int | None = None
            if paid:
                left = await db.spend_paid_video(user.id)
            elif bonus:
                left = await db.spend_bonus_video(user.id)
            if credit is not None and left is None:
                return t(item.lang, "rej.other")
            try:
                job_id, position = await db.enqueue_job(
                    user_id=item.user_id,
                    chat_id=item.chat_id,
                    file_id=item.file_id,
                    file_unique_id=item.file_unique_id,
                    file_size_bytes=item.file_size_bytes,
                    duration_sec=item.duration_sec,
                    style="preview" if preview else (matching_preset(item.options) or "custom"),
                    status_message_id=status_message_id,
                    options_json=item.options.to_json(),
                    media_kind=item.media_kind,
                    caption_plan_json=plan.to_json() if plan else None,
                    paid=paid,
                    bonus=bonus,
                )
            except Exception:
                if paid:
                    await db.return_paid_video(user.id)
                elif bonus:
                    await db.return_bonus_video(user.id)
                raise
            if bonus:
                await _log(user.id, "bonus_used", str(left))
                return job_id, position, "\n\n" + t(item.lang, "bonus.used", left=left)
            if not paid:
                return job_id, position, ""
            await _log(user.id, "pay_use", str(left))
            return job_id, position, "\n\n" + t(item.lang, "pay.used", left=left)

    async def _app_button(chat_id: int, user_id: int, lang: str, go: str = "", key: str = "app.open_btn") -> InlineKeyboardButton | None:
        """A button to the app's screen, in private chats while the app is connected to the bot."""
        return await app.open_button(lang, go, t(lang, key)) if app is not None and chat_id == user_id else None

    async def _hello(message: Message, user: User, lang: str) -> None:
        """/start: the clip and one button while the app is connected (start_view.py), else the long text."""
        if start_view is None or message.chat.id != user.id or not await start_view.send(message.bot, message.chat.id, user, lang):
            await answer_with_app(app, message, user, lang, await _welcome(user, lang))

    async def _welcome(user: User, lang: str) -> str:
        if await _unlimited_edits(user):
            limits = t(lang, "edits.unlimited")
        else:
            limits = t(lang, "edits.free_day", daily=settings.user_daily_limit,
                       zone=utc_label(settings.free_day_utc_offset))
        text = t(
            lang,
            "start",
            ai_line=t(lang, "ai.on" if has_ai else "ai.off"),
            max_dur=fmt_dur(settings.max_duration_sec),
            limits=limits,
        )
        if app is not None and await app.available():
            text += "\n\n" + t(lang, "app.start_note")
        if subscription is not None and subscription.enabled and not await _unlimited_edits(user):
            text += "\n\n" + t(lang, "sub.start_note", channel=html.escape(str(subscription.settings.channel)))
        bonus = await db.get_bonus_videos(user.id)
        if bonus and await db.is_fresh_invitee(user.id):
            # Came by a friend's link and has not tried the bot yet: the gift goes first.
            text = t(lang, "inv.gift", bonus=bonus) + "\n\n" + text
        elif bonus:
            text += "\n\n" + t(lang, "bonus.start_left", left=bonus)
        if settings.scripts.enabled and has_ai:
            text += "\n\n" + t(lang, "scr.start_note", n=settings.scripts.per_day)
        if settings.teleprompter.enabled:
            text += ("\n" if settings.scripts.enabled and has_ai else "\n\n") + t(lang, "tp.start_note")
        if settings.payments.enabled:
            left = await db.get_paid_videos(user.id)
            text += "\n\n" + (t(lang, "pay.start_left", left=left) if left else t(lang, "pay.start"))
        return text

    async def _ask_language(message: Message) -> None:
        current = await db.get_ui_lang(message.from_user.id) if message.from_user else None
        await message.answer(
            LANGUAGE_PROMPT, reply_markup=InlineKeyboardMarkup(inline_keyboard=language_keyboard("L:", current))
        )

    @router.message(Command("start", "help"))
    async def cmd_start(message: Message) -> None:
        if message.from_user is None:
            return
        parts = (message.text or "").split(maxsplit=1)
        referrer = parse_referral(parts[1] if len(parts) > 1 else None)
        if referrer is not None:
            try:
                if await db.set_referrer(message.from_user.id, referrer):
                    await _log(message.from_user.id, "ref_join")
                    # The new friend gets their bonus videos at once; the inviter after the
                    # friend's first finished video (retention.reward_inviter).
                    await welcome_invited(db, settings.retention, message.from_user.id)
            except Exception:  # noqa: BLE001 - an invite link must never break /start
                logger.debug("Could not store referrer.", exc_info=True)
        # First visit: choose the interface language before anything else.
        if await db.get_ui_lang(message.from_user.id) is None:
            await _ask_language(message)
            return
        lang = await _lang(message.from_user)
        await _hello(message, message.from_user, lang)

    @router.message(Command("language", "lang"))
    async def cmd_language(message: Message) -> None:
        await _ask_language(message)

    @router.callback_query(F.data.startswith("L:"))
    async def handle_language(callback: CallbackQuery) -> None:
        code = (callback.data or "").split(":", 1)[1]
        if code not in LANGS:
            await callback.answer()
            return
        await db.set_ui_lang(callback.from_user.id, code)
        if menu is not None:
            chat = event_chat(callback)
            # The "/" menu follows the language chosen here, not the Telegram app language.
            await menu.ensure(callback.from_user.id, getattr(chat, "id", None), _chat_type(chat), lang=code)
        await callback.answer(t(code, "lang.saved"))
        if callback.message is not None:
            with contextlib.suppress(Exception):
                await callback.message.edit_text(t(code, "lang.saved"))  # type: ignore[union-attr]
            await _hello(callback.message, callback.from_user, code)  # type: ignore[arg-type]

    @router.message(Command("settings"))
    async def cmd_settings(message: Message) -> None:
        if message.from_user is None:
            return
        _prune_pending()
        token = secrets.token_urlsafe(6)
        item = PendingSelection(
            user_id=message.from_user.id,
            chat_id=message.chat.id,
            file_id=None,
            file_unique_id=None,
            file_size_bytes=0,
            duration_sec=0.0,
            created_at=time.monotonic(),
            options=await _user_options(message.from_user.id),
            lang=await _lang(message.from_user),
        )
        pending[token] = item
        text, markup = render_panel(token, item, has_ai=has_ai)
        await message.answer(text, parse_mode="HTML", reply_markup=markup)

    @router.message(Command("cancel"))
    async def cmd_cancel(message: Message) -> None:
        if message.from_user is None:
            return
        lang = await _lang(message.from_user)
        _prune_pending()
        draft = drafts.pop((message.chat.id, message.from_user.id), None)
        n = await cancel_queued(message.bot, message.from_user)
        if not n:
            await message.answer(t(lang, "cancelled" if draft is not None else "cancel.none"))
            return
        await message.answer(t(lang, "cancel.done", n=n))

    async def cancel_queued(bot, user: User) -> int:  # type: ignore[no-untyped-def]
        """Takes the user's videos that haven't started out of the queue. Returns how many."""
        lang = await _lang(user)
        rows = await db.cancel_pending_jobs(user.id)
        for job_id, chat_id, status_id in rows:
            if status_id:
                with contextlib.suppress(Exception):
                    await bot.edit_message_text(chat_id=chat_id, message_id=status_id, text=t(lang, "cancel.job", job_id=job_id))
        return len(rows)

    async def _admin_only(message: Message) -> bool:
        return is_admin_message(message, settings.admin_ids)

    async def _log(user_id: int, kind: str, detail: str | None = None) -> None:
        try:
            await db.log_event(user_id, kind, detail)
        except Exception:  # noqa: BLE001 - statistics must never break the bot
            logger.debug("Could not log %s event.", kind, exc_info=True)

    @router.message(Command("stats"))
    async def cmd_stats(message: Message) -> None:
        """Admin dashboard: users, videos, failure reasons, requests. `/stats 30` = last 30 days."""
        if not await _admin_only(message):
            return
        parts = (message.text or "").split(maxsplit=1)
        days = parse_days(parts[1] if len(parts) > 1 else None)
        report = await collect(db, days)
        text = format_report(report)
        links = await link_report(db, days)
        if links:
            text = f"{text}\n\n{links}"
        await message.answer(text[:4000], parse_mode="HTML")

    @router.message(Command("fails"))
    async def cmd_fails(message: Message) -> None:
        """Admin: the last failed videos with type, length, size, step and the real error."""
        if not await _admin_only(message):
            return
        await message.answer(await recent_failures(db), parse_mode="HTML")

    @router.message(Command("users"))
    async def cmd_users(message: Message) -> None:
        """Admin: who uses the bot, by @username or name. `/users 50`, `/users top`, `/users ali`."""
        if not await _admin_only(message):
            return
        parts = (message.text or "").split(maxsplit=1)
        query = parse_users_args(parts[1] if len(parts) > 1 else None)
        rows = await list_users(db, query)
        if message.bot is not None and await fill_missing_profiles(db, message.bot, rows):
            rows = await list_users(db, query)
        total_rows = await db.fetch_all("SELECT COUNT(*) AS n FROM users;")
        total = int(total_rows[0]["n"]) if total_rows else len(rows)
        for chunk in format_users(rows, query, total):
            await message.answer(chunk, parse_mode="HTML")

    @router.message(Command("invites"))
    async def cmd_invites(message: Message) -> None:
        """Admin: who brought friends by /invite, what they made, bonus given. `/invites 30`, `/invites top 50`."""
        if not await _admin_only(message):
            return
        parts = (message.text or "").split(maxsplit=1)
        query = parse_invites_args(parts[1] if len(parts) > 1 else None)
        report = await collect_invites(db, query)
        ids = [row.user_id for row in report.rows]
        if ids and message.bot is not None:
            marks = ",".join("?" * len(ids))
            profiles = await db.fetch_all(
                "SELECT user_id, username, first_name, last_name, profile_checked FROM users "
                f"WHERE user_id IN ({marks});",
                tuple(ids),
            )
            if await fill_missing_profiles(db, message.bot, profiles):
                report = await collect_invites(db, query)
        for chunk in format_invites(report):
            await message.answer(chunk, parse_mode="HTML")

    speech_check_lock = asyncio.Lock()

    @router.message(Command("ai"))
    async def cmd_ai(message: Message) -> None:
        """Admin view of providers, model chains, startup check, cache hits and token use."""
        if not await _admin_only(message):
            return
        if (message.text or "").lower().split()[1:] == ["test"]:
            if message.chat.type != "private":
                return
            if speech_check_lock.locked():
                await message.answer("Nutq sinovi davom etyapti.")
                return
            from speech_check import run_check

            async with speech_check_lock:
                status = await message.answer("4 tilda nutq tekshirilmoqda…")
                try:
                    _, result = await run_check(settings)
                except Exception as exc:
                    result = f"Nutq sinovi bajarilmadi ({type(exc).__name__})."
                await status.edit_text(result[:3900], parse_mode=None)
            return
        text = ai.status_text() if ai is not None else "AI layer not initialised."
        await message.answer(f"<pre>{html.escape(text)[:3900]}</pre>", parse_mode="HTML")

    @router.message(F.video | F.video_note | (F.document & F.document.mime_type.startswith("video/")))
    async def handle_video(message: Message) -> None:
        if message.from_user is None:
            return
        media = message.video or message.video_note or message.document
        if media is None:
            return
        media_kind = "video" if message.video else "video_note" if message.video_note else "document"
        await _log(message.from_user.id, "video_in", media_kind)

        await _offer_edit(
            user=message.from_user,
            chat_id=message.chat.id,
            media=media,
            media_kind=media_kind,
            caption=message.caption,
            reply=message.reply,
        )
        lang = await _lang(message.from_user)
        if await _app_button(message.chat.id, message.from_user.id, lang) is None:  # its messages have the button already
            await introduce_app(app, message, message.from_user, lang)

    async def _offer_edit(*, user: User, chat_id: int, media, media_kind: str, caption: str | None, reply,  # type: ignore[no-untyped-def]
                          direct: bool = False) -> bool:
        """Check limits, then show the settings panel. Queued at once, without the panel, for a
        preset caption or `direct` (the saved settings). False when it was refused."""
        _prune_pending()
        user_id = user.id
        lang = await _lang(user)
        file_size = int(getattr(media, "file_size", 0) or 0)
        duration = float(getattr(media, "duration", 0) or 0.0)

        # A link video the bot downloaded itself is kept on disk, so Telegram's limit is no issue.
        kept = find_kept(settings.tmp_dir, getattr(media, "file_unique_id", None)) is not None
        if not kept and str(media.file_id).startswith(APP_VIDEO):
            await reply(t(lang, "app.cam_gone"))  # "another style" a day later: only this PC had it
            return False
        if file_size > settings.max_file_bytes and not kept:
            await _log(user_id, "reject", "too_big")
            await reply(t(lang, "too_big", size=file_size / (1024 * 1024), max_mb=settings.max_file_mb))
            return False
        if duration > settings.duration_limit_with_grace:
            await _log(user_id, "reject", "too_long")
            await reply(t(lang, "too_long", dur=fmt_dur(duration), max_dur=fmt_dur(settings.max_duration_sec)))
            return False

        rejection, _credit = await _check_limits(user, lang)
        if rejection:
            await reply(rejection, reply_markup=await _limit_markup(rejection, chat_id, user_id, lang))
            return False

        options = await _user_options(user_id)
        item = PendingSelection(
            user_id=user_id,
            chat_id=chat_id,
            file_id=media.file_id,
            file_unique_id=media.file_unique_id,
            file_size_bytes=file_size,
            duration_sec=duration,
            created_at=time.monotonic(),
            options=options,
            lang=lang,
            media_kind=media_kind,
        )

        # Shortcut: caption with a preset key (e.g. "reels_dynamic") starts immediately.
        caption_key = (caption or "").strip().lower()
        if direct or caption_key in PRESETS:
            if caption_key in PRESETS:
                item.options = apply_preset(caption_key, options)
            status = await reply(t(lang, "queuing"))
            result = await _enqueue(user, item, status.message_id)
            if isinstance(result, str):
                await status.edit_text(result, reply_markup=reply_markup_of(result))
                return False
            job_id, position, note = result
            with contextlib.suppress(Exception):  # it is in the queue whatever this message says
                await status.edit_text(
                    t(lang, "queued", job_id=job_id, position=position, summary=summary(item.options, lang)) + note,
                    parse_mode="HTML",
                )
            return True

        token = secrets.token_urlsafe(6)
        pending[token] = item
        if (style := await _app_button(chat_id, user_id, lang, "style", "chat.style_btn")) is not None:
            # The style and the rest are chosen in the app; what is saved there counts at the tap on Start.
            item.from_app = True
            rows = [[InlineKeyboardButton(text=t(lang, "btn.start"), callback_data=f"go:{token}")], [style]]
            if duration > PREVIEW_SEC:
                rows.append([InlineKeyboardButton(text=t(lang, "btn.try_clip"), callback_data=f"clip:{token}")])
            await reply(t(lang, "chat.video", dur=f" ({fmt_dur(duration)})" if duration else ""), parse_mode="HTML",
                        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
            return True
        text, markup = render_panel(token, item, has_ai=has_ai)
        await reply(text, parse_mode="HTML", reply_markup=markup)
        return True

    async def _limit_markup(rejection: str, chat_id: int, user_id: int, lang: str):  # type: ignore[no-untyped-def]
        """The refusal's own buttons, with the way to the packs where a video more would help."""
        markup = reply_markup_of(rejection)
        helps = markup is not None or "/buy" in rejection
        return await limit_markup(app, markup, lang) if helps and chat_id == user_id else markup

    # --- Videos filmed in the Mini App (app_upload.py brings them here) ----------------------
    async def _edit_app_video(user: User, token: str, path: Path, seconds: float, reply) -> bool:  # type: ignore[no-untyped-def]
        media = SimpleNamespace(file_id=app_video_id(user.id, token), file_unique_id=app_video_id(user.id, token),
                                file_size=path.stat().st_size, duration=seconds)
        return await _offer_edit(user=user, chat_id=user.id, media=media, media_kind="video", caption=None,
                                 reply=reply, direct=True)

    async def receive_app_video(bot: Bot, user_id: int, path: Path, seconds: float) -> dict:
        """"Send to editing" in the app: queued with the saved settings, by the usual limits. When a
        limit or the channel stands in the way, the video waits here behind a button."""
        await _log(user_id, "app", "video")
        await _log(user_id, "video_in", "app")
        rows = await db.fetch_all("SELECT username, first_name FROM users WHERE user_id = ?;", (user_id,))
        user = User(id=user_id, is_bot=False, first_name=(rows[0]["first_name"] if rows else None) or "?",
                    username=rows[0]["username"] if rows else None)
        token = secrets.token_hex(8)
        kept = keep_for_a_day(settings.tmp_dir, app_video_id(user_id, token), path, APP_KEEP_HOURS)
        if kept is None:
            raise OSError("the video could not be kept")
        if await _edit_app_video(user, token, kept, seconds, partial(bot.send_message, user_id)):
            return {"ok": 1}
        assert app is not None
        for old in [k for k, (_u, _s, at) in app.waiting.items() if at < time.time() - APP_KEEP_HOURS * 3600]:
            app.waiting.pop(old, None)
        app.waiting[token] = (user_id, seconds, time.time())
        lang = await _lang(user)
        await bot.send_message(user_id, t(lang, "app.cam_wait"), reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=t(lang, "app.cam_go"), callback_data=f"{APP_VIDEO_CALLBACK}{token}:{seconds:.1f}")]]))
        return {"ok": 1, "wait": 1}

    app_video_busy: set[str] = set()  # a double tap must not queue (and count) the video twice

    async def _start_app_video(user: User, token: str, seconds: float, reply) -> bool:  # type: ignore[no-untyped-def]
        """A waiting video, from its button in the chat or in the app. False: refused or already started."""
        kept = find_kept(settings.tmp_dir, app_video_id(user.id, token))
        if kept is None or token in app_video_busy:
            return False
        app_video_busy.add(token)
        queued = False
        try:
            queued = await _edit_app_video(user, token, kept, seconds, reply)
            return queued
        finally:
            if queued:
                if app is not None:
                    app.waiting.pop(token, None)
            else:  # refused by a limit: the button may be pressed again
                app_video_busy.discard(token)

    def _app_reply(bot: Bot, user: User, lang: str, said: list[str]):  # type: ignore[no-untyped-def]
        """For a press inside the app: why not is shown there (`said`), not written to the chat.
        A video that goes into the queue has its message in the chat, as always."""
        async def reply(text: str, **kw):  # type: ignore[no-untyped-def]
            if text != t(lang, "queuing"):
                said.append(text)
                return None
            sent = await bot.send_message(user.id, text, **kw)

            async def edit_text(text: str, **kw):  # type: ignore[no-untyped-def]
                said.append(text)
                return await sent.edit_text(text, **kw)

            return SimpleNamespace(message_id=sent.message_id, edit_text=edit_text)

        return reply

    async def start_waiting(bot: Bot, user: User, token: str) -> str | None:
        """None: it is in the queue. Otherwise why not ("" = nothing to say)."""
        found = app.waiting.get(token) if app is not None else None
        if found is None or found[0] != user.id:
            return ""
        said: list[str] = []
        if await _start_app_video(user, token, found[1], _app_reply(bot, user, await _lang(user), said)):
            return None
        return said[-1] if said else ""

    async def edit_link(bot: Bot, user: User, token: str) -> str | None:
        """A video that a link brought into the app (app_links.py), in the saved style. Answers like start_waiting."""
        found = app.links.ready(user.id, token) if app is not None and app.links is not None else None
        if found is None or not found.editable or found.used:
            return ""
        said: list[str] = []
        await _log(user.id, "link_edit")
        await _log(user.id, "video_in", "link")
        if await _start_app_video(user, token, found.seconds, _app_reply(bot, user, await _lang(user), said)):
            found.used = True
            return None
        return said[-1] if said else ""

    async def edit_again(bot: Bot, user: User, job_id: int) -> str | None:
        """The app's "edit again": the same upload in the style that is saved now. Answers like start_waiting."""
        job = await db.get_job_for_user(job_id, user.id)
        if job is None:
            return ""
        said: list[str] = []
        await _log(user.id, "reedit")
        await _log(user.id, "video_in", "reedit")
        if await _offer_edit(user=user, chat_id=user.id, media=media_of(job), media_kind=job["media_kind"] or "video",
                             caption=None, reply=_app_reply(bot, user, await _lang(user), said), direct=True):
            return None
        return said[-1] if said else ""

    if app is not None:
        app.receive_video, app.start_waiting = receive_app_video, start_waiting
        app.edit_again, app.cancel_queued, app.edit_link = edit_again, cancel_queued, edit_link

    @router.callback_query(F.data.startswith(APP_VIDEO_CALLBACK))
    async def handle_app_video(callback: CallbackQuery) -> None:
        user, msg = callback.from_user, callback.message
        token, _, seconds = (callback.data or "")[len(APP_VIDEO_CALLBACK):].partition(":")
        kept = find_kept(settings.tmp_dir, app_video_id(user.id, token))
        if kept is None or not callable(getattr(msg, "answer", None)) or not seconds.replace(".", "", 1).isdecimal():
            await callback.answer(t(await _lang(user), "app.cam_gone"), show_alert=True)
            return
        await callback.answer()
        if await _start_app_video(user, token, float(seconds), msg.answer):  # type: ignore[union-attr]
            with contextlib.suppress(Exception):
                await msg.edit_reply_markup(reply_markup=None)  # type: ignore[union-attr]

    @router.callback_query(F.data.startswith(EDIT_CALLBACK))
    async def handle_link_edit(callback: CallbackQuery) -> None:
        """The ✂️ button under a video downloaded from a link: the usual settings panel for it."""
        owner = (callback.data or "")[len(EDIT_CALLBACK):]
        user = callback.from_user
        lang = await _lang(user)
        if owner != str(user.id):
            await callback.answer(t(lang, "err.not_yours"), show_alert=True)
            return
        msg = callback.message
        video = getattr(msg, "video", None) if isinstance(msg, Message) else None
        if video is None:
            await callback.answer(t(lang, "err.expired"), show_alert=True)
            return
        await callback.answer()
        await _log(user.id, "link_edit")
        await _log(user.id, "video_in", "link")
        await _offer_edit(
            user=user, chat_id=msg.chat.id, media=video, media_kind="video", caption=None, reply=msg.reply
        )

    @router.callback_query(F.data.startswith(REEDIT_PREFIX))
    async def handle_reedit(callback: CallbackQuery) -> None:
        """"🔁 Another style" under a finished video: the settings panel again for the same upload."""
        user = callback.from_user
        lang = await _lang(user)
        raw = (callback.data or "")[len(REEDIT_PREFIX):]
        job = await db.get_job_for_user(int(raw), user.id) if raw.isdigit() else None
        msg = callback.message
        # An old message Telegram no longer lets the bot touch has no reply(): treat as expired.
        if job is None or not callable(getattr(msg, "reply", None)) or getattr(msg, "chat", None) is None:
            await callback.answer(t(lang, "err.expired"), show_alert=True)
            return
        await callback.answer()
        await _log(user.id, "reedit")
        await _log(user.id, "video_in", "reedit")
        await _offer_edit(
            user=user, chat_id=msg.chat.id, media=media_of(job), media_kind=job["media_kind"] or "video",
            caption=None, reply=msg.reply,
        )

    async def _get_item(callback: CallbackQuery, token: str) -> PendingSelection | None:
        item = pending.get(token)
        if item is None:
            await callback.answer(t(await _lang(callback.from_user), "err.expired"), show_alert=True)
            return None
        if callback.from_user.id != item.user_id:
            await callback.answer(t(await _lang(callback.from_user), "err.not_yours"), show_alert=True)
            return None
        return item

    async def _refresh(callback: CallbackQuery, token: str, item: PendingSelection) -> None:
        if callback.message is None:
            return
        text, markup = render_panel(token, item, has_ai=has_ai)
        with contextlib.suppress(Exception):
            await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)  # type: ignore[union-attr]

    @router.callback_query(F.data.startswith("clip:"))
    async def handle_clip(callback: CallbackQuery) -> None:
        _prune_pending()
        token = (callback.data or "").partition(":")[2]
        item = await _get_item(callback, token)
        if item is None:
            return
        if not item.file_id or callback.message is None or callback.message.chat.id != item.chat_id:
            await callback.answer(t(item.lang, "err.expired"), show_alert=True)
            return
        # Freeze choices at the instant of the tap and leave the original controls usable.
        if item.from_app:
            item.options = await _user_options(item.user_id)
        snapshot = dataclasses.replace(item)
        await callback.answer(t(item.lang, "clip.queue"))
        msg = await callback.message.answer(t(item.lang, "clip.queue"))
        result = await _enqueue(callback.from_user, snapshot, msg.message_id, preview=True)
        if isinstance(result, str):
            await msg.edit_text(result, reply_markup=await _limit_markup(result, item.chat_id, item.user_id, item.lang))
        else:
            job_id, position, _note = result
            await msg.edit_text(t(item.lang, "clip.wait", job_id=job_id, position=position))

    @router.callback_query(F.data.startswith("demo:"))
    async def handle_preview(callback: CallbackQuery) -> None:
        token = (callback.data or "").partition(":")[2]
        item = await _get_item(callback, token)
        if item is None:
            return
        key = matching_preset(item.options)
        if not key or callback.message is None:
            await callback.answer()
            return
        path = Path(__file__).resolve().parent / "previews" / f"{key}.mp4"
        if not path.is_file():
            await callback.answer(t(item.lang, f"prd.{key}"), show_alert=True)
            return
        await callback.answer()
        await callback.message.answer_video(
            video=FSInputFile(path), supports_streaming=True,
            caption=f"{t(item.lang, f'pr.{key}')} · {t(item.lang, f'prd.{key}')}",
        )

    @router.callback_query(F.data.regexp(r"^[pmstu]:"))
    async def handle_option(callback: CallbackQuery) -> None:
        parts = (callback.data or "").split(":", 2)
        if len(parts) != 3:
            await callback.answer()
            return
        kind, token, arg = parts
        item = await _get_item(callback, token)
        if item is None:
            return
        opts, lang = item.options, item.lang
        toast = ""
        if kind == "p" and arg in PRESETS:
            item.options = apply_preset(arg, opts)
            toast = t(lang, f"pr.{arg}")
        elif kind == "m":
            item.screen = arg
        elif kind == "s":
            field, _, value = arg.partition(":")
            if field not in PICK_FIELDS or value not in PICK_FIELDS[field]:
                await callback.answer()
                return
            auto = opts.auto_style and field in ("language", "aspect", "audio_mode")
            item.options = dataclasses.replace(opts, auto_style=auto, **{field: value})
            item.screen = "text" if field in TEXT_FIELDS else "more"
            toast = option_title(lang, field, value)
        elif kind == "t" and arg in TOGGLES:
            auto = opts.auto_style and arg in ("srt", "hook")
            item.options = dataclasses.replace(opts, auto_style=auto, **{arg: not getattr(opts, arg)})
        elif kind == "u" and arg in LANGS:
            item.lang = arg
            await db.set_ui_lang(item.user_id, arg)
            if menu is not None:
                chat = event_chat(callback)
                await menu.ensure(item.user_id, getattr(chat, "id", None), _chat_type(chat), lang=arg)
            item.screen = "more"
            toast = t(arg, "lang.saved")
        else:
            await callback.answer()
            return
        await callback.answer(toast)
        await _refresh(callback, token, item)

    @router.callback_query(F.data.startswith("x:"))
    async def handle_cancel(callback: CallbackQuery) -> None:
        token = (callback.data or "").split(":", 1)[1]
        item = await _get_item(callback, token)
        if item is None:
            return
        pending.pop(token, None)
        await callback.answer()
        if callback.message is not None:
            with contextlib.suppress(Exception):
                await callback.message.edit_text(t(item.lang, "cancelled"))  # type: ignore[union-attr]

    @router.callback_query(F.data.startswith("go:"))
    async def handle_go(callback: CallbackQuery) -> None:
        token = (callback.data or "").split(":", 1)[1]
        item = await _get_item(callback, token)
        if item is None or callback.message is None:
            return
        lang = item.lang

        if item.from_app:
            item.options = await _user_options(item.user_id)
        else:
            await db.save_user_prefs(item.user_id, item.options.to_json())
        if item.file_id is None:
            pending.pop(token, None)
            await callback.answer(t(lang, "saved"))
            text = f"{t(lang, 'saved')}\n\n{settings_block(item.options, lang, has_ai=has_ai)}"
            private = getattr(callback.message.chat, "type", None) == "private"
            if app is not None and private and await app.available():
                # An edited message can't bring a new Mini App button, and the old one shows the
                # settings from before: the panel makes way for a new message.
                with contextlib.suppress(Exception):
                    await answer_with_app(app, callback.message, callback.from_user, lang, text)
                    await callback.message.delete()  # type: ignore[union-attr]
                return
            with contextlib.suppress(Exception):
                await callback.message.edit_text(text, parse_mode="HTML")  # type: ignore[union-attr]
            return

        await _queue_panel(callback, item, token=token)

    async def _queue_panel(
        callback: CallbackQuery, item: PendingSelection, *,
        token: str | None = None, plan: CaptionPlan | None = None,
    ) -> None:
        assert callback.message is not None
        lang = item.lang
        if token is not None and pending.pop(token, None) is None:
            await callback.answer(t(lang, "err.expired"), show_alert=True)
            return
        result = await _enqueue(callback.from_user, item, callback.message.message_id, plan)
        if isinstance(result, str):
            if token is not None:
                pending[token] = item
            markup = reply_markup_of(result)
            if markup is not None or item.from_app:
                markup = await _limit_markup(result, item.chat_id, item.user_id, lang)
            if markup is None:
                await callback.answer(result, show_alert=True)
                return
            # Subscribe or buy: an alert can't hold buttons, so it comes as a message; the panel
            # stays, so the user can tap Start again after subscribing.
            await callback.answer()
            await callback.message.answer(result, reply_markup=markup)
            return
        job_id, position, note = result
        if plan is not None:
            drafts.pop((item.chat_id, item.user_id), None)
        await callback.answer(t(lang, "queued.toast"))
        with contextlib.suppress(Exception):
            await callback.message.edit_text(  # type: ignore[union-attr]
                t(lang, "queued", job_id=job_id, position=position, summary=summary(item.options, lang)) + note,
                parse_mode="HTML",
            )

    def _has_subtitles(job: Row) -> bool:
        """Its timed text and its upload are both still here, so the text can be corrected."""
        expired = (job["finished_at"] or 0) < time.time() - CAPTION_TTL_SEC
        needs_local_file = (job["file_size_bytes"] > settings.max_file_bytes
                            or str(job["file_id"]).startswith(APP_VIDEO))
        return bool(job["caption_plan"]) and not expired and (
            not needs_local_file or find_kept(settings.tmp_dir, job["file_unique_id"]) is not None)

    async def _editable_job(callback: CallbackQuery, job_id: int, lang: str) -> Row | None:
        job = await db.get_job_for_user(job_id, callback.from_user.id)
        msg = callback.message
        if job is None or not isinstance(msg, Message) or job["chat_id"] != msg.chat.id:
            await callback.answer(t(lang, "err.not_yours"), show_alert=True)
            return None
        if not _has_subtitles(job):
            await callback.answer(t(lang, "subedit.unavailable"), show_alert=True)
            return None
        return job

    @router.callback_query(F.data.startswith("subedit:"))
    async def open_subtitles(callback: CallbackQuery) -> None:
        user, msg = callback.from_user, callback.message
        lang = await _lang(user)
        raw = (callback.data or "").partition(":")[2]
        job_id = int(raw) if raw.isdecimal() and len(raw) <= 18 else 0
        job = await _editable_job(callback, job_id, lang)
        if job is None or not isinstance(msg, Message):
            return
        _prune_pending()
        key = (msg.chat.id, user.id)
        current = drafts.get(key)
        if current and current.busy:
            await callback.answer()
            return
        draft = SubtitleDraft(job["id"], CaptionPlan.from_json(job["caption_plan"]), lang)
        if current and current.job_id == draft.job_id:
            draft.changes = current.changes.copy()
            draft.page = current.page
        await callback.answer()
        text, markup = draft.panel()
        panel = await msg.reply(text, parse_mode="HTML", reply_markup=markup)
        draft.message_id = panel.message_id
        drafts[key] = draft

    def _same_edit(job: Row, lang: str) -> PendingSelection:
        return PendingSelection(
            user_id=job["user_id"], chat_id=job["chat_id"], file_id=job["file_id"],
            file_unique_id=job["file_unique_id"], file_size_bytes=job["file_size_bytes"],
            duration_sec=job["duration_sec"], created_at=time.monotonic(),
            options=EditOptions.from_json(job["options"]), lang=lang, media_kind=job["media_kind"],
        )

    async def _submit_subtitles(callback: CallbackQuery, draft: SubtitleDraft) -> None:
        job = await _editable_job(callback, draft.job_id, draft.lang)
        if job is not None:
            await _queue_panel(callback, _same_edit(job, draft.lang), plan=draft.corrected_plan())

    # The same, with the lines on the app's own screen instead of messages.
    async def subtitles_of(user: User, job_id: int) -> SubtitleDraft | None:
        job = await db.get_job_for_user(job_id, user.id)
        if job is None or not _has_subtitles(job):
            return None
        return SubtitleDraft(job["id"], CaptionPlan.from_json(job["caption_plan"]), await _lang(user))

    async def render_subtitles(bot: Bot, user: User, draft: SubtitleDraft) -> str | None:
        """None: the corrected video is in the queue. Otherwise why not ("" = nothing to say)."""
        job = await db.get_job_for_user(draft.job_id, user.id)
        if job is None or not draft.changes:
            return ""
        lang = draft.lang
        rejection, _credit = await _check_limits(user, lang)  # before anything appears in the chat
        if rejection:
            return rejection
        item = _same_edit(job, lang)
        item.chat_id = user.id
        status = await bot.send_message(user.id, t(lang, "queuing"))
        result = await _enqueue(user, item, status.message_id, draft.corrected_plan())
        if isinstance(result, str):
            await status.edit_text(result, reply_markup=reply_markup_of(result))
            return result
        number, position, note = result
        with contextlib.suppress(Exception):  # it is in the queue whatever this message says
            await status.edit_text(
                t(lang, "queued", job_id=number, position=position, summary=summary(item.options, lang)) + note,
                parse_mode="HTML",
            )
        return None

    if app is not None:
        app.has_subtitles, app.subtitles, app.render_subtitles = _has_subtitles, subtitles_of, render_subtitles

    @router.callback_query(F.data.startswith("sd:"))
    async def subtitle_action(callback: CallbackQuery) -> None:
        msg = callback.message
        if not isinstance(msg, Message):
            await callback.answer()
            return
        _prune_pending()
        key = (msg.chat.id, callback.from_user.id)
        draft = drafts.get(key)
        token, _, action = (callback.data or "")[3:].partition(":")
        if not draft or token != draft.token or msg.message_id != draft.message_id:
            await callback.answer(t(await _lang(callback.from_user), "subedit.expired"), show_alert=True)
            return
        if draft.busy:
            await callback.answer()
            return
        draft.updated = time.monotonic()
        draft.busy = True
        try:
            if action == "render" and draft.changes and draft.selected is None:
                await _submit_subtitles(callback, draft)
                return
            await callback.answer()
            if action == "cancel":
                drafts.pop(key, None)
                await msg.edit_text(t(draft.lang, "cancelled"))
                return
            updated = draft.next_panel()
            if updated.navigate(action):
                text, markup = updated.panel()
                await msg.edit_text(text, parse_mode="HTML", reply_markup=markup)
                if drafts.get(key) is draft:
                    drafts[key] = updated
        finally:
            draft.busy = False

    async def _awaiting_subtitle(message: Message) -> bool:
        if not message.from_user or not message.text or message.text.startswith("/"):
            return False
        draft = drafts.get((message.chat.id, message.from_user.id))
        if not draft or draft.selected is None or draft.busy:
            return False
        if message.reply_to_message:
            return message.reply_to_message.message_id == draft.message_id
        return message.chat.type == "private" and not find_link(message.text).any_url

    @router.message(_awaiting_subtitle)
    async def subtitle_text(message: Message) -> None:
        assert message.from_user and message.text
        key = (message.chat.id, message.from_user.id)
        draft = drafts.get(key)
        if not draft or time.monotonic() - draft.updated > PENDING_TTL_SEC:
            drafts.pop(key, None)
            await message.answer(t(await _lang(message.from_user), "subedit.expired"))
            return
        updated = draft.next_panel()
        if not updated.correct(message.text):
            await message.answer(t(draft.lang, "subedit.invalid", words=MAX_WORDS, chars=MAX_CHARS))
            return
        draft.busy = True
        try:
            text, markup = updated.panel()
            panel = await message.answer(text, parse_mode="HTML", reply_markup=markup)
            updated.message_id = panel.message_id
            if drafts.get(key) is draft:
                drafts[key] = updated
            with contextlib.suppress(Exception):
                await message.bot.edit_message_reply_markup(chat_id=message.chat.id, message_id=draft.message_id)
        finally:
            draft.busy = False

    return router


async def set_bot_commands(bot: Bot, user_commands: tuple[str, ...] = USER_COMMANDS) -> None:
    """Global menus by Telegram app language (Uzbek is the fallback).

    Users who picked a language with /language get their own chat menu (menu.py) instead.
    """
    for code in LANGS:
        commands = menu_commands(code, user_commands=user_commands)
        with contextlib.suppress(Exception):
            await bot.set_my_commands(commands, language_code=code)
            if code == "uz":
                await bot.set_my_commands(commands)


def check_ffmpeg(settings: Settings) -> list[str]:
    """Fail fast with a clear message if ffmpeg is missing or cannot burn subtitles.

    Also tries every optional audio clean-up filter once; the ones this FFmpeg build cannot
    run are skipped in renders. Returns a line per problem, for the admin alert.
    """
    try:
        out = subprocess.run(
            [settings.ffmpeg_bin, "-hide_banner", "-filters"], capture_output=True, text=True, timeout=15
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise SystemExit(f"FFmpeg not found ({settings.ffmpeg_bin}): {exc}") from exc
    if " ass " not in out:
        logger.error(
            "FFmpeg at %s has no libass ('ass' filter): subtitles cannot be burned. "
            "macOS: `brew install ffmpeg-full`; Linux: distro ffmpeg usually has it.",
            settings.ffmpeg_bin,
        )
    problems: list[str] = []
    if " ass " not in out:
        problems.append("ass (subtitles): missing, captions cannot be burned")
    version = ffmpeg_version(settings.ffmpeg_bin)
    results = probe_audio_filters(settings.ffmpeg_bin)
    bad = {name: res for name, res in results.items() if res != "ok"}
    logger.info("FFmpeg %s audio filters: %s", version,
                ", ".join(f"{n}={'ok' if r == 'ok' else 'OFF'}" for n, r in sorted(results.items())))
    for name, res in sorted(bad.items()):
        logger.warning("Audio filter %s is skipped (this FFmpeg cannot run it): %s", name, res)
        problems.append(f"{name}: skipped ({res[:200]})")
    if problems:
        problems.insert(0, f"FFmpeg {version}")
    return problems


def ffmpeg_problems(settings: Settings) -> str:
    """check_ffmpeg for a thread beside the running bot: what the admins should know, or ""."""
    try:
        problems = check_ffmpeg(settings)
    except SystemExit as exc:
        logger.error("%s", exc)
        return f"⚠️ FFmpeg ochilmadi, videolar montaj qilinmaydi: {exc}"
    except Exception:  # noqa: BLE001 - videos must not wait for a check that broke
        logger.warning("The FFmpeg check failed.", exc_info=True)
        return ""
    if not problems:
        return ""
    return ("⚠️ FFmpeg'ning ba'zi filtrlari bu kompyuterda ishlamaydi, videolar ularsiz montaj qilinadi:\n"
            + "\n".join(problems))


def ffmpeg_version(ffmpeg_bin: str) -> str:
    try:
        first = subprocess.run(
            [ffmpeg_bin, "-hide_banner", "-version"], capture_output=True, text=True, timeout=15
        ).stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        return "?"
    return first[0].replace("ffmpeg version ", "")[:80] if first else "?"


async def tell_crashed(
    bot: Bot, db: JobDatabase, job_id: int, user_id: int, chat_id: int, status_message_id: int | None
) -> None:
    """Tell a user that their video was dropped because it kept crashing the bot."""
    lang = norm_lang(await db.get_ui_lang(user_id))
    text = t(lang, "e.crashed", job_id=job_id)
    try:
        if status_message_id:
            await bot.edit_message_text(chat_id=chat_id, message_id=status_message_id, text=text, parse_mode="HTML")
        else:
            await bot.send_message(chat_id, text, parse_mode="HTML")
    except Exception:  # noqa: BLE001 - the message may be gone; never block startup on it
        logger.warning("Could not tell chat %d about crashed job #%d.", chat_id, job_id, exc_info=True)


def seconds_until_hour(hour: int, now: float | None = None) -> float:
    """Seconds from `now` until the next HH:00 on this machine's clock."""
    now = time.time() if now is None else now
    lt = time.localtime(now)
    target = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hour, 0, 0, 0, 0, -1))
    if target <= now:
        target = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday + 1, hour, 0, 0, 0, 0, -1))
    return max(1.0, target - now)


async def daily_summary(db: JobDatabase, notify, hour: int) -> None:  # type: ignore[no-untyped-def]
    """Once a day at STATS_DAILY_HOUR, send admins the last 24 hours of /stats."""
    while True:
        await asyncio.sleep(seconds_until_hour(hour))
        try:
            await notify(format_report(await collect(db, 1)), parse_mode="HTML")
            await db.prune_events()
        except Exception:  # noqa: BLE001
            logger.warning("Daily stats summary failed.", exc_info=True)
        await asyncio.sleep(60)


def describe_file_limit(settings: Settings) -> str:
    """One line for /version: how big a video the bot can take now, and through which server."""
    if settings.local_bot_api:
        return f"{settings.max_file_mb} MB gacha (mahalliy Bot API server)"
    return (
        f"{settings.max_file_mb} MB gacha (Telegram bulut serveri). 2 GB gacha ochish: my.telegram.org dagi "
        "ikkita kalitni /setkey TELEGRAM_API_ID va /setkey TELEGRAM_API_HASH bilan yuboring"
    )


ROOT = Path(__file__).resolve().parent
PROGRAM_RETRY_SEC = 600.0  # how often to look again for the Windows server program
PROGRAM_RETRY_TRIES = 144  # one day


async def start_local_server(early_logs: list[str]) -> object | None:
    """Start the local Bot API server here when run.py did not (an older run.py is running).

    Sets BOT_API_URL in this process's environment before the settings are read.
    """
    if os.environ.get(bot_api_server.STARTED_ENV) == "1":
        return None
    try:
        return await asyncio.to_thread(
            bot_api_server.start_if_configured, ROOT, os.environ, early_logs.append,
            download=bot_api_server.download_program,
        )
    except Exception as exc:  # noqa: BLE001 - the bot must start anyway
        early_logs.append(f"Local Bot API server: skipped ({exc}).")
        return None


async def program_download_loop(notify, worker, request_exit, *, every: float = PROGRAM_RETRY_SEC,
                                tries: int = PROGRAM_RETRY_TRIES, root: Path = ROOT,
                                supervised=is_supervised) -> bool:  # noqa: ANN001
    """Keep trying to download the Windows server program (GitHub may still be building it).

    Once it is there: restart through run.py after the current video (or ask for a restart).
    """
    for _ in range(tries):
        await asyncio.sleep(every)
        if not await asyncio.to_thread(bot_api_server.waiting_for_download, root):
            return False
        ok, message = await asyncio.to_thread(bot_api_server.download_program, root, logger.info)
        if not ok:
            logger.info("Local Bot API server program: %s", message)
            continue
        logger.info("Local Bot API server program downloaded: %s", message)
        if supervised():
            await notify("✅ Katta videolar (2 GB gacha) uchun server dasturi yuklab olindi. "
                         "Joriy video tugagach bot o'zi qayta yonadi.")
            while worker.busy:
                await asyncio.sleep(5)
            request_exit(EXIT_RESTART)
        else:
            await notify("✅ Katta videolar (2 GB gacha) uchun server dasturi yuklab olindi. "
                         "Botni qayta ishga tushiring (start.bat).")
        return True
    return False


HOME = Home(ROOT / "data")


async def reach_telegram(bot: Bot, *, sleep=asyncio.sleep) -> User:  # noqa: ANN001
    """The bot's own account. Waits as long as the internet or Telegram is away: at that moment a
    start must not fail (after /update a failed start would even go back to the old version)."""
    wait = 3.0
    while True:
        try:
            return await bot.get_me()
        except (TelegramNetworkError, TelegramServerError, TelegramRetryAfter) as exc:
            logger.warning("Telegram can't be reached yet (%s); trying again in %d s.", type(exc).__name__, wait)
        await sleep(wait)
        wait = min(wait * 2, 30.0)


async def main() -> int:
    """Run the bot; stop the local Bot API server it started (if any) on the way out."""
    early_logs: list[str] = []
    opened: list[JobDatabase] = []
    if problem := HOME.why_not():  # already running here, or moved to a server
        print(f"\n{problem}\n", file=sys.stderr)
        return 0
    server = await start_local_server(early_logs)
    try:
        return await _run(early_logs, opened)
    finally:
        for db in opened:  # still open when the start failed half-way; its thread would keep the process alive
            with contextlib.suppress(Exception):
                await db.close()
        if server is not None:
            await asyncio.to_thread(server.stop)


async def _run(early_logs: list[str], opened: list[JobDatabase]) -> int:
    """Initialize services, clean stale temp dirs, and run bot + worker.

    Returns the process exit code: 0, or EXIT_UPDATE / EXIT_RESTART for run.py to start it again.
    """
    started_at = time.time()
    settings = load_settings()
    setup_logging(settings)
    for line in early_logs:
        logger.info(line)
    # Before any connection: trust the PC's own certificates too (university/office networks).
    tls = setup_tls(data_dir=settings.db_path.parent)
    # Local Bot API server (videos up to 2 GB) when it is set up and answers, else the cloud API.
    telegram = await connect_telegram(settings)
    settings = telegram.settings
    probe = Bot(token=settings.bot_token, session=telegram.session)
    me = await reach_telegram(probe)
    if not await HOME.may_run(probe):
        print(f"\n{ELSEWHERE}\n", file=sys.stderr)
        await probe.session.close()
        return 0
    if telegram.session is None:
        await probe.session.close()
    cleanup_stale_tmp(settings.tmp_dir)

    db = JobDatabase(settings.db_path)
    opened.append(db)
    await db.connect()
    crashed = await db.fail_crash_looping_jobs()
    await db.recover_stale_processing_jobs()
    await db.prune_events()
    # settings.admin_ids is the one shared set of admin ids; usernames add to it when they write.
    admins = AdminRegistry(
        settings.admin_ids, settings.admin_usernames, db.pin_admin, await db.get_pinned_admins()
    )

    cleanup_stale_link_dirs(settings.tmp_dir)
    ai = AiRouter(settings.ai)
    editor = VideoEditor(settings=settings, ai=ai)

    bot = Bot(token=settings.bot_token, session=telegram.session)
    worker = JobWorker(bot=bot, db=db, editor=editor, settings=settings)
    for job_id, user_id, chat_id, status_message_id in crashed:
        await tell_crashed(bot, db, job_id, user_id, chat_id, status_message_id)

    dp = Dispatcher()
    pending: dict[str, PendingSelection] = {}
    async def notify_admins(text: str, parse_mode: str | None = None) -> bool:
        reached = False
        for admin_id in list(settings.admin_ids):  # a copy: admins can be added meanwhile
            with contextlib.suppress(Exception):
                await bot.send_message(admin_id, text[:4000], parse_mode=parse_mode)
                reached = True
        return reached

    ai.set_notifier(notify_admins)
    told = Told(HOME.folder / "told.json", env_file=ROOT / ".env")  # nothing is repeated at every start
    ai.is_new = told.is_new

    async def tell(key: str, text: str, days: float = 30.0) -> None:
        if settings.admin_ids and told.is_new(key, text, days) and not await notify_admins(text):
            told.forget(key)

    program_missing = await asyncio.to_thread(bot_api_server.waiting_for_download, ROOT)
    links = LinkDownloader(
        settings.links,
        tmp_dir=settings.tmp_dir,
        max_upload_bytes=settings.max_output_mb * 1024 * 1024,
        ffmpeg_bin=settings.ffmpeg_bin,
        ffprobe_bin=settings.ffprobe_bin,
        notify=notify_admins,
    )
    admin_menu = tuple(c for c in ADMIN_COMMANDS if c != "ytdlp" or settings.links.enabled)

    async def set_chat_menu(commands: list[BotCommand], scope: object) -> object:
        return await bot.set_my_commands(commands, scope=scope)  # type: ignore[arg-type]

    menu = CommandMenu(
        set_chat_menu, db.get_ui_lang, db.get_menu_sig, db.set_menu_sig,
        admin_ids=settings.admin_ids, admin_commands=admin_menu,
    )
    activity = ActivityMiddleware(db, admins, menu)
    dp.message.outer_middleware(activity)
    dp.callback_query.outer_middleware(activity)

    checker: SubscriptionChecker | None = None
    if settings.subscription.enabled:
        async def fetch_member(channel: str | int, user_id: int) -> tuple[str, bool | None]:
            member = await bot.get_chat_member(chat_id=channel, user_id=user_id)
            return str(getattr(member.status, "value", member.status)), getattr(member, "is_member", None)

        checker = SubscriptionChecker(
            settings.subscription, fetch_member, exempt_ids=settings.admin_ids, notify=notify_admins
        )
        # No middleware any more: the bot, /buy and bought videos work for everyone; only a
        # free video asks for the channel (create_router's _check_limits).
        dp.include_router(create_subscription_router(db, checker))

    exit_code = [0]

    def request_exit(code: int) -> None:
        """Stop polling soon (so Telegram gets the last update confirmed) and exit with `code`."""
        exit_code[0] = code
        loop = asyncio.get_running_loop()
        loop.call_later(1.5, lambda: asyncio.ensure_future(dp.stop_polling()))

    updater = Updater(Path(__file__).resolve().parent)
    dp.include_router(
        create_update_router(
            admin_ids=settings.admin_ids, updater=updater, worker=worker,
            request_exit=request_exit, started_at=started_at,
            file_limit=lambda: describe_file_limit(settings),
        )
    )
    dp.include_router(
        create_setkey_router(
            admin_ids=settings.admin_ids, worker=worker, request_exit=request_exit, lock=updater.lock,
        )
    )
    app = MiniApp(settings, db, has_ai=ai.has_any)
    # While the app is connected, commands and links lead to its screens; otherwise these say no.
    chat_first, chat_last = create_chat_routers(app)
    dp.include_router(chat_first)
    buttons = AppButtons(db)
    bot.session.middleware(buttons.middleware)
    if app.settings.enabled and app.settings.check:
        app_task = asyncio.ensure_future(app.check.live(wait=0.0))  # so the first /start has the button
        app_task.add_done_callback(lambda task: task.cancelled() or task.exception())
    # The admin commands and the app's admin section work on the same drafts (app_admin.py).
    casts, gifts = Broadcasts(db), Gifts(db, app=app)
    dp.include_router(
        create_retention_router(db=db, rs=settings.retention, admin_ids=settings.admin_ids, ai=ai, app=app, casts=casts)
    )
    # Before /script's router: the button's own text must not be taken for a topic.
    dp.include_router(create_miniapp_router(app=app, menu=menu))

    async def app_video(user_id: int, path: Path, seconds: float) -> dict:
        assert app.receive_video is not None
        return await app.receive_video(bot, user_id, path, seconds)

    camera = AppCamera(settings, data_dir=settings.db_path.parent, on_video=app_video)
    live_api = LiveApi(app=app, bot=bot, secret=settings.bot_token, menu=menu, progress=lambda: worker.progress,
                       reasons=lambda: worker.reasons, subscribed=checker.is_allowed if checker else None)
    live_api.admin = AdminApi(db=db, cfg=settings, bot=bot, gifts=gifts, casts=casts, ai=ai)
    camera.live(live_api)

    async def menu_button(address: str) -> None:
        """The button left of the text field opens the app, always with the address of this moment.
        One call for everybody; people without the live side keep Telegram's list of commands."""
        if not address:
            await bot.set_chat_menu_button(menu_button=MenuButtonCommands())
            return
        # The buttons in people's older messages get it too, while the menu button is being set.
        renew = asyncio.ensure_future(buttons.refresh(bot, address))
        renew.add_done_callback(lambda task: task.cancelled() or task.exception())
        for _ in range(30):  # right after the PC starts the internet may not be there yet
            if await app.available():
                with contextlib.suppress(Exception):
                    await bot.set_chat_menu_button(
                        menu_button=MenuButtonWebApp(text="Editor", web_app=WebAppInfo(url=app.live_url(address))))
                    return
            await asyncio.sleep(60)
        logger.warning("The menu button still opens the list of commands: the page or Telegram didn't answer.")

    # /server: the bot moves to an always-on server with everything it knows (server_move.py).
    handover = Handover(
        data_dir=HOME.folder, worker=worker, notify=notify_admins,
        jobs_left=partial(jobs_left, db), make_pack=partial(pack_for_move, settings),
        stop_polling=lambda: (setattr(camera.uploads, "closed", True), request_exit(0)),
    )
    camera.uploads.move = handover.handle
    dp.include_router(create_server_router(
        admin_ids=settings.admin_ids, handover=handover, address=lambda: camera.address))

    camera.on_address = menu_button
    worker.keep_output = lambda: bool(camera.address)
    worker.app_markup = lambda lang, job_id, private: after_video(app, lang, job_id, private=private)
    dp.include_router(create_camera_router(camera=camera, admin_ids=settings.admin_ids))
    app.upload_for = camera.info_for
    app.address = lambda: camera.app_address

    async def reply_with_app(message: Message, user: User, lang: str, text: str) -> None:
        await answer_with_app(app, message, user, lang, text, "bal")

    # Before the main router, so a finished payment is never taken for an ordinary message.
    dp.include_router(
        create_payments_router(db=db, ps=settings.payments, admin_ids=settings.admin_ids, reply=reply_with_app)
    )
    dp.include_router(create_bonus_router(db=db, admin_ids=settings.admin_ids, ai=ai, app=app, gifts=gifts))
    sync = DashboardSync(db, settings.admin_ids, lambda: worker.busy or worker.paused)
    dp.include_router(dashboard_router(db, settings.admin_ids, sync))
    dp.include_router(
        create_router(
            db=db, settings=settings, pending=pending, has_ai=ai.has_any, ai=ai, menu=menu, subscription=checker,
            app=app,
        )
    )
    # After the main router (commands, videos, subtitle fixes), before links: right after /script
    # the next text or voice message is the topic.
    async def prompter_alert(live: bool, error: str) -> None:
        await notify_admins(page_alert(settings.teleprompter.url, live, error))

    prompter = Teleprompter(settings.teleprompter, on_change=prompter_alert)
    prompter.upload_for = camera.info_for
    prompter.signed = lambda: True
    dp.include_router(
        create_script_router(
            db=db, ai=ai, ss=settings.scripts, admin_ids=settings.admin_ids, is_unlimited=settings.is_unlimited,
            subscription=checker, bot_api_url=settings.bot_api_url, bot_api_files_dir=settings.bot_api_files_dir,
            prompter=prompter, ffmpeg_bin=settings.ffmpeg_bin, app=app,
        )
    )
    if prompter.enabled and prompter.check is not None:
        # Look once now, so the first script after a start already gets the Mini App button.
        prompter_task = asyncio.ensure_future(prompter.check.live(wait=0.0))
        prompter_task.add_done_callback(lambda task: task.cancelled() or task.exception())
    if settings.links.enabled:
        # After the main router: commands and videos go there first; a link is never an edit job.
        dp.include_router(create_link_router(db=db, settings=settings, downloader=links))

        async def log_link(user_id: int, kind: str, detail: str | None = None) -> None:
            with contextlib.suppress(Exception):  # statistics must never break the bot
                await db.log_event(user_id, kind, detail)

        app.links = AppLinks(downloader=links, settings=settings, log=log_link, in_use=db.file_in_use)

    dp.include_router(chat_last)

    if app.settings.enabled:
        await camera.start()

    async def ffmpeg_first() -> None:
        """Videos wait until it is known which filters FFmpeg can run here; answers don't."""
        problems = await asyncio.to_thread(ffmpeg_problems, settings)
        if problems:
            await tell("ffmpeg", problems)
        await worker.run()

    async def start_checks() -> None:
        """What takes a while, or is only told to the admins: beside the running bot, one after another.
        On a PC that was just switched on these took minutes, and nobody got an answer until then."""
        async def menus() -> None:
            if await app.available():  # everything is inside the app: people's menu holds only the way in
                menu.user_commands = APP_COMMANDS
            await set_bot_commands(bot, menu.user_commands)

        async def notes() -> None:
            if tls.problems:
                await tell("tls", "⚠️ Sertifikat sozlamasi: " + "; ".join(tls.problems), 1)
            for i, note in enumerate(settings.ai.key_notes):
                await tell(f"key-note:{i}", "ℹ️ " + note)
            for i, note in enumerate(telegram.notes):
                lasting = note == settings.file_limit_note
                await tell(f"telegram:{i}", ("ℹ️ " if lasting else "⚠️ ") + note, 30 if lasting else 0)
            if program_missing:
                await tell("bot-api-program", (
                    "⏳ Katta videolar (2 GB gacha) uchun server dasturini hali yuklab bo'lmadi (GitHub uni "
                    "yig'ayotgan bo'lishi mumkin). Bot har 10 daqiqada qayta urinadi va tayyor bo'lgach o'zi "
                    f"qayta yonadi. Hozircha videolar {settings.max_file_mb} MB gacha."), 1)
            if app.settings.enabled and (note := camera.hint()):
                await notify_admins(note)
            if note := autostart_hint(HOME.folder):
                await notify_admins(note)

        async def channel() -> None:
            if checker is not None:
                await checker.verify_bot_access(me.id)

        async def words() -> None:
            await describe(bot)  # above the Start button, where the owner wrote nothing

        async def models() -> None:
            # Catch retired or misspelled models now instead of failing silently on every video.
            if ai.providers and settings.ai.check_models:
                await ai.verify_models()

        for check in (menus, notes, channel, words, models):
            try:
                await check()
            except Exception:  # noqa: BLE001 - a check must never stop the bot
                logger.warning("A check after the start failed (%s).", check.__name__, exc_info=True)

    worker_task = asyncio.create_task(ffmpeg_first(), name="job-worker")
    sync_task = asyncio.create_task(sync.run(), name="dashboard-sync")
    async def notify_with_app(text: str, parse_mode: str | None = None) -> None:
        """"Updated" comes with a fresh Mini App button: after a restart the old one is out of date."""
        for admin_id in list(settings.admin_ids):
            with contextlib.suppress(Exception):
                lang = norm_lang(await db.get_ui_lang(admin_id))
                markup = await app.keyboard(bot, SimpleNamespace(id=admin_id, username=None), lang)
                try:
                    await bot.send_message(admin_id, text[:4000], parse_mode=parse_mode, reply_markup=markup)
                except TelegramBadRequest:
                    await bot.send_message(admin_id, text[:4000], parse_mode=parse_mode)

    report_task = asyncio.create_task(report_last_run(notify_with_app, updater), name="update-report")
    daily_task = (
        asyncio.create_task(daily_summary(db, notify_admins, settings.stats_daily_hour), name="daily-stats")
        if 0 <= settings.stats_daily_hour <= 23
        else None
    )
    remind_task = (
        asyncio.create_task(reminder_loop(db, bot, settings.retention, app=app), name="reminders")
        if settings.retention.reminders
        else None
    )
    # /bonus messages a restart cut off; the list is taken before polling, so new ones are not in it.
    bonus_task = asyncio.create_task(
        resume_gifts(db, bot, await db.unsent_gift_batches(), app=app), name="bonus-messages")
    links_task = (
        asyncio.create_task(ytdlp_maintenance(links, notify_admins), name="ytdlp-check")
        if settings.links.enabled
        else None
    )
    program_task = (
        asyncio.create_task(program_download_loop(notify_admins, worker, request_exit), name="bot-api-program")
        if program_missing
        else None
    )
    if not settings.bot_api_url:
        logger.warning(
            "Cloud Bot API: Telegram limits bot downloads to %d MB. Set BOT_API_URL to a local "
            "Bot API server (see README) to accept files up to 2 GB.", settings.max_file_mb,
        )
    logger.info(
        "Bot polling started (AI providers: %s, transcribe=%s, ffmpeg=%s).",
        ", ".join(ai.providers) or "none", settings.transcribe_backend, settings.ffmpeg_bin,
    )

    async def leave_home() -> None:
        await notify_admins("🏠 Bot endi boshqa kompyuterda yoki serverda ishlaydi, shu nusxasi o'chdi.")
        request_exit(0)

    home_task = asyncio.create_task(HOME.watch(bot, leave_home), name="home-watch")
    checks_task = asyncio.create_task(start_checks(), name="start-checks")
    logger.info("Ready to answer %.1f s after the start.", time.time() - started_at)
    try:
        await dp.start_polling(bot, close_bot_session=False)  # closed below, after the last videos
        if handover.started:
            moved = await handover.run([home_task, checks_task, remind_task, bonus_task, daily_task, links_task, program_task, sync_task])
            exit_code[0] = 0 if moved else EXIT_RESTART
            if moved:
                with contextlib.suppress(OSError):
                    autostart.turn_off()
    finally:
        home_task.cancel()
        checks_task.cancel()
        logger.info("Shutting down bot and worker...")
        await camera.stop(restart=exit_code[0] != 0)
        if daily_task is not None:
            daily_task.cancel()
        if links_task is not None:
            links_task.cancel()
        if program_task is not None:
            program_task.cancel()
        if remind_task is not None:
            remind_task.cancel()
        report_task.cancel()
        bonus_task.cancel()
        sync_task.cancel()
        await asyncio.gather(sync_task, return_exceptions=True)
        worker.stop()
        try:
            await asyncio.wait_for(worker_task, timeout=15.0)
        except TimeoutError:
            worker_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await worker_task
        await db.close()
        await bot.session.close()
        logger.info("Shutdown complete.")
    return exit_code[0]


def run_main() -> int:
    try:
        return asyncio.run(main())
    except KeyboardInterrupt:
        return 130
    except BaseException:  # noqa: BLE001 - run.py shows it to the admins and starts the bot again
        traceback.print_exc()
        return 1


def leave(code: int) -> None:
    """End the process now. A thread that never finishes would otherwise keep a dead bot's process
    alive, and run.py starts the bot again only once the process has ended."""
    logging.shutdown()
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(Exception):
            stream.flush()
    os._exit(code)


if __name__ == "__main__":
    leave(run_main())
