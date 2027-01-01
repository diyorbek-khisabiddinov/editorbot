"""Takes videos filmed in the Mini App (docs/teleprompter) straight to this PC, for editing.

Telegram has no way to hand a video from a Mini App to a bot (sendData carries 4096 bytes), so the
page sends it here itself, over https. This receiver listens on 127.0.0.1 only; the internet
reaches it through a tunnel (tunnel.py) or the owner's own address (APP_UPLOAD_URL).

- Who: every request carries a pass in the X-App-Pass header: user id, expiry and a signature
  made from the bot token. The bot writes it into that user's own Mini App button, after "#", a
  part browsers never send to a web server. A pass is good for a day, and only to send a video
  that its owner gets back in their own chat, within their own limits.
- How: POST /up/new, then the pieces with PUT /up/<id>, then POST /up/<id>/end. The page sends
  several pieces at once, each with its place in the X-App-At header, and sends only a lost one
  again. The place is not in the address, because a browser asks for permission (OPTIONS, a whole
  trip there and back) once per address. Pages from before December 28 put it there (?o=<offset>)
  and send strictly one after another; that still works.
- Sending ahead: {"size": 0, "ahead": true} opens a video that is still being filmed. Its size
  comes with a second POST /up/new, when the person presses "send"; before that nothing is edited or
  counted, and it is deleted with POST /up/<id>/off or after AHEAD_SECONDS.
- Checks: size, number and disk space here; type and length with ffprobe at the end. The file is
  copied into a clean container (no re-encoding) before the editor sees it. Free videos, the
  channel, bonuses and bought videos are counted by the bot like for any other video.

The rest of the Mini App talks to the bot through the same address and pass: /app/... goes to
app_api.py. Opened from Telegram's menu button, the page has no pass of ours; Telegram's own signed
initData counts then (core.telegram.org/bots/webapps, "Validating data").

Nothing here logs the pass or the address.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import re
import secrets
import shutil
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl

logger = logging.getLogger(__name__)

DEFAULT_MAX_MB = 400  # two minutes of 1080p from the page are about 95 MB
DEFAULT_PORT = 8787  # only for APP_UPLOAD_URL; the tunnel gets any free port
PASS_SECONDS = 24 * 3600
PIECE = 2 * 1024 * 1024  # for pages that send one piece after another
PART = 1024 * 1024  # for pages that send several at once
MANY = 4  # so many at once
MAX_PIECE = 4 * 1024 * 1024
STALE_SECONDS = 24 * 3600  # an unfinished video is dropped after this
MAX_OPEN_PER_USER = 3
MAX_NEW_PER_DAY = 30
MAX_AHEAD_PER_DAY = 60  # takes sent while filming, most of them never "sent" by the person
AHEAD_SECONDS = 3600  # such a take is dropped after this, unless the person sends it
AHEAD_GUESS = 150 * 1024 * 1024  # disk space kept for one
FREE_DISK = 2 * 1024**3
FOLDER = "app_uploads"
TELEGRAM = "tma "  # before Telegram's initData in the pass header
CALLS_PER_MINUTE = 90  # /app/... for one user; the page asks every 3 seconds at most
ADMIN_PATH = "/app/admin/"  # only with Telegram's own signature (app_admin.py)
APP_VIDEO = "app:"  # starts the file id of a video that only this PC has (Telegram has no copy)
APP_KEEP_HOURS = 24.0
_ID = re.compile(r"[a-z0-9]{8,40}")
_OFF = {"0", "off", "no", "false", "none", "-"}


def app_video_id(user_id: int, token: str) -> str:
    return f"{APP_VIDEO}{user_id}:{token}"


@dataclass
class AppUploadSettings:
    enabled: bool = True  # APP_UPLOAD
    url: str = ""  # APP_UPLOAD_URL: the owner's own https address for this receiver; "" = the tunnel
    port: int = DEFAULT_PORT  # APP_UPLOAD_PORT, with APP_UPLOAD_URL
    max_mb: int = DEFAULT_MAX_MB  # APP_UPLOAD_MAX_MB


def parse_app_upload_settings(env: Mapping[str, str]) -> AppUploadSettings:
    def number(name: str, default: int, low: int, high: int) -> int:
        try:
            return max(low, min(high, int((env.get(name) or "").strip() or default)))
        except ValueError:
            return default

    url = (env.get("APP_UPLOAD_URL") or "").strip().rstrip("/")
    if url and not url.lower().startswith("https://"):
        logger.warning("APP_UPLOAD_URL must start with https:// (the page can't send to anything else); ignored.")
        url = ""
    return AppUploadSettings(
        enabled=(env.get("APP_UPLOAD") or "1").strip().lower() not in _OFF,
        url=url,
        port=number("APP_UPLOAD_PORT", DEFAULT_PORT, 1, 65535),
        max_mb=number("APP_UPLOAD_MAX_MB", DEFAULT_MAX_MB, 10, 4000),
    )


class Refused(Exception):
    """Answered to the page as {"e": code}; the page has a sentence for each code."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status, self.code = status, code


@dataclass
class Upload:
    user_id: int
    size: int  # 0: still being filmed (sent ahead)
    path: Path
    at: float
    have: list[tuple[int, int]] = field(default_factory=list)  # the parts that are here, in order
    gone: bool = False
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    result: dict | None = None  # answer to "end", kept in case the page asks again

    @property
    def start(self) -> int:
        """Everything before this is here."""
        return self.have[0][1] if self.have and self.have[0][0] == 0 else 0

    @property
    def bytes_here(self) -> int:
        return sum(b - a for a, b in self.have)

    def add(self, a: int, b: int) -> None:
        merged: list[tuple[int, int]] = []
        for x, y in sorted([*self.have, (a, b)]):
            if merged and x <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(y, merged[-1][1]))
            else:
                merged.append((x, y))
        self.have = merged


# (user_id, file, seconds) -> what the page is told: {"ok": 1}, plus {"wait": 1} when the bot's
# answer in the chat needs the person (limit reached, channel...).
OnVideo = Callable[[int, Path, float], Awaitable[dict]]
# file -> seconds, or Refused
Clean = Callable[[Path, Path], Awaitable[float]]


class AppUploads:
    def __init__(self, *, secret: str, tmp_dir: Path, max_mb: int, on_video: OnVideo, clean: Clean,
                 origins: Iterable[str] = (), clock: Callable[[], float] = time.time,
                 free_disk: Callable[[Path], int] | None = None) -> None:
        self._key = hashlib.sha256(b"editorbot app upload\0" + secret.encode()).digest()
        self.folder = tmp_dir / FOLDER
        self.max_bytes = max_mb * 1024 * 1024
        self.on_video, self.clean = on_video, clean
        self.origins = frozenset(origins)
        self._clock = clock
        self._free = free_disk or (lambda p: shutil.disk_usage(p).free)
        self.uploads: dict[tuple[int, str], Upload] = {}
        self._new: dict[int, list[float]] = {}
        self._ahead: dict[int, list[float]] = {}
        self._pieces = asyncio.Semaphore(24)  # at most 24 pieces in memory at once
        self._sending: dict[int, int] = {}  # user id -> pieces on their way now
        self._ends = asyncio.Semaphore(1)
        self._telegram_key = hmac.new(b"WebAppData", secret.encode(), hashlib.sha256).digest()
        self._calls: dict[int, list[float]] = {}
        # app_api.LiveApi: (user id, method, path, body) -> answer; the signed end of a video's
        # address -> (file, its name).
        self.api: Callable[[int, str, str, bytes], Awaitable[dict]] | None = None
        self.video: Callable[[str], tuple[Path, str] | None] = lambda signed: None
        # server_move.Handover: (method, path) -> (status, answer) for /move/..., when the bot moves to a server.
        self.move: Callable[[str, str], tuple[int, dict | bytes]] | None = None
        self.closed = False  # the bot is leaving this computer: nothing new comes in
        self.instance = secrets.token_hex(8)  # /up/ping answers it: is this address really ours?

    # --- The pass -------------------------------------------------------------------------
    def _sign(self, text: str) -> str:
        return hmac.new(self._key, text.encode(), hashlib.sha256).hexdigest()[:32]

    def make_pass(self, user_id: int) -> str:
        text = f"{user_id}.{int(self._clock()) + PASS_SECONDS}"
        return f"{text}.{self._sign(text)}"

    def _telegram_user(self, init_data: str) -> int:
        fields = dict(parse_qsl(init_data[:8000], keep_blank_values=True))
        sign = fields.pop("hash", "")
        text = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
        want = hmac.new(self._telegram_key, text.encode(), hashlib.sha256).hexdigest()
        if not sign.isascii() or not hmac.compare_digest(want, sign):
            raise Refused(401, "pass")
        if int(fields.get("auth_date") or 0) < self._clock() - PASS_SECONDS:
            raise Refused(401, "pass")
        try:
            return int(json.loads(fields["user"])["id"])
        except (KeyError, ValueError, TypeError):
            raise Refused(401, "pass") from None

    def read_pass(self, value: str | None) -> int:
        if value and value.startswith(TELEGRAM):
            return self._telegram_user(value[len(TELEGRAM):])
        text, _, sign = (value or "").rpartition(".")
        if not text or not sign.isascii() or not hmac.compare_digest(self._sign(text), sign):
            raise Refused(401, "pass")
        user, _, until = text.partition(".")
        if int(until) < self._clock():
            raise Refused(401, "pass")
        return int(user)

    # --- Requests -------------------------------------------------------------------------
    def cors(self, origin: str | None) -> dict[str, str]:
        headers = {"Cache-Control": "no-store", "Vary": "Origin", "X-Content-Type-Options": "nosniff"}
        if origin and origin in self.origins:
            headers |= {
                "Access-Control-Allow-Origin": origin,
                "Access-Control-Allow-Methods": "GET, POST, PUT",
                "Access-Control-Allow-Headers": "X-App-Pass, X-App-At, Content-Type",
                "Access-Control-Max-Age": "7200",
            }
        return headers

    async def handle(self, method: str, path: str, *, upload_pass: str | None = None, offset: str = "",
                     at: str | None = None, length: int | None = None, read: Callable[[int], Awaitable[bytes]]) -> tuple[int, dict]:
        """One request. `read(limit)` gives the body, or raises Refused(413) when it is longer.
        `at` (X-App-At) is a piece's place in the video; `offset` is what older pages send."""
        try:
            if method == "OPTIONS":
                return 200, {}
            if method == "GET" and path == "/up/ping":
                return 200, {"id": self.instance}
            user_id = self.read_pass(upload_pass)
            if path.startswith("/app/") and self.api is not None:
                # Our own pass is written into addresses and is good for sending a video, not for other people's data.
                if path.startswith(ADMIN_PATH) and not (upload_pass or "").startswith(TELEGRAM):
                    raise Refused(401, "sign")
                self._count(user_id)
                most = 300_000 if path == "/app/subfix" else 80_000 if path.startswith(ADMIN_PATH) else 8000
                return 200, await self.api(user_id, method, path, await read(most))
            if method == "POST" and path == "/up/new":
                return 200, await self._start(user_id, await read(2000))
            m = re.fullmatch(r"/up/([a-z0-9]{8,40})(/end|/off)?", path)
            if m and method == ("POST" if m[2] else "PUT"):
                up = self.uploads.get((user_id, m[1]))
                if up is None:
                    raise Refused(404, "gone")
                if m[2]:
                    return 200, await (self._finish(up) if m[2] == "/end" else self._off(up, (user_id, m[1])))
                if length is not None and length > MAX_PIECE:
                    raise Refused(413, "big")
                if self._sending.get(user_id, 0) >= 2 * MANY:
                    raise Refused(429, "busy")
                self._sending[user_id] = self._sending.get(user_id, 0) + 1
                try:
                    async with self._pieces:
                        return await self._piece(up, offset, at, await read(MAX_PIECE))
                finally:
                    self._sending[user_id] -= 1
                    if not self._sending[user_id]:
                        del self._sending[user_id]
            raise Refused(404, "path")
        except Refused as exc:
            return exc.status, {"e": exc.code}
        except Exception:
            logger.exception("App upload failed (%s).", method)
            return 500, {"e": "error"}

    def _count(self, user_id: int) -> None:
        now = self._clock()
        calls = [at for at in self._calls.get(user_id, []) if at > now - 60]
        if len(calls) >= CALLS_PER_MINUTE:
            raise Refused(429, "busy")
        if len(self._calls) > 5000:
            self._calls.clear()
        self._calls[user_id] = [*calls, now]

    def _drop(self, key: tuple[int, str]) -> None:
        up = self.uploads.pop(key, None)
        if up is not None:
            up.gone = True
            with contextlib.suppress(OSError):
                up.path.unlink(missing_ok=True)

    def prune(self) -> None:
        now = self._clock()
        for key in [k for k, u in self.uploads.items()
                    if u.at < now - (STALE_SECONDS if u.size else AHEAD_SECONDS) and not u.lock.locked()]:
            self._drop(key)

    def clear_leftovers(self) -> None:
        """At startup: unfinished videos of the last run (their pages start again)."""
        shutil.rmtree(self.folder, ignore_errors=True)

    async def _start(self, user_id: int, body: bytes) -> dict:
        try:
            data = json.loads(body)
            name, size = data["id"], data["size"]
        except (ValueError, KeyError, TypeError, RecursionError):
            raise Refused(400, "request") from None
        ahead = data.get("ahead") is True and type(size) is int and size == 0
        if not isinstance(name, str) or not _ID.fullmatch(name) or type(size) is not int or (size <= 0 and not ahead):
            raise Refused(400, "request")
        self.prune()
        key, now = (user_id, name), self._clock()
        if size > self.max_bytes:
            raise Refused(413, "big")
        up = self.uploads.get(key)
        if up is not None and (ahead or up.size == size):
            up.at = now
            return self._state(up)
        if up is not None and not up.size and (not up.have or up.have[-1][1] <= size):
            self._count_new(self._new, user_id, MAX_NEW_PER_DAY)
            up.size, up.at = size, now  # filmed, and the person pressed "send"
            return self._state(up)
        if up is not None:  # the same name with another size: starts anew
            if up.lock.locked():
                raise Refused(429, "busy")
            self._drop(key)
        # Finished ones make room first, then those sent ahead, then what waits to be sent on.
        mine = sorted((u.size > 0 and u.result is None, u.at, k) for k, u in self.uploads.items() if k[0] == user_id and not u.lock.locked())
        spare = mine[: max(0, len(mine) - MAX_OPEN_PER_USER + 1)]
        if ahead and any(waits for waits, _at, _key in spare):
            raise Refused(429, "busy")  # a video that waits to be sent on is worth more
        self._count_new(self._ahead if ahead else self._new, user_id, MAX_AHEAD_PER_DAY if ahead else MAX_NEW_PER_DAY)
        for _waits, _at, old in spare:
            self._drop(old)  # someone starting a fourth video has given up on the first
        self.folder.mkdir(parents=True, exist_ok=True)
        # Room for the videos on their way here, this one and its clean copy.
        guess = min(AHEAD_GUESS, self.max_bytes)
        waiting = sum(u.size or guess for u in self.uploads.values() if u.result is None)
        if self._free(self.folder) < FREE_DISK + waiting + 2 * (size or guess):
            logger.warning("App upload refused: the disk is almost full.")
            raise Refused(507, "busy")
        path = self.folder / f"{user_id}_{secrets.token_hex(8)}.part"
        path.touch()
        up = self.uploads[key] = Upload(user_id=user_id, size=size, path=path, at=now)
        if ahead:
            asyncio.get_running_loop().call_later(AHEAD_SECONDS + 5, self.prune)
        return self._state(up)

    def _count_new(self, counts: dict[int, list[float]], user_id: int, most: int) -> None:
        now = self._clock()
        recent = [at for at in counts.get(user_id, []) if at > now - 86400]
        if len(recent) >= most:
            raise Refused(429, "busy")
        counts[user_id] = [*recent, now]

    @staticmethod
    def _state(up: Upload) -> dict:
        """What the page goes on from. "o" and "piece" are for pages that send in order."""
        have = [(0, up.size)] if up.result else up.have
        return {"o": up.size if up.result else up.start, "piece": PIECE, "part": PART, "many": MANY, "have": have}

    async def _off(self, up: Upload, key: tuple[int, str]) -> dict:
        """The person films again: what was sent ahead goes. A video they did send stays."""
        async with up.lock:
            if not up.size and not up.gone:
                self._drop(key)
        return {"ok": 1}

    async def _piece(self, up: Upload, offset: str, at: str | None, body: bytes) -> tuple[int, dict]:
        async with up.lock:
            if up.gone:
                raise Refused(404, "gone")
            if up.result is not None:
                return 200, {"o": up.size}
            place = offset if at is None else at
            number = int(place) if place.isdecimal() and place.isascii() and len(place) <= 15 else -1
            if at is None and number != up.start:
                return 409, {"o": up.start}  # the page goes on from what is here
            if number < 0 or not body or number + len(body) > (up.size or self.max_bytes):
                raise Refused(400, "request")

            def write() -> None:
                with up.path.open("r+b") as f:
                    f.seek(number)
                    f.write(body)

            await asyncio.to_thread(write)
            up.add(number, number + len(body))
            up.at = self._clock()
            return 200, {"o": up.start}

    async def _finish(self, up: Upload) -> dict:
        async with up.lock:
            if up.result is not None:
                return up.result
            if up.gone:
                raise Refused(404, "gone")
            if not up.size or up.have != [(0, up.size)]:
                raise Refused(400, "request")
            clean = up.path.with_suffix(".clean")
            try:
                async with self._ends:
                    seconds = await self.clean(up.path, clean)
                    up.result = await self.on_video(up.user_id, clean, seconds)
            finally:
                with contextlib.suppress(OSError):
                    clean.unlink(missing_ok=True)
            with contextlib.suppress(OSError):
                up.path.unlink(missing_ok=True)
            up.at = self._clock()
            return up.result


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def container_of(head: bytes) -> str | None:
    """The FFmpeg reader for what phones record, by the file's first bytes. Anything else (a
    playlist that names other files, an image...) is refused before FFmpeg opens it."""
    if head[4:8] == b"ftyp":
        return "mov"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "matroska"
    return None


async def clean_video(src: Path, dst: Path, *, ffmpeg: str, ffprobe: str, max_seconds: float) -> float:
    """Copies the picture and sound (no re-encoding) into a plain file: browsers write theirs without
    a length or an index. .mp4 and .mov stay in their family, which keeps the "turned" mark of
    phone videos. Returns the length in seconds."""
    with src.open("rb") as f:
        head = f.read(12)
    kind = container_of(head)
    if kind is None:
        raise Refused(415, "bad")
    # Chrome on Android writes Opus sound (some also VP9) into .mp4: FFmpeg's "mov" refuses to write
    # those, "mp4" doesn't. iPhone's .mov is the other way round. The last one takes anything.
    into = ["matroska"] if kind == "matroska" else ["mov", "mp4", "matroska"] if head[8:12] == b"qt  " else ["mp4", "mov", "matroska"]
    code = 1
    for as_kind in into:
        code, _out = await _run([ffmpeg, "-v", "error", "-nostdin", "-y", "-protocol_whitelist", "file", "-fflags", "+genpts",
                                 "-f", kind, "-i", str(src), "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy",
                                 "-strict", "-2", "-f", as_kind, str(dst)], 240)
        if code == 0 and dst.is_file():
            kind = "matroska" if as_kind == "matroska" else "mov"
            break
    else:
        raise Refused(415, "bad")
    code, out = await _run([ffprobe, "-v", "error", "-protocol_whitelist", "file", "-f", kind,
                            "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(dst)], 60)
    try:
        seconds = float(out.strip().splitlines()[0])
    except (ValueError, IndexError):
        raise Refused(415, "bad") from None
    if code != 0 or not 0.3 < seconds < 86400:
        raise Refused(415, "bad")
    if seconds > max_seconds:
        raise Refused(422, "long")
    return seconds


async def _run(args: list[str], timeout: float) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except (TimeoutError, asyncio.TimeoutError, asyncio.CancelledError):
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        raise
    if proc.returncode:
        logger.info("App video: %s", err.decode("utf-8", "replace").strip()[-300:])
    return proc.returncode or 0, out.decode("utf-8", "replace")


async def serve(uploads: AppUploads, port: int = 0) -> tuple[Any, int]:
    """Starts the receiver on 127.0.0.1 (aiohttp comes with aiogram). Returns (runner, port);
    `await runner.cleanup()` stops it."""
    from aiohttp import web

    async def answer(request: web.Request) -> web.StreamResponse:
        if request.path.startswith("/move/") and uploads.move is not None:
            status, told = uploads.move(request.method, request.path)
            if isinstance(told, bytes):
                return web.Response(body=told, content_type="application/octet-stream")
            return web.json_response(told, status=status)
        if uploads.closed and request.path != "/up/ping":
            return web.json_response({"e": "busy"}, status=503, headers=uploads.cors(request.headers.get("Origin")))
        if request.method == "GET" and request.path.startswith("/app/video/"):
            found = uploads.video(request.path.removeprefix("/app/video/"))
            if found is None:
                return web.json_response({"e": "gone"}, status=404)
            # FileResponse answers byte ranges, which iPhone's player needs. The last header is for
            # Telegram's own "download" window (WebApp.downloadFile) on the web.
            return web.FileResponse(found[0], headers={
                "Content-Type": "video/mp4", "Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff",
                "Content-Disposition": f'{"attachment" if "save" in request.query else "inline"}; filename="{found[1]}"',
                "Access-Control-Allow-Origin": "https://web.telegram.org"})

        async def read(limit: int) -> bytes:
            data = bytearray()
            async for chunk in request.content.iter_chunked(65536):
                data += chunk
                if len(data) > limit:
                    raise Refused(413, "big")
            return bytes(data)

        status, body = await uploads.handle(
            request.method, request.path, upload_pass=request.headers.get("X-App-Pass"),
            offset=request.query.get("o", ""), at=request.headers.get("X-App-At"), length=request.content_length, read=read)
        return web.json_response(body, status=status, headers=uploads.cors(request.headers.get("Origin")))

    app = web.Application()
    app.router.add_route("*", "/{path:.*}", answer)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", port).start()
    except OSError:
        await runner.cleanup()
        raise
    return runner, runner.addresses[0][1]
