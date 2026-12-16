"""Telegram side of link downloads: a link in a message -> the video back, with a "✂️ Edit" button.

A link never starts an editing job by itself. The video is sent back as it is; editing starts
only when the user presses "✂️ Montaj qilish" under it (handled in bot.py).
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import logging
import time
from collections import Counter

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import (
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    ReplyParameters,
    User,
)

from config import Settings
from db import JobDatabase
from downloader import (
    PLATFORM_TITLES,
    SUPPORTED_LIST,
    LinkDownloader,
    LinkError,
    cleanup,
    find_link,
)
from i18n import fmt_dur, guess_lang, norm_lang, t

logger = logging.getLogger(__name__)

EDIT_CALLBACK = "le:"  # + owner user id; handled in bot.py


def edit_keyboard(user_id: int, lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=t(lang, "dl.btn_edit"), callback_data=f"{EDIT_CALLBACK}{user_id}")
    ]])


def can_edit(settings: Settings, duration: float, size: int) -> bool:
    """The edit button only when the editor will accept this video (length and download size)."""
    return 0 < duration <= settings.duration_limit_with_grace and 0 < size <= settings.max_file_bytes


def failure_text(lang: str, reason: str, platform: str, settings: Settings, max_duration_sec: int) -> str:
    key = f"dl.e.{reason}"
    try:
        return t(lang, key, platform=PLATFORM_TITLES.get(platform, platform), sites=SUPPORTED_LIST,
                 max_dur=fmt_dur(max_duration_sec))
    except KeyError:
        return t(lang, "dl.e.other")


def _too_big_upload(exc: Exception) -> bool:
    text = f"{type(exc).__name__} {exc}".lower()
    return "entitytoolarge" in text or "too large" in text or "too big" in text


def create_link_router(*, db: JobDatabase, settings: Settings, downloader: LinkDownloader) -> Router:
    router = Router()
    tasks: set[asyncio.Task] = set()

    async def _lang(user: User) -> str:
        return norm_lang(await db.get_ui_lang(user.id) or guess_lang(user.language_code))

    async def _log(user_id: int, kind: str, detail: str | None = None) -> None:
        try:
            await db.log_event(user_id, kind, detail)
        except Exception:  # noqa: BLE001 - statistics must never break the bot
            logger.debug("Could not log %s event.", kind, exc_info=True)

    @router.message(Command("ytdlp"))
    async def cmd_ytdlp(message: Message) -> None:
        """Admin: yt-dlp version, cookies, queue, last errors. `/ytdlp update` upgrades yt-dlp."""
        user = message.from_user
        if user is None or user.id not in settings.admin_ids:
            logger.info("Ignored admin command from non-admin user %s.", getattr(user, "id", "?"))
            return
        arg = ((message.text or "").split(maxsplit=1) + [""])[1].strip().lower()
        if arg in ("update", "yangila", "upgrade"):
            note = await message.answer("⏳ yt-dlp yangilanyapti (yuklashlar tugashini kutadi)...")
            ok, info = await downloader.update()
            text = f"{'✅' if ok else '❌'} yt-dlp: {html.escape(info)}"
            with contextlib.suppress(Exception):
                await note.edit_text(text[:4000])
                return
            await message.answer(text[:4000])
            return
        lines = downloader.status_lines()
        await message.answer(
            "📥 <b>Link orqali yuklash</b>\n<pre>" + html.escape("\n".join(lines))[:3600]
            + "</pre>\n/ytdlp update — yt-dlp ni yangilash",
            parse_mode="HTML",
        )

    @router.message(F.chat.type == "private", F.text, ~F.text.startswith("/"))
    async def handle_link(message: Message) -> None:
        user = message.from_user
        if user is None or user.is_bot:
            return
        found = find_link(message.text)
        if not found.any_url:
            return  # plain text: same as before, no answer
        lang = await _lang(user)
        if found.url is None or found.platform is None:
            await _log(user.id, "link_in", "unsupported")
            await message.reply(t(lang, "dl.unsupported", sites=SUPPORTED_LIST))
            return
        url, platform = found.url, found.platform
        await _log(user.id, "link_in", platform)
        if not downloader.available:
            await _log(user.id, "link_fail", f"{platform}:off")
            await message.reply(t(lang, "dl.off"))
            return

        hit = downloader.cached(url)
        if hit is not None:
            try:
                await message.reply_video(
                    video=hit.file_id,
                    caption=t(lang, "dl.caption", platform=PLATFORM_TITLES[platform]),
                    reply_markup=edit_keyboard(user.id, lang) if can_edit(settings, hit.duration, hit.size) else None,
                )
                await _log(user.id, "link_ok", f"{platform}:cache")
                return
            except Exception:  # noqa: BLE001 - the file id can expire; download it again
                logger.info("Cached video for a %s link could not be resent; downloading again.", platform)
                downloader.forget(url)

        unlimited = settings.is_unlimited(user.id, user.username) or user.id in settings.admin_ids
        adm = downloader.admit(user.id, unlimited=unlimited)
        if not adm.allowed:
            await _log(user.id, "link_reject", adm.reason)
            if adm.reason == "user_busy":
                await message.reply(t(lang, "dl.busy"))
            elif adm.reason == "hourly":
                wait = max(1, int(adm.retry_after_sec // 60) + 1)
                await message.reply(t(lang, "dl.hourly", limit=downloader.settings.user_hourly_limit, wait=wait))
            elif adm.reason == "queue_full":
                await message.reply(t(lang, "dl.queue_full"))
            else:
                await message.reply(t(lang, "dl.off"))
            return
        try:
            status = await message.reply(
                t(lang, "dl.queued", n=adm.position) if adm.position else t(lang, "dl.working")
            )
        except Exception:
            downloader.release(user.id)
            raise
        task = asyncio.create_task(_run(message, status, url, platform, lang, user.id), name="link-download")
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    async def _run(message: Message, status: Message, url: str, platform: str, lang: str, user_id: int) -> None:
        title = PLATFORM_TITLES[platform]
        started = time.monotonic()
        shown = {"download": bool(status.text and status.text == t(lang, "dl.working"))}

        async def on_stage(stage: str) -> None:
            if shown.get(stage):
                return
            shown[stage] = True
            with contextlib.suppress(Exception):
                await status.edit_text(t(lang, "dl.working" if stage == "download" else "dl.compress"))

        try:
            result = await downloader.fetch(url, platform, on_stage)
            try:
                sent = await message.bot.send_video(  # type: ignore[union-attr]
                    chat_id=message.chat.id,
                    video=FSInputFile(result.path, filename=f"{platform}.mp4"),
                    reply_parameters=ReplyParameters(
                        message_id=message.message_id, allow_sending_without_reply=True
                    ),
                    caption=t(lang, "dl.caption", platform=title),
                    duration=int(round(result.duration)) or None,
                    width=result.width or None,
                    height=result.height or None,
                    supports_streaming=True,
                    reply_markup=edit_keyboard(user_id, lang)
                    if can_edit(settings, result.duration, result.size) else None,
                    request_timeout=600,
                )
            except Exception as exc:  # noqa: BLE001
                if _too_big_upload(exc):
                    raise LinkError("too_big", str(exc)) from exc
                raise
            finally:
                cleanup(result.workdir)
            video = getattr(sent, "video", None)
            if video is not None:
                downloader.remember(url, video.file_id, result.duration, int(video.file_size or result.size))
            with contextlib.suppress(Exception):
                await status.delete()
            await _log(user_id, "link_ok", f"{platform}:{'compressed' if result.compressed else result.attempt}")
            logger.info("Link %s sent in %.1f s (%.1f MB).", platform, time.monotonic() - started,
                        result.size / 1048576)
        except LinkError as exc:
            await _log(user_id, "link_fail", f"{platform}:{exc.reason}")
            await downloader.record_failure(platform, exc.reason, exc.detail)
            with contextlib.suppress(Exception):
                await status.edit_text(failure_text(lang, exc.reason, platform, settings, downloader.settings.max_duration_sec))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.exception("Link download for %s failed.", platform)
            await _log(user_id, "link_fail", f"{platform}:other")
            await downloader.record_failure(platform, "other", f"{type(exc).__name__}: {exc}")
            with contextlib.suppress(Exception):
                await status.edit_text(t(lang, "dl.e.other"))
        finally:
            downloader.release(user_id)

    return router


async def link_report(db: JobDatabase, days: int, now: float | None = None) -> str:
    """Lines for /stats: links received, sent, failed (by site and reason)."""
    since = (time.time() if now is None else now) - days * 86400
    rows = await db.fetch_all(
        "SELECT kind, detail, COUNT(*) AS n, COUNT(DISTINCT user_id) AS u FROM events "
        "WHERE ts >= ? AND kind IN ('link_in', 'link_ok', 'link_fail', 'link_reject', 'link_edit') "
        "GROUP BY kind, detail;",
        (since,),
    )
    if not rows:
        return ""
    got: Counter = Counter()
    ok: Counter = Counter()
    fail: Counter = Counter()
    reasons: Counter = Counter()
    rejects: Counter = Counter()
    edits = 0
    users = 0
    for row in rows:
        kind, detail, n = str(row["kind"]), str(row["detail"] or ""), int(row["n"])
        site = detail.split(":", 1)[0]
        if kind == "link_in":
            got[site] += n
            users += int(row["u"])
        elif kind == "link_ok":
            ok[site] += n
        elif kind == "link_fail":
            fail[site] += n
            reasons[detail.split(":", 1)[1] if ":" in detail else "other"] += n
        elif kind == "link_reject":
            rejects[detail or "?"] += n
        elif kind == "link_edit":
            edits += n

    def title(site: str) -> str:
        return "boshqa sayt" if site == "unsupported" else PLATFORM_TITLES.get(site, site)

    lines = [f"📥 <b>Linklar</b> ({days} kun): {sum(got.values())} ta · ✅ {sum(ok.values())} · ❌ {sum(fail.values())}"]
    for site, n in got.most_common(6):
        part = f"• {html.escape(title(site))}: {n}"
        if site != "unsupported":
            part += f" (✅ {ok[site]}, ❌ {fail[site]})"
        lines.append(part)
    if reasons:
        lines.append("Xato sabablari: " + " · ".join(f"{html.escape(r)} {n}" for r, n in reasons.most_common(5)))
    if rejects:
        lines.append("Rad etilgan: " + " · ".join(f"{html.escape(r)} {n}" for r, n in rejects.most_common(4)))
    if edits:
        lines.append(f"Yuklangandan keyin montajga: {edits}")
    lines.append("Batafsil: /ytdlp")
    return "\n".join(lines)


async def ytdlp_maintenance(downloader: LinkDownloader, notify, every_sec: float = 86400.0) -> None:  # type: ignore[no-untyped-def]
    """Once a day: auto-update yt-dlp (YTDLP_AUTO_UPDATE=1) or warn admins when it is old or missing."""
    while True:
        await asyncio.sleep(every_sec)
        try:
            if downloader.settings.auto_update:
                ok, info = await downloader.update()
                if not ok:
                    await notify(f"⚠️ yt-dlp avto-yangilanmadi: {info[:500]}")
            else:
                await downloader.check_version()
            problem = downloader.version_problem()
            if problem:
                await notify("⚠️ " + problem)
        except Exception:  # noqa: BLE001
            logger.warning("yt-dlp daily check failed.", exc_info=True)

