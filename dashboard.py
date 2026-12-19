"""Owner-only dashboard export and opt-in background synchronisation."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import gzip
import json
import logging
import os
import re
import sqlite3
import tempfile
import time
from collections.abc import Callable
from contextlib import closing
from io import BytesIO
from pathlib import Path

import httpx
from aiogram import Router
from aiogram.filters import Command
from aiogram.types import BufferedInputFile, Message

from db import JobDatabase
from stats import REASON_TITLES, classify_failure

SITE = "https://editorbot-statistika.workspace-958129.chatgpt.site/"
MAX_BYTES = 12 * 1024 * 1024
logger = logging.getLogger(__name__)
SYNC_URL = "https://editorbot-sync-data.workspace-958129.chatgpt.site"
SYNC_INTERVAL = 180
SYNC_HEARTBEAT = 600
PAIR = re.compile(r"([A-Za-z0-9_-]{32})\.([A-Za-z0-9_-]{43})")
TOKEN = re.compile(r"[A-Za-z0-9_-]{32}")


class ReportTooLarge(Exception):
    pass


class Deferred(Exception):
    """The video worker needs the machine."""


def _post(route: str, token: str, payload: bytes = b"") -> httpx.Response:
    # Only this fixed origin. Never forward a credential to a redirect.
    return httpx.post(SYNC_URL + route, content=payload, headers={
        "X-Editorbot-Key": token, "Content-Type": "application/octet-stream",
    }, timeout=httpx.Timeout(12, connect=5), follow_redirects=False)


def _seal(payload: bytes, encryption_key: str) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = os.urandom(12)
    cipher = AESGCM(base64.urlsafe_b64decode(encryption_key + "="))
    return nonce + cipher.encrypt(nonce, gzip.compress(payload, compresslevel=1), b"editorbot-1")


class DashboardSync:
    """A single low-frequency producer, independent of video processing and polling."""

    def __init__(self, db: JobDatabase, admin_ids: set[int], busy: Callable[[], bool]):
        self.db, self.admin_ids, self.busy = db, admin_ids, busy
        self.file = db.db_path.with_name(".editorbot-sync.json")
        self.lock = asyncio.Lock()
        self.wake = asyncio.Event()
        self.state = "Avtomatik yangilash ulanmagan."
        self.last_sent: float | None = None  # monotonic time of the last upload; None = never
        self.previous = None
        self.credentials: tuple[int, str, str] | None = None

    def _restore(self) -> None:
        try:
            uid, token, key = json.loads(self.file.read_text(encoding="utf8"))
            if not isinstance(uid, int) or not PAIR.fullmatch(token + "." + key):
                raise ValueError
            self.credentials = uid, token, key
            self.state = "Ulangan. Birinchi yangilanish kutilmoqda."
        except FileNotFoundError:
            pass
        except Exception:
            self.state = "Ulanishni saytdan qayta sozlang."

    def _register(self, uid: int, code: str, key: str) -> tuple[int, str, str]:
        response = _post("/connect", code)
        if response.status_code != 200 or not TOKEN.fullmatch(response.text):
            raise ValueError("Not linked")
        credentials = (uid, response.text, key)
        fp = tempfile.NamedTemporaryFile(mode="w", encoding="utf8", dir=self.file.parent, delete=False)
        try:
            with fp:
                json.dump(credentials, fp)
            os.replace(fp.name, self.file)
        finally:
            Path(fp.name).unlink(missing_ok=True)
        return credentials

    async def configure(self, uid: int, arg: str) -> str:
        if arg == "status":
            return self.state
        async with self.lock:
            if arg == "off":
                self.credentials = None
                self.file.unlink(missing_ok=True)
                self.state = "Avtomatik yuborish o‘chirildi."
                self.wake.set()
                return self.state
            match = PAIR.fullmatch(arg)
            if not match:
                return f"Ulash uchun saytda «Botni ulash»ni bosing va buyruqni to‘liq nusxalang.\n{SITE}"
            try:
                self.credentials = await asyncio.to_thread(self._register, uid, *match.groups())
            except ValueError:
                return "Kod eskirgan yoki ishlatilgan. Saytdan yangi kod oling."
            except Exception:
                return "Ulab bo‘lmadi. Internetni tekshirib, yangi kod bilan urinib ko‘ring."
            self.previous = None
            self.last_sent = None
            self.state = "Ulandi. Bot bo‘shashi bilan statistika yuboriladi."
            self.wake.set()
            return self.state + f"\n{SITE}\nHolat: /dashboard status · To‘xtatish: /dashboard off"

    def _send(self, token: str, key: str) -> str:
        def modified(path: Path) -> int:
            try:
                return path.stat().st_mtime_ns
            except FileNotFoundError:
                return 0

        path = self.db.db_path
        version = (modified(path), modified(Path(str(path) + "-wal")))
        # time.monotonic() starts near 0 after the PC boots, so "never sent" is None, not 0.
        recent = self.last_sent is not None and time.monotonic() - self.last_sent < SYNC_HEARTBEAT
        if version == self.previous and recent:
            return "unchanged"
        try:
            raw = export_report(path, defer=self.busy)
        except sqlite3.OperationalError:
            if self.busy():
                raise Deferred from None
            raise
        if self.busy():
            raise Deferred
        sealed = _seal(raw, key)
        if self.busy():
            raise Deferred
        res = _post("/ingest", token, sealed)
        if res.status_code == 403:
            return "revoked"
        if res.status_code != 204:
            raise RuntimeError("Upload unavailable")
        self.previous = version
        self.last_sent = time.monotonic()
        return "sent"

    async def tick(self) -> int:
        if self.busy() or self.lock.locked():
            return 30
        async with self.lock:
            if self.credentials is None:
                return SYNC_INTERVAL
            uid, token, key = self.credentials
            if uid not in self.admin_ids or (await self.db.get_pinned_admins()).get("khissab") != uid:
                self.state = "Egasi tasdiqlanmadi. Yuborish to‘xtatildi."
                return SYNC_INTERVAL
            try:
                status = await asyncio.to_thread(self._send, token, key)
            except Deferred:
                return 30
            if status == "revoked":
                self.credentials = None
                self.state = "Kalit bekor qilingan. Sayt orqali qayta ulang."
                self.file.unlink(missing_ok=True)
            elif status == "sent":
                self.state = "Oxirgi yuborish " + time.strftime("%d.%m %H:%M (Toshkent)", time.gmtime(time.time() + 18000))
        return SYNC_INTERVAL

    async def run(self) -> None:
        self._restore()
        delay = 20
        failures = 0
        while True:
            try:
                await asyncio.wait_for(self.wake.wait(), delay if self.credentials else None)
            except TimeoutError:
                pass
            self.wake.clear()
            try:
                delay = await self.tick()
                failures = 0
            except Exception as exc:
                # Never log credentials, headers, response content or user data.
                failures = min(5, failures + 1)
                delay = min(1800, 60 * 2 ** (failures - 1))
                self.state = ("Hisobot 12 MB dan oshdi." if isinstance(exc, ReportTooLarge)
                              else "Vaqtinchalik xato. Avtomatik qayta urinaman.")
                logger.warning("Dashboard sync deferred for %ds (%s).", delay, type(exc).__name__)


def export_report(path: Path, *, defer: Callable[[], bool] | None = None) -> bytes:
    """Stream only selected columns from one consistent read snapshot. Times are Unix seconds."""
    buf = BytesIO()
    count = 0

    def write(value: object) -> None:
        nonlocal count
        count += 1
        if defer and count % 128 == 0 and defer():
            raise Deferred
        buf.write(json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode())
        if buf.tell() > MAX_BYTES:
            raise ReportTooLarge

    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        deadline = time.monotonic() + 15
        db.set_progress_handler(lambda: int(time.monotonic() > deadline or bool(defer and defer())), 10000)
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if defer and (defer() or db.execute(
            "SELECT 1 FROM jobs WHERE status IN ('pending','processing') LIMIT 1"
        ).fetchone()):
            raise Deferred
        first_event = db.execute("SELECT min(ts) FROM events").fetchone()[0]
        buf.write(b'{"format":"editorbot-1","at":')
        write(int(time.time()))
        buf.write(b',"since":')
        write(int(first_event) if first_event else None)
        buf.write(b',"users":[')
        for i, row in enumerate(db.execute("""
            SELECT u.user_id, coalesce(username,''), trim(coalesce(first_name,'')||' '||coalesce(last_name,'')),
                   coalesce(lang,''), cast(first_seen as integer), cast(last_seen as integer),
                   notify_off, blocked_at IS NOT NULL, referred_by
            FROM users u LEFT JOIN user_lang USING(user_id)
        """)):
            if i:
                buf.write(b',')
            write(row)
        buf.write(b'],"jobs":[')
        for i, row in enumerate(db.execute("""
            SELECT user_id, cast(created_at as integer), status, style, coalesce(media_kind,''),
                   cast(duration_sec as integer), cast(finished_at-started_at as integer),
                   error_message, fail_stage, options
            FROM jobs WHERE style != 'preview'
        """)):
            uid, ts, status, style, kind, duration, work, error, stage, options = row
            reason = ""
            if status == "failed":
                code = classify_failure(error, stage)
                if code == "cancelled":
                    status = "cancelled"
                else:
                    reason = REASON_TITLES[code]
            try:
                opts = json.loads(options or "{}")
            except ValueError:
                opts = {}
            if not isinstance(opts, dict):
                opts = {}
            if i:
                buf.write(b',')
            write([uid, ts, status, style, kind, duration, work, reason,
                   *(str(opts.get(key) or "")[:32] for key in ("aspect", "captions", "language"))])
        # Reduce repeated events to daily counts in Tashkent time. Exclude arbitrary details.
        buf.write(b'],"events":[')
        for i, row in enumerate(db.execute("""
            SELECT user_id, date(ts,'unixepoch','+5 hours'), kind,
                   CASE WHEN kind IN ('cmd','msg','reject','video_in','link_in','remind')
                        THEN coalesce(detail,'') ELSE '' END, count(*)
            FROM events WHERE kind IN ('cmd','msg','reject','video_in','sub_block','reedit','ref_join',
                'remind','comeback','link_in','link_ok','link_fail','link_reject','link_edit','notify')
            GROUP BY 1,2,3,4
        """)):
            if i:
                buf.write(b',')
            write(row)
        buf.write(b']}')
    if buf.tell() > MAX_BYTES:
        raise ReportTooLarge
    return buf.getvalue()


def dashboard_router(db: JobDatabase, admin_ids: set[int], sync: DashboardSync | None = None) -> Router:
    router = Router()
    busy = sync.lock if sync else asyncio.Lock()

    @router.message(Command("dashboard"))
    async def dashboard(message: Message) -> None:
        user = message.from_user
        if (not user or message.chat.type != "private" or message.chat.id != user.id
                or user.id not in admin_ids or (await db.get_pinned_admins()).get("khissab") != user.id):
            return
        parts = (getattr(message, "text", "") or "").split(maxsplit=1)
        if sync and len(parts) == 2:
            arg = parts[1].strip()
            if arg not in ("status", "off"):
                with contextlib.suppress(Exception):
                    await message.delete()
            await message.answer(await sync.configure(user.id, arg), disable_web_page_preview=True)
            return
        if busy.locked():
            await message.answer("Hisobot tayyorlanyapti. Biroz kuting.")
            return
        async with busy:
            try:
                payload = await asyncio.to_thread(export_report, db.db_path)
                await message.answer_document(
                    BufferedInputFile(payload, filename="editorbot.json"),
                    caption=f"📊 Shaxsiy hisobot\n\nAvtomatik yangilash uchun saytda «Botni ulash»ni bosing. "
                            f"Faylda foydalanuvchilar ma’lumotlari bor. Uni ulashmang.\n\n{SITE}",
                )
            except ReportTooLarge:
                await message.answer("Hisobot hajmi 12 MB dan oshdi. Qisqa hisobot uchun /stats yuboring.")
            except Exception:
                logger.warning("Dashboard export failed", exc_info=True)
                await message.answer("Hisobotni tayyorlab bo‘lmadi. Birozdan keyin /dashboard ni qayta yuboring.")

    return router
