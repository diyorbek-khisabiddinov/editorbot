"""Bringing people back: rare reminders, friend invites, admin broadcasts.

Telegram only lets a bot write to people who started it, and people who get messages they did
not want block the bot. So everything here is rare and easy to stop:

- Reminders (REMINDERS=1): one nudge to someone who opened the bot but never got a video
  edited, and a "got a new video?" note after REMINDER_IDLE_DAYS of silence, at most once every
  REMINDER_GAP_DAYS, never more than REMINDER_MAX in a row without an answer, only between
  REMINDER_HOURS (this PC's clock, or UTC+REMINDER_UTC_OFFSET when set). Every reminder has a "turn off" button; /notify switches
  them on and off. A user who blocked the bot is skipped until they write again.
- Invites: /invite gives a personal link. A user with no videos yet who comes by it gets REFERRAL_BONUS
  bonus videos at once; the inviter gets REFERRAL_BONUS too, after that friend's first finished
  video (so empty fake accounts earn nothing). Anyone who has never sent a video counts as new, also
  if they pressed /start long ago; each person accepts one invite, nobody can invite themselves
  or the friend who invited them, and one person holds at most
  REFERRAL_MAX_BONUS bonus videos. Bonus videos are used after the free daily videos, before
  videos bought with Stars, and come back if the edit fails or is cancelled. REFERRAL_BONUS=0
  turns bonuses off (the link still works).
- Admins: /broadcast sends a message in each user's interface language (after a preview and a confirm button),
  skipping people who turned reminders off or blocked the bot.
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import logging
import re
import secrets
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from aiogram import F, Router
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from ai_router import AiRouter
from ai_tasks import translate_broadcast
from db import JobDatabase
from i18n import LANG_NAMES, LANGS, guess_lang, norm_lang, t

logger = logging.getLogger(__name__)

DAY = 86400.0
OFF_CALLBACK = "rm:off"
INVITE_CALLBACK = "inv"
REEDIT_PREFIX = "re:"
REFERRAL_PREFIX = "r"
_REF_RE = re.compile(r"^r(\d{1,15})$")
SEND_PAUSE_SEC = 0.05  # pause after each reminder or broadcast message
AI_WAIT = 75.0  # seconds for a translation; the way from the Mini App to this PC closes after about 100
MIN_SEND_GAP_SEC = 0.045  # all retention messages together: at most ~22 a second (Telegram: ~30)


@dataclass(frozen=True)
class RetentionSettings:
    reminders: bool = True
    first_after_hours: float = 24.0  # nudge to someone who never got a video edited
    idle_days: float = 7.0  # "got a new video?" after this many quiet days
    max_idle_days: float = 90.0  # people quiet longer than this are left alone
    gap_days: float = 14.0  # at least this long between two reminders to one person
    max_unanswered: int = 3  # reminders in a row with no answer, then none more
    hours: tuple[int, int] = (10, 20)  # send only from..to (hours)
    utc_offset: float | None = None  # hours' clock: UTC+offset; None = this PC's own clock
    batch: int = 30  # reminders per hourly run at most
    referral_bonus: int = 3  # bonus videos for the inviter and for the friend who came (0 = off)
    max_bonus: int = 30  # one person holds at most this many bonus videos
    after_video_buttons: bool = True  # "🔁 Another style" / "👥 Share" under a finished video


def _flag(raw: str | None, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off")


def _num(env: Mapping[str, str], name: str, default: float) -> float:
    try:
        return float((env.get(name) or "").strip() or default)
    except ValueError:
        return default


def _hours(raw: str | None, default: tuple[int, int]) -> tuple[int, int]:
    match = re.match(r"^\s*(\d{1,2})\s*[-–]\s*(\d{1,2})\s*$", raw or "")
    if not match:
        return default
    start, end = int(match.group(1)), int(match.group(2))
    if not (0 <= start <= 23 and 1 <= end <= 24 and start < end):
        return default
    return start, end


def _offset(raw: str | None) -> float | None:
    try:
        value = float((raw or "").strip().replace("UTC", "").replace("+", "") or "x")
    except ValueError:
        return None
    return value if -12 <= value <= 14 else None


def parse_retention_settings(env: Mapping[str, str]) -> RetentionSettings:
    max_bonus = max(0, min(1000, int(_num(env, "REFERRAL_MAX_BONUS", 30))))
    bonus = max(0, min(max_bonus, int(_num(env, "REFERRAL_BONUS", 3))))
    return RetentionSettings(
        reminders=_flag(env.get("REMINDERS"), True),
        first_after_hours=max(1.0, _num(env, "REMINDER_FIRST_HOURS", 24)),
        idle_days=max(1.0, _num(env, "REMINDER_IDLE_DAYS", 7)),
        max_idle_days=max(2.0, _num(env, "REMINDER_MAX_IDLE_DAYS", 90)),
        gap_days=max(1.0, _num(env, "REMINDER_GAP_DAYS", 14)),
        max_unanswered=max(0, int(_num(env, "REMINDER_MAX", 3))),
        hours=_hours(env.get("REMINDER_HOURS"), (10, 20)),
        utc_offset=_offset(env.get("REMINDER_UTC_OFFSET")),
        batch=max(1, min(500, int(_num(env, "REMINDER_BATCH", 30)))),
        referral_bonus=bonus,
        max_bonus=max_bonus,
        after_video_buttons=_flag(env.get("AFTER_VIDEO_BUTTONS"), True),
    )


# --- Texts and buttons ---------------------------------------------------------------------

TIPS = ("tip.link", "tip.settings", "tip.round", "tip.reedit", "tip.invite")


def pick_tip(lang: str, user_id: int, count: int, bonus: int, now: float) -> str:
    """A different tip each time; the invite tip only when invites give a bonus."""
    tips = [k for k in TIPS if k != "tip.invite" or bonus > 0]
    key = tips[(user_id + count + int(now // DAY)) % len(tips)]
    return t(lang, key, bonus=bonus) if key == "tip.invite" else t(lang, key)


def share_text(rs: RetentionSettings, lang: str) -> str:
    """What the inviter sends to a friend, in the inviter's own bot language."""
    if rs.referral_bonus > 0:
        return t(lang, "inv.share", bonus=rs.referral_bonus)
    return t(lang, "inv.share_plain")


def invite_hint(rs: RetentionSettings, lang: str) -> str:
    """One line under "limit reached" messages: invite a friend, both get bonus videos."""
    return t(lang, "inv.hint", bonus=rs.referral_bonus) if rs.referral_bonus > 0 else ""


def reminder_text(lang: str, kind: str, tip: str | None = None) -> str:
    text = t(lang, "rm.first" if kind == "first" else "rm.idle")
    if tip and kind != "first":
        text += "\n\n" + t(lang, "rm.tip", tip=html.escape(tip))
    return text


def off_keyboard(lang: str, first: InlineKeyboardButton | None = None) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[*([[first]] if first is not None else []), [InlineKeyboardButton(text=t(lang, "rm.btn_off"), callback_data=OFF_CALLBACK)]]
    )


def after_video_keyboard(lang: str, job_id: int, *, editable: bool = False) -> InlineKeyboardMarkup:
    rows = []
    if editable:
        rows.append([InlineKeyboardButton(text=t(lang, "subedit.open"), callback_data=f"subedit:{job_id}")])
    rows.append([
        InlineKeyboardButton(text=t(lang, "btn.reedit"), callback_data=f"{REEDIT_PREFIX}{job_id}"),
        InlineKeyboardButton(text=t(lang, "btn.invite"), callback_data=INVITE_CALLBACK),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def invite_link(bot_username: str, user_id: int) -> str:
    return f"https://t.me/{bot_username}?start={REFERRAL_PREFIX}{user_id}"


def share_url(link: str, text: str) -> str:
    return f"https://t.me/share/url?url={quote(link, safe='')}&text={quote(text, safe='')}"


def parse_referral(payload: str | None) -> int | None:
    """The inviter's id from a /start payload such as 'r123456', else None."""
    match = _REF_RE.match((payload or "").strip())
    return int(match.group(1)) if match else None


def in_hours(hours: tuple[int, int], now: float | None = None, utc_offset: float | None = None) -> bool:
    ts = time.time() if now is None else now
    if utc_offset is None:
        hour = time.localtime(ts).tm_hour
    else:
        hour = time.gmtime(ts + utc_offset * 3600).tm_hour
    return hours[0] <= hour < hours[1]


async def user_lang(db: JobDatabase, user_id: int, telegram_code: str | None = None) -> str:
    return norm_lang(await db.get_ui_lang(user_id) or (guess_lang(telegram_code) if telegram_code else None))


# --- Sending -------------------------------------------------------------------------------

Send = Callable[[int], Awaitable[object]]
_send_locks: dict[int, asyncio.Lock] = {}
_last_send = [0.0]


async def _throttle(sleep) -> None:  # type: ignore[no-untyped-def]
    """Reminders, broadcasts and invite rewards share one pace, so together they stay under
    Telegram's limit even when a broadcast and the hourly reminder run overlap."""
    loop_id = id(asyncio.get_running_loop())
    lock = _send_locks.get(loop_id)
    if lock is None:
        _send_locks.clear()  # one event loop in the bot; tests start a new one each time
        lock = _send_locks[loop_id] = asyncio.Lock()
    async with lock:
        wait = _last_send[0] + MIN_SEND_GAP_SEC - time.monotonic()
        if wait > 0:
            await sleep(wait)
        _last_send[0] = time.monotonic()


async def deliver(db: JobDatabase, user_id: int, send: Send, *, sleep=asyncio.sleep) -> str:  # type: ignore[no-untyped-def]
    """Send one message. Returns 'ok', 'blocked' (user blocked the bot or deleted the account),
    'retry' (Telegram asked to slow down; already waited) or 'error'."""
    try:
        await _throttle(sleep)
        await send(user_id)
        return "ok"
    except TelegramForbiddenError:
        with contextlib.suppress(Exception):
            await db.mark_blocked(user_id)
        return "blocked"
    except TelegramRetryAfter as exc:
        await sleep(float(getattr(exc, "retry_after", 5) or 5) + 1)
        return "retry"
    except Exception as exc:  # noqa: BLE001 - chat not found, deactivated, network...
        if "chat not found" in str(exc).lower() or "deactivated" in str(exc).lower():
            with contextlib.suppress(Exception):
                await db.mark_blocked(user_id)
            return "blocked"
        logger.debug("Could not message user %s.", user_id, exc_info=True)
        return "error"


async def send_reminders(db: JobDatabase, bot, rs: RetentionSettings, *, now: float | None = None,  # type: ignore[no-untyped-def]
                         sleep=asyncio.sleep, check_hours: bool = True, app: Any = None) -> dict[str, int]:
    """One reminder run. Returns counts: sent, blocked, error."""
    now = time.time() if now is None else now
    counts = {"sent": 0, "blocked": 0, "error": 0}
    if not rs.reminders or rs.max_unanswered <= 0 or (
        check_hours and not in_hours(rs.hours, now, rs.utc_offset)
    ):
        return counts
    candidates = await db.reminder_candidates(
        now=now,
        first_after_sec=rs.first_after_hours * 3600,
        first_fresh_sec=max(14 * DAY, rs.first_after_hours * 3600 * 3),
        idle_sec=rs.idle_days * DAY,
        idle_max_sec=rs.max_idle_days * DAY,
        gap_sec=rs.gap_days * DAY,
        max_unanswered=rs.max_unanswered,
        limit=rs.batch,
    )
    for user_id, kind in candidates:
        lang = await user_lang(db, user_id)
        rows = await db.fetch_all("SELECT reminder_count FROM users WHERE user_id = ?;", (user_id,))
        count = int(rows[0]["reminder_count"] or 0) if rows else 0
        text = reminder_text(lang, kind, pick_tip(lang, user_id, count, rs.referral_bonus, now))

        button = await app.open_button(lang) if app is not None else None

        async def send(uid: int, text: str = text, lang: str = lang, button: Any = button) -> None:
            await bot.send_message(uid, text, parse_mode="HTML", reply_markup=off_keyboard(lang, button))

        result = await deliver(db, user_id, send, sleep=sleep)
        if result == "retry":
            break  # Telegram wants a pause: the rest wait for the next run
        if result == "ok":
            counts["sent"] += 1
            await db.log_event(user_id, "remind", kind, now)
        else:
            counts[result] += 1
        # Marked even when it failed, so one broken chat is not retried every hour.
        await db.mark_reminded(user_id, now)
        await sleep(SEND_PAUSE_SEC)
    if any(counts.values()):
        logger.info("Reminders: %s", counts)
    return counts


async def reminder_loop(db: JobDatabase, bot, rs: RetentionSettings, *, first_delay: float = 600.0,  # type: ignore[no-untyped-def]
                        every: float = 3600.0, app: Any = None) -> None:
    """Once an hour (first run 10 minutes after the start), send the reminders that are due."""
    await asyncio.sleep(first_delay)
    while True:
        try:
            await send_reminders(db, bot, rs, app=app)
        except Exception:  # noqa: BLE001 - reminders must never stop the bot
            logger.warning("Reminder run failed.", exc_info=True)
        await asyncio.sleep(every)


async def welcome_invited(db: JobDatabase, rs: RetentionSettings, user_id: int) -> int:
    """A new user who came by a friend's link: give them their bonus videos at once.

    Call only right after db.set_referrer() said yes (new user, once). Returns videos given.
    """
    if rs.referral_bonus <= 0:
        return 0
    rows = await db.fetch_all("SELECT referred_by FROM users WHERE user_id = ?;", (user_id,))
    inviter = rows[0]["referred_by"] if rows else None
    given, _total = await db.give_bonus_videos(user_id, rs.referral_bonus, cap=rs.max_bonus,
                                               reason="welcome", other_id=inviter)
    if given:
        await db.log_event(user_id, "ref_new_bonus", str(given))
    return given


async def reward_inviter(db: JobDatabase, bot, rs: RetentionSettings, user_id: int) -> int | None:  # type: ignore[no-untyped-def]
    """After a user's finished video: if a friend invited them, give the friend their bonus once."""
    if rs.referral_bonus <= 0:
        return None
    reward = await db.reward_referral(user_id, rs.referral_bonus, cap=rs.max_bonus)
    if reward is None:
        return None
    inviter, total, given = reward
    if given <= 0:
        return None  # already holds the most bonus videos allowed
    await db.log_event(inviter, "ref_bonus", str(given))
    lang = await user_lang(db, inviter)
    text = t(lang, "inv.reward", bonus=given, total=total)

    async def send(uid: int) -> None:
        await bot.send_message(uid, text, parse_mode="HTML")

    await deliver(db, inviter, send)
    return inviter


# --- Telegram handlers ---------------------------------------------------------------------

@dataclass
class PendingBroadcast:
    admin_id: int
    created: float
    texts: dict[str, str] = field(default_factory=dict)  # localized message or media caption
    from_chat_id: int | None = None  # or a message to copy (the one /broadcast replied to)
    message_id: int | None = None


_LANG_HEADER = re.compile(r"^(" + "|".join(LANGS) + r"):", re.MULTILINE | re.IGNORECASE)
_MANUAL_HELP = "Har bir til uchun alohida matn yozing:\n/broadcast uz: Salom!\nru: Привет!\nkk: Сәлем!\nen: Hello!"


async def broadcast_texts(text: str, ai: AiRouter | None) -> dict[str, str]:
    """Allow reviewed translations offline as well as a single AI-translated draft."""
    if _LANG_HEADER.match(text):
        parts = _LANG_HEADER.split(text)
        texts = {lang.lower(): body.strip() for lang, body in zip(parts[1::2], parts[2::2])}
        if len(parts) != 1 + 2 * len(LANGS) or not all(texts.get(lang) for lang in LANGS):
            raise ValueError(_MANUAL_HELP)
        return texts
    if ai is not None and ai.enabled("light"):
        try:
            translations = await translate_broadcast(ai, text)
        except Exception:
            logger.warning("Broadcast translation failed.", exc_info=True)
        else:
            if translations:
                return translations
    raise ValueError("Avtomatik tarjima tayyor bo‘lmadi. Qayta urining yoki barcha tillarni kiriting.\n\n"
                     + _MANUAL_HELP)


async def run_broadcast(db: JobDatabase, bot, item: PendingBroadcast, *, sleep=asyncio.sleep,  # type: ignore[no-untyped-def]
                        counts: dict[str, int] | None = None, targets: list[int] | None = None) -> dict[str, int]:
    """Send the broadcast to every target, slowly. Returns counts: sent, blocked, error
    (the caller's own dict, when given, so it can be watched meanwhile)."""
    counts = {} if counts is None else counts
    counts.update(sent=0, blocked=0, error=0)
    for user_id in await db.broadcast_targets() if targets is None else targets:
        lang = await user_lang(db, user_id)

        async def send(uid: int, lang: str = lang) -> None:
            markup = off_keyboard(lang)
            if item.message_id is not None and item.from_chat_id is not None:
                caption = {"caption": item.texts[lang]} if item.texts else {}
                await bot.copy_message(chat_id=uid, from_chat_id=item.from_chat_id,
                                       message_id=item.message_id, reply_markup=markup, **caption)
            else:
                await bot.send_message(uid, item.texts[lang], reply_markup=markup)

        result = await deliver(db, user_id, send, sleep=sleep)
        if result == "retry":  # waited as Telegram asked; one more try
            result = await deliver(db, user_id, send, sleep=sleep)
            result = "error" if result == "retry" else result
        counts["sent" if result == "ok" else result] += 1
        await sleep(SEND_PAUSE_SEC)
    logger.info("Broadcast by %s: %s", item.admin_id, counts)
    return counts


@dataclass
class Sending:
    """The broadcast that is going out now, or the last one that did."""
    token: str
    admin_id: int
    started: float
    state: str = "run"  # run | done | failed
    total: int = 0
    counts: dict[str, int] = field(default_factory=lambda: {"sent": 0, "blocked": 0, "error": 0})


class Broadcasts:
    """Messages to everyone that wait for an admin's yes, and the one being sent. /broadcast and the
    Mini App share this, so two never go out at once and one yes sends once."""

    KEEP_SEC = 1800.0

    def __init__(self, db: JobDatabase) -> None:
        self.db = db
        self.last: Sending | None = None
        self._drafts: dict[str, PendingBroadcast] = {}
        self._tasks: set[asyncio.Task] = set()

    @property
    def running(self) -> bool:
        return self.last is not None and self.last.state == "run"

    def hold(self, item: PendingBroadcast) -> str:
        """Keeps a checked message until the admin confirms it. Returns the name of this draft."""
        for key in [k for k, v in self._drafts.items() if item.created - v.created > self.KEEP_SEC]:
            del self._drafts[key]
        token = secrets.token_urlsafe(6)
        self._drafts[token] = item
        return token

    def draft(self, token: str) -> PendingBroadcast | None:
        item = self._drafts.get(token)
        return item if item is not None and time.time() - item.created <= self.KEEP_SEC else None

    def drop(self, token: str) -> None:
        self._drafts.pop(token, None)

    def start(self, bot, token: str, *, sleep=asyncio.sleep,  # type: ignore[no-untyped-def]
              on_end: Callable[[Sending], Awaitable[None]] | None = None) -> Sending | None:
        """Sends that draft in the background. None: there is no such draft, or another one is still going out."""
        if self.running or (item := self.draft(token)) is None:
            return None
        self.drop(token)
        now = self.last = Sending(token, item.admin_id, time.time())

        async def go() -> None:
            try:
                targets = await self.db.broadcast_targets()
                now.total = len(targets)
                # Written down first: after a restart in the middle the admin can be told (app_admin.py).
                await self.db.log_event(item.admin_id, "broadcast_on", str(now.total))
                await run_broadcast(self.db, bot, item, sleep=sleep, counts=now.counts, targets=targets)
                await self.db.log_event(item.admin_id, "broadcast", str(now.counts["sent"]))
                now.state = "done"
            except Exception:  # noqa: BLE001
                logger.warning("Broadcast failed.", exc_info=True)
                now.state = "failed"
            finally:
                if now.state == "run":  # cancelled: the bot is stopping
                    now.state = "failed"
            if on_end is not None:
                with contextlib.suppress(Exception):
                    await on_end(now)

        task = asyncio.create_task(go(), name="broadcast")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return now


def create_retention_router(*, db: JobDatabase, rs: RetentionSettings, admin_ids: set[int],
                            ai: AiRouter | None = None, app: Any = None, casts: Broadcasts | None = None) -> Router:
    """/invite, /notify, the "turn off reminders" button and the admin /broadcast."""
    router = Router()
    me: dict[str, str] = {}
    casts = casts or Broadcasts(db)

    async def bot_username(bot) -> str:  # type: ignore[no-untyped-def]
        if "username" not in me:
            me["username"] = str((await bot.get_me()).username or "")
        return me["username"]

    async def send_invite(bot, chat_id: int, user) -> None:  # type: ignore[no-untyped-def]
        lang = await user_lang(db, user.id, getattr(user, "language_code", None))
        link = invite_link(await bot_username(bot), user.id)
        if rs.referral_bonus > 0:
            joined, done = await db.referral_counts(user.id)
            text = t(lang, "inv.text", bonus=rs.referral_bonus, link=html.escape(link), joined=joined,
                     done=done, left=await db.get_bonus_videos(user.id))
        else:
            text = t(lang, "inv.plain", link=html.escape(link))
        markup = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text=t(lang, "inv.btn_share"), url=share_url(link, share_text(rs, lang)))
        ]])
        await bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=markup,
                               disable_web_page_preview=True)

    if app is not None:
        app.send_invite = send_invite  # the Mini App's invite button

    @router.message(Command("invite", "referral", "ref"))
    async def cmd_invite(message: Message) -> None:
        if message.from_user is None:
            return
        await send_invite(message.bot, message.chat.id, message.from_user)

    @router.callback_query(F.data == INVITE_CALLBACK)
    async def handle_invite(callback: CallbackQuery) -> None:
        await callback.answer()
        chat = getattr(callback.message, "chat", None)
        await send_invite(callback.bot, chat.id if chat else callback.from_user.id, callback.from_user)

    @router.message(Command("notify", "reminders"))
    async def cmd_notify(message: Message) -> None:
        user = message.from_user
        if user is None:
            return
        off = not await db.get_notify_off(user.id)
        await db.set_notify_off(user.id, off)
        await db.log_event(user.id, "notify", "off" if off else "on")
        lang = await user_lang(db, user.id, getattr(user, "language_code", None))
        await message.answer(t(lang, "rm.off" if off else "rm.on"))

    @router.callback_query(F.data == OFF_CALLBACK)
    async def handle_off(callback: CallbackQuery) -> None:
        user = callback.from_user
        await db.set_notify_off(user.id, True)
        await db.log_event(user.id, "notify", "off")
        lang = await user_lang(db, user.id, getattr(user, "language_code", None))
        await callback.answer(t(lang, "rm.off"), show_alert=False)
        msg = callback.message
        if isinstance(msg, Message):
            with contextlib.suppress(Exception):
                await msg.edit_reply_markup(reply_markup=None)
            with contextlib.suppress(Exception):
                await msg.answer(t(lang, "rm.off"))

    def is_admin(user) -> bool:  # type: ignore[no-untyped-def]
        if user is not None and user.id in admin_ids:
            return True
        logger.info("Ignored /broadcast from non-admin user %s.", getattr(user, "id", "?"))
        return False

    @router.message(Command("broadcast"))
    async def cmd_broadcast(message: Message) -> None:
        """Prepare every language before offering the admin a confirmation button."""
        if not is_admin(message.from_user):
            return
        now = time.time()
        parts = (message.text or "").split(maxsplit=1)
        arg = parts[1].strip() if len(parts) > 1 else ""
        replied = message.reply_to_message
        media = replied is not None and not replied.text
        text = arg or ((replied.text or replied.caption or "").strip() if replied else "")
        if not text and not media:
            await message.answer(
                "📣 /broadcast update — tayyor yangilanish e’loni.\n"
                "/broadcast matn — AI matnni to‘rt tilga tarjima qiladi.\n"
                "Matn, rasm yoki videoga javoban /broadcast yozing. Media izohi ham tarjima qilinadi.\n\n"
                + _MANUAL_HELP + "\n\nAvval tarjimalarni ko‘rib, keyin tasdiqlaysiz."
            )
            return
        item = PendingBroadcast(message.from_user.id, now)
        if media:
            item.from_chat_id = message.chat.id
            item.message_id = replied.message_id
        if arg == "update":
            item.texts = {lang: t(lang, "broadcast.update") for lang in LANGS}
        elif text:
            try:
                item.texts = await broadcast_texts(text, ai)
            except ValueError as exc:
                await message.answer(f"⚠️ {exc}")
                return
        limit = 1024 if media else 4000
        preview = ""
        if item.texts:
            for lang in LANGS:
                body = item.texts[lang]
                if len(body) > limit:
                    await message.answer(f"⚠️ {LANG_NAMES[lang]} matnini {limit} belgigacha qisqartiring.")
                    return
                preview += f"<b>{LANG_NAMES[lang]}</b>\n{html.escape(body)}\n\n"
            # Long translations may not all fit alongside the confirmation buttons.
            if len(preview) > 3800:
                for lang in LANGS:
                    await message.answer(f"{LANG_NAMES[lang]}\n{item.texts[lang]}")
                preview = ""
        if media:
            preview += "📎 Javob berilgan media ham yuboriladi.\n\n"
        n = len(await db.broadcast_targets())
        token = casts.hold(item)
        await message.answer(
            f"📣 Xabar <b>{n}</b> ta foydalanuvchiga boradi.\n\n{preview}"
            "Har kim o‘zi tanlagan tilda oladi. Til tanlanmagan bo‘lsa, o‘zbekcha yuboriladi.\n"
            "Har xabar ostida «🔕 Eslatmalarni o‘chirish» tugmasi bo‘ladi.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text=f"✅ {n} kishiga yuborish", callback_data=f"bc:go:{token}"),
                InlineKeyboardButton(text="❌ Bekor", callback_data=f"bc:no:{token}"),
            ]]),
        )

    @router.callback_query(F.data.startswith("bc:"))
    async def handle_broadcast(callback: CallbackQuery) -> None:
        if callback.from_user.id not in admin_ids:
            await callback.answer()
            return
        _, action, token = ((callback.data or "") + "::").split(":")[:3]
        msg = callback.message if isinstance(callback.message, Message) else None
        if casts.draft(token) is None:
            await callback.answer("Eskirgan. /broadcast ni qayta yuboring.", show_alert=True)
            return
        if action != "go":
            casts.drop(token)
            await callback.answer("Bekor qilindi")
            if msg:
                with contextlib.suppress(Exception):
                    await msg.edit_text("❌ Xabar yuborilmadi.")
            return
        bot = callback.bot
        admin_chat = msg.chat.id if msg else callback.from_user.id

        async def report(done: Sending) -> None:
            counts = done.counts
            await bot.send_message(admin_chat, (
                f"📣 Tayyor: ✅ {counts['sent']} yuborildi · 🚫 {counts['blocked']} botni bloklagan"
                f" · ⚠️ {counts['error']} xato") if done.state == "done"
                else "⚠️ Xabar yuborish to'xtadi, bot.log'ni ko'ring.")

        if casts.start(bot, token, on_end=report) is None:  # the draft stays: they can press again once the first one ends
            await callback.answer("Oldingi xabar hali yuborilyapti. U tugagach bosing.", show_alert=True)
            return
        await callback.answer("Yuborilyapti…")
        if msg:
            with contextlib.suppress(Exception):
                await msg.edit_text("📣 Yuborilyapti… Tugagach natijani yozaman.")

    return router
