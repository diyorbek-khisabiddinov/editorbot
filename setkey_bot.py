"""Admin command /setkey: write a key into the bot's .env from Telegram, e.g. from a phone.

    /setkey TELEGRAM_API_ID 1234567
    /setkey TELEGRAM_API_HASH 0123456789abcdef0123456789abcdef

- Admins only, in the private chat with the bot; silent to everyone else (like /stats).
- The admin's message holds a secret, so it is deleted from the chat at once, whatever happens
  next. Values are never shown back: only their last 4 characters.
- Only keys can be set (TELEGRAM_API_ID / TELEGRAM_API_HASH, *_API_KEYS): see env_edit.py.
  The file is edited line by line and replaced atomically.
- Settings are read when the bot starts, so after a change the bot restarts itself through
  run.py (start.bat / start.sh), after the current video and a short pause in which more keys
  can be sent (so ID and HASH sent one after another cost one restart). A change that would
  not do anything yet (TELEGRAM_API_ID without TELEGRAM_API_HASH) does not restart.

`/setkey` alone shows how to use it and which keys .env has (masked).
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import logging
import os
import time
from collections.abc import Callable
from pathlib import Path

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

import env_edit
from env_edit import EnvEditError
from updater import EXIT_RESTART, STATE_FILE, is_supervised, write_state

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent
RESTART_DELAY_SEC = 20.0
# The environment this process got from run.py / the PC, before .env was loaded into it.
PROCESS_ENV: dict[str, str] = dict(os.environ)
STARTED_ENV = "EDITORBOT_BOT_API_STARTED"  # same as bot_api_server.STARTED_ENV

USAGE = (
    "🔑 <b>/setkey</b>: kalitni telefondan botning .env fayliga yozish (faqat adminlar).\n\n"
    "<code>/setkey TELEGRAM_API_ID 1234567</code>\n"
    "<code>/setkey TELEGRAM_API_HASH 0123456789abcdef0123456789abcdef</code>\n\n"
    "• Bir xabarda bir nechtasini ham yozsa bo'ladi, har birini yangi qatorda.\n"
    "• <code>/setkey GEMINI_API_KEYS +kalit</code> bor kalitlarga qo'shadi, "
    "<code>/setkey GROQ_API_KEYS -</code> o'chiradi.\n"
    "• Xabaringizni chatdan darhol o'chiraman, javobda faqat oxirgi 4 belgini ko'rsataman. "
    "Keyin bot o'zi qayta yonadi.\n"
    "• BOT_TOKEN va boshqa sozlamalar faqat kompyuterda o'zgartiriladi."
)


def _e(text: str) -> str:
    return html.escape(text or "", quote=False)


def describe_keys(values: dict[str, str]) -> str:
    """Which keys .env has, each masked to its last 4 characters."""
    names = list(env_edit.KNOWN_KEYS) + sorted(
        n for n, v in values.items() if v and env_edit.allowed(n) and n not in env_edit.KNOWN_KEYS
    )
    lines = []
    for name in names:
        value = values.get(name, "")
        shown = (env_edit.mask_list(value) if env_edit.is_key_list(name) else env_edit.mask(value)) if value else "yo'q"
        lines.append(f"• {name}: {_e(shown)}")
    return "Hozir .env da:\n" + "\n".join(lines)


def create_setkey_router(
    *,
    admin_ids: set[int],
    worker,  # JobWorker: pause(), wait_idle(), busy, current_job_id
    request_exit: Callable[[int], None],
    lock: asyncio.Lock,  # the /update lock: never restart in the middle of an update
    env_path: Path | None = None,
    backup_path: Path | None = None,
    supervised: Callable[[], bool] = is_supervised,
    state_file: Path = STATE_FILE,
    restart_delay: float = RESTART_DELAY_SEC,
    loaded_env: dict[str, str] | None = None,
    pc_env: dict[str, str] | None = None,
) -> Router:
    router = Router()
    env_path = env_path or ROOT / ".env"
    backup_path = backup_path or ROOT / env_edit.BACKUP
    # What this run of the bot uses: a key equal to it needs no restart.
    loaded = dict(os.environ if loaded_env is None else loaded_env)
    pc = PROCESS_ENV if pc_env is None else pc_env
    pending: dict[str, asyncio.Task | None] = {"task": None}

    async def restart_later(chat_id: int | None) -> None:
        await asyncio.sleep(restart_delay)
        if lock.locked():
            return  # an update is running; it restarts the bot anyway
        async with lock:
            worker.pause()
            if worker.busy:
                await worker.wait_idle()
            write_state({"phase": "restart", "chat_id": chat_id, "at": time.time()}, state_file)
            logger.info("Restarting after /setkey so the new keys are read.")
            request_exit(EXIT_RESTART)

    def schedule_restart(chat_id: int | None) -> None:
        old = pending["task"]
        if old is not None and not old.done():
            old.cancel()  # one restart for keys sent one after another
        pending["task"] = asyncio.create_task(restart_later(chat_id), name="setkey-restart")

    router.setkey_pending = pending  # type: ignore[attr-defined]  # for tests

    @router.message(Command("setkey"))
    async def cmd_setkey(message: Message) -> None:
        user = message.from_user
        if user is None or user.id not in admin_ids:
            logger.info("Ignored /setkey from non-admin user %s.", getattr(user, "id", "?"))
            return
        text = message.text or ""
        args = text.split(maxsplit=1)[1] if len(text.split(maxsplit=1)) > 1 else ""
        deleted = True
        if args.strip():
            # The message holds a secret: take it out of the chat history before anything else.
            try:
                await message.delete()
            except Exception:  # noqa: BLE001 - too old, no rights, network
                deleted = False
        removed = (
            "🗑 Kalit yozilgan xabaringiz chatdan o'chirildi."
            if deleted else
            "⚠️ Xabaringizni o'chira olmadim: kalit chat tarixida qolmasligi uchun uni o'zingiz o'chiring."
        )
        chat = getattr(message, "chat", None)
        chat_id = getattr(chat, "id", None)
        if getattr(chat, "type", "private") != "private":
            reply = "🔒 /setkey faqat bot bilan shaxsiy chatda ishlaydi. Hech narsa yozmadim."
            if args.strip():
                reply += "\n" + removed + "\nBu kalitni yangisiga almashtirish tavsiya qilinadi: guruhdagilar ko'rgan bo'lishi mumkin."
            await message.answer(reply)
            return

        current = env_edit.read_values(env_path)
        if not args.strip():
            await message.answer(USAGE + "\n\n" + describe_keys(current), parse_mode="HTML")
            return
        try:
            changes = env_edit.plan_changes(args, current)
        except EnvEditError as exc:
            await message.answer(f"❌ {_e(str(exc))}\nHech narsa yozmadim.\n{removed}\n\nYordam: /setkey", parse_mode="HTML")
            return

        to_write = {c.name: c.value for c in changes if not c.same}
        if to_write:
            try:
                env_edit.write_values(env_path, to_write, backup=backup_path)
            except (OSError, EnvEditError) as exc:
                logger.error("/setkey could not write .env: %s", type(exc).__name__)
                await message.answer(
                    f"❌ .env faylini yoza olmadim ({_e(type(exc).__name__)}). Hech narsa o'zgarmadi.\n{removed}"
                )
                return
        logger.info("/setkey by %s: %s", user.id, ", ".join(
            f"{c.name}={'unchanged' if c.same else 'cleared' if not c.value else 'set'}" for c in changes))

        lines = []
        for c in changes:
            shown = env_edit.mask_list(c.value) if env_edit.is_key_list(c.name) else env_edit.mask(c.value)
            if c.same:
                lines.append(f"• {c.name}: o'zgarmadi ({_e(shown)})")
            elif not c.value:
                lines.append(f"• {c.name}: o'chirildi")
            else:
                verb = "qo'shildi" if c.appended else "yozildi"
                lines.append(f"• {c.name}: {verb}, {_e(shown)}")
        reply = ["✅ .env yangilandi:" if to_write else "ℹ️ .env da allaqachon shu qiymatlar bor:", *lines, removed]

        for c in changes:
            outside = (pc.get(c.name) or "").strip()
            if c.name in env_edit.TELEGRAM_KEYS and outside and outside != c.value:
                reply.append(
                    f"⚠️ Kompyuterda {c.name} nomli muhit o'zgaruvchisi (Windows) ham bor, u .env dan ustun "
                    "turadi. Kompyuterga yetganda uni o'chirib qo'ying."
                )

        after = env_edit.read_values(env_path)
        api_id, api_hash = after.get("TELEGRAM_API_ID", ""), after.get("TELEGRAM_API_HASH", "")
        telegram_changed = any(c.name in env_edit.TELEGRAM_KEYS for c in changes)
        if telegram_changed and bool(api_id) != bool(api_hash):
            missing = "TELEGRAM_API_HASH" if api_id else "TELEGRAM_API_ID"
            reply.append(f"Endi <code>/setkey {missing} ...</code> ni yuboring. Ikkalasi bo'lgach bot qayta yonadi.")
            await message.answer("\n".join(reply), parse_mode="HTML")
            return
        if telegram_changed and pc.get(STARTED_ENV) == "1" and api_id and api_hash:
            reply.append(
                "ℹ️ Katta videolar uchun server allaqachon ishlayapti. Yangi TELEGRAM qiymatlari kompyuterda "
                "botni to'liq qayta yoqqanda (Ctrl+C, start.bat) ishlatiladi."
            )

        needs_restart = any((loaded.get(c.name) or "").strip() != c.value for c in changes)
        if not needs_restart:
            reply.append("Bot shu qiymatlar bilan ishlayapti, qayta yoqish shart emas.")
        elif not supervised():
            reply.append(
                "⚠️ Bot start.bat / ./start.sh orqali yoqilmagan, o'zi qayta yona olmaydi. Yangi kalitlar bot "
                "kompyuterda qayta yoqilganda ishlaydi."
            )
        else:
            busy = " Joriy video bo'lsa, u tugashini kutaman." if worker.busy else ""
            reply.append(
                f"🔄 {int(restart_delay)} soniyadan keyin qayta yonaman.{busy} Yana kalit bo'lsa, hozir yuboring. "
                "Yonganimdan keyin /version ni tekshiring."
            )
            schedule_restart(chat_id)
        await message.answer("\n".join(reply), parse_mode="HTML")

    return router
