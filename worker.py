"""Single sequential background worker for video editing jobs."""

from __future__ import annotations

import asyncio
import contextlib
import html
import logging
import shutil
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.types import FSInputFile

from config import LOCAL_API_WORKDIR, Settings
from db import Job, JobDatabase
from app_upload import APP_VIDEO
from downloader import find_kept, keep_for_a_day
from editor import CaptionPlan, VideoEditor
from i18n import fmt_dur, has, norm_lang, summary, t
from retention import after_video_keyboard, reward_inviter
from render_check import RenderError
from styles import EditOptions, get_preset

logger = logging.getLogger(__name__)

KEEP_FREE_DISK = 5 * 1024**3  # finished videos stay for the Mini App only while the disk has this much left

# (i18n key, start %, end %) for each pipeline stage, used to draw one smooth progress bar.
STAGES: dict[str, tuple[str, float, float]] = {
    "download": ("st.download", 0, 5),
    "audio": ("st.audio", 5, 8),
    "transcribe": ("st.transcribe", 8, 45),
    "analyze": ("st.analyze", 45, 55),
    "render": ("st.render", 55, 90),
    "check": ("st.check", 90, 92),
    "repair": ("st.repair", 92, 96),
    "recheck": ("st.check", 96, 97),
    "send": ("st.send", 97, 100),
}


class FileTooBig(Exception):
    """Telegram would not hand the bot this file: over the Bot API server's download limit."""

    def __init__(self, size_bytes: int, max_mb: int, detail: str) -> None:
        super().__init__(f"file is too big ({size_bytes / 1048576:.1f} MB, limit {max_mb} MB): {detail}")
        self.size_bytes = size_bytes
        self.max_mb = max_mb


def _bar(pct: float, width: int = 12) -> str:
    filled = int(round(width * pct / 100))
    return "▰" * filled + "▱" * (width - filled)


def describe_options(opts: EditOptions, lang: str | None = None) -> str:
    return summary(opts, lang)


def format_error(exc: BaseException, settings: Settings, lang: str | None = None) -> str:
    if isinstance(exc, RenderError):
        return t(lang, "e.check")
    text = str(exc)
    if isinstance(exc, ValueError) and "exceeds limit" in text:
        return t(lang, "e.too_long", max_dur=fmt_dur(settings.max_duration_sec))
    if "No video stream" in text:
        return t(lang, "e.no_video")
    if "file is too big" in text.lower():
        return t(lang, "e.too_big", max_mb=settings.max_file_mb)
    return t(lang, "e.generic")


def short_error(exc: BaseException, limit: int = 600) -> str:
    """One line with the real reason, for admins: exception type and its message."""
    text = " ".join(str(exc).split())
    line = f"{type(exc).__name__}: {text}" if text else type(exc).__name__
    return line if len(line) <= limit else line[: limit - 1] + "…"


POST_CAPTION_LIMIT = 3500  # Telegram allows 4096 characters; room left for the header line


def post_caption_html(lang: str, caption: str) -> str:
    """The ready post text as one <pre> block: Telegram puts a Copy button on it."""
    body = caption.strip()[:POST_CAPTION_LIMIT]
    return t(lang, "done.post") + "\n<pre>" + html.escape(body, quote=False) + "</pre>"


def done_status(lang: str, done_no: int | None, summary: str) -> str:
    """The status line once a video is ready: its place among all finished videos (#90)."""
    if done_no:
        return t(lang, "done.status", n=done_no, summary=summary)
    return t(lang, "done.status_plain", summary=summary)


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
        self._resume = asyncio.Event()  # cleared = paused: no new job is started
        self._resume.set()
        self._idle = asyncio.Event()  # set while no job is being claimed or edited
        self._idle.set()
        self.current_job_id: int | None = None
        self.reasons: dict[int, str] = {}  # failed job -> what the user was told, for the Mini App
        self.keep_output: Callable[[], bool] = lambda: False  # bot.py: can the Mini App show videos now?
        # bot.py: the app's own buttons for a finished video (language, job, private chat), None without the app
        self.app_markup: Callable[[str, int, bool], Awaitable[Any]] | None = None
        self.progress: dict[int, tuple[str, float]] = {}  # running job -> (step, percent), for the Mini App

    def _tell_app(self, job_id: int, text: str) -> str:
        self.reasons[job_id] = text
        for old in list(self.reasons)[:-200]:
            del self.reasons[old]
        return text

    async def _after_video(self, job: Any, lang: str, editable: bool) -> Any:
        if not self.settings.retention.after_video_buttons:
            return None
        if self.app_markup is not None:
            with contextlib.suppress(Exception):  # the video matters more than its buttons
                if markup := await self.app_markup(lang, job.id, job.chat_id == job.user_id):
                    return markup
        return after_video_keyboard(lang, job.id, editable=editable)

    def _keep_for_app(self, job_id: int, path: Path) -> None:
        with contextlib.suppress(OSError):
            if shutil.disk_usage(self.settings.tmp_dir).free > KEEP_FREE_DISK:
                keep_for_a_day(self.settings.tmp_dir, f"out:{job_id}", path)

    def stop(self) -> None:
        """Signal the worker loop to stop after the current poll/job."""
        self._stop_event.set()
        self._resume.set()

    def pause(self) -> None:
        """Start no new job (the running one finishes). Queued jobs wait in SQLite."""
        self._resume.clear()

    def resume(self) -> None:
        self._resume.set()

    @property
    def paused(self) -> bool:
        return not self._resume.is_set()

    @property
    def busy(self) -> bool:
        return not self._idle.is_set()

    async def wait_idle(self) -> None:
        """Return once no job is running (call pause() first, or a new one may start)."""
        await self._idle.wait()

    async def run(self) -> None:
        """Main sequential worker loop."""
        logger.info("Sequential JobWorker started (poll_interval=%.1fs).", self.settings.worker_poll_interval_sec)
        while not self._stop_event.is_set():
            try:
                if not self._resume.is_set():
                    # Paused for an update or restart: wait without claiming anything.
                    await self._resume.wait()
                    continue
                self._idle.clear()
                try:
                    job = await self.db.claim_next_job()
                    if job is not None:
                        self.current_job_id = job.id
                        await self._execute_job(job)
                finally:
                    self.current_job_id = None
                    self._idle.set()
                if job is None:
                    try:
                        await asyncio.wait_for(
                            self._stop_event.wait(),
                            timeout=self.settings.worker_poll_interval_sec,
                        )
                    except TimeoutError:
                        continue
                    continue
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

    async def _notify_admins(self, job: Job, detail: str, stage: str) -> None:
        """Tell admins (other than the sender, who already sees it) why a video failed."""
        text = f"⚠️ {job.id}-video (foydalanuvchi {job.user_id}) tayyor bo'lmadi, bosqich: {stage}.\n{detail}"
        for admin_id in list(self.settings.admin_ids):  # a copy: admins can be added meanwhile
            if admin_id == job.user_id:
                continue
            try:
                await self.bot.send_message(admin_id, text[:4000])
            except Exception:  # noqa: BLE001 - an alert must never break the worker
                logger.debug("Could not alert admin %d about job #%d.", admin_id, job.id, exc_info=True)

    async def _download(self, job: Job, destination: Path) -> None:
        kept = find_kept(self.settings.tmp_dir, job.file_unique_id)
        if kept is not None:
            # A video the bot downloaded from a link: already here, even over Telegram's 20 MB.
            await asyncio.to_thread(shutil.copyfile, kept, destination)
            return
        if str(job.file_id).startswith(APP_VIDEO):
            raise RuntimeError("this video from the Mini App was kept for 24 hours and is gone")
        # A local server downloads the whole file from Telegram before getFile answers, and a
        # big file on a slow network needs longer than the default 60 s for either step.
        wait = self.settings.transfer_timeout(job.file_size_bytes)
        try:
            tg_file = await self.bot.get_file(job.file_id, request_timeout=int(wait))
        except TelegramBadRequest as exc:
            if "file is too big" in str(exc).lower():
                raise FileTooBig(int(job.file_size_bytes or 0), self.settings.max_file_mb, str(exc)) from exc
            raise
        if not tg_file.file_path:
            raise RuntimeError("Telegram did not return a downloadable file path.")
        local = Path(tg_file.file_path)
        files_dir = self.settings.bot_api_files_dir
        if self.settings.bot_api_url and files_dir and local.is_absolute():
            # The server runs in Docker: map its working dir onto the mounted host folder.
            with contextlib.suppress(ValueError):
                local = files_dir / local.relative_to(LOCAL_API_WORKDIR)
        if self.settings.bot_api_url and local.is_absolute() and local.exists():
            # Local Bot API server (--local) returns a path on this machine.
            await asyncio.to_thread(shutil.copyfile, local, destination)
            return
        await self.bot.download_file(tg_file.file_path, destination=destination, timeout=int(wait))

    async def _send_video(self, job: Job, video_kwargs: dict, path: Path) -> None:
        """Upload the result. A slow network gets a size-based timeout and one more try."""
        size = path.stat().st_size if path.exists() else 0
        wait = int(self.settings.transfer_timeout(size))
        for attempt in (1, 2):
            video_kwargs["video"] = FSInputFile(path)  # a fresh file object for every try
            try:
                await self.bot.send_video(**video_kwargs, request_timeout=wait)
                return
            except TelegramNetworkError:
                if attempt == 2:
                    raise
                logger.warning("job_id=%d upload of %.1f MB timed out or broke off; trying once more.",
                               job.id, size / 1048576, exc_info=True)
                await asyncio.sleep(3)
                wait = min(3600, wait * 2)

    async def _execute_job(self, job: Job) -> None:
        job_dir: Path = self.settings.tmp_dir / f"job_{job.id}"
        options = EditOptions.from_json(job.options_json) if job.options_json else get_preset(job.style).options
        lang = norm_lang(await self.db.get_ui_lang(job.user_id))
        preview = job.style == "preview"
        summary = html.escape(describe_options(options, lang))
        if preview:
            summary = f"{t(lang, 'clip.title')} · {summary}"
        logger.info(
            "Starting job_id=%d user_id=%d options=%s duration=%.1fs",
            job.id, job.user_id, options.to_json(), job.duration_sec,
        )

        last_edit = [0.0, ""]
        current_stage = ["download"]

        async def progress(stage: str, frac: float) -> None:
            current_stage[0] = stage
            key, lo, hi = STAGES.get(stage, ("st.other", 0, 100))
            label = t(lang, key)
            pct = lo + (hi - lo) * max(0.0, min(1.0, frac))
            self.progress[job.id] = (stage, pct)
            text = f"{summary}\n\n{label}…\n{_bar(pct)} {pct:.0f}%"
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

            if preview:
                input_path = await asyncio.wait_for(
                    self.editor.preview_source(input_path, job_dir), timeout=self.settings.timeout_for(job.duration_sec)
                )
            result = await self.editor.process_video(
                job_id=job.id,
                input_path=input_path,
                job_dir=job_dir,
                options=options,
                progress=progress,
                caption_plan=CaptionPlan.from_json(job.caption_plan_json) if job.caption_plan_json else None,
                video_note=job.media_kind == "video_note",
            )

            if preview:
                lines = [summary, t(lang, "clip.again")]
                lines.extend(html.escape(t(lang, note) if has(note) else note) for note in result.notes)
                await progress("send", 0.)
                await self._send_video(job, dict(
                    chat_id=job.chat_id, caption="\n".join(lines), parse_mode="HTML", supports_streaming=True,
                    width=result.width, height=result.height, duration=round(result.edited_duration_sec),
                ), result.output_path)
                await self.db.mark_done(job.id)
                await self._safe_edit_status(job, t(lang, "clip.title"))
                return
            saved = result.original_duration_sec - result.edited_duration_sec
            lines = [
                t(lang, "done.title"),
                f"⏱ {fmt_dur(result.original_duration_sec)} → {fmt_dur(result.edited_duration_sec)}"
                + (f" (−{fmt_dur(saved)})" if saved >= 1.0 else ""),
            ]
            if result.cut_count:
                lines.append(t(lang, "done.cuts", n=result.cut_count))
            if result.removed_sentences:
                lines.append(t(lang, "done.retakes", n=result.removed_sentences))
            if result.subtitle_count:
                lines.append(t(lang, "done.subs", n=result.subtitle_count))
            for note in result.notes:
                lines.append(f"ℹ️ {html.escape(t(lang, note) if has(note) else note)}")

            plan = result.caption_plan if self.settings.retention.after_video_buttons else None
            video_kwargs = dict(
                chat_id=job.chat_id,
                caption="\n".join(lines),
                parse_mode="HTML",
                width=result.width,
                height=result.height,
                duration=int(round(result.edited_duration_sec)),
                supports_streaming=True,
                reply_markup=await self._after_video(job, lang, plan is not None),
            )
            await progress("send", 0.0)
            await self._send_video(job, video_kwargs, result.output_path)
            done_no = await self.db.mark_done(job.id, plan.to_json() if plan else None)
            try:
                if result.srt_path and result.srt_path.exists():
                    await self.bot.send_document(
                        chat_id=job.chat_id,
                        document=FSInputFile(result.srt_path),
                        caption=t(lang, "done.srt"),
                    )
                if result.post_caption:
                    await self.bot.send_message(
                        chat_id=job.chat_id,
                        text=post_caption_html(lang, result.post_caption),
                        parse_mode="HTML",
                    )
            except Exception:
                logger.warning("job_id=%d could not send an attachment.", job.id, exc_info=True)

            await self._safe_edit_status(job, done_status(lang, done_no, summary))
            if self.keep_output():
                # Watched and saved in the Mini App for a day; Telegram has it in the chat for good.
                await asyncio.to_thread(self._keep_for_app, job.id, result.output_path)
            try:
                # A friend invited this user: their first finished video earns the friend a bonus.
                await reward_inviter(self.db, self.bot, self.settings.retention, job.user_id)
            except Exception:  # noqa: BLE001 - a bonus must never fail a finished video
                logger.warning("Could not reward the inviter of user %d.", job.user_id, exc_info=True)
            logger.info(
                "Completed job_id=%d (%.1fs -> %.1fs, cuts=%d, subtitles=%d).",
                job.id, result.original_duration_sec, result.edited_duration_sec,
                result.cut_count, result.subtitle_count,
            )

        except asyncio.CancelledError:
            # Clean shutdown mid-job: back to the queue without counting it as a crash.
            with contextlib.suppress(Exception):
                await asyncio.shield(self.db.release_job(job.id))
            raise
        except TimeoutError:
            logger.error("Job #%d timed out.", job.id)
            limit = self.settings.timeout_for(job.duration_sec)
            await self.db.mark_failed(job.id, f"Job timed out after {limit}s.", current_stage[0])
            await self._safe_edit_status(job, self._tell_app(job.id, t(lang, "timeout", job_id=job.id, limit=limit)))
            await self._notify_admins(job, f"{limit} soniyada tugamadi", current_stage[0])
        except FileTooBig as exc:
            # Telegram's limit, not a fault of the bot: the user gets a way around it.
            logger.warning("Job #%d: %s", job.id, exc)
            await self.db.mark_failed(job.id, short_error(exc, 1000), "download")
            await self._safe_edit_status(
                job, self._tell_app(job.id, "❌ " + t(lang, "e.too_big", max_mb=exc.max_mb, size=exc.size_bytes / 1048576))
            )
        except Exception as exc:
            logger.exception("Job #%d failed at stage %s: %s", job.id, current_stage[0], exc)
            await self.db.mark_failed(job.id, short_error(exc, 1000), current_stage[0])
            detail = short_error(exc)
            text = self._tell_app(job.id, f"❌ {html.escape(format_error(exc, self.settings, lang))}")
            if job.user_id in self.settings.admin_ids:
                # The admin sent it: show the real reason right here, no need to open bot.log.
                text += f"\n\n<code>#{job.id} {html.escape(current_stage[0])}: {html.escape(detail)}</code>"
            await self._safe_edit_status(job, text)
            await self._notify_admins(job, detail, current_stage[0])
        finally:
            self.progress.pop(job.id, None)
            shutil.rmtree(job_dir, ignore_errors=True)
            logger.debug("Cleaned up temp directory %s", job_dir)
