"""Admin command /bonus: give bonus videos to people and tell them why they got them.

    /bonus @ali 5 Konkursda g'olib bo'ldingiz
    /bonus @ali @vali 123456789 3 Botni sinab ko'rganingiz uchun
    /bonus hammaga 1 Yangi yil bilan!

- Admins only; silent to everyone else (like /stats).
- First a preview: who was found, how many videos, the message itself. Nothing is given before
  the admin presses the button, and one preview gives once, however often it is pressed.
- A @username can move to another account, so Telegram is asked who holds it now.
- The message comes in each person's bot language. The reason is translated with AI when somebody
  uses another language than Uzbek; without AI it goes as the admin wrote it.
- The videos are on the balance even if the message cannot be delivered (the person blocked the
  bot); the admin gets a list of those people. Messages cut off by a restart go out after it.
- These videos are kept apart from invite bonuses: /invites does not count them and they do not
  use up REFERRAL_MAX_BONUS.
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import logging
import re
import secrets
import time
from dataclasses import dataclass
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from ai_router import AiRouter
from ai_tasks import translate_broadcast
from db import JobDatabase
from i18n import LANG_NAMES, LANGS, t
from retention import AI_WAIT, SEND_PAUSE_SEC, deliver, user_lang

logger = logging.getLogger(__name__)

PREFIX = "gb:"
MAX_VIDEOS = 100  # per person in one command: a typing mistake must not give thousands
MAX_TARGETS = 20  # people named in one command; more = "hammaga"
MAX_REASON = 300
MAX_TRANSLATED = 450
MAX_NAMED_IN_REPORT = 20
PREVIEW_TTL_SEC = 1800.0
EVERYONE = frozenset({"hammaga", "hamma", "barchaga", "all"})

USAGE = (
    "🎁 <b>/bonus</b>: odamga bonus video berish. Bot unga nechta va nima uchun olganini yozadi.\n\n"
    "<code>/bonus @ali 5 Konkursda g'olib bo'ldingiz</code>\n"
    "<code>/bonus @ali @vali 3 Botni sinab ko'rganingiz uchun</code>\n"
    "<code>/bonus hammaga 1 Yangi yil bilan!</code>\n\n"
    "Tartibi: kimga, nechta, nima uchun. Username yo'q bo'lsa, /users dagi raqamni (id) yozing.\n"
    "Avval ko'rsataman, siz tasdiqlagach beriladi."
)

_COUNT = re.compile(r"^\+?(\d{1,4})(?:ta)?$", re.IGNORECASE)
_USER_ID = re.compile(r"^\d{5,15}$")
_USERNAME = re.compile(r"^@?[A-Za-z][A-Za-z0-9_]{2,31}$")


@dataclass(frozen=True)
class BonusRequest:
    everyone: bool
    targets: tuple[str, ...]  # "ali" (a username) or "123456789" (a user id)
    videos: int
    reason: str


@dataclass
class GiftPlan:
    """A /bonus that was worked out but not given: what the admin sees before saying yes."""
    videos: int
    ids: list[int]
    people: list  # their rows, when they were named
    problems: list[tuple[str, str]]  # (whom the admin named, why that person is not in it)
    langs: dict[int, str]  # user id -> bot language
    reasons: dict[str, str]  # language -> the reason in it
    untranslated: bool  # the reason goes as the admin wrote it, though some speak another language

    @property
    def used(self) -> list[str]:
        """The languages of these people, in the bot's order."""
        return [lang for lang in LANGS if lang in self.langs.values()]

    def text(self, lang: str) -> str:
        """The message as it will come, in one of those languages."""
        total = int(self.people[0]["bonus_videos"] or 0) + self.videos if self.people else "…"
        return gift_text(lang, self.videos, self.reasons[lang], total)


@dataclass
class PendingGift:
    created: float
    admin_id: int
    videos: int
    reasons: dict[int, str]  # user id -> the reason in that person's language


def parse_bonus(args: str) -> BonusRequest:
    """'@ali @vali 5 sabab' -> who, how many, why. Raises ValueError with what to fix, in Uzbek."""
    targets: list[str] = []
    everyone = False
    for word in re.finditer(r"[^\s,;]+", args):
        token = word.group(0)
        count = _COUNT.match(token)
        if count is None:
            if token.lower() in EVERYONE:
                everyone = True
            elif _USER_ID.match(token) or _USERNAME.match(token):
                name = token.lstrip("@").lower()
                if name not in targets:
                    targets.append(name)
            else:
                raise ValueError(f"«{token[:40]}» username yoki id emas.")
            continue
        videos = int(count.group(1))
        # "5 ta konkurs uchun": the "ta" belongs to the number.
        reason = re.sub(r"^ta\s+", "", args[word.end():].strip(), flags=re.IGNORECASE)
        if not targets and not everyone:
            raise ValueError("Kimga berishni yozing: @username, id yoki hammaga.")
        if everyone and targets:
            raise ValueError("Yo hammaga, yo ayrim odamlarga: ikkalasi birga bo'lmaydi.")
        if len(targets) > MAX_TARGETS:
            raise ValueError(f"Bir buyruqda ko'pi bilan {MAX_TARGETS} ta odam yoziladi.")
        if not 1 <= videos <= MAX_VIDEOS:
            raise ValueError(f"Bir odamga bir martada 1 tadan {MAX_VIDEOS} tagacha video beriladi.")
        if not reason:
            raise ValueError("Nima uchun berayotganingizni ham yozing, odam shuni o'qiydi.")
        if len(reason) > MAX_REASON:
            raise ValueError(f"Sababni {MAX_REASON} belgigacha qisqartiring (hozir {len(reason)}).")
        return BonusRequest(everyone, tuple(targets), videos, reason)
    raise ValueError("Nechta video berishni yozing.")


def who(row) -> str:  # type: ignore[no-untyped-def]
    """'@ali · 123' or 'Ali V · 123' for the admin, HTML-escaped."""
    name = " ".join(str(x) for x in (row["first_name"], row["last_name"]) if x)[:40]
    label = f"@{row['username']}" if row["username"] else name
    uid = int(row["user_id"])
    return f"{html.escape(label)} · <code>{uid}</code>" if label else f"<code>{uid}</code>"


_FIELDS = "SELECT user_id, username, first_name, last_name, bonus_videos, blocked_at FROM users "


async def find_user(db: JobDatabase, bot, target: str):  # type: ignore[no-untyped-def]
    """The one person behind a username or an id, or None with the reason: (row, problem)."""
    by_id = target.isdigit()
    sql = _FIELDS + ("WHERE user_id = ?;" if by_id else "WHERE username = ? COLLATE NOCASE;")
    param = int(target) if by_id else target
    known = await db.fetch_all(sql, (param,))
    if not known:
        return None, "botga yozmagan" if by_id else "botda bunday username yo'q"
    for row in known:
        # The stored name is from the last time they wrote: it may belong to somebody else by now.
        try:
            chat = await bot.get_chat(int(row["user_id"]))
        except Exception:  # noqa: BLE001 - blocked the bot, deleted account, network
            logger.debug("Could not refresh the name of user %s.", row["user_id"], exc_info=True)
            continue
        await db.set_user_profile(
            int(row["user_id"]), username=getattr(chat, "username", None),
            first_name=getattr(chat, "first_name", None), last_name=getattr(chat, "last_name", None),
        )
    found = await db.fetch_all(sql, (param,))
    if len(found) == 1:
        return found[0], ""
    if found:
        ids = ", ".join(str(int(r["user_id"])) for r in found)
        return None, f"bu username bir nechta odamda yozilgan, id bilan yozing: {ids}"
    return None, "username'ini o'zgartirgan, /users dan id sini oling"


def gift_text(lang: str, videos: int, reason: str, total: int | str) -> str:
    return t(lang, "bonus.gift", videos=videos, reason=html.escape(reason, quote=False), total=total)


async def reason_by_lang(reason: str, langs: set[str], ai: AiRouter | None) -> tuple[dict[str, str], bool]:
    """The reason for each language, and True if it could not be translated though it should be."""
    same = {lang: reason for lang in LANGS}
    if langs <= {"uz"}:
        return same, False
    if ai is not None and ai.enabled("light"):
        try:
            translated = await asyncio.wait_for(translate_broadcast(ai, reason), AI_WAIT)
        except Exception:  # noqa: BLE001 - the gift goes out without a translation
            logger.warning("Could not translate the bonus reason.", exc_info=True)
        else:
            if translated and all(len(text) <= MAX_TRANSLATED for text in translated.values()):
                return translated, False
    return same, True


async def send_gift_messages(db: JobDatabase, bot, batch: str, *, sleep=asyncio.sleep, app: Any = None) -> None:  # type: ignore[no-untyped-def]
    """Tell everyone in a batch who has not been told yet, slowly, each in their own language."""
    for row in await db.gift_rows(batch):
        if row["status"] != "pending":
            continue
        user_id = int(row["user_id"])
        lang = await user_lang(db, user_id)
        text = gift_text(lang, int(row["videos"]), str(row["reason"]), await db.get_bonus_videos(user_id))
        button = await app.open_button(lang) if app is not None else None
        extra = {"reply_markup": InlineKeyboardMarkup(inline_keyboard=[[button]])} if button is not None else {}

        async def send(uid: int, text: str = text, extra: dict = extra) -> None:
            await bot.send_message(uid, text, parse_mode="HTML", **extra)

        result = await deliver(db, user_id, send, sleep=sleep)
        if result == "retry":  # waited as Telegram asked; one more try
            result = await deliver(db, user_id, send, sleep=sleep)
        await db.set_gift_status(int(row["id"]), "error" if result == "retry" else result)
        await sleep(SEND_PAUSE_SEC)


def gift_report(rows: list) -> str:
    """What happened, for the admin: how many got the videos, whom the message did not reach."""
    by_status: dict[str, list] = {"ok": [], "blocked": [], "error": []}
    for row in rows:
        by_status.get(str(row["status"]), by_status["error"]).append(row)
    lines = [f"🎁 Tayyor: {len(rows)} kishiga {int(rows[0]['videos'])} tadan bonus video berildi.",
             f"✉️ Xabar bordi: {len(by_status['ok'])}"]
    for status, title in (("blocked", "🚫 Botni bloklagan, xabar bormadi"),
                          ("error", "⚠️ Xatolik, xabar bormadi")):
        missed = by_status[status]
        if not missed:
            continue
        lines.append(f"{title}: {len(missed)}")
        lines += [f"• {who(r)}" for r in missed[:MAX_NAMED_IN_REPORT]]
        if len(missed) > MAX_NAMED_IN_REPORT:
            lines.append(f"• va yana {len(missed) - MAX_NAMED_IN_REPORT} kishi")
    if by_status["blocked"] or by_status["error"]:
        lines.append("Ularning bonusi ham balansida turibdi, botga qaytsa ishlatadi.")
    return "\n".join(lines)


async def finish_gifts(db: JobDatabase, bot, batch: str, admin_chat: int | None, *, sleep=asyncio.sleep, app: Any = None) -> None:  # type: ignore[no-untyped-def]
    """Send the messages of a batch and report to the admin (None: they watch it in the Mini App)."""
    try:
        await send_gift_messages(db, bot, batch, sleep=sleep, app=app)
        text = gift_report(await db.gift_rows(batch))
    except Exception:  # noqa: BLE001
        logger.warning("Bonus messages of batch %s stopped.", batch, exc_info=True)
        text = "⚠️ Bonus berildi, lekin xabarlarni yuborish to'xtab qoldi. Bot qayta yongach davom etadi."
    if admin_chat is not None:
        with contextlib.suppress(Exception):
            await bot.send_message(admin_chat, text, parse_mode="HTML")


async def resume_gifts(db: JobDatabase, bot, batches: list[str], *, sleep=asyncio.sleep, app: Any = None) -> None:  # type: ignore[no-untyped-def]
    """After a restart: messages that were not sent before it (the videos were already given)."""
    for batch in batches:
        rows = await db.gift_rows(batch)
        if rows:
            await finish_gifts(db, bot, batch, int(rows[0]["admin_id"]), sleep=sleep, app=app)


async def plan_gift(db: JobDatabase, bot, ai: AiRouter | None, req: BonusRequest) -> GiftPlan:  # type: ignore[no-untyped-def]
    """Who would get it and what they would read. Gives nothing."""
    people: list = []
    problems: list[tuple[str, str]] = []
    if req.everyone:
        ids = await db.bonus_targets()
    else:
        for target in req.targets:
            row, problem = await find_user(db, bot, target)
            if row is None:
                problems.append((target if target.isdigit() else "@" + target, problem))
            elif all(int(row["user_id"]) != int(p["user_id"]) for p in people):
                people.append(row)
        ids = [int(p["user_id"]) for p in people]
    langs = {uid: await user_lang(db, uid) for uid in ids}
    reasons, untranslated = await reason_by_lang(req.reason, set(langs.values()), ai) if ids else ({}, False)
    return GiftPlan(req.videos, ids, people, problems, langs, reasons, untranslated)


class Gifts:
    """Bonuses that wait for an admin's yes. /bonus and the Mini App share this: a yes gives once."""

    def __init__(self, db: JobDatabase, *, app: Any = None) -> None:
        self.db, self.app = db, app
        self.tasks: set[asyncio.Task] = set()
        self._pending: dict[str, PendingGift] = {}

    def hold(self, plan: GiftPlan, admin_id: int) -> str:
        now = time.time()
        for key in [k for k, v in self._pending.items() if now - v.created > PREVIEW_TTL_SEC]:
            del self._pending[key]
        token = secrets.token_urlsafe(6)
        self._pending[token] = PendingGift(now, admin_id, plan.videos,
                                           {uid: plan.reasons[lang] for uid, lang in plan.langs.items()})
        return token

    def waits_for(self, token: str) -> int | None:
        """The admin who worked this bonus out, while it is still waiting."""
        item = self._pending.get(token)
        return item.admin_id if item is not None else None

    def take(self, token: str) -> PendingGift | None:
        """The waiting bonus, which is then no longer waiting: a double press finds nothing."""
        item = self._pending.pop(token, None)
        return item if item is not None and time.time() - item.created <= PREVIEW_TTL_SEC else None

    async def give(self, token: str, item: PendingGift, admin_id: int) -> int:
        """Puts the videos on the balances. When that fails nothing was given and the bonus waits again."""
        try:
            n = await self.db.give_gifts(token, admin_id, item.videos, item.reasons)
        except Exception:
            self._pending[token] = item
            raise
        logger.info("Bonus by %s: %d videos to %d users (batch %s).", admin_id, item.videos, n, token)
        return n

    def tell(self, bot, token: str, report_to: int | None) -> None:  # type: ignore[no-untyped-def]
        """Sends the messages in the background; `report_to`: the chat that is told how it went."""
        task = asyncio.create_task(finish_gifts(self.db, bot, token, report_to, app=self.app), name="bonus-messages")
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)


def create_bonus_router(*, db: JobDatabase, admin_ids: set[int], ai: AiRouter | None = None, app: Any = None,
                        gifts: Gifts | None = None) -> Router:
    router = Router()
    gifts = gifts or Gifts(db, app=app)
    router.bonus_tasks = gifts.tasks  # type: ignore[attr-defined]  # for tests

    @router.message(Command("bonus"))
    async def cmd_bonus(message: Message) -> None:
        user = message.from_user
        if user is None or user.id not in admin_ids:
            logger.info("Ignored /bonus from non-admin user %s.", getattr(user, "id", "?"))
            return
        parts = (message.text or "").split(maxsplit=1)
        if len(parts) < 2:
            await message.answer(USAGE, parse_mode="HTML")
            return
        try:
            req = parse_bonus(parts[1])
        except ValueError as exc:
            await message.answer(f"⚠️ {html.escape(str(exc))}\n\n{USAGE}", parse_mode="HTML")
            return

        plan = await plan_gift(db, message.bot, ai, req)
        people = plan.people
        problems = [f"❓ {html.escape(shown)}: {html.escape(problem)}" for shown, problem in plan.problems]
        if not plan.ids:
            await message.answer("\n".join(["Hech kim topilmadi, bonus berilmadi.", *problems]), parse_mode="HTML")
            return

        n = len(plan.ids)
        head = f"🎁 <b>{n} kishiga {req.videos} tadan bonus video</b>"
        lines = [head + (f" (jami {n * req.videos} ta)" if n > 1 else "")]
        for i, p in enumerate(people, 1):
            have = int(p["bonus_videos"] or 0)
            lines.append(f"{i}. {who(p)}: {have} → {have + req.videos}"
                         + (" · 🚫 botni bloklagan, xabar bormaydi" if p["blocked_at"] is not None else ""))
        if req.everyone:
            lines.append("Botni bloklaganlardan tashqari hamma.")
        lines += problems
        first = plan.langs[plan.ids[0]] if people else plan.used[0]
        lines += ["", "Xabar shunday boradi:", f"<blockquote>{plan.text(first)}</blockquote>"]
        if plan.untranslated:
            lines.append("⚠️ Sababni tarjima qilib bo'lmadi, hammaga siz yozgandek boradi.")
        elif len(plan.used) > 1:
            lines.append("Boshqa tildagilar uchun sabab:")
            lines += [f"{LANG_NAMES[lang]}: {html.escape(plan.reasons[lang], quote=False)}" for lang in plan.used if lang != first]

        token = gifts.hold(plan, user.id)
        await message.answer("\n".join(lines), parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text=f"✅ {n} kishiga berish", callback_data=f"{PREFIX}go:{token}"),
            InlineKeyboardButton(text="❌ Bekor", callback_data=f"{PREFIX}no:{token}"),
        ]]))

    @router.callback_query(F.data.startswith(PREFIX))
    async def handle_bonus(callback: CallbackQuery) -> None:
        if callback.from_user.id not in admin_ids:
            await callback.answer()
            return
        _, action, token = ((callback.data or "") + "::").split(":")[:3]
        item = gifts.take(token)  # before anything is awaited: a double press finds nothing
        msg = callback.message

        async def edit(text: str) -> None:
            with contextlib.suppress(Exception):
                await msg.edit_text(text, parse_mode="HTML")  # type: ignore[union-attr]

        if item is None:
            given = bool(token) and bool(await db.gift_rows(token))
            await callback.answer("Bu bonus allaqachon berilgan." if given
                                  else "Eskirgan, hech narsa berilmadi. /bonus ni qayta yuboring.", show_alert=True)
            return
        if action != "go":
            await callback.answer("Bekor qilindi")
            await edit("❌ Bonus berilmadi.")
            return
        try:
            n = await gifts.give(token, item, callback.from_user.id)
        except Exception:  # noqa: BLE001 - nothing was given: the button still works
            logger.warning("Could not give bonus videos.", exc_info=True)
            await callback.answer("Xatolik, bonus berilmadi. Yana bosib ko'ring.", show_alert=True)
            return
        # The messages must go out even if this answer fails (e.g. a press that waited too long).
        chat = getattr(msg, "chat", None)
        gifts.tell(callback.bot, token, chat.id if chat else callback.from_user.id)
        with contextlib.suppress(Exception):
            await callback.answer("Berildi ✅")
        await edit(f"🎁 {n} kishiga {item.videos} tadan bonus video berildi. Xabarlar yuborilyapti, natijani yozaman.")

    return router
