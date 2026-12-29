"""Download a video from a link (Instagram, TikTok, YouTube...) with yt-dlp, ready for Telegram.

Kept apart from the editing queue on purpose: downloads have their own small queue
(`LINK_CONCURRENCY`, default 1), run yt-dlp and FFmpeg at low CPU priority with one thread,
and never touch the SQLite job queue, so an editing job is never blocked or slowed by them.

yt-dlp runs as a separate process (`python net_tls.py yt_dlp`: `python -m yt_dlp` that trusts the
PC's own certificates, see net_tls.py), so a hang can be killed, and an
updated yt-dlp (`/ytdlp update` or `YTDLP_AUTO_UPDATE=1`) is used by the next link without
restarting the bot.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from net_tls import module_command
import threads_dl

logger = logging.getLogger(__name__)

# --- which links are accepted -------------------------------------------------------------

# Only these sites are accepted (never yt-dlp's "generic" extractor), so a link can't make the
# bot open an arbitrary address, such as a router page on the PC's own network.
PLATFORMS: dict[str, tuple[str, ...]] = {
    "instagram": ("instagram.com", "instagr.am"),
    "tiktok": ("tiktok.com",),
    "youtube": ("youtube.com", "youtu.be"),
    "twitter": ("twitter.com", "x.com"),
    "facebook": ("facebook.com", "fb.watch", "fb.com"),
    "threads": ("threads.net", "threads.com"),
    "vk": ("vk.com", "vk.ru", "vkvideo.ru"),
    "ok": ("ok.ru",),
    "pinterest": ("pinterest.com", "pin.it"),
    "reddit": ("reddit.com", "redd.it"),
    "likee": ("likee.video",),
    "snapchat": ("snapchat.com",),
}
PLATFORM_TITLES: dict[str, str] = {
    "instagram": "Instagram",
    "tiktok": "TikTok",
    "youtube": "YouTube",
    "twitter": "X (Twitter)",
    "facebook": "Facebook",
    "threads": "Threads",
    "vk": "VK",
    "ok": "OK.ru",
    "pinterest": "Pinterest",
    "reddit": "Reddit",
    "likee": "Likee",
    "snapchat": "Snapchat",
}
SUPPORTED_LIST = ", ".join(PLATFORM_TITLES[p] for p in ("instagram", "tiktok", "youtube", "twitter",
                                                          "facebook", "threads", "vk", "pinterest",
                                                          "reddit", "likee"))

# Any scheme and any user:password@ are captured too, so "ftp://instagram.com/..." or
# "https://x@instagram.com/..." is seen whole (and refused) instead of matching its tail.
_URL_RE = re.compile(
    r"(?i)(?<![\w@.-])(?:[a-z][a-z0-9+.-]{1,15}://)?(?:[^\s/@<>\"']+@)?"
    r"(?:(?:[a-z0-9-]+\.)+[a-z]{2,24}|\d{1,3}(?:\.\d{1,3}){3})(?::\d{1,5})?(?:/[^\s<>\"']*)?"
)
_TRAILING = ".,!?;:)]}»”'\""
# Query parameters that only track who shared the link; dropping them makes the cache hit more.
_TRACKING = re.compile(r"(?i)^(utm_.*|igsh|igshid|is_from_webapp|sender_device|sender_web_id|_r|_t|si|"
                       r"feature|share_id|share_app_id|share_link_id|mibextid|rdid|fbclid|ref|refsrc)$")


def platform_of(url: str) -> str | None:
    """The supported site a URL belongs to, or None. Only http(s), no user:password@ or odd port."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower().rstrip(".")
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not host or parts.username or parts.password:
        return None
    if port not in (None, 80, 443):
        return None
    for name, domains in PLATFORMS.items():
        if any(host == d or host.endswith("." + d) for d in domains):
            return name
    return None


def normalize_url(url: str) -> str:
    """https, no fragment, no share-tracking parameters. Used for the request and the cache key."""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not _TRACKING.match(k)]
    host = (parts.hostname or "").lower()
    return urlunsplit(("https", host, parts.path or "/", urlencode(query), ""))


@dataclass(frozen=True)
class FoundLink:
    url: str | None  # normalized, supported link (first one in the message)
    platform: str | None
    any_url: bool  # the message had something that looked like a web link


def find_link(text: str | None) -> FoundLink:
    """First supported video link in a message; `any_url` tells "unsupported site" from plain text."""
    any_url = False
    for match in _URL_RE.finditer(text or ""):
        raw = match.group(0).rstrip(_TRAILING)
        looks_like_link = "://" in raw or raw.lower().startswith("www.") or "/" in raw
        if not looks_like_link:
            continue
        any_url = True
        url = raw if "://" in raw else "https://" + raw
        platform = platform_of(url)
        if platform:
            return FoundLink(normalize_url(url), platform, True)
    return FoundLink(None, None, any_url)


# --- settings -------------------------------------------------------------------------------

YTDLP_PACKAGE = "yt-dlp[default,curl-cffi]"


def _flag(raw: str | None, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off")


def _num(env: Mapping[str, str], name: str, default: float) -> float:
    raw = (env.get(name) or "").strip()
    try:
        return float(raw) if raw else default
    except ValueError:
        return default


@dataclass(frozen=True)
class LinkSettings:
    enabled: bool = True
    max_duration_sec: int = 600  # longest video accepted from a link (10 min)
    max_download_mb: int = 0  # biggest file yt-dlp may fetch; 0 = auto (400 MB, or the upload limit if bigger)
    concurrency: int = 1  # downloads at the same time
    max_pending: int = 10  # downloads waiting + running, all users
    user_max_active: int = 1
    user_hourly_limit: int = 15
    timeout_sec: int = 240  # one yt-dlp attempt
    ffmpeg_threads: int = 2  # for converting; the process runs at low priority, editing comes first
    # Cookies: per site (INSTAGRAM_COOKIES_FILE, TIKTOK_COOKIES_FILE...) or for all (YTDLP_COOKIES_FILE)
    cookies_files: dict[str, Path] = field(default_factory=dict)
    cookies_file: Path | None = None
    # Folder where `/cookies` (admins, in Telegram) saves <platform>.txt; used with no .env line.
    cookies_dir: Path | None = None  # files /cookies saved (parse_link_settings: data/cookies)
    cookies_from_browser: str = ""  # e.g. "firefox"; only tried after a plain attempt fails
    proxy: str = ""
    ytdlp_cmd: tuple[str, ...] = ()  # empty = this Python's yt_dlp module (through net_tls)
    auto_update: bool = True  # yt-dlp updated daily between downloads; rolled back if it breaks
    js_runtime: str = ""  # YTDLP_JS_RUNTIME, e.g. "node" or "deno:C:/deno.exe"; empty = find one
    max_age_days: int = 45  # warn admins when the installed yt-dlp is older than this
    cache_hours: float = 72.0  # resend a link already sent, by Telegram file id, for this long

    @property
    def command(self) -> tuple[str, ...]:
        # net_tls runs the module with the bot's certificate trust (university/office networks).
        return self.ytdlp_cmd or module_command("yt_dlp")

    @property
    def uses_module(self) -> bool:
        return not self.ytdlp_cmd

    def cookies_for(self, platform: str) -> Path | None:
        """.env file for this site, else the one `/cookies` saved, else YTDLP_COOKIES_FILE."""
        candidates = [self.cookies_files.get(platform)]
        if self.cookies_dir is not None:
            candidates.append(self.cookies_dir / f"{platform}.txt")
        candidates.append(self.cookies_file)
        for path in candidates:
            if path is not None and path.is_file() and path.stat().st_size > 0:
                return path
        return None

    def download_limit_mb(self, upload_bytes: int) -> int:
        if self.max_download_mb > 0:
            return self.max_download_mb
        return max(400, min(2000, upload_bytes // 1048576))


def _cookies_dir(raw: str | None) -> Path | None:
    """Not set: data/cookies. Set but empty: no folder (cookies only from .env paths)."""
    if raw is None:
        return Path("data/cookies")
    raw = raw.strip()
    return Path(raw).expanduser() if raw else None


def parse_link_settings(env: Mapping[str, str]) -> LinkSettings:
    files: dict[str, Path] = {}
    for name in PLATFORMS:
        raw = (env.get(f"{name.upper()}_COOKIES_FILE") or "").strip()
        if raw:
            files[name] = Path(raw).expanduser()
    general = (env.get("YTDLP_COOKIES_FILE") or "").strip()
    binary = (env.get("YTDLP_BIN") or "").strip()
    return LinkSettings(
        enabled=_flag(env.get("LINK_DOWNLOADS"), True),
        max_duration_sec=int(_num(env, "LINK_MAX_DURATION_SEC", 600)),
        max_download_mb=max(0, int(_num(env, "LINK_MAX_DOWNLOAD_MB", 0))),
        concurrency=max(1, int(_num(env, "LINK_CONCURRENCY", 1))),
        max_pending=max(1, int(_num(env, "LINK_MAX_PENDING", 10))),
        user_max_active=max(1, int(_num(env, "LINK_USER_MAX_ACTIVE", 1))),
        user_hourly_limit=max(0, int(_num(env, "LINK_USER_HOURLY_LIMIT", 15))),
        timeout_sec=max(30, int(_num(env, "LINK_TIMEOUT_SEC", 240))),
        ffmpeg_threads=max(1, int(_num(env, "LINK_FFMPEG_THREADS", 2))),
        cookies_files=files,
        cookies_file=Path(general).expanduser() if general else None,
        cookies_dir=_cookies_dir(env.get("YTDLP_COOKIES_DIR")),
        cookies_from_browser=(env.get("YTDLP_COOKIES_FROM_BROWSER") or "").strip(),
        proxy=(env.get("YTDLP_PROXY") or "").strip(),
        ytdlp_cmd=(binary,) if binary else (),
        auto_update=_flag(env.get("YTDLP_AUTO_UPDATE"), True),
        js_runtime=(env.get("YTDLP_JS_RUNTIME") or "").strip(),
        max_age_days=max(1, int(_num(env, "YTDLP_MAX_AGE_DAYS", 45))),
        cache_hours=max(0.0, _num(env, "LINK_CACHE_HOURS", 72)),
    )


# --- errors -----------------------------------------------------------------------------------

# Reasons, each with a user message `dl.e.<reason>` in i18n.py.
FINAL_REASONS = {"private", "unavailable", "no_video", "too_long", "too_big", "unsupported", "live"}
RETRY_REASONS = {"login", "rate_limited", "network", "timeout", "other"}

_PATTERNS: list[tuple[str, str]] = [
    (r"is live|live event|premieres in|this live stream", "live"),
    (r"does not pass filter", "too_long"),
    (r"larger than max-filesize|file is larger than", "too_big"),
    (r"unsupported url|no suitable extractor", "unsupported"),
    (r"private|only available to (?:its )?(?:followers|registered)|this account is private", "private"),
    (r"login required|log in|sign in|logged-in|cookies|rate-limit reached|requested content is not "
     r"available|confirm you.?re not a bot|checkpoint|authentication", "login"),
    (r"http error 429|too many requests|rate limit", "rate_limited"),
    (r"no video formats|there is no video|no video in this|requested format is not available|"
     r"only images|is a photo|image post", "no_video"),
    (r"video unavailable|not available|has been removed|was deleted|does not exist|http error 404|"
     r"http error 410|page not found|content isn.?t available|not found", "unavailable"),
    (r"timed out|timeout|connection|network|resolve|temporary failure|ssl|reset by peer|"
     r"unable to download webpage|http error 5\d\d", "network"),
]


def classify_error(stderr: str) -> str:
    """Group yt-dlp's error output into one reason. Only ERROR lines count (warnings are noise)."""
    lines = [ln for ln in (stderr or "").splitlines() if "ERROR" in ln] or (stderr or "").splitlines()[-3:]
    text = "\n".join(lines).lower()
    if not text.strip():
        return "other"
    for pattern, reason in _PATTERNS:
        if re.search(pattern, text):
            return reason
    return "other"


class LinkError(Exception):
    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail[:300]}")
        self.reason = reason
        self.detail = detail


def error_tail(stderr: str, limit: int = 400) -> str:
    lines = [ln.strip() for ln in (stderr or "").splitlines() if ln.strip()]
    errors = [ln for ln in lines if "ERROR" in ln]
    return ("\n".join(errors[-2:] or lines[-3:]))[-limit:]


# --- yt-dlp command ---------------------------------------------------------------------------

# Telegram plays H.264 + AAC in MP4 inline. Sites like Instagram offer 1080p only in VP9/AV1 and
# H.264 a step lower; taking the H.264 one (720p or more) avoids a slow re-encode on this PC.
# Each choice is also kept under the upload limit, so a fitting file is picked instead of a big
# one that has to be compressed. Anything else is converted afterwards.
SORT = "res:1080,vcodec:h264,acodec:aac,ext:mp4:m4a"


def build_format(max_bytes: int) -> str:
    """yt-dlp -f: H.264 that fits, then anything that fits, then anything (converted later).

    Sizes are checked by both sides, so vertical Reels (1080x1920) count as 1080p too:
    "good" is at least 720 on the short side, "not too big" at most 1920 on the long side."""
    mb = max(1, int(max_bytes / 1048576))
    video_mb = max(1, int(mb * 0.9))  # leave room for the audio track
    fit_v = f"[filesize<?{video_mb}MiB][filesize_approx<?{video_mb}MiB]"
    fit = f"[filesize<?{mb}MiB][filesize_approx<?{mb}MiB]"
    h264 = "[vcodec^=avc1]"
    good = "[width>=720][height>=720]"
    hd = "[width<=?1920][height<=?1920]"
    return "/".join([
        f"bv*{h264}{good}{hd}{fit_v}+ba[acodec^=mp4a]",
        f"b{h264}{good}{hd}{fit}",
        f"bv*{h264}{good}{hd}{fit_v}+ba",
        f"bv*{hd}{fit_v}+ba[acodec^=mp4a]",
        f"bv*{hd}{fit_v}+ba",
        f"b{hd}{fit}",
        f"bv*{h264}{fit_v}+ba",
        f"b{fit}",
        f"bv*{hd}+ba/b{hd}/bv*+ba/b",
    ])


FORMAT = build_format(48 * 1024 * 1024)
PROGRESS_MARK = "DLPROG"


def find_js_runtime(settings: "LinkSettings") -> str | None:
    """`--js-runtimes` value: YouTube needs a JavaScript runtime (deno is in requirements.txt)."""
    if settings.js_runtime:
        return settings.js_runtime
    scripts = Path(sys.executable).parent
    for name in ("deno", "node", "bun"):
        exe = name + (".exe" if os.name == "nt" else "")
        for folder in (scripts, scripts / "Scripts", scripts / "bin"):
            if (folder / exe).is_file():
                return f"{name}:{folder / exe}"
        found = shutil.which(name)
        if found:
            return f"{name}:{found}"
    with contextlib.suppress(Exception):
        import deno  # type: ignore[import-not-found]  # the PyPI package that ships the binary

        path = deno.find_deno_bin()
        if path and Path(path).is_file():
            return f"deno:{path}"
    return None
_INFO = "%(.{filepath,extractor_key,id,duration,width,height,title})j"


@dataclass(frozen=True)
class Attempt:
    name: str
    cookies: Path | None = None
    browser: str = ""
    impersonate: bool = False


def impersonation_available(settings: LinkSettings) -> bool:
    """curl_cffi lets yt-dlp look like a real Chrome; TikTok and others block plain requests more."""
    return settings.uses_module and importlib.util.find_spec("curl_cffi") is not None


def plan_attempts(platform: str, settings: LinkSettings, impersonate: bool) -> list[Attempt]:
    """At most three tries, cheapest first. Cookies only after a plain try, so an account is used
    only when a site insists, which keeps that account from being flagged."""
    attempts = [Attempt("plain")]
    cookies = settings.cookies_for(platform)
    if cookies is not None:
        attempts.append(Attempt("cookies", cookies=cookies, impersonate=impersonate))
    elif settings.cookies_from_browser:
        attempts.append(Attempt("browser", browser=settings.cookies_from_browser, impersonate=impersonate))
    if impersonate:
        attempts.append(Attempt("impersonate", impersonate=True))
    return attempts[:3]


def build_command(
    url: str, out_dir: Path, settings: LinkSettings, attempt: Attempt, ffmpeg_bin: str = "ffmpeg",
    *, max_bytes: int = 48 * 1024 * 1024, js_runtime: str | None = None, progress: bool = False,
) -> list[str]:
    cmd = [
        *settings.command,
        "--ignore-config",
        "--no-playlist",
        "--playlist-items", "1",  # a carousel post: the first video only
        "--use-extractors", "default,-generic",
        *(["--progress", "--newline", "--progress-template",
            f"download:{PROGRESS_MARK} %(progress._percent_str)s"] if progress else ["--no-progress"]),
        "--no-colors",
        "--restrict-filenames",
        "--no-mtime",
        "--no-part",
        "-o", str(out_dir / "video.%(ext)s"),
        "-f", build_format(max_bytes),
        "-S", SORT,
        "--merge-output-format", "mp4",
        "--max-filesize", f"{settings.download_limit_mb(max_bytes)}M",
        "--match-filter", f"!is_live & duration <=? {settings.max_duration_sec}",
        "--socket-timeout", "20",
        "--retries", "3",
        "--fragment-retries", "3",
        "--extractor-retries", "2",
        "--no-simulate",
        "--print", f"after_move:{_INFO}",
    ]
    if ffmpeg_bin and (os.sep in ffmpeg_bin or "/" in ffmpeg_bin):
        cmd += ["--ffmpeg-location", ffmpeg_bin]
    if attempt.cookies is not None:
        cmd += ["--cookies", str(attempt.cookies)]
    if attempt.browser:
        cmd += ["--cookies-from-browser", attempt.browser]
    if attempt.impersonate:
        cmd += ["--impersonate", "chrome"]
    if settings.proxy:
        cmd += ["--proxy", settings.proxy]
    if js_runtime:
        cmd += ["--js-runtimes", js_runtime]
    return [*cmd, "--", url]


def parse_info(stdout: str) -> dict:
    """The JSON line yt-dlp prints after the file is in place (the last one, if several)."""
    for line in reversed((stdout or "").splitlines()):
        line = line.strip()
        if line.startswith("{"):
            with contextlib.suppress(ValueError):
                return json.loads(line)
    return {}


# --- making it fit Telegram -------------------------------------------------------------------

@dataclass(frozen=True)
class Probe:
    vcodec: str | None
    acodec: str | None
    width: int
    height: int
    duration: float
    size: int
    container: str


@dataclass(frozen=True)
class EncodePlan:
    action: str  # send | remux | encode | too_big
    video_kbps: int = 0
    audio_kbps: int = 128
    max_short_side: int = 1080
    reason: str = "size"  # size: over the upload limit; codec: fits, but Telegram can't play it


def plan_encode(p: Probe, max_bytes: int) -> EncodePlan:
    """Send as is when Telegram can play it and it fits; else remux, or re-encode to fit."""
    playable = p.vcodec == "h264" and p.acodec in (None, "aac", "mp3")
    is_mp4 = "mp4" in p.container or "mov" in p.container
    if playable and p.size <= max_bytes:
        return EncodePlan("send" if is_mp4 else "remux")
    if p.duration <= 0:
        return EncodePlan("too_big")
    total_kbps = max_bytes * 8 / 1000 / p.duration * 0.92
    audio = 128 if total_kbps > 900 else 64
    video = int(min(total_kbps - audio, 6000))
    if video < 150:
        return EncodePlan("too_big")
    short = 1080 if video >= 2500 else 720 if video >= 900 else 480
    reason = "codec" if p.size <= max_bytes else "size"
    return EncodePlan("encode", video_kbps=video, audio_kbps=audio, max_short_side=short, reason=reason)


def encode_command(src: Path, dst: Path, plan: EncodePlan, ffmpeg_bin: str, threads: int) -> list[str]:
    s = plan.max_short_side
    scale = f"scale='if(gt(iw,ih),-2,min({s},iw))':'if(gt(iw,ih),min({s},ih),-2)'"
    return [
        ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
        "-map", "0:v:0", "-map", "0:a:0?",
        "-vf", f"{scale},format=yuv420p",
        "-c:v", "libx264", "-preset", "veryfast",
        # Only converting: constant quality, capped so it still fits. Too big: a set bitrate.
        *(["-crf", "23", "-maxrate", f"{plan.video_kbps}k", "-bufsize", f"{plan.video_kbps * 2}k"]
          if plan.reason == "codec" else
          ["-b:v", f"{plan.video_kbps}k", "-maxrate", f"{int(plan.video_kbps * 1.3)}k",
           "-bufsize", f"{plan.video_kbps * 2}k"]),
        "-c:a", "aac", "-b:a", f"{plan.audio_kbps}k", "-ac", "2",
        "-movflags", "+faststart", "-threads", str(threads), str(dst),
    ]


def remux_command(src: Path, dst: Path, ffmpeg_bin: str) -> list[str]:
    return [ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
            "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-movflags", "+faststart", str(dst)]


# --- running processes at low priority ----------------------------------------------------------

Runner = Callable[[list[str], float], Awaitable[tuple[int, str, str]]]


def _low_priority_kwargs() -> dict:
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)}

    def _nice() -> None:  # pragma: no cover - runs in the child
        with contextlib.suppress(OSError):
            os.nice(10)

    return {"preexec_fn": _nice}


async def run_process(
    cmd: list[str], timeout: float, on_line: Callable[[str], Awaitable[None]] | None = None
) -> tuple[int, str, str]:
    """Run at low CPU priority; kill on timeout. Returns (code, stdout, stderr); code -9 = timeout.

    With `on_line`, every output line (stdout and stderr) is also passed on as it comes."""
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.DEVNULL, **_low_priority_kwargs(),
    )

    async def pump(stream: asyncio.StreamReader, sink: list[bytes]) -> None:
        while True:
            line = await stream.readline()
            if not line:
                return
            text = line.decode("utf-8", "replace")
            if PROGRESS_MARK in text:
                if on_line is not None:
                    with contextlib.suppress(Exception):
                        await on_line(text)
                continue  # progress lines are not kept: thousands of them on a long video
            sink.append(line)

    async def communicate() -> tuple[bytes, bytes]:
        if on_line is None:
            return await proc.communicate()
        out_lines: list[bytes] = []
        err_lines: list[bytes] = []
        await asyncio.gather(pump(proc.stdout, out_lines), pump(proc.stderr, err_lines))  # type: ignore[arg-type]
        await proc.wait()
        return b"".join(out_lines), b"".join(err_lines)

    try:
        out, err = await asyncio.wait_for(communicate(), timeout=timeout)
    except (TimeoutError, asyncio.TimeoutError, asyncio.CancelledError) as exc:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(Exception):
            await proc.wait()
        if isinstance(exc, asyncio.CancelledError):
            raise
        return -9, "", "timed out"
    return proc.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


# --- the downloader -------------------------------------------------------------------------------

@dataclass
class Downloaded:
    path: Path
    workdir: Path
    platform: str
    duration: float
    width: int
    height: int
    size: int
    title: str = ""
    compressed: bool = False
    attempt: str = "plain"


@dataclass(frozen=True)
class CachedVideo:
    file_id: str  # Telegram file id of the video the bot already sent for this link
    duration: float
    size: int
    ts: float
    unique_id: str = ""  # file_unique_id: finds a copy kept on disk for editing


@dataclass(frozen=True)
class Admission:
    allowed: bool
    reason: str = ""  # user_busy | hourly | queue_full | off
    retry_after_sec: float = 0.0
    position: int = 0  # downloads ahead of this one


def version_age_days(version: str | None, today: date | None = None) -> int | None:
    """yt-dlp versions are dates (2026.12.12, nightly 2026.12.12.232659)."""
    m = re.match(r"(\d{4})\.(\d{1,2})\.(\d{1,2})", version or "")
    if not m:
        return None
    try:
        released = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None
    return ((today or date.today()) - released).days


class LinkDownloader:
    def __init__(
        self,
        settings: LinkSettings,
        *,
        tmp_dir: Path,
        max_upload_bytes: int,
        ffmpeg_bin: str = "ffmpeg",
        ffprobe_bin: str = "ffprobe",
        runner: Runner | None = None,
        notify: Callable[..., Awaitable[None]] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.settings = settings
        self.tmp_dir = tmp_dir
        self.max_upload_bytes = max_upload_bytes
        self.ffmpeg_bin = ffmpeg_bin
        self.ffprobe_bin = ffprobe_bin
        self.run = runner or run_process
        self._streams = runner is None  # the real runner can pass progress lines on
        # yt-dlp can't open Threads; the bot reads Threads pages itself (threads_dl.py).
        self.threads_clients: Callable[[], list[threads_dl.Http]] = threads_dl.default_clients
        self.js_runtime = find_js_runtime(settings)
        self.notify = notify
        self.clock = clock
        self.version: str | None = None
        self.version_checked = False
        self.version_error = ""  # why it doesn't start; "" with version None = not known (yet)
        self.impersonate = impersonation_available(settings)
        self._slots = asyncio.Semaphore(settings.concurrency)
        self._pending = 0
        self._active: dict[int, int] = {}
        self._hourly: dict[int, deque[float]] = {}
        self._cache: OrderedDict[str, CachedVideo] = OrderedDict()
        self._failures: deque[tuple[float, str, str]] = deque(maxlen=200)  # (ts, platform, reason)
        self.recent_errors: deque[tuple[float, str, str, str]] = deque(maxlen=15)  # + error tail
        self._alerted: dict[str, float] = {}
        self._updating = False
        self.last_update: tuple[float, bool, str] | None = None

    # --- availability & version ---------------------------------------------------------------
    @property
    def available(self) -> bool:
        return self.settings.enabled and (self.version is not None or not self.version_checked)

    async def check_version(self, timeout: float = 30) -> str | None:
        code, out, err = await self.run([*self.settings.command, "--version"], timeout)
        if code == -9:
            # No answer in time says nothing about yt-dlp: a PC that was just switched on is slow.
            logger.warning("yt-dlp --version gave no answer in %d s.", timeout)
            return self.version
        self.version_checked = True
        self.version = out.strip().splitlines()[0] if code == 0 and out.strip() else None
        self.version_error = "" if self.version else (error_tail(err) or f"exit {code}")
        if self.version is None:
            logger.error("yt-dlp is not available (%s). Link downloads are off until it is installed: %s",
                         error_tail(err) or code, self.update_hint())
        else:
            logger.info("yt-dlp %s ready for link downloads (impersonation: %s).",
                        self.version, "on" if self.impersonate else "off")
        return self.version

    def update_hint(self) -> str:
        if self.settings.uses_module:
            return f'{Path(sys.executable).name} -m pip install -U "{YTDLP_PACKAGE}"'
        return f"{self.settings.ytdlp_cmd[0]} -U"

    def version_problem(self) -> str | None:
        """One line for admins when yt-dlp is missing or old, else None."""
        if not self.settings.enabled:
            return None
        if self.version is None:
            if not self.version_checked:
                return None  # not known yet
            return (f"Linkdan yuklash ishlamayapti, yt-dlp dasturi ochilmadi ({self.version_error[:200]}). "
                    "Tuzatish uchun /ytdlp update yuboring.")
        age = version_age_days(self.version)
        if age is not None and age > self.settings.max_age_days:
            return (f"yt-dlp eskirgan ({self.version}, {age} kun). Instagram/TikTok buzilishi mumkin. "
                    "Yangilash: /ytdlp update")
        return None

    async def update(self) -> tuple[bool, str]:
        """pip-upgrade yt-dlp in this Python (or `YTDLP_BIN -U`), between downloads.

        If the new version does not even start, the previous one is put back."""
        if self._updating:
            return False, "already updating"
        self._updating = True
        try:
            quiet = ["--disable-pip-version-check", "--no-input"]
            if self.settings.uses_module:
                cmd = [sys.executable, "-m", "pip", "install", "-U", *quiet, YTDLP_PACKAGE]
            else:
                cmd = [self.settings.ytdlp_cmd[0], "-U"]
            rolled_back = ""
            async with self._all_slots():
                before = self.version
                code, out, err = await self.run(cmd, 600)
                await self.check_version()
                if self.version is None and before and self.settings.uses_module:
                    # The new yt-dlp is broken on this PC: back to the one that worked.
                    package = f"{YTDLP_PACKAGE.split('>')[0].split('=')[0]}=={before}"
                    await self.run([sys.executable, "-m", "pip", "install", *quiet, package], 600)
                    await self.check_version()
                    rolled_back = f" (yangi versiya ishga tushmadi, {before} qaytarildi)"
                    code = 1
                self.impersonate = impersonation_available(self.settings)
                self.js_runtime = find_js_runtime(self.settings)
            ok = code == 0 and self.version is not None
            text = (f"{before or '—'} → {self.version or '—'}" if ok
                    else (error_tail(err or out, 600) or f"exit {code}") + rolled_back)
            self.last_update = (self.clock(), ok, text)
            (logger.info if ok else logger.warning)("yt-dlp update: %s", text)
            return ok, text
        finally:
            self._updating = False

    @contextlib.asynccontextmanager
    async def _all_slots(self):  # type: ignore[no-untyped-def]
        taken = 0
        try:
            for _ in range(self.settings.concurrency):
                await self._slots.acquire()
                taken += 1
            yield
        finally:
            for _ in range(taken):
                self._slots.release()

    # --- queue & limits ------------------------------------------------------------------------
    def admit(self, user_id: int, unlimited: bool = False) -> Admission:
        """Reserve a place in the download queue, or say why not. Call `release` when done."""
        if not self.available:
            return Admission(False, "off")
        now = self.clock()
        if self._active.get(user_id, 0) >= self.settings.user_max_active and not unlimited:
            return Admission(False, "user_busy")
        if self._pending >= self.settings.max_pending:
            return Admission(False, "queue_full")
        history = self._hourly.setdefault(user_id, deque())
        while history and now - history[0] > 3600:
            history.popleft()
        if not unlimited and self.settings.user_hourly_limit and len(history) >= self.settings.user_hourly_limit:
            return Admission(False, "hourly", retry_after_sec=3600 - (now - history[0]))
        history.append(now)
        position = max(0, self._pending - self.settings.concurrency + 1)
        self._pending += 1
        self._active[user_id] = self._active.get(user_id, 0) + 1
        return Admission(True, position=position)

    def release(self, user_id: int) -> None:
        self._pending = max(0, self._pending - 1)
        left = self._active.get(user_id, 0) - 1
        if left > 0:
            self._active[user_id] = left
        else:
            self._active.pop(user_id, None)

    @property
    def pending(self) -> int:
        return self._pending

    # --- cache of links already sent -------------------------------------------------------------
    def cached(self, url: str) -> CachedVideo | None:
        item = self._cache.get(url)
        if item is None:
            return None
        if self.clock() - item.ts > self.settings.cache_hours * 3600:
            self._cache.pop(url, None)
            return None
        self._cache.move_to_end(url)
        return item

    def remember(self, url: str, file_id: str, duration: float = 0.0, size: int = 0,
                 unique_id: str = "") -> None:
        if self.settings.cache_hours <= 0 or not file_id:
            return
        self._cache[url] = CachedVideo(file_id, duration, size, self.clock(), unique_id or "")
        self._cache.move_to_end(url)
        while len(self._cache) > 1000:
            self._cache.popitem(last=False)

    def forget(self, url: str) -> None:
        self._cache.pop(url, None)

    # --- download --------------------------------------------------------------------------------
    async def fetch(
        self,
        url: str,
        platform: str,
        on_stage: Callable[[str], Awaitable[None]] | None = None,
        on_progress: Callable[[float], Awaitable[None]] | None = None,
    ) -> Downloaded:
        """Download in this job's queue slot and make the file fit Telegram. Raises LinkError.

        Stages: download, then convert (Telegram can't play the format) or compress (over the
        upload limit). `on_progress` gets the download's percent. The caller owns
        `result.workdir` and must delete it (`cleanup`).
        """
        async with self._slots:
            if on_stage is not None:
                await on_stage("download")
            workdir = self.tmp_dir / f"link_{uuid.uuid4().hex[:12]}"
            workdir.mkdir(parents=True, exist_ok=True)
            try:
                result = await self._download(url, platform, workdir, on_progress)
                return await self._fit(result, on_stage)
            except BaseException:
                cleanup(workdir)
                raise

    async def _download(
        self, url: str, platform: str, workdir: Path,
        on_progress: Callable[[float], Awaitable[None]] | None = None,
    ) -> Downloaded:
        if platform == "threads":
            return await self._download_threads(url, workdir, on_progress)
        attempts = plan_attempts(platform, self.settings, self.impersonate)
        last = LinkError("other")
        for i, attempt in enumerate(attempts):
            for leftover in workdir.iterdir():
                with contextlib.suppress(OSError):
                    leftover.unlink()
            stream = self._streams and on_progress is not None
            cmd = build_command(url, workdir, self.settings, attempt, self.ffmpeg_bin,
                                max_bytes=self.max_upload_bytes, js_runtime=self.js_runtime,
                                progress=stream)
            started = self.clock()
            if stream:
                code, out, err = await run_process(cmd, self._timeout(), _progress_reader(on_progress))
            else:
                code, out, err = await self.run(cmd, self._timeout())
            took = self.clock() - started
            if code == -9:
                last = LinkError("timeout", f"yt-dlp took over {self._timeout():.0f} s")
            else:
                path = self._find_output(workdir, parse_info(out))
                if code == 0 and path is not None:
                    info = parse_info(out)
                    logger.info("Link %s downloaded (%s, try %d, %.1f s).", platform, attempt.name, i + 1, took)
                    return Downloaded(
                        path=path, workdir=workdir, platform=platform,
                        duration=float(info.get("duration") or 0.0),
                        width=int(info.get("width") or 0), height=int(info.get("height") or 0),
                        size=path.stat().st_size, title=str(info.get("title") or "")[:200],
                        attempt=attempt.name,
                    )
                skipped = "does not pass filter" in (out + err).lower()
                if skipped:  # the duration / live filter said no; yt-dlp exits 0 then
                    reason = "too_long"
                else:
                    reason = classify_error(err) if code != 0 else "no_video"
                last = LinkError(reason, error_tail(err or out))
            logger.warning("Link %s, try %d (%s) failed: %s | %s", platform, i + 1, attempt.name,
                           last.reason, last.detail.replace("\n", " | ")[:400])
            if last.reason in FINAL_REASONS:
                break
            if last.reason == "rate_limited" and i + 1 < len(attempts):
                await asyncio.sleep(3)
        raise last

    async def _download_threads(
        self, url: str, workdir: Path,
        on_progress: Callable[[float], Awaitable[None]] | None = None,
    ) -> Downloaded:
        dest = workdir / "threads.mp4"
        max_bytes = self.settings.download_limit_mb(self.max_upload_bytes) * 1048576
        cookie_sets = [{}]
        cookies = threads_dl.load_cookies(self.settings.cookies_for("threads"))
        if cookies:
            cookie_sets.append(cookies)
        loop = asyncio.get_running_loop()
        shown = [-100.0]

        def on_chunk(done: int, total: int) -> None:
            if on_progress is None or not total:
                return
            pct = min(100.0, done * 100.0 / total)
            if pct - shown[0] >= 5 or (pct >= 100 and shown[0] < 100):
                shown[0] = pct
                asyncio.run_coroutine_threadsafe(on_progress(pct), loop)

        def work() -> tuple[threads_dl.ThreadsVideo, str]:
            return threads_dl.fetch_with_fallback(self.threads_clients(), url, dest, max_bytes,
                                                  cookie_sets, on_chunk)

        started = self.clock()
        try:
            video, attempt = await asyncio.wait_for(asyncio.to_thread(work), self._timeout())
        except asyncio.TimeoutError:
            raise LinkError("timeout", f"Threads took over {self._timeout():.0f} s") from None
        except threads_dl.ThreadsError as e:
            logger.warning("Link threads failed: %s | %s", e.reason, e.detail[:400])
            raise LinkError(e.reason, e.detail) from None
        logger.info("Link threads downloaded (%s, %.1f s).", attempt, self.clock() - started)
        return Downloaded(
            path=dest, workdir=workdir, platform="threads", duration=video.duration,
            width=video.width, height=video.height, size=dest.stat().st_size,
            title=video.title, attempt=attempt,
        )

    def _timeout(self) -> float:
        """One attempt's limit: LINK_TIMEOUT_SEC, longer when big files (local server) are allowed."""
        mb = self.max_upload_bytes // 1048576
        if mb <= 100:
            return float(self.settings.timeout_sec)
        return float(max(self.settings.timeout_sec, min(3600, int(mb * 1.5))))

    @staticmethod
    def _find_output(workdir: Path, info: dict) -> Path | None:
        named = info.get("filepath")
        if named:
            p = Path(named)
            if p.is_file() and p.stat().st_size > 0:
                return p
        files = [f for f in workdir.iterdir() if f.is_file() and f.suffix.lower() in
                 (".mp4", ".mkv", ".webm", ".mov", ".m4v", ".flv", ".ts") and f.stat().st_size > 0]
        return max(files, key=lambda f: f.stat().st_size) if files else None

    async def probe(self, path: Path) -> Probe:
        code, out, err = await self.run([
            self.ffprobe_bin, "-v", "error", "-show_entries",
            "stream=codec_type,codec_name,width,height:format=duration,format_name,size",
            "-of", "json", str(path)], 60)
        if code != 0:
            raise LinkError("no_video", error_tail(err) or "ffprobe failed")
        data = json.loads(out or "{}")
        streams = data.get("streams") or []
        video = next((s for s in streams if s.get("codec_type") == "video"), None)
        audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
        if video is None:
            raise LinkError("no_video", "no video stream")
        fmt = data.get("format") or {}
        return Probe(
            vcodec=str(video.get("codec_name") or "") or None,
            acodec=str(audio.get("codec_name") or "") or None if audio else None,
            width=int(video.get("width") or 0), height=int(video.get("height") or 0),
            duration=float(fmt.get("duration") or 0.0),
            size=int(fmt.get("size") or path.stat().st_size),
            container=str(fmt.get("format_name") or ""),
        )

    async def _fit(self, d: Downloaded, on_stage: Callable[[str], Awaitable[None]] | None) -> Downloaded:
        p = await self.probe(d.path)
        d.width, d.height = p.width or d.width, p.height or d.height
        d.duration = p.duration or d.duration
        if d.duration > self.settings.max_duration_sec + 2:
            raise LinkError("too_long", f"{d.duration:.0f} s")
        plan = plan_encode(p, self.max_upload_bytes)
        if plan.action == "send":
            return d
        if plan.action == "too_big":
            raise LinkError("too_big", f"{p.size} bytes, {p.duration:.0f} s")
        out = d.workdir / "telegram.mp4"
        timeout = max(180.0, d.duration * 6)
        if plan.action == "remux":
            code, _, err = await self.run(remux_command(d.path, out, self.ffmpeg_bin), timeout)
            if code == 0 and out.is_file():
                return await self._replace(d, out, compressed=False)
            plan = plan_encode(replace(p, vcodec="other"), self.max_upload_bytes)
            if plan.action != "encode":
                raise LinkError("too_big", error_tail(err))
        if on_stage is not None:
            await on_stage("convert" if plan.reason == "codec" else "compress")
        for factor in (1.0, 0.75):
            step = EncodePlan("encode", int(plan.video_kbps * factor), plan.audio_kbps,
                              plan.max_short_side if factor == 1.0 else min(plan.max_short_side, 720),
                              reason=plan.reason if factor == 1.0 else "size")
            code, _, err = await self.run(
                encode_command(d.path, out, step, self.ffmpeg_bin, self.settings.ffmpeg_threads), timeout)
            if code == -9:
                raise LinkError("timeout", "compress took too long")
            if code != 0 or not out.is_file():
                raise LinkError("other", "compress failed: " + error_tail(err))
            if out.stat().st_size <= self.max_upload_bytes:
                return await self._replace(d, out, compressed=True)
        raise LinkError("too_big", f"{out.stat().st_size} bytes after compressing")

    async def _replace(self, d: Downloaded, out: Path, compressed: bool) -> Downloaded:
        p = await self.probe(out)
        d.path, d.size, d.compressed = out, out.stat().st_size, compressed
        d.width, d.height = p.width or d.width, p.height or d.height
        return d

    # --- health -------------------------------------------------------------------------------------
    async def record_failure(self, platform: str, reason: str, detail: str = "") -> None:
        """Keep the last errors for /ytdlp and tell admins when a site keeps failing."""
        now = self.clock()
        self._failures.append((now, platform, reason))
        self.recent_errors.append((now, platform, reason, detail[-300:]))
        if reason not in ("login", "other", "network", "timeout"):
            return
        recent = [f for f in self._failures if f[1] == platform and f[2] == reason and now - f[0] < 3600]
        if len(recent) < 3:
            return
        key = f"{platform}:{reason}"
        if key in self._alerted and now - self._alerted[key] < 6 * 3600:
            return
        self._alerted[key] = now
        title = PLATFORM_TITLES.get(platform, platform)
        if reason == "login":
            text = (f"⚠️ {title} oxirgi 1 soatda {len(recent)} ta linkni bermadi (login yoki limit).\n"
                    + ("Cookie fayl bor, lekin eskirgan bo'lishi mumkin: yangisini /cookies bilan yuboring."
                       if self.settings.cookies_for(platform) else
                       "Yechim: zaxira akkaunt cookie faylini botga yuboring (/cookies yozib ko'ring)."))
        else:
            text = (f"⚠️ {title}dan yuklash oxirgi 1 soatda {len(recent)} marta xato berdi ({reason}).\n"
                    f"Oxirgi xato: {detail[-300:] or '—'}\nKo'pincha yt-dlp yangilansa tuzaladi: /ytdlp update")
        if self.settings.auto_update and reason in ("other", "login") and not self._updating:
            ok, info = await self.update()
            text += f"\n\nAvto-yangilash: {'✅' if ok else '❌'} {info}"
        if self.notify is not None:
            with contextlib.suppress(Exception):
                await self.notify(text)

    async def make_ready(self, waits: tuple[float, ...] = (30, 120, 300)) -> str | None:
        """At start, beside the running bot: is yt-dlp there? A missing or broken one is installed
        again right away. Returns what the admins have to know, None when links work."""
        if not self.settings.enabled:
            return None
        for wait in waits:
            await self.check_version(wait)
            if self.version_checked:
                break
        if self.version is None and self.version_checked and self.settings.auto_update and self.settings.uses_module:
            logger.info("yt-dlp does not start; installing it again.")
            ok, info = await self.update()
            if not ok:
                return f"{self.version_problem() or 'yt-dlp o‘rnatilmadi.'}\nO'zim o'rnatib ko'rdim, bo'lmadi: {info[-300:]}"
        return self.version_problem()

    async def startup_update(self, delay_sec: float = 60.0) -> None:
        """With auto-update on, bring an old yt-dlp up to date soon after start (not at once:
        the bot answers first). Sites change every few days, so 3+ days old is worth a check."""
        if not (self.settings.enabled and self.settings.auto_update and self.settings.uses_module):
            return
        age = version_age_days(self.version)
        if self.version is None or (age is not None and age < 3):
            return  # a missing one is make_ready's
        await asyncio.sleep(delay_sec)
        ok, info = await self.update()
        if not ok and self.notify is not None:
            with contextlib.suppress(Exception):
                await self.notify(f"⚠️ yt-dlp avto-yangilanmadi: {info[:500]}")

    def status_lines(self) -> list[str]:
        s = self.settings
        age = version_age_days(self.version)
        cookies = [p for p in PLATFORMS if s.cookies_for(p) is not None]
        lines = [
            f"Link yuklash: {'yoqilgan' if s.enabled else 'o`chirilgan'}",
            f"yt-dlp: {self.version or ('ishlamayapti' if self.version_checked else 'tekshirilmoqda')}" + (f" ({age} kun oldin chiqqan)" if age is not None else ""),
            f"Brauzer niqobi (curl_cffi): {'bor' if self.impersonate else 'yo`q'}",
            f"Cookie: {', '.join(PLATFORM_TITLES[c] for c in cookies) or ('brauzerdan: ' + s.cookies_from_browser if s.cookies_from_browser else 'yo`q (Instagram uchun: /cookies)')}",
            f"YouTube uchun JS (deno): {self.js_runtime.split(':', 1)[0] if self.js_runtime else 'yo`q (pip install -r requirements.txt)'}",
            f"Telegram'ga yuborish chegarasi: {self.max_upload_bytes // 1048576} MB"
            + (" (2 GB uchun mahalliy server kerak)" if self.max_upload_bytes < 100 * 1048576 else ""),
            f"Navbat: {self._pending} / {s.max_pending}, bir vaqtda {s.concurrency}",
            f"Avto-yangilash: {'yoqilgan' if s.auto_update else 'o`chirilgan'}",
        ]
        if self.last_update:
            ts, ok, info = self.last_update
            lines.append(f"Oxirgi yangilash: {time.strftime('%d.%m %H:%M', time.localtime(ts))} "
                         f"{'✅' if ok else '❌'} {info[:200]}")
        problem = self.version_problem()
        if problem:
            lines.append("⚠️ " + problem)
        if self.recent_errors:
            lines.append("")
            lines.append("Oxirgi xatolar:")
            for ts, platform, reason, detail in list(self.recent_errors)[-5:]:
                lines.append(f"• {time.strftime('%d.%m %H:%M', time.localtime(ts))} "
                             f"{PLATFORM_TITLES.get(platform, platform)} · {reason}"
                             + (f"\n  {detail[-200:]}" if detail else ""))
        return lines


def cleanup(path: Path | None) -> None:
    if path is not None:
        shutil.rmtree(path, ignore_errors=True)


def cleanup_stale_link_dirs(tmp_dir: Path) -> int:
    """Remove `link_*` folders left by a crash (called at startup)."""
    if not tmp_dir.exists():
        return 0
    removed = 0
    for entry in tmp_dir.iterdir():
        if entry.is_dir() and entry.name.startswith("link_"):
            shutil.rmtree(entry, ignore_errors=True)
            removed += 1
    return removed


def _progress_reader(on_progress: Callable[[float], Awaitable[None]]) -> Callable[[str], Awaitable[None]]:
    async def read(line: str) -> None:
        m = re.search(PROGRESS_MARK + r"\s+([\d.]+)%", line)
        if m:
            await on_progress(min(100.0, float(m.group(1))))

    return read


# --- cookies sent by an admin in Telegram (/cookies) --------------------------------------------

def parse_cookies(text: str) -> dict[str, list[str]]:
    """Netscape cookies.txt -> lines per supported site. Lines for other sites are dropped, so a
    full browser export never leaves more than the bot needs on disk."""
    found: dict[str, list[str]] = {}
    for raw in (text or "").splitlines():
        line = raw.strip("\r")
        if not line.strip():
            continue
        body = line[len("#HttpOnly_"):] if line.startswith("#HttpOnly_") else line
        if body.startswith("#"):
            continue
        fields = body.split("\t")
        if len(fields) != 7:
            continue
        host = fields[0].lstrip(".").lower()
        for platform, domains in PLATFORMS.items():
            if any(host == d or host.endswith("." + d) for d in domains):
                found.setdefault(platform, []).append(line)
                break
    return found


def save_cookies(cookies_dir: Path, text: str) -> dict[str, int]:
    """Write <platform>.txt for each site in the file. Returns cookies saved per site."""
    found = parse_cookies(text)
    if not found:
        return {}
    cookies_dir.mkdir(parents=True, exist_ok=True)
    for platform, lines in found.items():
        path = cookies_dir / f"{platform}.txt"
        tmp = path.with_suffix(".tmp")
        tmp.write_text("# Netscape HTTP Cookie File\n" + "\n".join(lines) + "\n", encoding="utf-8")
        with contextlib.suppress(OSError):
            os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    return {p: len(v) for p, v in found.items()}


def delete_cookies(cookies_dir: Path, platform: str) -> bool:
    path = cookies_dir / f"{platform}.txt"
    if path.is_file():
        path.unlink()
        return True
    return False


# --- a downloaded video kept for "✂️ Montaj qilish" --------------------------------------------
# The editor gets the file from here instead of Telegram, so a link video over the cloud Bot
# API's 20 MB download limit can still be edited.

KEEP_DIR = "keep_for_edit"  # not "link_*": cleanup_stale_link_dirs must not remove it
KEEP_HOURS = 6.0


def kept_path(tmp_dir: Path, file_unique_id: str) -> Path:
    import hashlib

    return tmp_dir / KEEP_DIR / (hashlib.sha256(file_unique_id.encode()).hexdigest()[:32] + ".mp4")


def keep_for_edit(tmp_dir: Path, file_unique_id: str | None, src: Path) -> Path | None:
    """Move `src` into the keep folder under the sent video's file_unique_id. Old ones go."""
    if not file_unique_id or not src.is_file():
        return None
    prune_kept(tmp_dir)
    path = kept_path(tmp_dir, file_unique_id)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), path)
    except OSError:
        logger.warning("Could not keep a link video for editing.", exc_info=True)
        return None
    return path


def keep_for_a_day(tmp_dir: Path, file_unique_id: str, src: Path, hours: float = 24.0) -> Path | None:
    """keep_for_edit for a video with no other copy to go back to: kept longer than KEEP_HOURS."""
    path = keep_for_edit(tmp_dir, file_unique_id, src)
    if path is not None:
        until = time.time() + (hours - KEEP_HOURS) * 3600
        with contextlib.suppress(OSError):
            os.utime(path, (until, until))
    return path


def find_kept(tmp_dir: Path, file_unique_id: str | None, max_age_hours: float = KEEP_HOURS) -> Path | None:
    if not file_unique_id:
        return None
    path = kept_path(tmp_dir, file_unique_id)
    try:
        if path.is_file() and time.time() - path.stat().st_mtime < max_age_hours * 3600:
            return path
    except OSError:
        return None
    return None


def prune_kept(tmp_dir: Path, max_age_hours: float = KEEP_HOURS) -> int:
    folder = tmp_dir / KEEP_DIR
    if not folder.is_dir():
        return 0
    removed = 0
    for entry in folder.iterdir():
        with contextlib.suppress(OSError):
            if time.time() - entry.stat().st_mtime > max_age_hours * 3600:
                entry.unlink()
                removed += 1
    return removed
