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
from pathlib import Path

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
    Admission,
    LinkDownloader,
    LinkError,
    cleanup,
    delete_cookies,
    find_kept,
    find_link,
    keep_for_edit,
    save_cookies,
)
from i18n import fmt_dur, guess_lang, norm_lang, t

logger = logging.getLogger(__name__)

EDIT_CALLBACK = "le:"  # + owner user id; handled in bot.py


def edit_keyboard(user_id: int, lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=t(lang, "dl.btn_edit"), callback_data=f"{EDIT_CALLBACK}{user_id}")
    ]])


def can_edit(settings: Settings, duration: float, size: int, kept: bool = False) -> bool:
    """The edit button only when the editor will accept this video: its length, and a size
    Telegram lets the bot download again (no size limit when the file is kept on disk)."""
    return 0 < duration <= settings.duration_limit_with_grace and (kept or 0 < size <= settings.max_file_bytes)


PROGRESS_EVERY_SEC = 4.0


def failure_text(lang: str, reason: str, platform: str, settings: Settings, max_duration_sec: int) -> str:
    key = f"dl.e.{reason}"
    try:
        return t(lang, key, platform=PLATFORM_TITLES.get(platform, platform), sites=SUPPORTED_LIST,
                 max_dur=fmt_dur(max_duration_sec))
    except KeyError:
        return t(lang, "dl.e.other")


def refusal_text(lang: str, adm: Admission, downloader: LinkDownloader) -> str:
    """Why a link isn't taken now."""
    if adm.reason == "user_busy":
        return t(lang, "dl.busy")
    if adm.reason == "hourly":
        wait = max(1, int(adm.retry_after_sec // 60) + 1)
        return t(lang, "dl.hourly", limit=downloader.settings.user_hourly_limit, wait=wait)
    return t(lang, "dl.queue_full" if adm.reason == "queue_full" else "dl.off")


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
            + "</pre>\n/ytdlp update — yt-dlp ni yangilash\n/cookies — login so'raydigan saytlar uchun",
            parse_mode="HTML",
        )

    def _is_admin(message: Message) -> bool:
        user = message.from_user
        return user is not None and user.id in settings.admin_ids

    @router.message(Command("cookies"))
    async def cmd_cookies(message: Message) -> None:
        """Admin: which sites have a cookie file; `/cookies delete instagram` removes one."""
        if not _is_admin(message):
            return
        folder = downloader.settings.cookies_dir
        if folder is None:
            await message.answer("Cookie papkasi o'chirilgan (YTDLP_COOKIES_DIR bo'sh).")
            return
        parts = (message.text or "").split()
        if len(parts) >= 3 and parts[1].lower() in ("delete", "del", "ochir", "o'chir", "remove"):
            site = parts[2].lower()
            if site not in PLATFORM_TITLES:
                await message.answer("Sayt nomi: " + ", ".join(PLATFORM_TITLES))
                return
            gone = delete_cookies(folder, site)
            await message.answer(f"{'✅ ' + PLATFORM_TITLES[site] + ' cookie o`chirildi.' if gone else 'Bu sayt uchun cookie yo`q edi.'}")
            return
        lines = []
        for site, title in PLATFORM_TITLES.items():
            path = downloader.settings.cookies_for(site)
            if path is not None:
                days = (time.time() - path.stat().st_mtime) / 86400
                lines.append(f"✅ {title}: bor ({days:.0f} kun oldin)")
        await message.answer(
            "🍪 <b>Cookie</b> (Instagram/TikTok ba'zan login so'raydi)\n"
            + ("\n".join(lines) or "Hozircha hech qaysi sayt uchun yo'q.")
            + "\n\nQo'shish: brauzerda <b>zaxira</b> akkaunt bilan saytga kiring, cookies.txt faylini "
            "(Netscape formatida, masalan «Get cookies.txt LOCALLY» kengaytmasi bilan) yuklab oling va "
            "shu chatga <b>fayl</b> qilib yuboring. Bot faylni saqlab, xabaringizni o'chiradi. Asosiy "
            "akkauntingizni ishlatmang: sayt uni bloklashi mumkin.\n"
            "O'chirish: /cookies delete instagram",
            parse_mode="HTML",
        )

    @router.message(F.chat.type == "private", F.document)
    async def handle_cookie_file(message: Message) -> None:
        """An admin's cookies.txt: saved per site (only the supported sites' lines), message deleted."""
        doc = message.document
        if doc is None or not _is_admin(message) or downloader.settings.cookies_dir is None:
            return
        name = (doc.file_name or "").lower()
        if not (name.endswith(".txt") or (doc.mime_type or "").startswith("text/")):
            return
        if (doc.file_size or 0) > 2 * 1024 * 1024:
            await message.answer("Cookie fayl juda katta (2 MB dan ko'p).")
            return
        try:
            text = await _read_document(message, doc.file_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not read a cookie file: %s", exc)
            await message.answer("Faylni o'qib bo'lmadi, yana yuborib ko'ring.")
            return
        if "\t" not in text:
            return  # an ordinary text file, not cookies
        saved = save_cookies(downloader.settings.cookies_dir, text)
        with contextlib.suppress(Exception):
            await message.delete()  # the file holds a sign-in: keep it out of the chat
        if not saved:
            await message.answer("Bu faylda Instagram, TikTok, YouTube va boshqa qo'llanadigan saytlar "
                                 "uchun cookie topilmadi. Netscape formatidagi cookies.txt kerak.")
            return
        logger.info("Admin %s saved cookies for %s.", message.from_user.id, ", ".join(saved))  # type: ignore[union-attr]
        await message.answer(
            "✅ Cookie saqlandi: " + ", ".join(f"{PLATFORM_TITLES[p]} ({n})" for p, n in saved.items())
            + ". Faylingizni chatdan o'chirdim. Holat: /cookies"
        )

    async def _read_document(message: Message, file_id: str) -> str:
        bot = message.bot
        tg_file = await bot.get_file(file_id)  # type: ignore[union-attr]
        local = Path(tg_file.file_path or "")
        if settings.bot_api_url and local.is_absolute() and local.exists():
            data = local.read_bytes()  # local Bot API server: the file is already on this PC
        else:
            buf = await bot.download_file(tg_file.file_path, timeout=60)  # type: ignore[union-attr]
            data = buf.read() if buf is not None else b""
        return data.decode("utf-8", errors="replace")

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
                    reply_markup=edit_keyboard(user.id, lang)
                    if can_edit(settings, hit.duration, hit.size,
                                find_kept(settings.tmp_dir, hit.unique_id) is not None) else None,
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
            await message.reply(refusal_text(lang, adm, downloader))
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
        progress = {"at": 0.0, "pct": -100.0, "stage": "download"}

        async def on_stage(stage: str) -> None:
            progress["stage"] = stage
            if shown.get(stage):
                return
            shown[stage] = True
            key = {"download": "dl.working", "convert": "dl.convert"}.get(stage, "dl.compress")
            with contextlib.suppress(Exception):
                await status.edit_text(t(lang, key))

        async def on_progress(pct: float) -> None:
            # A few edits at most: Telegram limits edits, and big files take a while.
            now = time.monotonic()
            if (progress["stage"] != "download" or pct >= 99.5 or now - progress["at"] < PROGRESS_EVERY_SEC
                    or pct - progress["pct"] < 10):
                return
            progress["at"], progress["pct"] = now, pct
            with contextlib.suppress(Exception):
                await status.edit_text(t(lang, "dl.progress", pct=int(pct)))

        try:
            result = await downloader.fetch(url, platform, on_stage, on_progress)
            # Over the cloud Bot API's 20 MB the bot can't get the file back from Telegram for
            # editing, so it keeps its own copy for a few hours.
            keep = result.size > settings.max_file_bytes and can_edit(settings, result.duration, 1)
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
                    if can_edit(settings, result.duration, result.size, keep) else None,
                    request_timeout=int(settings.transfer_timeout(result.size)),
                )
                video = getattr(sent, "video", None)
                if keep and video is not None:
                    keep_for_edit(settings.tmp_dir, getattr(video, "file_unique_id", None), result.path)
            except Exception as exc:  # noqa: BLE001
                if _too_big_upload(exc):
                    raise LinkError("too_big", str(exc)) from exc
                raise
            finally:
                cleanup(result.workdir)
            if video is not None:
                downloader.remember(url, video.file_id, result.duration, int(video.file_size or result.size),
                                    unique_id=getattr(video, "file_unique_id", "") or "")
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
    """Right after start: is yt-dlp there (make_ready)? Then, if it is 3+ days old, and once a day: auto-update yt-dlp
    (YTDLP_AUTO_UPDATE=1, the default) or warn admins when it is old or missing."""
    try:
        if problem := await downloader.make_ready():
            await notify("⚠️ " + problem)
        await downloader.startup_update()
    except Exception:  # noqa: BLE001
        logger.warning("yt-dlp startup update failed.", exc_info=True)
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

