"""Admin commands about where the bot runs: /server (move to an always-on server) and /autostart.

/server gives one line to paste on the new server; server_move.py does the rest.
/autostart: on Windows the bot starts by itself after the computer was switched off and on.
"""

from __future__ import annotations

import html
import logging
import os
from collections.abc import Callable
from pathlib import Path

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

import autostart
from config import Settings
from db import JobDatabase
from get_bot_api import repo_slug
from server_move import Handover, MoveError, pack

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent
AUTOSTART = "AUTOSTART:"

NO_ADDRESS = (
    "Yangi server shu kompyuterga ulanishi uchun botga manzil kerak. Avval /camera yuborib, uni yoqing, "
    "bir daqiqadan keyin /server ni qayta yuboring."
)
AUTOSTART_HINT = (
    "🔌 Kompyuter o'chib yonsa, bot hozir o'zi yonmaydi. Yoqib qo'yish uchun /autostart yuboring."
)


def move_text(command: str) -> str:
    return (
        "🖥 <b>Botni serverga ko'chirish</b>\n\n"
        "1. Yangi serverga kiring (Ubuntu 24.04).\n"
        "2. Shu qatorni to'liq nusxalab, serverga qo'ying va Enter bosing:\n"
        f"<pre>{html.escape(command)}</pre>\n"
        "Server kerakli dasturlarni o'rnatadi, keyin bot navbatdagi videolarni tugatib, foydalanuvchilar, "
        "balanslar va kalitlar bilan ko'chadi. Shu payt kompyuter yoniq tursin. Ko'chgach, bu yerdagi bot o'zi to'xtaydi.\n\n"
        "⚠️ Qator 3 soat ishlaydi. Uni hech kimga bermang: u botning kalitlarini ochadi."
    )


def install_command(code: str) -> str:
    return f"curl -fsSL https://raw.githubusercontent.com/{repo_slug()}/main/install.sh | sudo bash -s -- {code}"


async def jobs_left(db: JobDatabase) -> int:
    rows = await db.fetch_all("SELECT COUNT(*) AS n FROM jobs WHERE status IN ('pending', 'processing');", ())
    return int(rows[0]["n"])


def pack_for_move(settings: Settings) -> bytes:
    cookies: dict[str, Path] = {}
    folder = settings.links.cookies_dir
    if folder is not None and folder.is_dir():
        cookies = {path.stem: path for path in folder.glob("*.txt")}
    cookies |= {name: path for name, path in settings.links.cookies_files.items() if path.is_file()}
    return pack(db_path=settings.db_path, env_file=ROOT / ".env", cookies=cookies, environ=os.environ,
                cache=settings.ai.cache_path)


def autostart_hint(data_dir: Path) -> str | None:
    """Told to the admins once, on a Windows computer where the bot does not start by itself."""
    told = data_dir / "autostart_told"
    if autostart.startup_file() is None or autostart.is_on() or told.exists():
        return None
    try:
        told.touch()
    except OSError:
        return None
    return AUTOSTART_HINT


def autostart_panel() -> tuple[str, InlineKeyboardMarkup | None]:
    if autostart.startup_file() is None:
        return "✅ Bu yerda bot server yonganda o'zi yonadi (install.sh orqali o'rnatilgan bo'lsa).", None
    on = autostart.is_on()
    text = (
        "✅ Yoqilgan: kompyuter qayta yonib, Windows'ga kirilganda bot o'zi ishga tushadi." if on else
        "🔌 Kompyuter o'chib yonganda bot o'zi ishga tushsinmi?\n\n"
        "Windows'ning Startup papkasiga bitta kichik fayl qo'yiladi. Bot Windows'ga shu foydalanuvchi "
        "bilan kirilgandan keyin yonadi: kirish oynasida turgan kompyuterda yonmaydi."
    )
    button = InlineKeyboardButton(text="O'chirish" if on else "✅ Yoqish", callback_data=AUTOSTART + ("off" if on else "on"))
    return text, InlineKeyboardMarkup(inline_keyboard=[[button]])


def create_server_router(*, admin_ids: set[int], handover: Handover, address: Callable[[], str]) -> Router:
    router = Router()

    def allowed(event: Message | CallbackQuery) -> bool:
        message = event if isinstance(event, Message) else event.message
        chat = getattr(message, "chat", None)
        return event.from_user is not None and event.from_user.id in admin_ids and getattr(chat, "type", "") == "private"

    @router.message(Command("server"))
    async def cmd_server(message: Message) -> None:
        if not allowed(message):
            return
        if not (here := address()):
            await message.answer(NO_ADDRESS)
            return
        try:
            code = handover.offer(here)
        except MoveError as exc:
            await message.answer(str(exc))
            return
        await message.answer(move_text(install_command(code)), parse_mode="HTML")

    @router.message(Command("autostart"))
    async def cmd_autostart(message: Message) -> None:
        if allowed(message):
            text, markup = autostart_panel()
            await message.answer(text, reply_markup=markup)

    @router.callback_query(lambda c: (c.data or "").startswith(AUTOSTART))
    async def press_autostart(callback: CallbackQuery) -> None:
        if not allowed(callback):
            await callback.answer()
            return
        try:
            autostart.turn_on() if callback.data == AUTOSTART + "on" else autostart.turn_off()
        except OSError as exc:
            await callback.answer(f"Bo'lmadi: {exc}"[:190], show_alert=True)
            return
        await callback.answer("Tayyor")
        text, markup = autostart_panel()
        if isinstance(callback.message, Message):
            await callback.message.edit_text(text, reply_markup=markup)

    return router
