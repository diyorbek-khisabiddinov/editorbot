"""Telegram bot entrypoint (`aiogram` v3) with queue validation and style selection."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
import time
from dataclasses import dataclass

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from config import Settings, load_settings, setup_logging
from db import EnqueueCheck, JobDatabase
from editor import VideoEditor, cleanup_stale_tmp
from key_manager import KeyManager
from styles import STYLES
from worker import JobWorker

logger = logging.getLogger(__name__)

PENDING_TTL_SEC = 1800.0  # 30 minutes to pick a style


@dataclass(frozen=True)
class PendingSelection:
    """Temporarily holds validated video metadata until the user taps a style button."""

    user_id: int
    chat_id: int
    file_id: str
    file_unique_id: str | None
    file_size_bytes: int
    duration_sec: float
    created_at: float


def _build_style_keyboard(token: str) -> InlineKeyboardMarkup:
    buttons = [
        [
            InlineKeyboardButton(
                text=f"🎬 {preset.title}",
                callback_data=f"style:{preset.key}:{token}",
            )
        ]
        for preset in STYLES.values()
    ]
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def _format_rejection(check: EnqueueCheck, settings: Settings) -> str:
    if check.reason == "active_limit":
        return (
            "⏳ You already have an active video in the queue. "
            "Please wait for it to finish before sending another."
        )
    if check.reason == "hourly_limit":
        return (
            f"🚫 Hourly limit reached ({settings.user_hourly_limit} videos/hour). "
            "Please try again later."
        )
    if check.reason == "queue_full":
        return (
            f"🚦 The server queue is currently full ({settings.max_queue_size} jobs). "
            "Please try again in a few minutes."
        )
    return "❌ Cannot accept your video right now. Please try again later."


def create_router(
    *,
    db: JobDatabase,
    settings: Settings,
    pending: dict[str, PendingSelection],
    key_manager: KeyManager | None = None,
) -> Router:
    """Create the main aiogram Router with command, video, and callback handlers."""
    router = Router()

    def _prune_pending() -> None:
        cutoff = time.monotonic() - PENDING_TTL_SEC
        expired = [k for k, v in pending.items() if v.created_at < cutoff]
        for k in expired:
            pending.pop(k, None)

    @router.message(Command("start", "help"))
    async def cmd_start(message: Message) -> None:
        style_lines = "\n".join(
            f"• <b>{p.title}</b> (<code>{p.key}</code>) — {p.description}"
            for p in STYLES.values()
        )
        await message.answer(
            "👋 <b>Reels &amp; Stories Auto-Editor Bot</b>\n\n"
            "Send me a short video, choose an editing style, and I will:\n"
            "• Trim long awkward silences while keeping natural pauses\n"
            "• Format to 9:16 vertical\n"
            "• Generate &amp; burn clean subtitles locally\n\n"
            f"<b>Styles:</b>\n{style_lines}\n\n"
            f"<b>Limits:</b> max {settings.max_duration_sec}s, max {settings.max_file_mb} MB, "
            f"{settings.user_hourly_limit} videos/hour.",
            parse_mode="HTML",
        )

    @router.message(Command("stats"))
    async def cmd_stats(message: Message) -> None:
        user_id = message.from_user.id if message.from_user else 0
        if settings.admin_ids and user_id not in settings.admin_ids:
            await message.answer("⛔ This command is restricted to administrators.")
            return

        stats = await db.get_stats()
        keys_line = (
            f"\n• API Keys: <code>{key_manager.available_count()}/{key_manager.total_count}</code> available"
            if key_manager is not None
            else ""
        )
        await message.answer(
            "📊 <b>Queue Statistics</b>\n"
            f"• Pending: <code>{stats['pending']}</code>\n"
            f"• Processing: <code>{stats['processing']}</code>\n"
            f"• Done: <code>{stats['done']}</code>\n"
            f"• Failed: <code>{stats['failed']}</code>\n"
            f"• Total: <code>{stats['total']}</code>"
            f"{keys_line}",
            parse_mode="HTML",
        )

    @router.message(F.video | (F.document & F.document.mime_type.startswith("video/")))
    async def handle_video(message: Message) -> None:
        if message.from_user is None:
            return
        _prune_pending()

        user_id = message.from_user.id
        chat_id = message.chat.id

        if message.video is not None:
            file_id = message.video.file_id
            file_unique_id = message.video.file_unique_id
            file_size = int(message.video.file_size or 0)
            duration = float(message.video.duration or 0.0)
        elif message.document is not None:
            file_id = message.document.file_id
            file_unique_id = message.document.file_unique_id
            file_size = int(message.document.file_size or 0)
            duration = 0.0  # Document uploads may lack duration; ffprobe checks it too
        else:
            return

        if file_size > settings.max_file_bytes:
            await message.reply(
                f"❌ Video is too large ({file_size / (1024 * 1024):.1f} MB). "
                f"Maximum allowed is {settings.max_file_mb} MB."
            )
            return

        if duration > settings.max_duration_sec:
            await message.reply(
                f"❌ Video is too long ({duration:.0f}s). "
                f"Maximum allowed is {settings.max_duration_sec}s."
            )
            return

        check = await db.check_enqueue_allowed(
            user_id,
            max_queue_size=settings.max_queue_size,
            user_max_active_jobs=settings.user_max_active_jobs,
            user_hourly_limit=settings.user_hourly_limit,
        )
        if not check.allowed:
            await message.reply(_format_rejection(check, settings))
            return

        # Optional caption shortcut: if user typed a valid style key in caption, enqueue directly
        caption_key = (message.caption or "").strip().lower()
        if caption_key in STYLES:
            status_msg = await message.reply("⏳ Adding to queue...")
            job_id, position = await db.enqueue_job(
                user_id=user_id,
                chat_id=chat_id,
                file_id=file_id,
                file_unique_id=file_unique_id,
                file_size_bytes=file_size,
                duration_sec=duration,
                style=caption_key,
                status_message_id=status_msg.message_id,
            )
            await status_msg.edit_text(
                f"📥 Queued as Job #{job_id} ({STYLES[caption_key].title}).\n"
                f"Queue position: #{position}"
            )
            return

        token = secrets.token_urlsafe(8)
        pending[token] = PendingSelection(
            user_id=user_id,
            chat_id=chat_id,
            file_id=file_id,
            file_unique_id=file_unique_id,
            file_size_bytes=file_size,
            duration_sec=duration,
            created_at=time.monotonic(),
        )
        await message.reply(
            "🎨 Choose an editing style for your video:",
            reply_markup=_build_style_keyboard(token),
        )

    @router.callback_query(F.data.startswith("style:"))
    async def handle_style_callback(callback: CallbackQuery) -> None:
        if callback.data is None or callback.message is None:
            return
        parts = callback.data.split(":", 2)
        if len(parts) != 3:
            await callback.answer("Invalid selection.", show_alert=True)
            return

        _, style_key, token = parts
        if style_key not in STYLES:
            await callback.answer("Unknown style.", show_alert=True)
            return

        item = pending.pop(token, None)
        if item is None:
            await callback.answer("This selection expired. Please send the video again.", show_alert=True)
            return

        if callback.from_user.id != item.user_id:
            pending[token] = item
            await callback.answer("This button belongs to another user.", show_alert=True)
            return

        check = await db.check_enqueue_allowed(
            item.user_id,
            max_queue_size=settings.max_queue_size,
            user_max_active_jobs=settings.user_max_active_jobs,
            user_hourly_limit=settings.user_hourly_limit,
        )
        if not check.allowed:
            pending[token] = item
            await callback.answer(_format_rejection(check, settings), show_alert=True)
            return

        job_id, position = await db.enqueue_job(
            user_id=item.user_id,
            chat_id=item.chat_id,
            file_id=item.file_id,
            file_unique_id=item.file_unique_id,
            file_size_bytes=item.file_size_bytes,
            duration_sec=item.duration_sec,
            style=style_key,
            status_message_id=callback.message.message_id,
        )

        preset = STYLES[style_key]
        await callback.message.edit_text(
            f"📥 Queued as Job #{job_id} ({preset.title}).\n"
            f"Queue position: #{position}\n"
            "I will send your edited video here as soon as it is ready."
        )
        await callback.answer(f"Queued ({preset.title})")

    return router


async def main() -> None:
    """Initialize services, clean stale temp dirs, and run bot + worker."""
    settings = load_settings()
    setup_logging(settings)
    cleanup_stale_tmp(settings.tmp_dir)

    db = JobDatabase(settings.db_path)
    await db.connect()
    await db.recover_stale_processing_jobs()

    key_manager = KeyManager(settings.api_keys, cooldown_sec=settings.key_cooldown_sec)
    await key_manager.probe_unknown_keys(
        default_base_url=settings.llm_api_base_url,
        default_chat_model=settings.llm_model,
        default_whisper_model=settings.whisper_api_model,
    )
    editor = VideoEditor(settings=settings, key_manager=key_manager)
    bot = Bot(token=settings.bot_token)
    worker = JobWorker(bot=bot, db=db, editor=editor, settings=settings)

    dp = Dispatcher()
    pending: dict[str, PendingSelection] = {}
    dp.include_router(
        create_router(db=db, settings=settings, pending=pending, key_manager=key_manager)
    )

    worker_task = asyncio.create_task(worker.run(), name="job-worker")
    logger.info("Bot polling started.")
    try:
        await dp.start_polling(bot)
    finally:
        logger.info("Shutting down bot and worker...")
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


if __name__ == "__main__":
    asyncio.run(main())
