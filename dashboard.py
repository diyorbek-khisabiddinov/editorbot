"""Owner-only, on-demand dashboard export. No listeners, scheduled work or bot credentials."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import time
from contextlib import closing
from io import BytesIO
from pathlib import Path

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import BufferedInputFile, Message

from db import JobDatabase
from stats import REASON_TITLES, classify_failure

SITE = "https://editorbot-statistika.workspace-958129.chatgpt.site/"
MAX_BYTES = 12 * 1024 * 1024
logger = logging.getLogger(__name__)


class ReportTooLarge(Exception):
    pass


def export_report(path: Path) -> bytes:
    """Stream only selected columns from one consistent read snapshot. Times are Unix seconds."""
    buf = BytesIO()

    def write(value: object) -> None:
        buf.write(json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode())
        if buf.tell() > MAX_BYTES:
            raise ReportTooLarge

    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        deadline = time.monotonic() + 15
        db.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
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


def dashboard_router(db: JobDatabase, admin_ids: set[int]) -> Router:
    router = Router()
    busy = asyncio.Lock()

    @router.message(Command("dashboard"))
    async def dashboard(message: Message) -> None:
        user = message.from_user
        if (not user or message.chat.type != "private" or message.chat.id != user.id
                or user.id not in admin_ids or (await db.get_pinned_admins()).get("khissab") != user.id):
            return
        if busy.locked():
            await message.answer("Hisobot tayyorlanyapti. Biroz kuting.")
            return
        async with busy:
            try:
                payload = await asyncio.to_thread(export_report, db.db_path)
                await message.answer_document(
                    BufferedInputFile(payload, filename="editorbot.json"),
                    caption=f"📊 Shaxsiy hisobot\n\nFaylni saqlang va saytda «Hisobot yuklash»ni bosing. "
                            f"Faylda foydalanuvchilar ma’lumotlari bor. Uni ulashmang.\n\n{SITE}",
                )
            except ReportTooLarge:
                await message.answer("Hisobot hajmi 12 MB dan oshdi. Qisqa hisobot uchun /stats yuboring.")
            except Exception:
                logger.warning("Dashboard export failed", exc_info=True)
                await message.answer("Hisobotni tayyorlab bo‘lmadi. Birozdan keyin /dashboard ni qayta yuboring.")

    return router
