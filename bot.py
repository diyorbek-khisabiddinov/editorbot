"""Telegram bot entrypoint (`aiogram` v3): upload validation, settings panel, queueing."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import secrets
import subprocess
import time
from dataclasses import dataclass

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.filters import Command
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from config import Settings, load_settings, setup_logging
from db import EnqueueCheck, JobDatabase
from editor import VideoEditor, cleanup_stale_tmp
from key_manager import KeyManager
from styles import (
    CAPTION_STYLES,
    CUT_PROFILES,
    FORMATS,
    HIGHLIGHT_COLORS,
    LANGUAGES,
    POSITIONS,
    PRESETS,
    EditOptions,
    get_preset,
)
from worker import JobWorker, describe_options

logger = logging.getLogger(__name__)

PENDING_TTL_SEC = 1800.0  # 30 minutes to configure and start

# Fields that cycle through a list of values when their button is tapped.
CYCLE_FIELDS: dict[str, tuple[str, list[str]]] = {
    "captions": ("💬 Subtitr", list(CAPTION_STYLES)),
    "highlight": ("🎨 Rang", list(HIGHLIGHT_COLORS)),
    "cut": ("✂️ Kesish", list(CUT_PROFILES)),
    "aspect": ("📐 Format", list(FORMATS)),
    "position": ("📍 Joyi", list(POSITIONS)),
    "language": ("🌐 Til", list(LANGUAGES)),
}
TOGGLE_FIELDS: dict[str, str] = {
    "smart_cut": "🧠 Aqlli kesish",
    "fillers": "🗣 Ee-mm'siz",
    "zoom": "🔍 Zoom",
    "audio_fix": "🎧 Toza ovoz",
    "color": "🌈 Rang+",
    "srt": "📄 SRT fayl",
    "hook": "🪝 Hook + post matni",
}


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


def _value_title(field: str, value: str) -> str:
    if field == "captions":
        return CAPTION_STYLES[value].title
    if field == "highlight":
        return HIGHLIGHT_COLORS[value][0]
    if field == "cut":
        return CUT_PROFILES[value].title
    if field == "aspect":
        return value
    if field == "position":
        return POSITIONS[value]
    if field == "language":
        return LANGUAGES[value]
    return value


def matching_preset(opts: EditOptions) -> str | None:
    for key, preset in PRESETS.items():
        p = preset.options
        if (p.captions, p.cut, p.zoom, p.fillers, p.position, p.smart_cut) == (
            opts.captions, opts.cut, opts.zoom, opts.fillers, opts.position, opts.smart_cut,
        ):
            return key
    return None


def build_panel(token: str, opts: EditOptions, *, has_ai: bool, save_mode: bool) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    current = matching_preset(opts)
    preset_buttons = [
        InlineKeyboardButton(
            text=("• " if key == current else "") + preset.title,
            callback_data=f"p:{token}:{key}",
        )
        for key, preset in PRESETS.items()
    ]
    rows += [preset_buttons[i : i + 2] for i in range(0, len(preset_buttons), 2)]

    def cycle_btn(field: str) -> InlineKeyboardButton:
        label, _values = CYCLE_FIELDS[field]
        return InlineKeyboardButton(
            text=f"{label}: {_value_title(field, getattr(opts, field))} ▸",
            callback_data=f"c:{token}:{field}",
        )

    rows.append([cycle_btn("captions")])
    if CAPTION_STYLES[opts.captions].mode in ("karaoke", "word"):
        rows.append([cycle_btn("highlight"), cycle_btn("position")])
    elif opts.captions != "none":
        rows.append([cycle_btn("position")])
    rows.append([cycle_btn("cut")])
    rows.append([cycle_btn("aspect"), cycle_btn("language")])

    toggles = [f for f in TOGGLE_FIELDS if f != "hook" or has_ai]
    toggle_buttons = [
        InlineKeyboardButton(
            text=("✅ " if getattr(opts, f) else "⬜ ") + TOGGLE_FIELDS[f],
            callback_data=f"t:{token}:{f}",
        )
        for f in toggles
    ]
    rows += [toggle_buttons[i : i + 2] for i in range(0, len(toggle_buttons), 2)]
    rows.append(
        [
            InlineKeyboardButton(
                text="💾 Saqlash" if save_mode else "▶️ Boshlash", callback_data=f"go:{token}"
            ),
            InlineKeyboardButton(text="❌ Bekor", callback_data=f"x:{token}"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def panel_text(item: PendingSelection) -> str:
    head = (
        "⚙️ <b>Standart sozlamalar</b>\nBu sozlamalar keyingi videolaringizga qo'llanadi."
        if item.file_id is None
        else "🎬 <b>Video qabul qilindi</b>"
        + (f" ({item.duration_sec:.0f}s)" if item.duration_sec else "")
        + "\nShablonni tanlang yoki o'zingiz sozlang, so'ng <b>▶️ Boshlash</b>ni bosing."
    )
    return f"{head}\n\n<i>{describe_options(item.options)}</i>"


def _format_rejection(check: EnqueueCheck, settings: Settings) -> str:
    if check.reason == "active_limit":
        return "⏳ Navbatda videongiz bor. U tayyor bo'lgach keyingisini yuboring."
    if check.reason == "hourly_limit":
        return f"🚫 Soatlik limit tugadi ({settings.user_hourly_limit} ta video/soat). Keyinroq urinib ko'ring."
    if check.reason == "queue_full":
        return "🚦 Server navbati to'la. Bir necha daqiqadan so'ng urinib ko'ring."
    return "❌ Hozir videoni qabul qila olmayman. Keyinroq urinib ko'ring."


def create_router(
    *,
    db: JobDatabase,
    settings: Settings,
    pending: dict[str, PendingSelection],
    has_ai: bool = False,
) -> Router:
    """Create the main aiogram Router with command, video, and callback handlers."""
    router = Router()

    def _prune_pending() -> None:
        cutoff = time.monotonic() - PENDING_TTL_SEC
        for k in [k for k, v in pending.items() if v.created_at < cutoff]:
            pending.pop(k, None)

    async def _user_options(user_id: int) -> EditOptions:
        raw = await db.get_user_prefs(user_id)
        return EditOptions.from_json(raw) if raw else get_preset("reels_dynamic").options

    async def _enqueue(item: PendingSelection, status_message_id: int) -> tuple[int, int]:
        assert item.file_id is not None
        return await db.enqueue_job(
            user_id=item.user_id,
            chat_id=item.chat_id,
            file_id=item.file_id,
            file_unique_id=item.file_unique_id,
            file_size_bytes=item.file_size_bytes,
            duration_sec=item.duration_sec,
            style=matching_preset(item.options) or "custom",
            status_message_id=status_message_id,
            options_json=item.options.to_json(),
        )

    @router.message(Command("start", "help"))
    async def cmd_start(message: Message) -> None:
        presets = "\n".join(f"• <b>{p.title}</b> — {p.description}" for p in PRESETS.values())
        ai_line = (
            "🧠 AI yoqilgan: nutq aniq taniladi, takror/xato gaplar ma'nosiga qarab kesiladi, subtitr imlosi tuzatiladi.\n"
            if has_ai
            else "🧠 Lokal rejim: takrorlar algoritm bilan topiladi (AI uchun API_KEYS sozlang).\n"
        )
        await message.answer(
            "👋 <b>Reels &amp; Stories Avto-Montaj</b>\n\n"
            "Menga video yuboring, men:\n"
            "• uzun pauzalar, «eee/mmm» va qayta olingan gaplarni kesaman (tabiiy pauzalar qoladi)\n"
            "• karaoke uslubidagi subtitr qo'shaman (so'zlar ovoz bilan sinxron yonadi)\n"
            "• 9:16 / 4:5 / 1:1 formatga keltiraman, zoom va ovozni tozalayman\n\n"
            f"{ai_line}\n"
            f"<b>Shablonlar:</b>\n{presets}\n\n"
            "Buyruqlar: /settings — standart sozlamalar, /cancel — navbatdagi videoni bekor qilish\n\n"
            f"<b>Limitlar:</b> {settings.max_duration_sec}s gacha, {settings.max_file_mb} MB gacha, "
            f"soatiga {settings.user_hourly_limit} ta video.",
            parse_mode="HTML",
        )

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
        )
        pending[token] = item
        await message.answer(
            panel_text(item),
            parse_mode="HTML",
            reply_markup=build_panel(token, item.options, has_ai=has_ai, save_mode=True),
        )

    @router.message(Command("cancel"))
    async def cmd_cancel(message: Message) -> None:
        if message.from_user is None:
            return
        rows = await db.cancel_pending_jobs(message.from_user.id)
        if not rows:
            await message.answer("Navbatda kutayotgan videongiz yo'q (ishlanayotgan video to'xtatilmaydi).")
            return
        for job_id, chat_id, status_id in rows:
            if status_id:
                with contextlib.suppress(Exception):
                    await message.bot.edit_message_text(  # type: ignore[union-attr]
                        chat_id=chat_id, message_id=status_id, text=f"🚫 #{job_id} bekor qilindi."
                    )
        await message.answer(f"🚫 {len(rows)} ta video navbatdan olib tashlandi.")

    @router.message(Command("stats"))
    async def cmd_stats(message: Message) -> None:
        user_id = message.from_user.id if message.from_user else 0
        if not settings.admin_ids or user_id not in settings.admin_ids:
            await message.answer("⛔ Bu buyruq faqat adminlar uchun.")
            return
        stats = await db.get_stats()
        await message.answer(
            "📊 <b>Navbat statistikasi</b>\n"
            f"• Kutmoqda: <code>{stats['pending']}</code>\n"
            f"• Ishlanmoqda: <code>{stats['processing']}</code>\n"
            f"• Tayyor: <code>{stats['done']}</code>\n"
            f"• Xato: <code>{stats['failed']}</code>\n"
            f"• Jami: <code>{stats['total']}</code>",
            parse_mode="HTML",
        )

    @router.message(F.video | F.video_note | (F.document & F.document.mime_type.startswith("video/")))
    async def handle_video(message: Message) -> None:
        if message.from_user is None:
            return
        _prune_pending()
        user_id = message.from_user.id

        media = message.video or message.video_note or message.document
        if media is None:
            return
        file_size = int(getattr(media, "file_size", 0) or 0)
        duration = float(getattr(media, "duration", 0) or 0.0)

        if file_size > settings.max_file_bytes:
            await message.reply(
                f"❌ Video juda katta ({file_size / (1024 * 1024):.1f} MB). "
                f"Maksimal: {settings.max_file_mb} MB.\n"
                "💡 Telegram'da «Siqish» (compress) yoqilgan holda yuboring."
            )
            return
        if duration > settings.max_duration_sec:
            await message.reply(
                f"❌ Video juda uzun ({duration:.0f}s). Maksimal: {settings.max_duration_sec}s."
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

        options = await _user_options(user_id)
        item = PendingSelection(
            user_id=user_id,
            chat_id=message.chat.id,
            file_id=media.file_id,
            file_unique_id=media.file_unique_id,
            file_size_bytes=file_size,
            duration_sec=duration,
            created_at=time.monotonic(),
            options=options,
        )

        # Shortcut: caption with a preset key (e.g. "reels_dynamic") starts immediately.
        caption_key = (message.caption or "").strip().lower()
        if caption_key in PRESETS:
            item.options = dataclasses.replace(
                PRESETS[caption_key].options, language=options.language, highlight=options.highlight
            )
            status = await message.reply("⏳ Navbatga qo'shilmoqda...")
            job_id, position = await _enqueue(item, status.message_id)
            await status.edit_text(f"📥 #{job_id} navbatda ({PRESETS[caption_key].title}). O'rni: {position}")
            return

        token = secrets.token_urlsafe(6)
        pending[token] = item
        await message.reply(
            panel_text(item),
            parse_mode="HTML",
            reply_markup=build_panel(token, item.options, has_ai=has_ai, save_mode=False),
        )

    async def _get_item(callback: CallbackQuery, token: str) -> PendingSelection | None:
        item = pending.get(token)
        if item is None:
            await callback.answer("Bu menyu eskirgan. Videoni qayta yuboring.", show_alert=True)
            return None
        if callback.from_user.id != item.user_id:
            await callback.answer("Bu tugmalar boshqa foydalanuvchiniki.", show_alert=True)
            return None
        return item

    async def _refresh(callback: CallbackQuery, token: str, item: PendingSelection) -> None:
        if callback.message is None:
            return
        with contextlib.suppress(Exception):
            await callback.message.edit_text(  # type: ignore[union-attr]
                panel_text(item),
                parse_mode="HTML",
                reply_markup=build_panel(token, item.options, has_ai=has_ai, save_mode=item.file_id is None),
            )

    @router.callback_query(F.data.regexp(r"^[pct]:"))
    async def handle_option(callback: CallbackQuery) -> None:
        parts = (callback.data or "").split(":", 2)
        if len(parts) != 3:
            await callback.answer()
            return
        kind, token, arg = parts
        item = await _get_item(callback, token)
        if item is None:
            return
        opts = item.options
        if kind == "p" and arg in PRESETS:
            # Presets change the editing look but keep personal choices (language, colour, format).
            item.options = dataclasses.replace(
                PRESETS[arg].options,
                language=opts.language,
                highlight=opts.highlight,
                aspect=opts.aspect,
                srt=opts.srt,
                hook=opts.hook,
            )
            await callback.answer(PRESETS[arg].title)
        elif kind == "c" and arg in CYCLE_FIELDS:
            values = CYCLE_FIELDS[arg][1]
            cur = getattr(opts, arg)
            nxt = values[(values.index(cur) + 1) % len(values)] if cur in values else values[0]
            item.options = dataclasses.replace(opts, **{arg: nxt})
            await callback.answer(_value_title(arg, nxt))
        elif kind == "t" and arg in TOGGLE_FIELDS:
            item.options = dataclasses.replace(opts, **{arg: not getattr(opts, arg)})
            await callback.answer()
        else:
            await callback.answer()
            return
        await _refresh(callback, token, item)

    @router.callback_query(F.data.startswith("x:"))
    async def handle_cancel(callback: CallbackQuery) -> None:
        token = (callback.data or "").split(":", 1)[1]
        item = await _get_item(callback, token)
        if item is None:
            return
        pending.pop(token, None)
        await callback.answer("Bekor qilindi")
        if callback.message is not None:
            with contextlib.suppress(Exception):
                await callback.message.edit_text("❌ Bekor qilindi.")  # type: ignore[union-attr]

    @router.callback_query(F.data.startswith("go:"))
    async def handle_go(callback: CallbackQuery) -> None:
        token = (callback.data or "").split(":", 1)[1]
        item = await _get_item(callback, token)
        if item is None or callback.message is None:
            return

        await db.save_user_prefs(item.user_id, item.options.to_json())
        if item.file_id is None:
            pending.pop(token, None)
            await callback.answer("Saqlandi")
            with contextlib.suppress(Exception):
                await callback.message.edit_text(  # type: ignore[union-attr]
                    f"💾 Saqlandi.\n<i>{describe_options(item.options)}</i>", parse_mode="HTML"
                )
            return

        check = await db.check_enqueue_allowed(
            item.user_id,
            max_queue_size=settings.max_queue_size,
            user_max_active_jobs=settings.user_max_active_jobs,
            user_hourly_limit=settings.user_hourly_limit,
        )
        if not check.allowed:
            await callback.answer(_format_rejection(check, settings), show_alert=True)
            return

        pending.pop(token, None)
        job_id, position = await _enqueue(item, callback.message.message_id)
        await callback.answer("Navbatga qo'shildi")
        with contextlib.suppress(Exception):
            await callback.message.edit_text(  # type: ignore[union-attr]
                f"📥 <b>#{job_id}</b> navbatda · o'rni: {position}\n"
                f"<i>{describe_options(item.options)}</i>\n\nTayyor bo'lishi bilan shu yerga yuboraman.",
                parse_mode="HTML",
            )

    return router


def check_ffmpeg(settings: Settings) -> None:
    """Fail fast with a clear message if ffmpeg is missing or cannot burn subtitles."""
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


async def main() -> None:
    """Initialize services, clean stale temp dirs, and run bot + worker."""
    settings = load_settings()
    setup_logging(settings)
    check_ffmpeg(settings)
    cleanup_stale_tmp(settings.tmp_dir)

    db = JobDatabase(settings.db_path)
    await db.connect()
    await db.recover_stale_processing_jobs()

    key_manager = KeyManager(settings.api_keys, cooldown_sec=settings.key_cooldown_sec)
    editor = VideoEditor(settings=settings, key_manager=key_manager)

    session = None
    if settings.bot_api_url:
        session = AiohttpSession(api=TelegramAPIServer.from_base(settings.bot_api_url, is_local=True))
    bot = Bot(token=settings.bot_token, session=session)
    worker = JobWorker(bot=bot, db=db, editor=editor, settings=settings)

    dp = Dispatcher()
    pending: dict[str, PendingSelection] = {}
    dp.include_router(create_router(db=db, settings=settings, pending=pending, has_ai=key_manager.has_keys))

    with contextlib.suppress(Exception):
        await bot.set_my_commands(
            [
                BotCommand(command="start", description="Bot haqida"),
                BotCommand(command="settings", description="Standart sozlamalar"),
                BotCommand(command="cancel", description="Navbatdagi videoni bekor qilish"),
            ]
        )

    worker_task = asyncio.create_task(worker.run(), name="job-worker")
    logger.info(
        "Bot polling started (AI keys: %d, transcribe=%s, ffmpeg=%s).",
        len(settings.api_keys), settings.transcribe_backend, settings.ffmpeg_bin,
    )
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
