"""Video packs paid with Telegram Stars (currency XTR).

Telegram allows bots to sell digital goods only for Stars: no payment provider, an empty
provider token, currency "XTR" (https://core.telegram.org/bots/payments-stars).

- /buy shows the packs; a button sends an invoice for that pack.
- pre_checkout_query is answered at once (Telegram waits at most 10 seconds): the pack and
  the price must match the packs set now, else the payment is refused.
- Videos are given only after `successful_payment`, once per telegram_payment_charge_id
  (stored in the `payments` table; it is what a refund needs).
- Bought videos are used only when the free hourly/daily limit is reached. A failed or
  cancelled edit gives its video back (db.py).
- /terms, /support and /paysupport answer as Telegram requires for bots that take payments.
- Admins: /payments (totals and the last payments, or one user's) and /refund <charge id>.

Settings (.env): PAYMENTS=0 turns it off; STARS_PACKS="4:100,12:250,30:500" is
"videos:stars" per pack; PAY_SUPPORT=@username is who /paysupport points to.
"""

from __future__ import annotations

import contextlib
import html
import logging
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
)

from db import JobDatabase
from i18n import guess_lang, norm_lang, t

logger = logging.getLogger(__name__)

CURRENCY = "XTR"
BUY_PREFIX = "buy:"
BUY_MENU_CALLBACK = "buy"
PAYLOAD_PREFIX = "pack"
DEFAULT_PACKS_RAW = "4:100,12:250,30:500"
MAX_PACK_VIDEOS = 1000
MAX_PACK_STARS = 100_000  # Telegram's own limit for one Stars invoice is far below this anyway
_PAYLOAD_RE = re.compile(r"^pack:(\d{1,4}):(\d{1,6})$")


@dataclass(frozen=True)
class Pack:
    videos: int
    stars: int


def parse_packs(raw: str | None) -> tuple[Pack, ...]:
    """"4:100, 12:250" -> packs sorted by size. Bad entries are skipped; none left = defaults."""
    packs: dict[int, Pack] = {}
    for part in (raw or "").replace(";", ",").split(","):
        match = re.match(r"^\s*(\d+)\s*[:=x]\s*(\d+)\s*$", part)
        if not match:
            continue
        videos, stars = int(match.group(1)), int(match.group(2))
        if 1 <= videos <= MAX_PACK_VIDEOS and 1 <= stars <= MAX_PACK_STARS:
            packs[videos] = Pack(videos, stars)
    if not packs and raw != DEFAULT_PACKS_RAW:
        return parse_packs(DEFAULT_PACKS_RAW)
    return tuple(sorted(packs.values(), key=lambda p: p.videos))


@dataclass(frozen=True)
class PaymentSettings:
    enabled: bool = True
    packs: tuple[Pack, ...] = field(default_factory=lambda: parse_packs(DEFAULT_PACKS_RAW))
    support: str = "@khissab"

    def find(self, videos: int, stars: int | None = None) -> Pack | None:
        for pack in self.packs:
            if pack.videos == videos and (stars is None or pack.stars == stars):
                return pack
        return None


def parse_payment_settings(env: Mapping[str, str]) -> PaymentSettings:
    raw_flag = (env.get("PAYMENTS") or "").strip().lower()
    enabled = raw_flag not in ("0", "false", "no", "off")
    support = (env.get("PAY_SUPPORT") or "").strip() or "@khissab"
    if re.fullmatch(r"@?[A-Za-z0-9_]{3,32}", support):
        support = "@" + support.lstrip("@")
    packs = parse_packs((env.get("STARS_PACKS") or "").strip() or DEFAULT_PACKS_RAW)
    return PaymentSettings(enabled=enabled and bool(packs), packs=packs, support=support)


def make_payload(pack: Pack) -> str:
    return f"{PAYLOAD_PREFIX}:{pack.videos}:{pack.stars}"


def parse_payload(payload: str | None) -> Pack | None:
    match = _PAYLOAD_RE.match(payload or "")
    return Pack(int(match.group(1)), int(match.group(2))) if match else None


def check_pre_checkout(ps: PaymentSettings, payload: str | None, currency: str | None, total: int | None) -> bool:
    """True if a payment about to be made is for a pack that is on sale now, at its price."""
    if not ps.enabled or currency != CURRENCY:
        return False
    pack = parse_payload(payload)
    if pack is None or total != pack.stars:
        return False
    return ps.find(pack.videos, pack.stars) is not None


def invoice_fields(pack: Pack, lang: str) -> dict:
    """One pack's invoice, the same in the chat and in the Mini App."""
    title = t(lang, "pay.title", videos=pack.videos)[:32]
    return {
        "title": title,
        "description": t(lang, "pay.desc", videos=pack.videos)[:255],
        "payload": make_payload(pack),
        "provider_token": "",
        "currency": CURRENCY,
        "prices": [LabeledPrice(label=title, amount=pack.stars)],
    }


async def send_pack_invoice(bot, chat_id: int, pack: Pack, lang: str) -> None:  # type: ignore[no-untyped-def]
    await bot.send_invoice(chat_id=chat_id, **invoice_fields(pack, lang))


# --- Texts and buttons ---------------------------------------------------------------------

def pack_button_text(lang: str, pack: Pack) -> str:
    return t(lang, "pay.btn", videos=pack.videos, stars=pack.stars)


def buy_keyboard(ps: PaymentSettings, lang: str) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text=pack_button_text(lang, p), callback_data=f"{BUY_PREFIX}{p.videos}")]
            for p in ps.packs]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def buy_text(ps: PaymentSettings, lang: str, balance: int) -> str:
    lines = [t(lang, "pay.menu", left=balance)]
    lines += [f"• {pack_button_text(lang, p)}" for p in ps.packs]
    lines.append("")
    lines.append(t(lang, "pay.menu_note"))
    return "\n".join(lines)


def limit_hint(ps: PaymentSettings, lang: str) -> str:
    """One line under "limit reached" messages."""
    if not ps.enabled or not ps.packs:
        return ""
    cheapest = ps.packs[0]
    return t(lang, "pay.hint", videos=cheapest.videos, stars=cheapest.stars)


async def user_lang(db: JobDatabase, user) -> str:  # type: ignore[no-untyped-def]
    return norm_lang(await db.get_ui_lang(user.id) or guess_lang(getattr(user, "language_code", None)))


def is_payment_message(event: object) -> bool:
    """Payment messages and the commands Telegram requires must work for everyone
    (also for someone who left the required channel after paying)."""
    if getattr(event, "successful_payment", None) is not None:
        return True
    text = getattr(event, "text", None) or ""
    match = re.match(r"^/([A-Za-z0-9_]+)", text)
    return bool(match) and match.group(1).lower() in ("paysupport", "terms", "support")


def _fmt_ts(ts: float) -> str:
    return time.strftime("%d.%m %H:%M", time.localtime(ts))


# --- Router --------------------------------------------------------------------------------

def create_payments_router(*, db: JobDatabase, ps: PaymentSettings, admin_ids: set[int],
                           reply: Callable[..., Awaitable[None]] | None = None) -> Router:
    """reply(message, user, lang, text): answers with a fresh Mini App button (miniapp.py)."""
    router = Router()

    async def send_buy_menu(bot, chat_id: int, user) -> None:  # type: ignore[no-untyped-def]
        lang = await user_lang(db, user)
        if not ps.enabled:
            await bot.send_message(chat_id, t(lang, "pay.off"))
            return
        balance = await db.get_paid_videos(user.id)
        await bot.send_message(chat_id, buy_text(ps, lang, balance), parse_mode="HTML",
                               reply_markup=buy_keyboard(ps, lang))

    @router.message(Command("buy", "premium", "stars", "shop"))
    async def cmd_buy(message: Message) -> None:
        if message.from_user is None:
            return
        await send_buy_menu(message.bot, message.chat.id, message.from_user)

    @router.callback_query(F.data == BUY_MENU_CALLBACK)
    async def handle_buy_menu(callback: CallbackQuery) -> None:
        await callback.answer()
        chat = getattr(callback.message, "chat", None)
        await send_buy_menu(callback.bot, chat.id if chat else callback.from_user.id, callback.from_user)

    @router.callback_query(F.data.startswith(BUY_PREFIX))
    async def handle_buy(callback: CallbackQuery) -> None:
        user = callback.from_user
        lang = await user_lang(db, user)
        try:
            videos = int((callback.data or "")[len(BUY_PREFIX):])
        except ValueError:
            videos = 0
        pack = ps.find(videos) if ps.enabled else None
        if pack is None:
            await callback.answer(t(lang, "pay.gone"), show_alert=True)
            return
        await callback.answer()
        chat = getattr(callback.message, "chat", None)
        await send_pack_invoice(callback.bot, chat.id if chat else user.id, pack, lang)
        with contextlib.suppress(Exception):
            await db.log_event(user.id, "pay_invoice", str(pack.videos))

    @router.pre_checkout_query()
    async def handle_pre_checkout(query: PreCheckoutQuery) -> None:
        # Telegram cancels the payment if this is not answered within 10 seconds: no slow work here.
        ok = check_pre_checkout(ps, query.invoice_payload, query.currency, query.total_amount)
        if ok:
            await query.answer(ok=True)
            return
        lang = norm_lang(guess_lang(getattr(query.from_user, "language_code", None)))
        with contextlib.suppress(Exception):
            lang = await user_lang(db, query.from_user)
        await query.answer(ok=False, error_message=t(lang, "pay.gone"))

    @router.message(F.successful_payment)
    async def handle_paid(message: Message) -> None:
        paid = message.successful_payment
        user = message.from_user
        if paid is None or user is None:
            return
        pack = parse_payload(paid.invoice_payload)
        charge_id = paid.telegram_payment_charge_id
        if pack is None or paid.currency != CURRENCY:
            logger.error("Unknown payment from %s: payload=%r currency=%s charge=%s",
                         user.id, paid.invoice_payload, paid.currency, charge_id)
            for admin_id in list(admin_ids):
                with contextlib.suppress(Exception):
                    await message.bot.send_message(
                        admin_id, f"⚠️ Noma'lum to'lov: user {user.id}, {paid.total_amount} {paid.currency}, "
                                  f"charge <code>{html.escape(charge_id)}</code>", parse_mode="HTML")
            return
        balance = await db.add_payment(user_id=user.id, charge_id=charge_id, videos=pack.videos,
                                       stars=int(paid.total_amount), payload=paid.invoice_payload)
        lang = await user_lang(db, user)
        if balance is None:
            return  # Telegram sent the same payment twice; videos were already given
        logger.info("Stars payment: user=%s videos=%d stars=%d charge=%s",
                    user.id, pack.videos, paid.total_amount, charge_id)
        with contextlib.suppress(Exception):
            await db.log_event(user.id, "pay", str(pack.videos))
        done = t(lang, "pay.done", videos=pack.videos, left=balance)
        if reply is not None:
            await reply(message, user, lang, done)
        else:
            await message.answer(done, parse_mode="HTML")
        name = f"@{user.username}" if user.username else html.escape(user.full_name or str(user.id))
        for admin_id in list(admin_ids):
            if admin_id == user.id:
                continue
            with contextlib.suppress(Exception):
                await message.bot.send_message(
                    admin_id, f"⭐ To'lov: {name} ({user.id}) — {pack.videos} video, {paid.total_amount} Stars")

    @router.message(Command("terms"))
    async def cmd_terms(message: Message) -> None:
        lang = await user_lang(db, message.from_user) if message.from_user else "uz"
        await message.answer(t(lang, "pay.terms", support=html.escape(ps.support)), parse_mode="HTML")

    @router.message(Command("paysupport", "support"))
    async def cmd_paysupport(message: Message) -> None:
        lang = await user_lang(db, message.from_user) if message.from_user else "uz"
        await message.answer(t(lang, "pay.support", support=html.escape(ps.support)), parse_mode="HTML")

    # --- admins ---

    @router.message(Command("payments"))
    async def cmd_payments(message: Message, command: CommandObject) -> None:
        if message.from_user is None or message.from_user.id not in admin_ids:
            return
        arg = (command.args or "").strip()
        user_id = int(arg) if arg.isdigit() else None
        now = time.time()
        lines = ["⭐ <b>Stars to'lovlari</b>" + ("" if ps.enabled else " (o'chiq: PAYMENTS=0)")]
        if user_id is None:
            for title, since in (("24 soat", now - 86400), ("30 kun", now - 30 * 86400), ("Hammasi", 0.0)):
                s = await db.payment_totals(since)
                lines.append(f"{title}: {s['count']} ta, {s['stars']} ⭐, {s['buyers']} kishi"
                             + (f", qaytarilgan {s['refunds']}" if s["refunds"] else ""))
            lines.append("Paketlar: " + ", ".join(f"{p.videos} video = {p.stars} ⭐" for p in ps.packs))
        else:
            lines.append(f"Foydalanuvchi {user_id}: qolgan {await db.get_paid_videos(user_id)} video")
        rows = await db.recent_payments(10, user_id)
        if rows:
            lines.append("")
            lines.append("Oxirgilari:")
        for r in rows:
            who = f"@{r['username']}" if r["username"] else str(r["user_id"])
            mark = " ↩️ qaytarilgan" if r["refunded_at"] is not None else ""
            lines.append(f"{_fmt_ts(float(r['created_at']))} {html.escape(who)} ({r['user_id']}) — "
                         f"{r['videos']} video, {r['stars']} ⭐{mark}\n<code>{html.escape(str(r['charge_id']))}</code>")
        if not rows:
            lines.append("Hali to'lov yo'q.")
        lines.append("\nQaytarish: /refund &lt;charge id&gt;  ·  bir kishi: /payments &lt;user id&gt;")
        await message.answer("\n".join(lines)[:4000], parse_mode="HTML")

    @router.message(Command("refund"))
    async def cmd_refund(message: Message, command: CommandObject) -> None:
        if message.from_user is None or message.from_user.id not in admin_ids:
            return
        charge_id = (command.args or "").strip()
        if not charge_id:
            await message.answer("Yozing: /refund &lt;charge id&gt; (/payments ro'yxatidan).", parse_mode="HTML")
            return
        row = await db.get_payment(charge_id)
        if row is None:
            await message.answer("Bunday to'lov topilmadi.")
            return
        if row["refunded_at"] is not None:
            await message.answer("Bu to'lov allaqachon qaytarilgan.")
            return
        user_id = int(row["user_id"])
        try:
            await message.bot.refund_star_payment(user_id=user_id, telegram_payment_charge_id=charge_id)
        except Exception as exc:  # noqa: BLE001 - show Telegram's own reason to the admin
            await message.answer(f"Telegram qaytarmadi: {html.escape(str(exc))[:500]}")
            return
        result = await db.mark_refunded(charge_id)
        taken, left = result if result else (0, await db.get_paid_videos(user_id))
        await db.log_event(user_id, "pay_refund", str(row["stars"]))
        await message.answer(f"↩️ {row['stars']} Stars qaytarildi (user {user_id}). "
                             f"Olib qo'yilgan video: {taken}, qoldi: {left}.")
        lang = norm_lang(await db.get_ui_lang(user_id))
        with contextlib.suppress(Exception):
            await message.bot.send_message(user_id, t(lang, "pay.refunded", stars=row["stars"], left=left))

    return router
