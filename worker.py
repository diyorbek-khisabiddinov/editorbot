"""Single sequential background worker for video editing jobs."""

from __future__ import annotations

import asyncio
import html
import logging
import shutil
import time
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import FSInputFile

from config import Settings
from db import Job, JobDatabase
from editor import VideoEditor
from styles import CAPTION_STYLES, CUT_PROFILES, EditOptions, get_preset

logger = logging.getLogger(__name__)

# (label, start %, end %) for each pipeline stage, used to draw one smooth progress bar.
_STAGES: dict[str, tuple[str, float, float]] = {
    "download": ("📥 Video yuklab olinmoqda", 0, 5),
    "audio": ("🎧 Ovoz ajratilmoqda", 5, 8),
    "transcribe": ("🧠 Nutq tanilmoqda (AI)", 8, 45),
    "analyze": ("✂️ Montaj rejasi tuzilmoqda", 45, 55),
    "render": ("🎬 Video yig'ilmoqda", 55, 100),
}


def _bar(pct: float, width: int = 12) -> str:
    filled = int(round(width * pct / 100))
    return "▰" * filled + "▱" * (width - filled)


def describe_options(opts: EditOptions) -> str:
    flags = []
    if opts.smart_cut:
        flags.append("aqlli kesish")
    if opts.fillers:
        flags.append("ee-mm yo'q")
    if opts.zoom:
        flags.append("zoom")
    if opts.audio_fix:
        flags.append("ovoz tozalash")
    if opts.color:
        flags.append("rang")
    extra = f" · {', '.join(flags)}" if flags else ""
    return (
        f"{CAPTION_STYLES[opts.captions].title} · {CUT_PROFILES[opts.cut].title} · {opts.aspect}{extra}"
    )


def format_error(exc: BaseException, settings: Settings) -> str:
    text = str(exc)
    if isinstance(exc, ValueError) and "exceeds limit" in text:
        return f"Video juda uzun. Maksimal: {settings.max_duration_sec} soniya."
    if "No video stream" in text:
        return "Faylda video topilmadi."
    if "file is too big" in text.lower():
        return f"Fayl Telegram limitidan katta ({settings.max_file_mb} MB)."
    return "Montajda xatolik yuz berdi. Boshqa video bilan urinib ko'ring."


class JobWorker:
    """Processes SQLite-queued video jobs one at a time to protect CPU and RAM."""

    def __init__(
        self,
        *,
        bot: Bot,
        db: JobDatabase,
        editor: VideoEditor,
        settings: Settings,
    ) -> None:
        self.bot = bot
        self.db = db
        self.editor = editor
        self.settings = settings
        self._stop_event = asyncio.Event()

    def stop(self) -> None:
        """Signal the worker loop to stop after the current poll/job."""
        self._stop_event.set()

    async def run(self) -> None:
        """Main sequential worker loop."""
        logger.info("Sequential JobWorker started (poll_interval=%.1fs).", self.settings.worker_poll_interval_sec)
        while not self._stop_event.is_set():
            try:
                job = await self.db.claim_next_job()
                if job is None:
                    try:
                        await asyncio.wait_for(
                            self._stop_event.wait(),
                            timeout=self.settings.worker_poll_interval_sec,
                        )
                    except TimeoutError:
                        continue
                    continue
                await self._execute_job(job)
            except asyncio.CancelledError:
                logger.info("JobWorker cancelled.")
                raise
            except Exception:
                logger.exception("Unexpected error in JobWorker loop.")
                await asyncio.sleep(self.settings.worker_poll_interval_sec)
        logger.info("JobWorker stopped cleanly.")

    async def _safe_edit_status(self, job: Job, text: str) -> None:
        if job.status_message_id is None:
            return
        try:
            await self.bot.edit_message_text(
                chat_id=job.chat_id,
                message_id=job.status_message_id,
                text=text,
                parse_mode="HTML",
            )
        except TelegramBadRequest:
            pass  # "message is not modified" or message deleted
        except Exception:
            logger.debug("Failed to edit status message for job_id=%d", job.id, exc_info=True)

    async def _download(self, job: Job, destination: Path) -> None:
        tg_file = await self.bot.get_file(job.file_id)
        if not tg_file.file_path:
            raise RuntimeError("Telegram did not return a downloadable file path.")
        local = Path(tg_file.file_path)
        if self.settings.bot_api_url and local.is_absolute() and local.exists():
            # Local Bot API server (--local) returns a path on this machine.
            await asyncio.to_thread(shutil.copyfile, local, destination)
            return
        await self.bot.download_file(tg_file.file_path, destination=destination)

    async def _execute_job(self, job: Job) -> None:
        job_dir: Path = self.settings.tmp_dir / f"job_{job.id}"
        options = EditOptions.from_json(job.options_json) if job.options_json else get_preset(job.style).options
        summary = html.escape(describe_options(options))
        logger.info(
            "Starting job_id=%d user_id=%d options=%s duration=%.1fs",
            job.id, job.user_id, options.to_json(), job.duration_sec,
        )

        last_edit = [0.0, ""]

        async def progress(stage: str, frac: float) -> None:
            label, lo, hi = _STAGES.get(stage, ("⚙️ Ishlanmoqda", 0, 100))
            pct = lo + (hi - lo) * max(0.0, min(1.0, frac))
            text = f"<b>#{job.id}</b> · {summary}\n\n{label}…\n{_bar(pct)} {pct:.0f}%"
            now = time.monotonic()
            # Telegram allows ~1 edit/sec per chat; stay well below.
            if text == last_edit[1] or (now - last_edit[0] < 2.5 and frac < 1.0 and frac > 0.0):
                return
            last_edit[0], last_edit[1] = now, text
            await self._safe_edit_status(job, text)

        try:
            job_dir.mkdir(parents=True, exist_ok=True)
            await progress("download", 0.0)
            input_path = job_dir / "input.mp4"
            await self._download(job, input_path)

            result = await self.editor.process_video(
                job_id=job.id,
                input_path=input_path,
                job_dir=job_dir,
                options=options,
                progress=progress,
            )

            saved = result.original_duration_sec - result.edited_duration_sec
            lines = [
                "✅ <b>Tayyor!</b>",
                f"⏱ {result.original_duration_sec:.1f}s → {result.edited_duration_sec:.1f}s"
                + (f" (−{saved:.1f}s)" if saved > 0.3 else ""),
            ]
            if result.cut_count:
                lines.append(f"✂️ Kesishlar: {result.cut_count}")
            if result.removed_sentences:
                lines.append(f"🔁 Olib tashlangan takror/xato gaplar: {result.removed_sentences}")
            if result.subtitle_count:
                lines.append(f"💬 Subtitrlar: {result.subtitle_count}")
            for note in result.notes:
                lines.append(f"ℹ️ {html.escape(note)}")

            await self.bot.send_video(
                chat_id=job.chat_id,
                video=FSInputFile(result.output_path),
                caption="\n".join(lines),
                parse_mode="HTML",
                width=result.width,
                height=result.height,
                duration=int(round(result.edited_duration_sec)),
                supports_streaming=True,
            )
            if result.srt_path and result.srt_path.exists():
                await self.bot.send_document(
                    chat_id=job.chat_id,
                    document=FSInputFile(result.srt_path),
                    caption="📄 Subtitr fayli (.srt)",
                )
            if result.post_caption:
                await self.bot.send_message(
                    chat_id=job.chat_id,
                    text="📝 <b>Post uchun tayyor matn:</b>\n\n<code>"
                    + html.escape(result.post_caption[:3500])
                    + "</code>",
                    parse_mode="HTML",
                )

            await self.db.mark_done(job.id)
            await self._safe_edit_status(job, f"✅ <b>#{job.id}</b> tayyor · {summary}")
            logger.info(
                "Completed job_id=%d (%.1fs -> %.1fs, cuts=%d, subtitles=%d).",
                job.id, result.original_duration_sec, result.edited_duration_sec,
                result.cut_count, result.subtitle_count,
            )

        except TimeoutError:
            logger.error("Job #%d timed out.", job.id)
            await self.db.mark_failed(job.id, f"Job timed out after {self.settings.job_timeout_sec}s.")
            await self._safe_edit_status(
                job,
                f"⏱ <b>#{job.id}</b>: vaqt limiti ({self.settings.job_timeout_sec}s) tugadi. "
                "Qisqaroq video yuboring.",
            )
        except Exception as exc:
            logger.exception("Job #%d failed: %s", job.id, exc)
            await self.db.mark_failed(job.id, str(exc))
            await self._safe_edit_status(job, f"❌ <b>#{job.id}</b>: {html.escape(format_error(exc, self.settings))}")
        finally:
            shutil.rmtree(job_dir, ignore_errors=True)
            logger.debug("Cleaned up temp directory %s", job_dir)
