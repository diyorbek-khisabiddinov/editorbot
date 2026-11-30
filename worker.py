"""Single sequential background worker for video editing jobs."""

from __future__ import annotations

import asyncio
import logging
import shutil
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import FSInputFile

from config import Settings
from db import Job, JobDatabase
from editor import VideoEditor
from styles import get_style

logger = logging.getLogger(__name__)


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
            )
        except TelegramBadRequest:
            pass
        except Exception:
            logger.debug("Failed to edit status message for job_id=%d", job.id, exc_info=True)

    async def _execute_job(self, job: Job) -> None:
        job_dir: Path = self.settings.tmp_dir / f"job_{job.id}"
        style = get_style(job.style)
        logger.info(
            "Starting job_id=%d user_id=%d style=%s duration=%.1fs",
            job.id,
            job.user_id,
            style.key,
            job.duration_sec,
        )

        try:
            job_dir.mkdir(parents=True, exist_ok=True)
            await self._safe_edit_status(
                job,
                f"⚙️ Processing job #{job.id} ({style.title})...\n"
                "Downloading video and running local AI transcription.",
            )

            tg_file = await self.bot.get_file(job.file_id)
            if not tg_file.file_path:
                raise RuntimeError("Telegram did not return a downloadable file path.")

            input_path = job_dir / "input.mp4"
            await self.bot.download_file(tg_file.file_path, destination=input_path)

            await self._safe_edit_status(
                job,
                f"🎬 Editing job #{job.id} ({style.title})...\n"
                "Trimming long silences, formatting 9:16, and burning subtitles.",
            )

            result = await self.editor.process_video(
                job_id=job.id,
                input_path=input_path,
                job_dir=job_dir,
                style_key=style.key,
            )

            cuts_info = f" | ✂️ {result.ai_cuts} AI cut(s)" if result.ai_cuts > 0 else ""
            caption = (
                f"✅ Ready! Style: {style.title}\n"
                f"⏱ {result.original_duration_sec:.1f}s → {result.edited_duration_sec:.1f}s | "
                f"💬 {result.subtitle_count} subtitle lines{cuts_info}"
            )
            if result.ai_caption:
                caption = f"{caption}\n\n{result.ai_caption}"[:1024]
            await self.bot.send_video(
                chat_id=job.chat_id,
                video=FSInputFile(result.output_path),
                caption=caption,
                width=1080,
                height=1920,
                duration=max(1, int(round(result.edited_duration_sec))),
                supports_streaming=True,
            )

            await self.db.mark_done(job.id)
            await self._safe_edit_status(job, f"✅ Job #{job.id} completed!")
            logger.info(
                "Completed job_id=%d (%.1fs -> %.1fs, subtitles=%d).",
                job.id,
                result.original_duration_sec,
                result.edited_duration_sec,
                result.subtitle_count,
            )

        except TimeoutError:
            err_msg = f"Job timed out after {self.settings.job_timeout_sec}s."
            logger.error("Job #%d timed out.", job.id)
            await self.db.mark_failed(job.id, err_msg)
            await self._safe_edit_status(
                job,
                f"⏱ Job #{job.id} timed out ({self.settings.job_timeout_sec}s limit). "
                "Please try a shorter clip.",
            )
        except Exception as exc:
            logger.exception("Job #%d failed: %s", job.id, exc)
            await self.db.mark_failed(job.id, str(exc))
            await self._safe_edit_status(
                job,
                f"❌ Job #{job.id} failed: {exc}",
            )
        finally:
            shutil.rmtree(job_dir, ignore_errors=True)
            logger.debug("Cleaned up temp directory %s", job_dir)
