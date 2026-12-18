"""Admin commands to update and restart the bot from Telegram: /update, /restart, /version.

Like /stats, they are silent to anyone who is not an admin.
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import logging
import platform
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

import net_tls
from updater import (
    CRASH_FILE,
    EXIT_RESTART,
    EXIT_UPDATE,
    STATE_FILE,
    UpdateCheck,
    Updater,
    UpdateError,
    clear_state,
    is_supervised,
    read_state,
    tail,
    update_state,
    write_state,
)

logger = logging.getLogger(__name__)

UPDATE_CALLBACK = "UPD:"
CONFIRM_AFTER_SEC = 30.0  # the new version counts as good once it has run this long

NOT_SUPERVISED = (
    "⚠️ Bot <b>start.bat</b> (Windows) yoki <b>./start.sh</b> (Linux/macOS) orqali yoqilmagan, "
    "shuning uchun o'zini qayta yoqa olmaydi.\n"
    "Bir marta kompyuterda: botni to'xtating (Ctrl+C), <code>git pull</code>, keyin start.bat "
    "yoki ./start.sh bilan yoqing. Shundan keyin /update va /restart telefondan ishlaydi."
)

_STEP_TEXT = {
    "pull": "⬇️ GitHub'dan yuklab olinmoqda…",
    "pip": "📦 Kutubxonalar o'rnatilmoqda (pip install)…",
    "tests": "🧪 Testlar tekshirilmoqda…",
}


def _e(text: str) -> str:
    return html.escape(text or "")


def format_check(check: UpdateCheck, supervised: bool) -> tuple[str, InlineKeyboardMarkup | None]:
    """The /update answer: what would come in, and the buttons when an update can run."""
    if check.error:
        return f"❌ Yangilab bo'lmaydi: {_e(check.error)}", None
    cur = check.current
    cur_line = f"<code>{_e(cur.short)}</code> {_e(cur.subject)}" if cur else "?"
    if not check.incoming:
        return f"✅ Bot eng yangi versiyada.\n{cur_line}", None
    lines = [f"🆕 {len(check.incoming) + check.more} ta yangilanish bor ({_e(check.branch)}):"]
    lines += [f"• <code>{_e(c.short)}</code> {_e(c.subject)}" for c in check.incoming]
    if check.more:
        lines.append(f"… va yana {check.more} ta")
    lines.append(f"\nHozirgi versiya: {cur_line}")
    if check.dirty:
        files = "\n".join(f"• {_e(f)}" for f in check.dirty[:15])
        lines.append(
            "\n❌ Kompyuterda bu fayllar o'zgartirilgan, ularning ustidan yozmaslik uchun yangilamayman:\n"
            f"{files}\nUlarni saqlab qo'ying (masalan, <code>git stash</code>), keyin qaytadan /update."
        )
        return "\n".join(lines), None
    if not supervised:
        lines.append("\n" + NOT_SUPERVISED)
        return "\n".join(lines), None
    lines.append("\nYangilaymi? Hozirgi video tugashini kutaman, navbatdagi videolar yo'qolmaydi.")
    assert check.target is not None
    markup = InlineKeyboardMarkup(
        inline_keyboard=[[
            InlineKeyboardButton(text="✅ Yangilash", callback_data=f"{UPDATE_CALLBACK}go:{check.target.sha}"),
            InlineKeyboardButton(text="Bekor qilish", callback_data=f"{UPDATE_CALLBACK}no"),
        ]]
    )
    return "\n".join(lines), markup


def format_failure(exc: UpdateError, old_title: str) -> str:
    where = {"git pull": "GitHub'dan olish", "pip install": "kutubxonalarni o'rnatish", "tests": "testlar"}
    step = where.get(exc.step, exc.step)
    if exc.rolled_back:
        head = f"❌ Yangilanmadi, eski versiyada qoldim: <code>{_e(old_title)}</code>"
    else:
        head = (
            "❌ Yangilanmadi va eski versiyaga qaytara olmadim. Kompyuterda <code>git status</code> "
            "bilan tekshiring."
        )
    text = f"{head}\nQadam: {_e(step)}\n<pre>{_e(tail(exc.detail, 2500))}</pre>"
    if exc.step == "tests":
        text += (
            "\nYangi versiyaning testlari shu kompyuterda o'tmadi. Testsiz yangilash ham mumkin: "
            "yangi versiya ishga tushmasa, bot baribir eski versiyaga qaytadi."
        )
    return text


def create_update_router(
    *,
    admin_ids: set[int],
    updater: Updater,
    worker,  # JobWorker: pause(), resume(), wait_idle(), busy, current_job_id
    request_exit: Callable[[int], None],
    started_at: float,
    supervised: Callable[[], bool] = is_supervised,
    state_file: Path = STATE_FILE,
    file_limit: Callable[[], str] | None = None,
) -> Router:
    router = Router()

    def _is_admin(user) -> bool:  # type: ignore[no-untyped-def]
        if user is not None and user.id in admin_ids:
            return True
        logger.info("Ignored update command from non-admin user %s.", getattr(user, "id", "?"))
        return False

    def _old_message(message: Message) -> bool:
        """A command sent before this process started (Telegram resending it): never act on it twice."""
        date = getattr(message, "date", None)
        return date is not None and date.timestamp() < started_at - 2

    async def _wait_for_job(edit: Callable[[str], Awaitable[None]]) -> None:
        worker.pause()
        if worker.busy:
            job = worker.current_job_id
            await edit(
                "⏳ Hozirgi video" + (f" (#{job})" if job else "") + " tugashini kutyapman. "
                "Yangi videolar navbatda turadi."
            )
            await worker.wait_idle()

    @router.message(Command("version"))
    async def cmd_version(message: Message) -> None:
        if not _is_admin(message.from_user):
            return
        try:
            cur = await updater.current()
            branch = await updater.branch()
            text = f"🤖 Versiya: <code>{_e(cur.short)}</code> {_e(cur.subject)}\n📅 {_e(cur.date)} · 🌿 {_e(branch)}"
        except UpdateError as exc:
            text = f"🤖 Versiya noma'lum: {_e(exc.detail)}"
        up = int(time.time() - started_at)
        launch_status = "ha" if supervised() else "yo'q (/update qayta yoqa olmaydi)"
        text += (
            f"\n🐍 Python {platform.python_version()} · ishlayapti {up // 3600} soat {up % 3600 // 60} daqiqa"
            f"\n🔁 start.bat/start.sh orqali: {launch_status}"
        )
        if net_tls.LAST_STATUS is not None:
            text += f"\n🔒 Sertifikatlar: {_e(net_tls.LAST_STATUS.describe())}"
        if file_limit is not None:
            text += f"\n📦 Video hajmi: {_e(file_limit())}"
        await message.answer(text, parse_mode="HTML")

    @router.message(Command("update"))
    async def cmd_update(message: Message) -> None:
        if not _is_admin(message.from_user) or _old_message(message):
            return
        status = await message.answer("🔎 GitHub'dan yangilanishlar tekshirilmoqda…")
        check = await updater.check()
        text, markup = format_check(check, supervised())
        with contextlib.suppress(Exception):
            await status.edit_text(text, parse_mode="HTML", reply_markup=markup)

    @router.callback_query(F.data.startswith(UPDATE_CALLBACK))
    async def handle_update_button(callback: CallbackQuery) -> None:
        if not _is_admin(callback.from_user):
            await callback.answer()
            return
        parts = (callback.data or "").split(":")
        action = parts[1] if len(parts) > 1 else ""
        target = parts[2] if len(parts) > 2 else ""
        msg = callback.message if hasattr(callback.message, "edit_text") else None  # gone if too old

        async def edit(text: str, markup: InlineKeyboardMarkup | None = None) -> None:
            if msg is not None:
                with contextlib.suppress(Exception):
                    await msg.edit_text(text, parse_mode="HTML", reply_markup=markup)

        if action == "no":
            await callback.answer()
            await edit("Yangilash bekor qilindi.")
            return
        if action not in ("go", "nt") or not target:
            await callback.answer()
            return
        if not supervised():
            await callback.answer()
            await edit(NOT_SUPERVISED)
            return
        if updater.lock.locked():
            await callback.answer("Yangilanish allaqachon ketmoqda.", show_alert=True)
            return
        await callback.answer("Boshladim")
        async with updater.lock:
            try:
                current = await updater.current()
            except UpdateError as exc:
                await edit(f"❌ {_e(exc.detail)}")
                return
            if current.sha == target:
                # Pressed twice, or Telegram resent the press after the restart.
                await edit(f"✅ Bot allaqachon shu versiyada: <code>{_e(current.short)}</code> {_e(current.subject)}")
                return
            await _wait_for_job(edit)
            try:
                result = await updater.apply(
                    target, run_tests=action == "go", progress=lambda step: edit(_STEP_TEXT.get(step, step))
                )
            except UpdateError as exc:
                worker.resume()
                markup = None
                if exc.step == "tests" and exc.rolled_back:
                    markup = InlineKeyboardMarkup(inline_keyboard=[[
                        InlineKeyboardButton(text="⚠️ Testsiz yangilash", callback_data=f"{UPDATE_CALLBACK}nt:{target}"),
                        InlineKeyboardButton(text="Bekor qilish", callback_data=f"{UPDATE_CALLBACK}no"),
                    ]])
                await edit(format_failure(exc, f"{current.short} {current.subject}"), markup)
                return
            except Exception as exc:  # noqa: BLE001
                logger.exception("Update failed unexpectedly.")
                ok = await updater.rollback(current.sha)
                worker.resume()
                await edit(format_failure(UpdateError("update", f"{type(exc).__name__}: {exc}", ok),
                                          f"{current.short} {current.subject}"))
                return
            write_state(update_state(result, msg.chat.id if msg else None), state_file)
            extra = " Kutubxonalar ham o'rnatildi." if result.installed else ""
            if not result.tested:
                extra += " Testlar o'tkazilmadi."
            await edit(
                f"🔄 <code>{_e(result.new.short)}</code> {_e(result.new.subject)} o'rnatildi.{extra}\n"
                "Qayta ishga tushyapman, bir daqiqada xabar beraman."
            )
            logger.info("Update %s -> %s installed; restarting.", result.old.short, result.new.short)
            request_exit(EXIT_UPDATE)

    @router.message(Command("restart"))
    async def cmd_restart(message: Message) -> None:
        if not _is_admin(message.from_user) or _old_message(message):
            return
        if not supervised():
            await message.answer(NOT_SUPERVISED, parse_mode="HTML")
            return
        if updater.lock.locked():
            await message.answer("Yangilanish ketmoqda, u tugagach bot o'zi qayta yonadi.")
            return
        async with updater.lock:
            status = await message.answer("🔄 Qayta ishga tushiraman…")

            async def edit(text: str) -> None:
                with contextlib.suppress(Exception):
                    await status.edit_text(text)

            await _wait_for_job(edit)
            write_state({"phase": "restart", "chat_id": message.chat.id, "at": time.time()}, state_file)
            await edit("🔄 Qayta ishga tushyapman, bir daqiqada xabar beraman.")
            request_exit(EXIT_RESTART)

    return router


async def report_last_run(
    notify: Callable[..., Awaitable[None]],
    updater: Updater,
    *,
    state_file: Path = STATE_FILE,
    crash_file: Path = CRASH_FILE,
    confirm_after: float = CONFIRM_AFTER_SEC,
) -> None:
    """At start: tell admins about the last crash, a rolled-back update, or (after a healthy
    `confirm_after` seconds) that the update or restart worked. Removing the state file is what
    tells run.py the new version is good."""
    try:
        crash = crash_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        crash = ""
    if crash:
        with contextlib.suppress(OSError):
            crash_file.unlink()
        await notify(
            "⚠️ Bot to'xtab qolgan edi, o'zi qayta yoqildi. Oxirgi xato:\n"
            f"<pre>{_e(tail(crash, 3000))}</pre>",
            parse_mode="HTML",
        )

    state = read_state(state_file)
    if not state:
        return
    phase = state.get("phase")
    if phase == "rolled_back":
        clear_state(state_file)
        if state.get("reset_ok", True):
            head = f"❌ Yangi versiya <code>{_e(state.get('new_title', '?'))}</code> ishga tushmadi, " \
                   f"eski versiyaga qaytdim: <code>{_e(state.get('old_title', '?'))}</code>."
        else:
            head = "❌ Yangi versiya ishga tushmadi va eski versiyaga qaytara olmadim. Kompyuterda tekshiring."
        await notify(f"{head}\nXato:\n<pre>{_e(tail(state.get('error') or '', 3000))}</pre>", parse_mode="HTML")
        return
    if phase not in ("restarting", "restart"):
        clear_state(state_file)
        return
    await asyncio.sleep(confirm_after)
    if read_state(state_file) != state:
        return
    if phase == "restart":
        clear_state(state_file)
        await notify("✅ Bot qayta ishga tushdi.")
        return
    try:
        cur = await updater.current()
    except UpdateError:
        cur = None
    clear_state(state_file)
    if cur is not None and cur.sha != state.get("new"):
        return  # the checkout was changed by hand meanwhile; nothing to report
    title = f"{cur.short} {cur.subject}" if cur else state.get("new_title", "")
    await notify(f"✅ Yangilandi: <code>{_e(title)}</code>", parse_mode="HTML")
