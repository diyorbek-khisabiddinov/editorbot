"""A video from a link, inside the Mini App (link_bot.py does the same in the chat).

The link is pasted in the app, the download is shown in its list of videos, and the finished file
stays here for a day: to watch, to save to the phone, or to edit. Nothing about it goes to the
chat. Which sites work, how many at once and how many an hour is decided by the same downloader.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import shutil
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from app_upload import APP_KEEP_HOURS, app_video_id
from config import Settings
from downloader import (
    PLATFORM_TITLES,
    SUPPORTED_LIST,
    LinkDownloader,
    LinkError,
    cleanup,
    find_kept,
    find_link,
    keep_for_a_day,
    kept_path,
)
from i18n import t
from link_bot import can_edit, failure_text, refusal_text

logger = logging.getLogger(__name__)

KEEP_VIDEOS = 5  # for one person: a new link takes the place of the oldest
LOW_DISK = 5 * 1024**3  # less than this is free: only the newest stays
FAILED_FOR = 3600.0  # how long a link that didn't work stays in the list


@dataclass
class LinkVideo:
    user_id: int
    url: str
    platform: str
    at: float
    state: str = "get"  # get | got | bad
    stage: str = "queued"  # queued | download | convert | compress
    percent: float = 0.0
    seconds: float = 0.0
    editable: bool = False  # short enough for the editor
    used: bool = False  # sent to editing already: the finished video can be edited again
    reason: str = ""  # LinkError.reason


class AppLinks:
    def __init__(self, *, downloader: LinkDownloader, settings: Settings,
                 log: Callable[..., Awaitable[None]], in_use: Callable[[str], Awaitable[bool]],
                 clock: Callable[[], float] = time.time) -> None:
        self.downloader, self.settings = downloader, settings
        self._log = log  # (user, kind, detail): the same events as links in the chat, for /stats
        self._in_use = in_use  # a video in the editing queue still needs its file
        self._clock = clock
        self._videos: dict[str, LinkVideo] = {}
        self._tasks: set[asyncio.Task] = set()

    @property
    def available(self) -> bool:
        return self.downloader.available

    def _prune(self) -> None:
        now = self._clock()
        for token, video in list(self._videos.items()):
            age = now - video.at
            if video.state != "get" and age > (FAILED_FOR if video.state == "bad" else APP_KEEP_HOURS * 3600):
                del self._videos[token]

    def of(self, user_id: int) -> list[tuple[str, LinkVideo]]:
        """This person's links, the newest first."""
        self._prune()
        return [(token, v) for token, v in reversed(self._videos.items()) if v.user_id == user_id
                and (v.state != "got" or self.path(user_id, token) is not None)]

    def path(self, user_id: int, token: str) -> Path | None:
        return find_kept(self.settings.tmp_dir, app_video_id(user_id, token))

    def ready(self, user_id: int, token: str) -> LinkVideo | None:
        video = self._videos.get(token)
        return video if video is not None and video.user_id == user_id and video.state == "got" else None

    async def start(self, user_id: int, text: str, lang: str, *, unlimited: bool = False) -> str | None:
        """None: it is being downloaded (or is here already). Otherwise what to tell the person."""
        found = find_link(text)
        if found.url is None or found.platform is None:
            if found.any_url:
                await self._log(user_id, "link_in", "unsupported")
            return t(lang, "dl.unsupported", sites=SUPPORTED_LIST) if found.any_url else t(lang, "dl.no_link")
        for _token, video in self.of(user_id):
            if video.url == found.url and video.state != "bad":
                return None
        await self._log(user_id, "link_in", found.platform)
        adm = self.downloader.admit(user_id, unlimited=unlimited)
        if not adm.allowed:
            await self._log(user_id, "link_reject", adm.reason)
            return refusal_text(lang, adm, self.downloader)
        # The place is taken: from here on only _run gives it back.
        for token, video in self.of(user_id):
            if video.state == "bad":
                del self._videos[token]
        token = secrets.token_hex(8)
        video = LinkVideo(user_id, found.url, found.platform, self._clock(), stage="queued" if adm.position else "download")
        self._videos[token] = video
        task = asyncio.create_task(self._run(token, video), name="app-link-download")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return None

    async def _run(self, token: str, video: LinkVideo) -> None:
        started = time.monotonic()

        async def on_stage(stage: str) -> None:
            video.stage, video.percent = stage, 0.0

        async def on_progress(percent: float) -> None:
            if video.stage == "download":
                video.percent = max(video.percent, min(99.0, percent))  # sound comes after the picture, from 0 again

        platform = video.platform
        try:
            result = await self.downloader.fetch(video.url, platform, on_stage, on_progress)
            try:
                kept = keep_for_a_day(self.settings.tmp_dir, app_video_id(video.user_id, token), result.path, APP_KEEP_HOURS)
            finally:
                cleanup(result.workdir)
            if kept is None:
                raise OSError("the video could not be kept")
            video.seconds, video.editable = result.duration, can_edit(self.settings, result.duration, 1, kept=True)
            video.at, video.state = self._clock(), "got"
            await self._make_room(video.user_id)
            await self._log(video.user_id, "link_ok", f"{platform}:app")
            logger.info("Link %s is ready in the app after %.1f s (%.1f MB).", platform,
                        time.monotonic() - started, result.size / 1048576)
        except LinkError as exc:
            video.state, video.reason, video.at = "bad", exc.reason, self._clock()
            await self._log(video.user_id, "link_fail", f"{platform}:{exc.reason}")
            await self.downloader.record_failure(platform, exc.reason, exc.detail)
        except asyncio.CancelledError:
            self._videos.pop(token, None)
            raise
        except Exception:  # noqa: BLE001
            logger.exception("A link could not be downloaded for the app.")
            video.state, video.reason, video.at = "bad", "other", self._clock()
            await self._log(video.user_id, "link_fail", f"{platform}:other")
        finally:
            self.downloader.release(video.user_id)

    async def _make_room(self, user_id: int) -> None:
        most = KEEP_VIDEOS if shutil.disk_usage(self.settings.tmp_dir).free > LOW_DISK else 1
        for token, _video in [x for x in self.of(user_id) if x[1].state == "got"][most:]:
            name = app_video_id(user_id, token)
            if await self._in_use(name):
                continue
            self._videos.pop(token, None)
            try:
                kept_path(self.settings.tmp_dir, name).unlink(missing_ok=True)
            except OSError:
                logger.debug("An old link video could not be deleted yet.", exc_info=True)  # being watched; prune_kept later

    def rows(self, user_id: int, lang: str, sign: Callable[[int, str], str]) -> list[dict]:
        """For the app's list of videos."""
        out = []
        for token, v in self.of(user_id):
            row: dict = {"id": token, "t": int(v.at), "s": PLATFORM_TITLES.get(v.platform, v.platform)}
            if v.state == "get":
                row |= {"st": "get", "w": t(lang, f"dl.app_{v.stage}"), "p": round(v.percent)}
            elif v.state == "got":
                row |= {"st": "got", "d": round(v.seconds), "v": sign(user_id, token), "x": 2 if v.used else int(v.editable)}
            else:
                row |= {"st": "bad", "y": failure_text(lang, v.reason, v.platform, self.settings,
                                                       self.downloader.settings.max_duration_sec)}
            out.append(row)
        return out
