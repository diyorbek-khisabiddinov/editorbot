"""Persistent SQLite job queue and user rate-limiting."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path

import aiosqlite

logger = logging.getLogger(__name__)

VALID_STATUSES = ("pending", "processing", "done", "failed")


def local_day_start(now: float, utc_offset_hours: float) -> float:
    """Unix time of 00:00 today on a UTC+offset clock (the free-video day)."""
    shift = utc_offset_hours * 3600.0
    local = now + shift
    return local - (local % 86400.0) - shift
# A job still 'processing' after this many bot restarts is the reason for the restarts.
MAX_JOB_ATTEMPTS = 2
CAPTION_TTL_SEC = 7 * 86400


def _clean_name(value: str | None, limit: int = 64) -> str | None:
    """Trim a Telegram name/username for storage; empty means none."""
    text = " ".join(str(value or "").split())[:limit]
    return text or None


@dataclass(frozen=True)
class Job:
    """Represents a single video-editing job in the SQLite queue."""

    id: int
    user_id: int
    chat_id: int
    status_message_id: int | None
    file_id: str
    file_unique_id: str | None
    file_size_bytes: int
    duration_sec: float
    style: str
    status: str
    error_message: str | None
    created_at: float
    started_at: float | None
    finished_at: float | None
    options_json: str | None = None
    caption_plan_json: str | None = None
    media_kind: str | None = None


@dataclass(frozen=True)
class EnqueueCheck:
    """Result of checking whether a user may enqueue a new job."""

    allowed: bool
    reason: str | None = None
    active_for_user: int = 0
    hourly_for_user: int = 0
    total_queued: int = 0
    retry_after_sec: float = 0.0


class JobDatabase:
    """Async SQLite queue manager for sequential video processing."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._conn: aiosqlite.Connection | None = None

    async def connect(self) -> None:
        """Open SQLite connection and initialize schema."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.db_path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL;")
        await self._conn.execute("PRAGMA synchronous=NORMAL;")
        await self._conn.execute("PRAGMA busy_timeout=5000;")
        await self._create_schema()

    async def close(self) -> None:
        """Close the SQLite connection cleanly."""
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    def _require_conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("JobDatabase is not connected. Call connect() first.")
        return self._conn

    async def _create_schema(self) -> None:
        conn = self._require_conn()
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                chat_id INTEGER NOT NULL,
                status_message_id INTEGER,
                file_id TEXT NOT NULL,
                file_unique_id TEXT,
                file_size_bytes INTEGER NOT NULL,
                duration_sec REAL NOT NULL,
                style TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                error_message TEXT,
                created_at REAL NOT NULL,
                started_at REAL,
                finished_at REAL
            );
            """
        )
        # Migration for databases created by older versions of the bot.
        async with conn.execute("PRAGMA table_info(jobs);") as cur:
            columns = {str(row["name"]) async for row in cur}
        if "options" not in columns:
            await conn.execute("ALTER TABLE jobs ADD COLUMN options TEXT;")
        if "caption_plan" not in columns:
            await conn.execute("ALTER TABLE jobs ADD COLUMN caption_plan TEXT;")
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_caption_expiry ON jobs(finished_at) WHERE caption_plan IS NOT NULL;"
        )
        await self._prune_caption_plans()
        if "attempts" not in columns:
            await conn.execute("ALTER TABLE jobs ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0;")
        # For /stats: what was sent (video, video_note, document) and at which step it failed.
        if "media_kind" not in columns:
            await conn.execute("ALTER TABLE jobs ADD COLUMN media_kind TEXT;")
        if "fail_stage" not in columns:
            await conn.execute("ALTER TABLE jobs ADD COLUMN fail_stage TEXT;")
        # 1 = this job used a video bought with Telegram Stars (payments.py); given back if it fails.
        if "paid" not in columns:
            await conn.execute("ALTER TABLE jobs ADD COLUMN paid INTEGER NOT NULL DEFAULT 0;")
        # 1 = this job used a bonus video from an invite (retention.py); given back if it fails.
        if "bonus" not in columns:
            await conn.execute("ALTER TABLE jobs ADD COLUMN bonus INTEGER NOT NULL DEFAULT 0;")
        # Which finished video this was, counted over all users (the "#90" users see when it's ready).
        if "done_no" not in columns:
            await conn.execute("ALTER TABLE jobs ADD COLUMN done_no INTEGER;")
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_prefs (
                user_id INTEGER PRIMARY KEY,
                options TEXT NOT NULL,
                updated_at REAL NOT NULL
            );
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_lang (
                user_id INTEGER PRIMARY KEY,
                lang TEXT NOT NULL,
                updated_at REAL NOT NULL
            );
            """
        )
        async with conn.execute("PRAGMA table_info(user_lang);") as cur:
            lang_cols = {str(row["name"]) async for row in cur}
        if "menu_sig" not in lang_cols:
            # Which command menu (menu.py) this user's chat already shows.
            await conn.execute("ALTER TABLE user_lang ADD COLUMN menu_sig TEXT;")
        await self._create_stats_schema()
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_jobs_status_created ON jobs (status, created_at, id);"
        )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_jobs_user_created ON jobs (user_id, created_at);"
        )
        await conn.commit()

    async def _create_stats_schema(self) -> None:
        """Tables behind the admin /stats and /users commands.

        `users` keeps the Telegram id, the public @username and the first/last name shown in
        Telegram, so admins can see who uses the bot. Never message text or files.
        On the first run after an update, `users` is filled from what the bot already knew
        (jobs, chosen language, saved settings), so the user count includes older users.
        """
        conn = self._require_conn()
        async with conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'users';"
        ) as cur:
            had_users = await cur.fetchone() is not None
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                first_seen REAL NOT NULL,
                last_seen REAL NOT NULL
            );
            """
        )
        # Migration: names for /users. profile_checked = when Telegram was last asked for them.
        async with conn.execute("PRAGMA table_info(users);") as cur:
            user_cols = {str(row["name"]) async for row in cur}
        for col, ddl in (
            ("username", "TEXT"),
            ("first_name", "TEXT"),
            ("last_name", "TEXT"),
            ("profile_checked", "REAL"),
            # Bringing people back (retention.py): reminders, opt-out, referrals, bonus videos.
            ("notify_off", "INTEGER NOT NULL DEFAULT 0"),
            ("blocked_at", "REAL"),
            ("reminded_at", "REAL"),
            ("reminder_count", "INTEGER NOT NULL DEFAULT 0"),
            ("referred_by", "INTEGER"),
            # When the friend's invite link was accepted (may be long after their first /start).
            ("referred_at", "REAL"),
            ("referral_rewarded", "INTEGER NOT NULL DEFAULT 0"),
            ("bonus_videos", "INTEGER NOT NULL DEFAULT 0"),
            # How many of bonus_videos an admin gave with /bonus (bonus_bot.py): these do not
            # count towards the most bonus videos a person can hold from invites.
            ("gift_videos", "INTEGER NOT NULL DEFAULT 0"),
            # Videos bought with Telegram Stars (payments.py), used once the free limit is reached.
            ("paid_videos", "INTEGER NOT NULL DEFAULT 0"),
            # /script: the language the user picked for scripts (uz, ru, kk, en); NULL = the topic's own.
            ("script_lang", "TEXT"),
        ):
            if col not in user_cols:
                await conn.execute(f"ALTER TABLE users ADD COLUMN {col} {ddl};")
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_users_username ON users (username COLLATE NOCASE);"
        )
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_users_referred ON users (referred_by);")
        # Telegram Stars payments. charge_id is Telegram's telegram_payment_charge_id (needed to refund).
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS payments (
                charge_id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                videos INTEGER NOT NULL,
                stars INTEGER NOT NULL,
                payload TEXT,
                created_at REAL NOT NULL,
                refunded_at REAL
            );
            """
        )
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_payments_user ON payments (user_id, created_at);")
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                user_id INTEGER NOT NULL,
                kind TEXT NOT NULL,
                detail TEXT
            );
            """
        )
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_events_ts ON events (ts);")
        # Files the bot sends again and again (start_view.py): Telegram's id for them, so they go up once.
        await conn.execute("CREATE TABLE IF NOT EXISTS sent_files (key TEXT PRIMARY KEY, file_id TEXT NOT NULL);")
        # Messages with a button that opens the Mini App (app_buttons.py): `address` is the bot's in it.
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS app_buttons (
                chat_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                markup TEXT NOT NULL,
                address TEXT NOT NULL,
                at REAL NOT NULL,
                PRIMARY KEY (chat_id, message_id)
            );
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS admin_usernames (
                username TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                pinned_at REAL NOT NULL
            );
            """
        )
        await self._create_referral_bonus_schema()
        # Bonus videos given by an admin with /bonus. batch = one confirmed command; reason = the
        # text this person gets; status: pending (message not sent yet), ok, blocked or error.
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS bonus_gifts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                batch TEXT NOT NULL,
                ts REAL NOT NULL,
                admin_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                videos INTEGER NOT NULL,
                reason TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                UNIQUE (batch, user_id)
            );
            """
        )
        if not had_users:
            await conn.execute(
                """
                INSERT OR IGNORE INTO users (user_id, first_seen, last_seen)
                SELECT user_id, MIN(ts), MAX(ts) FROM (
                    SELECT user_id, created_at AS ts FROM jobs
                    UNION ALL SELECT user_id, updated_at FROM user_lang
                    UNION ALL SELECT user_id, updated_at FROM user_prefs
                ) GROUP BY user_id;
                """
            )

    async def _create_referral_bonus_schema(self) -> None:
        """Every bonus video given for an invite, for the admin /invites numbers.

        kind 'invite' = the inviter's reward after their friend's first finished video
        (other_id = that friend); kind 'welcome' = what a new user got for coming by a link
        (other_id = who invited them). Only videos really given are stored (the cap may give
        fewer or none). On the first run after an update the table is filled from the
        'ref_bonus' / 'ref_new_bonus' events the bot already logged, so older invites count too.
        """
        conn = self._require_conn()
        async with conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'referral_bonuses';"
        ) as cur:
            existed = await cur.fetchone() is not None
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS referral_bonuses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                user_id INTEGER NOT NULL,
                kind TEXT NOT NULL,
                other_id INTEGER,
                videos INTEGER NOT NULL
            );
            """
        )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_referral_bonuses_user ON referral_bonuses (user_id, kind);"
        )
        if existed:
            return
        async with conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'events';"
        ) as cur:
            if await cur.fetchone() is None:
                return
        await conn.execute(
            """
            INSERT INTO referral_bonuses (ts, user_id, kind, other_id, videos)
            SELECT e.ts, e.user_id, CASE e.kind WHEN 'ref_bonus' THEN 'invite' ELSE 'welcome' END,
                   CASE e.kind WHEN 'ref_new_bonus' THEN u.referred_by END, CAST(e.detail AS INTEGER)
            FROM events e LEFT JOIN users u ON u.user_id = e.user_id
            WHERE e.kind IN ('ref_bonus', 'ref_new_bonus') AND CAST(e.detail AS INTEGER) > 0
            ORDER BY e.ts, e.id;
            """
        )

    async def touch_user(
        self,
        user_id: int,
        now: float | None = None,
        *,
        username: str | None = None,
        first_name: str | None = None,
        last_name: str | None = None,
        update_profile: bool = False,
    ) -> None:
        """Record that a user wrote to the bot (first and last time seen).

        With `update_profile`, also store the user's current @username and name exactly as
        Telegram sent them (a removed username becomes empty again).
        """
        conn = self._require_conn()
        ts = time.time() if now is None else now
        if not update_profile:
            await conn.execute(
                """
                INSERT INTO users (user_id, first_seen, last_seen) VALUES (?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET last_seen = MAX(last_seen, excluded.last_seen),
                    blocked_at = NULL;
                """,
                (user_id, ts, ts),
            )
        else:
            await conn.execute(
                """
                INSERT INTO users (user_id, first_seen, last_seen, username, first_name, last_name,
                                   profile_checked)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    last_seen = MAX(last_seen, excluded.last_seen),
                    username = excluded.username,
                    first_name = excluded.first_name,
                    last_name = excluded.last_name,
                    profile_checked = excluded.profile_checked,
                    blocked_at = NULL;
                """,
                (user_id, ts, ts, _clean_name(username), _clean_name(first_name),
                 _clean_name(last_name), ts),
            )
        await conn.commit()

    async def set_user_profile(
        self,
        user_id: int,
        *,
        username: str | None,
        first_name: str | None,
        last_name: str | None,
        now: float | None = None,
    ) -> None:
        """Store names fetched from Telegram for a user already in `users` (does not touch last_seen)."""
        conn = self._require_conn()
        await conn.execute(
            "UPDATE users SET username = ?, first_name = ?, last_name = ?, profile_checked = ? "
            "WHERE user_id = ?;",
            (_clean_name(username), _clean_name(first_name), _clean_name(last_name),
             time.time() if now is None else now, user_id),
        )
        await conn.commit()

    async def mark_profile_checked(self, user_id: int, now: float | None = None) -> None:
        """Telegram could not give this user's names (e.g. they blocked the bot); don't ask again soon."""
        conn = self._require_conn()
        await conn.execute(
            "UPDATE users SET profile_checked = ? WHERE user_id = ?;",
            (time.time() if now is None else now, user_id),
        )
        await conn.commit()

    async def log_event(self, user_id: int, kind: str, detail: str | None = None,
                        now: float | None = None) -> None:
        """Store one request (a command, an ignored message, a refused video...) for /stats."""
        conn = self._require_conn()
        await conn.execute(
            "INSERT INTO events (ts, user_id, kind, detail) VALUES (?, ?, ?, ?);",
            (time.time() if now is None else now, user_id, kind[:32], (detail or "")[:64] or None),
        )
        await conn.commit()

    async def save_app_button(self, chat_id: int, message_id: int, markup: str, address: str, now: float) -> None:
        conn = self._require_conn()
        await conn.execute(
            """
            INSERT INTO app_buttons (chat_id, message_id, markup, address, at) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(chat_id, message_id) DO UPDATE SET markup = excluded.markup, address = excluded.address;
            """,
            (chat_id, message_id, markup, address, now),
        )
        await conn.commit()

    async def drop_app_button(self, chat_id: int, message_id: int) -> None:
        conn = self._require_conn()
        await conn.execute("DELETE FROM app_buttons WHERE chat_id = ? AND message_id = ?;", (chat_id, message_id))
        await conn.commit()

    async def app_button_keys(self) -> set[tuple[int, int]]:
        rows = await self.fetch_all("SELECT chat_id, message_id FROM app_buttons;", ())
        return {(int(r["chat_id"]), int(r["message_id"])) for r in rows}

    async def old_app_buttons(self, address: str, *, per_chat: int, limit: int) -> list:
        """The newest app buttons of each chat that carry another address, newest first."""
        return list(await self.fetch_all(
            """
            SELECT chat_id, message_id, markup FROM (
                SELECT *, ROW_NUMBER() OVER (PARTITION BY chat_id ORDER BY message_id DESC) AS nth FROM app_buttons
            ) WHERE nth <= ? AND address != ? ORDER BY at DESC LIMIT ?;
            """,
            (per_chat, address, limit)))

    async def prune_app_buttons(self, before: float) -> None:
        conn = self._require_conn()
        await conn.execute("DELETE FROM app_buttons WHERE at < ?;", (before,))
        await conn.commit()

    async def count_events(self, user_id: int, kind: str, since: float) -> int:
        """How many `kind` events this user had since `since` (e.g. scripts written today)."""
        conn = self._require_conn()
        async with conn.execute(
            "SELECT COUNT(*) FROM events WHERE user_id = ? AND kind = ? AND ts >= ?;", (user_id, kind[:32], since)
        ) as cur:
            row = await cur.fetchone()
        return int(row[0] or 0) if row else 0

    async def last_event(self, user_id: int, kind: str) -> int:
        """The number of this user's newest `kind` event, 0 when there is none: newer is larger."""
        rows = await self.fetch_all("SELECT MAX(id) FROM events WHERE user_id = ? AND kind = ?;", (user_id, kind[:32]))
        return int(rows[0][0] or 0)

    async def get_sent_file(self, key: str) -> str:
        rows = await self.fetch_all("SELECT file_id FROM sent_files WHERE key = ?;", (key,))
        return str(rows[0][0]) if rows else ""

    async def save_sent_file(self, key: str, file_id: str) -> None:
        conn = self._require_conn()
        await conn.execute("INSERT OR REPLACE INTO sent_files (key, file_id) VALUES (?, ?);", (key, file_id))
        await conn.commit()

    async def prune_events(self, older_than_sec: float = 180 * 86400.0) -> None:
        """Keep the events table small: drop entries older than ~6 months."""
        conn = self._require_conn()
        await conn.execute("DELETE FROM events WHERE ts < ?;", (time.time() - older_than_sec,))
        await conn.commit()

    async def get_pinned_admins(self) -> dict[str, int]:
        """Admin usernames already tied to the account that first used them."""
        conn = self._require_conn()
        async with conn.execute("SELECT username, user_id FROM admin_usernames;") as cur:
            return {str(r["username"]): int(r["user_id"]) async for r in cur}

    async def pin_admin(self, username: str, user_id: int) -> int:
        """Tie an admin username to a user id once; returns the id it is tied to."""
        conn = self._require_conn()
        await conn.execute(
            "INSERT OR IGNORE INTO admin_usernames (username, user_id, pinned_at) VALUES (?, ?, ?);",
            (username, user_id, time.time()),
        )
        await conn.commit()
        async with conn.execute(
            "SELECT user_id FROM admin_usernames WHERE username = ?;", (username,)
        ) as cur:
            row = await cur.fetchone()
        return int(row["user_id"]) if row else user_id

    async def file_in_use(self, file_id: str) -> bool:
        """A video still in the queue (or being edited) needs this file."""
        return bool(await self.fetch_all(
            "SELECT 1 FROM jobs WHERE file_id = ? AND status IN ('pending', 'processing') LIMIT 1;", (file_id,)))

    async def fetch_all(self, sql: str, params: tuple = ()) -> list:
        """Read-only helper for the stats module."""
        conn = self._require_conn()
        async with conn.execute(sql, params) as cur:
            return [row async for row in cur]

    async def fail_crash_looping_jobs(
        self, max_attempts: int = MAX_JOB_ATTEMPTS
    ) -> list[tuple[int, int, int, int | None]]:
        """Give up on jobs that were 'processing' when the bot died `max_attempts` times.

        A video that makes the machine run out of memory would otherwise be retried after every
        restart and take the bot down again and again. Returns (job_id, user_id, chat_id,
        status_message_id) of the jobs marked failed, so their owners can be told.
        """
        conn = self._require_conn()
        async with conn.execute(
            "SELECT id, user_id, chat_id, status_message_id FROM jobs "
            "WHERE status = 'processing' AND attempts >= ?;",
            (max_attempts,),
        ) as cur:
            rows = [
                (
                    int(r["id"]), int(r["user_id"]), int(r["chat_id"]),
                    int(r["status_message_id"]) if r["status_message_id"] else None,
                )
                async for r in cur
            ]
        if rows:
            await self._give_back_paid("status = 'processing' AND attempts >= ?", (max_attempts,))
            await conn.execute(
                "UPDATE jobs SET status = 'failed', caption_plan = NULL, finished_at = ?, "
                "error_message = 'stopped the bot on every attempt' "
                "WHERE status = 'processing' AND attempts >= ?;",
                (time.time(), max_attempts),
            )
            await conn.commit()
            logger.error("Gave up on %d job(s) that crashed the bot %d times: %s",
                         len(rows), max_attempts, [r[0] for r in rows])
        return rows

    async def release_job(self, job_id: int) -> None:
        """Put a job back in the queue after a clean shutdown interrupted it (not its fault)."""
        conn = self._require_conn()
        await conn.execute(
            "UPDATE jobs SET status = 'pending', started_at = NULL, attempts = MAX(0, attempts - 1) "
            "WHERE id = ? AND status = 'processing';",
            (job_id,),
        )
        await conn.commit()

    async def recover_stale_processing_jobs(self) -> int:
        """Reset any jobs left in `processing` after an unclean shutdown back to `pending`."""
        conn = self._require_conn()
        cursor = await conn.execute(
            """
            UPDATE jobs
            SET status = 'pending', started_at = NULL
            WHERE status = 'processing';
            """
        )
        await conn.commit()
        count = cursor.rowcount if cursor.rowcount is not None else 0
        if count > 0:
            logger.warning("Recovered %d interrupted 'processing' job(s) back to 'pending'.", count)
        return count

    async def check_enqueue_allowed(
        self,
        user_id: int,
        *,
        max_queue_size: int,
        user_max_active_jobs: int,
        user_hourly_limit: int,
        user_daily_limit: int = 2,
        unlimited: bool = False,
        preview: bool = False,
        skip_rate_limits: bool = False,
        day_start: float | None = None,
    ) -> EnqueueCheck:
        """Check rolling edit limits and queue capacity for every user.

        Jobs that used a bought video (paid = 1) or a bonus video (bonus = 1) do not take free
        hourly/daily slots.
        skip_rate_limits: only the active-job and queue checks (for a bonus or bought video).
        day_start: count the daily limit per calendar day from this moment (00:00 today), so an
        unused free video never piles up; without it the daily limit is a rolling 24 hours.
        user_hourly_limit 0 = no hourly limit.
        """
        conn = self._require_conn()
        now = time.time()

        # Cancelled jobs are also marked failed. Only the most recent jobs can block a slot.
        async with conn.execute(
            "SELECT created_at FROM jobs WHERE user_id = ? AND created_at > ? AND status != 'failed' "
            "AND paid = 0 AND bonus = 0 AND (style = 'preview') = ? ORDER BY created_at DESC LIMIT ?;",
            (user_id, now - 86400 if day_start is None else min(day_start, now - 3600), int(preview),
             max(user_hourly_limit, user_daily_limit, 1)),
        ) as cur:
            recent = [float(row["created_at"]) async for row in cur]

        hourly_for_user = sum(created > now - 3600 for created in recent)
        hourly_wait = 0.0
        daily_wait = 0.0
        if user_hourly_limit > 0 and hourly_for_user >= user_hourly_limit:
            hourly_wait = recent[user_hourly_limit - 1] + 3600 - now
        if day_start is not None:
            today = sum(created >= day_start for created in recent)
            if today >= user_daily_limit:
                daily_wait = day_start + 86400 - now
        elif user_daily_limit > 0 and len(recent) >= user_daily_limit:
            daily_wait = recent[user_daily_limit - 1] + 86400 - now
        # Both slots must be free before the user can submit the next edit.
        if not unlimited and not skip_rate_limits and (hourly_wait > 0 or daily_wait > 0):
            return EnqueueCheck(
                allowed=False,
                reason="daily_limit" if daily_wait >= hourly_wait else "hourly_limit",
                hourly_for_user=hourly_for_user,
                retry_after_sec=max(hourly_wait, daily_wait),
            )

        async with conn.execute(
            "SELECT COUNT(*) AS cnt FROM jobs WHERE user_id = ? AND status IN ('pending', 'processing');",
            (user_id,),
        ) as cur:
            row = await cur.fetchone()
            active_for_user = int(row["cnt"]) if row else 0

        if not unlimited and active_for_user >= user_max_active_jobs:
            return EnqueueCheck(
                allowed=False,
                reason="active_limit",
                active_for_user=active_for_user,
            )

        async with conn.execute(
            "SELECT COUNT(*) AS cnt FROM jobs WHERE status IN ('pending', 'processing');"
        ) as cur:
            row = await cur.fetchone()
            total_queued = int(row["cnt"]) if row else 0

        if total_queued >= max_queue_size:
            return EnqueueCheck(
                allowed=False,
                reason="queue_full",
                active_for_user=active_for_user,
                hourly_for_user=hourly_for_user,
                total_queued=total_queued,
            )

        return EnqueueCheck(
            allowed=True,
            active_for_user=active_for_user,
            hourly_for_user=hourly_for_user,
            total_queued=total_queued,
        )

    async def count_free_videos(self, user_id: int, since: float) -> int:
        """Free videos used since `since` (00:00 today), counted like check_enqueue_allowed does."""
        conn = self._require_conn()
        async with conn.execute(
            "SELECT COUNT(*) AS n FROM jobs WHERE user_id = ? AND created_at >= ? AND status != 'failed' "
            "AND paid = 0 AND bonus = 0 AND style != 'preview';",
            (user_id, since),
        ) as cur:
            row = await cur.fetchone()
        return int(row["n"]) if row else 0

    async def enqueue_job(
        self,
        *,
        user_id: int,
        chat_id: int,
        file_id: str,
        file_unique_id: str | None,
        file_size_bytes: int,
        duration_sec: float,
        style: str,
        status_message_id: int | None = None,
        options_json: str | None = None,
        media_kind: str | None = None,
        caption_plan_json: str | None = None,
        paid: bool = False,
        bonus: bool = False,
    ) -> tuple[int, int]:
        """Insert a new pending job and return `(job_id, queue_position)`.

        paid: the job uses a video bought with Stars (given back if the job fails).
        bonus: the job uses a bonus video from an invite (given back if the job fails).
        """
        conn = self._require_conn()
        now = time.time()
        cursor = await conn.execute(
            """
            INSERT INTO jobs (
                user_id, chat_id, status_message_id, file_id, file_unique_id,
                file_size_bytes, duration_sec, style, status, created_at, options, media_kind, caption_plan,
                paid, bonus
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?);
            """,
            (
                user_id,
                chat_id,
                status_message_id,
                file_id,
                file_unique_id,
                file_size_bytes,
                duration_sec,
                style,
                now,
                options_json,
                media_kind,
                caption_plan_json,
                int(paid),
                int(bonus),
            ),
        )
        await conn.commit()
        job_id = int(cursor.lastrowid)
        position = await self.get_queue_position(job_id)
        logger.info(
            "Enqueued job_id=%d user_id=%d style=%s duration=%.1fs size=%.2fMB position=%d",
            job_id,
            user_id,
            style,
            duration_sec,
            file_size_bytes / (1024 * 1024),
            position,
        )
        return job_id, position

    async def set_status_message_id(self, job_id: int, message_id: int) -> None:
        conn = self._require_conn()
        await conn.execute(
            "UPDATE jobs SET status_message_id = ? WHERE id = ?;",
            (message_id, job_id),
        )
        await conn.commit()

    async def get_queue_position(self, job_id: int) -> int:
        """Return 1-based position in the active queue (`pending` + `processing`)."""
        conn = self._require_conn()
        async with conn.execute("SELECT created_at FROM jobs WHERE id = ?;", (job_id,)) as cur:
            row = await cur.fetchone()
            if row is None:
                return 0
            created_at = float(row["created_at"])

        async with conn.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM jobs
            WHERE status IN ('pending', 'processing')
              AND (created_at < ? OR (created_at = ? AND id <= ?));
            """,
            (created_at, created_at, job_id),
        ) as cur:
            row = await cur.fetchone()
            return int(row["cnt"]) if row else 1

    async def claim_next_job(self) -> Job | None:
        """Atomically claim the oldest `pending` job and transition it to `processing`."""
        conn = self._require_conn()
        now = time.time()
        await conn.execute("BEGIN IMMEDIATE;")
        try:
            async with conn.execute(
                """
                SELECT * FROM jobs
                WHERE status = 'pending'
                ORDER BY created_at ASC, id ASC
                LIMIT 1;
                """
            ) as cur:
                row = await cur.fetchone()

            if row is None:
                await conn.commit()
                return None

            job_id = int(row["id"])
            await conn.execute(
                "UPDATE jobs SET status = 'processing', started_at = ?, attempts = attempts + 1 WHERE id = ?;",
                (now, job_id),
            )
            await conn.commit()

            return Job(
                id=job_id,
                user_id=int(row["user_id"]),
                chat_id=int(row["chat_id"]),
                status_message_id=int(row["status_message_id"]) if row["status_message_id"] is not None else None,
                file_id=str(row["file_id"]),
                file_unique_id=str(row["file_unique_id"]) if row["file_unique_id"] is not None else None,
                file_size_bytes=int(row["file_size_bytes"]),
                duration_sec=float(row["duration_sec"]),
                style=str(row["style"]),
                status="processing",
                error_message=None,
                created_at=float(row["created_at"]),
                started_at=now,
                finished_at=None,
                options_json=str(row["options"]) if row["options"] is not None else None,
                caption_plan_json=row["caption_plan"],
                media_kind=row["media_kind"],
            )
        except Exception:
            await conn.rollback()
            raise

    async def _prune_caption_plans(self) -> None:
        await self._require_conn().execute(
            "UPDATE jobs SET caption_plan = NULL WHERE caption_plan IS NOT NULL AND finished_at < ?;",
            (time.time() - CAPTION_TTL_SEC,),
        )

    async def mark_done(self, job_id: int, caption_plan_json: str | None = None) -> int | None:
        """Mark the job done. Returns its place among all finished videos (previews not counted).

        The number is the same count /stats shows as finished videos, so the 90th finished
        video says #90, whatever its job id (failed, cancelled and preview jobs use ids too).
        """
        conn = self._require_conn()
        # One statement, so two jobs finishing together can't get the same number.
        await conn.execute(
            "UPDATE jobs SET status = 'done', finished_at = ?, error_message = NULL, caption_plan = ?, "
            "done_no = CASE WHEN style = 'preview' THEN NULL ELSE COALESCE(done_no, "
            "(SELECT COUNT(*) FROM jobs o WHERE o.status = 'done' AND o.style != 'preview' AND o.id != ?) + 1) END "
            "WHERE id = ?;",
            (time.time(), caption_plan_json, job_id, job_id),
        )
        async with conn.execute("SELECT done_no FROM jobs WHERE id = ?;", (job_id,)) as cur:
            row = await cur.fetchone()
        await self._prune_caption_plans()
        await conn.commit()
        return int(row["done_no"]) if row is not None and row["done_no"] is not None else None

    async def mark_failed(self, job_id: int, error_message: str, stage: str | None = None) -> None:
        conn = self._require_conn()
        await self._give_back_paid("id = ?", (job_id,))
        await conn.execute(
            "UPDATE jobs SET status = 'failed', caption_plan = NULL, finished_at = ?, "
            "error_message = ?, fail_stage = ? "
            "WHERE id = ?;",
            (time.time(), error_message[:1000], stage, job_id),
        )
        await conn.commit()

    async def get_stats(self) -> dict[str, int]:
        """Return counts per status for monitoring/admin `/stats`."""
        conn = self._require_conn()
        stats = {status: 0 for status in VALID_STATUSES}
        async with conn.execute("SELECT status, COUNT(*) AS cnt FROM jobs GROUP BY status;") as cur:
            async for row in cur:
                status = str(row["status"])
                if status in stats:
                    stats[status] = int(row["cnt"])
        stats["total"] = sum(stats.values())
        return stats

    async def cancel_pending_jobs(self, user_id: int) -> list[tuple[int, int, int | None]]:
        """Cancel the user's not-yet-started jobs. Returns (job_id, chat_id, status_message_id)."""
        conn = self._require_conn()
        async with conn.execute(
            "SELECT id, chat_id, status_message_id FROM jobs WHERE user_id = ? AND status = 'pending';",
            (user_id,),
        ) as cur:
            rows = [
                (int(r["id"]), int(r["chat_id"]), int(r["status_message_id"]) if r["status_message_id"] else None)
                async for r in cur
            ]
        if rows:
            await self._give_back_paid("user_id = ? AND status = 'pending'", (user_id,))
            await conn.execute(
                "UPDATE jobs SET status = 'failed', caption_plan = NULL, finished_at = ?, "
                "error_message = 'cancelled by user' "
                "WHERE user_id = ? AND status = 'pending';",
                (time.time(), user_id),
            )
            await conn.commit()
        return rows

    async def get_user_prefs(self, user_id: int) -> str | None:
        conn = self._require_conn()
        async with conn.execute("SELECT options FROM user_prefs WHERE user_id = ?;", (user_id,)) as cur:
            row = await cur.fetchone()
        return str(row["options"]) if row else None

    async def save_user_prefs(self, user_id: int, options_json: str) -> None:
        conn = self._require_conn()
        await conn.execute(
            """
            INSERT INTO user_prefs (user_id, options, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET options = excluded.options, updated_at = excluded.updated_at;
            """,
            (user_id, options_json, time.time()),
        )
        await conn.commit()

    async def get_ui_lang(self, user_id: int) -> str | None:
        """Interface language the user picked, or None if they never chose one."""
        conn = self._require_conn()
        async with conn.execute("SELECT lang FROM user_lang WHERE user_id = ?;", (user_id,)) as cur:
            row = await cur.fetchone()
        return str(row["lang"]) if row else None

    async def set_ui_lang(self, user_id: int, lang: str) -> None:
        conn = self._require_conn()
        await conn.execute(
            """
            INSERT INTO user_lang (user_id, lang, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET lang = excluded.lang, updated_at = excluded.updated_at;
            """,
            (user_id, lang, time.time()),
        )
        await conn.commit()

    async def get_script_lang(self, user_id: int) -> str | None:
        """Language picked for /script (script_bot.py), or None = write in the topic's language."""
        conn = self._require_conn()
        async with conn.execute("SELECT script_lang FROM users WHERE user_id = ?;", (user_id,)) as cur:
            row = await cur.fetchone()
        return str(row["script_lang"]) if row and row["script_lang"] else None

    async def set_script_lang(self, user_id: int, lang: str | None) -> None:
        conn = self._require_conn()
        now = time.time()
        await conn.execute(
            """
            INSERT INTO users (user_id, first_seen, last_seen, script_lang) VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET script_lang = excluded.script_lang;
            """,
            (user_id, now, now, lang or None),
        )
        await conn.commit()

    async def get_menu_sig(self, user_id: int) -> str | None:
        """Fingerprint of the command menu last set for this user's chat (menu.py)."""
        conn = self._require_conn()
        async with conn.execute("SELECT menu_sig FROM user_lang WHERE user_id = ?;", (user_id,)) as cur:
            row = await cur.fetchone()
        return str(row["menu_sig"]) if row and row["menu_sig"] else None

    async def set_menu_sig(self, user_id: int, sig: str) -> None:
        conn = self._require_conn()
        await conn.execute("UPDATE user_lang SET menu_sig = ? WHERE user_id = ?;", (sig, user_id))
        await conn.commit()

    # --- Bringing people back (retention.py) ------------------------------------------------

    async def get_job_for_user(self, job_id: int, user_id: int):  # type: ignore[no-untyped-def]
        """A finished job of this user (for "edit it again in another style"), else None."""
        conn = self._require_conn()
        async with conn.execute(
            "SELECT * FROM jobs WHERE id = ? AND user_id = ? AND status = 'done' AND style != 'preview';", (job_id, user_id)
        ) as cur:
            return await cur.fetchone()

    async def get_bonus_videos(self, user_id: int) -> int:
        conn = self._require_conn()
        async with conn.execute("SELECT bonus_videos FROM users WHERE user_id = ?;", (user_id,)) as cur:
            row = await cur.fetchone()
        return int(row["bonus_videos"] or 0) if row else 0

    async def give_bonus_videos(self, user_id: int, videos: int, *, cap: int = 30,
                                reason: str | None = None, other_id: int | None = None) -> tuple[int, int]:
        """Add up to `videos` bonus videos for an invite, never taking the user above `cap`
        (videos an admin gave with /bonus are not counted in the cap).

        reason ('invite' or 'welcome') stores what was given in referral_bonuses, for /invites.
        Returns (videos given, bonus videos now).
        """
        rows = await self.fetch_all("SELECT bonus_videos, gift_videos FROM users WHERE user_id = ?;", (user_id,))
        before = int(rows[0]["bonus_videos"] or 0) if rows else 0
        gifts = int(rows[0]["gift_videos"] or 0) if rows else 0
        given = max(0, min(videos, cap - (before - gifts)))
        if given:
            conn = self._require_conn()
            cur = await conn.execute(
                "UPDATE users SET bonus_videos = bonus_videos + ? WHERE user_id = ?;", (given, user_id)
            )
            if reason and cur.rowcount:
                await conn.execute(
                    "INSERT INTO referral_bonuses (ts, user_id, kind, other_id, videos) VALUES (?, ?, ?, ?, ?);",
                    (time.time(), user_id, reason, other_id, given),
                )
            await conn.commit()
        return given, before + given

    async def spend_bonus_video(self, user_id: int) -> int | None:
        """Take one bonus video (those from invites first, then an admin's gifts). Returns how many
        are left, or None if the user had none."""
        conn = self._require_conn()
        cur = await conn.execute(
            "UPDATE users SET bonus_videos = bonus_videos - 1, gift_videos = MIN(gift_videos, bonus_videos - 1) "
            "WHERE user_id = ? AND bonus_videos > 0;", (user_id,)
        )
        await conn.commit()
        if not cur.rowcount:
            return None
        return await self.get_bonus_videos(user_id)

    async def return_bonus_video(self, user_id: int) -> None:
        conn = self._require_conn()
        await conn.execute("UPDATE users SET bonus_videos = bonus_videos + 1 WHERE user_id = ?;", (user_id,))
        await conn.commit()

    # --- Bonus videos from an admin (/bonus, bonus_bot.py) ---------------------------------------

    async def bonus_targets(self) -> list[int]:
        """Everyone the bot knows except those who blocked it: a gift is about their own balance,
        so people who turned reminders off get it and its message too."""
        rows = await self.fetch_all("SELECT user_id FROM users WHERE blocked_at IS NULL ORDER BY last_seen DESC;")
        return [int(r["user_id"]) for r in rows]

    async def give_gifts(self, batch: str, admin_id: int, videos: int, reasons: dict[int, str]) -> int:
        """Add `videos` bonus videos to every user in `reasons` ({user id: reason text}), all at once.

        Once per batch: a second call with the same batch gives nothing. Returns how many people got them.
        """
        if not reasons or await self.gift_rows(batch):
            return 0
        conn = self._require_conn()
        now = time.time()
        try:
            await conn.executemany(
                "INSERT INTO bonus_gifts (batch, ts, admin_id, user_id, videos, reason) "
                "SELECT ?, ?, ?, user_id, ?, ? FROM users WHERE user_id = ?;",
                [(batch, now, admin_id, videos, reason, uid) for uid, reason in reasons.items()],
            )
            cur = await conn.execute(
                "UPDATE users SET bonus_videos = bonus_videos + ?, gift_videos = gift_videos + ? "
                "WHERE user_id IN (SELECT user_id FROM bonus_gifts WHERE batch = ?);",
                (videos, videos, batch),
            )
            await conn.commit()
        except Exception:
            await conn.rollback()
            raise
        return int(cur.rowcount or 0)

    async def gift_rows(self, batch: str) -> list:
        """Everyone in one /bonus, with their names and whether the message reached them."""
        return await self.fetch_all(
            "SELECT g.*, u.username, u.first_name, u.last_name FROM bonus_gifts g "
            "LEFT JOIN users u ON u.user_id = g.user_id WHERE g.batch = ? ORDER BY g.id;", (batch,)
        )

    async def set_gift_status(self, gift_id: int, status: str) -> None:
        conn = self._require_conn()
        await conn.execute("UPDATE bonus_gifts SET status = ? WHERE id = ?;", (status, gift_id))
        await conn.commit()

    async def unsent_gift_batches(self, within_sec: float = 2 * 86400.0) -> list[str]:
        """Batches whose messages were cut off by a restart (videos were already given)."""
        rows = await self.fetch_all(
            "SELECT batch FROM bonus_gifts WHERE status = 'pending' AND ts >= ? GROUP BY batch ORDER BY MIN(id);",
            (time.time() - within_sec,),
        )
        return [str(r["batch"]) for r in rows]

    async def set_referrer(self, user_id: int, referrer_id: int, *, now: float | None = None) -> bool:
        """Remember who invited a user who has never sent a video.

        Someone who pressed /start long ago but never edited a video counts too: for the bot
        they are still new. Once per person, never yourself, the inviter must have used the
        bot, and two people cannot invite each other.
        """
        if user_id == referrer_id:
            return False
        conn = self._require_conn()
        ts = time.time() if now is None else now
        cur = await conn.execute(
            """
            UPDATE users SET referred_by = ?, referred_at = ?
            WHERE user_id = ? AND referred_by IS NULL
              AND EXISTS (SELECT 1 FROM users r WHERE r.user_id = ?)
              AND NOT EXISTS (SELECT 1 FROM users r WHERE r.user_id = ? AND r.referred_by = users.user_id)
              AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.user_id = users.user_id);
            """,
            (referrer_id, ts, user_id, referrer_id, referrer_id),
        )
        await conn.commit()
        return bool(cur.rowcount)

    async def reward_referral(self, user_id: int, bonus: int, *, cap: int = 30) -> tuple[int, int, int] | None:
        """After an invited user's first finished video: give their inviter `bonus` videos once,
        never taking the inviter above `cap` bonus videos.

        Returns (inviter_id, inviter's bonus videos now, videos given) or None when nobody
        invited this user or they were already counted.
        """
        if bonus <= 0:
            return None
        conn = self._require_conn()
        async with conn.execute(
            "SELECT referred_by FROM users WHERE user_id = ? AND referred_by IS NOT NULL "
            "AND referral_rewarded = 0;",
            (user_id,),
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            return None
        inviter = int(row["referred_by"])
        cur = await conn.execute(
            "UPDATE users SET referral_rewarded = 1 WHERE user_id = ? AND referral_rewarded = 0;",
            (user_id,),
        )
        if not cur.rowcount:
            await conn.commit()
            return None
        await conn.commit()
        given, total = await self.give_bonus_videos(inviter, bonus, cap=cap, reason="invite", other_id=user_id)
        return inviter, total, given

    async def is_fresh_invitee(self, user_id: int) -> bool:
        """True for someone who came by a friend's link and has not sent a video yet."""
        rows = await self.fetch_all(
            "SELECT 1 FROM users u WHERE u.user_id = ? AND u.referred_by IS NOT NULL "
            "AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.user_id = u.user_id);",
            (user_id,),
        )
        return bool(rows)

    async def has_sent_a_video(self, user_id: int) -> bool:
        return bool(await self.fetch_all("SELECT 1 FROM jobs WHERE user_id = ? LIMIT 1;", (user_id,)))

    async def referral_counts(self, user_id: int) -> tuple[int, int]:
        """(friends who came by this user's link, of them who finished a video)."""
        rows = await self.fetch_all(
            "SELECT COUNT(*) AS n, COALESCE(SUM(referral_rewarded), 0) AS d FROM users "
            "WHERE referred_by = ?;",
            (user_id,),
        )
        return int(rows[0]["n"] or 0), int(rows[0]["d"] or 0)

    async def get_notify_off(self, user_id: int) -> bool:
        rows = await self.fetch_all("SELECT notify_off FROM users WHERE user_id = ?;", (user_id,))
        return bool(rows and rows[0]["notify_off"])

    async def set_notify_off(self, user_id: int, off: bool) -> None:
        conn = self._require_conn()
        await conn.execute(
            "UPDATE users SET notify_off = ? WHERE user_id = ?;", (1 if off else 0, user_id)
        )
        await conn.commit()

    async def mark_blocked(self, user_id: int, now: float | None = None) -> None:
        """The user blocked the bot: send them nothing until they write again."""
        conn = self._require_conn()
        await conn.execute(
            "UPDATE users SET blocked_at = ? WHERE user_id = ?;",
            (time.time() if now is None else now, user_id),
        )
        await conn.commit()

    async def mark_reminded(self, user_id: int, now: float | None = None) -> None:
        conn = self._require_conn()
        await conn.execute(
            "UPDATE users SET reminded_at = ?, reminder_count = reminder_count + 1 WHERE user_id = ?;",
            (time.time() if now is None else now, user_id),
        )
        await conn.commit()

    async def note_return(self, user_id: int, now: float | None = None,
                          window_sec: float = 7 * 86400.0) -> bool:
        """Call before `touch_user`. True when this is the user's first action since a reminder.

        Their unanswered-reminder count starts again from zero, and a return within `window_sec`
        of the reminder is logged as a 'comeback' for /stats.
        """
        conn = self._require_conn()
        ts = time.time() if now is None else now
        async with conn.execute(
            "SELECT reminded_at, last_seen FROM users WHERE user_id = ?;", (user_id,)
        ) as cur:
            row = await cur.fetchone()
        if row is None or row["reminded_at"] is None:
            return False
        reminded, last = float(row["reminded_at"]), float(row["last_seen"])
        if last > reminded:
            return False  # already came back earlier
        await conn.execute("UPDATE users SET reminder_count = 0 WHERE user_id = ?;", (user_id,))
        await conn.commit()
        if ts - reminded <= window_sec:
            await self.log_event(user_id, "comeback", None, ts)
            return True
        return False

    async def reminder_candidates(
        self,
        *,
        now: float,
        first_after_sec: float,
        first_fresh_sec: float,
        idle_sec: float,
        idle_max_sec: float,
        gap_sec: float,
        max_unanswered: int,
        limit: int,
    ) -> list[tuple[int, str]]:
        """Users to remind now: (user_id, 'first' | 'idle'), most recently active first.

        'first': came recently, wrote nothing for `first_after_sec`, never got a finished video,
        never reminded. 'idle': has finished videos, quiet for `idle_sec` (but not longer than
        `idle_max_sec`). Never: users who turned reminders off, blocked the bot, have a video in
        the queue, were reminded less than `gap_sec` ago, or left `max_unanswered` reminders
        unanswered in a row.
        """
        rows = await self.fetch_all(
            """
            SELECT user_id, done FROM (
                SELECT u.user_id, u.last_seen, u.first_seen, u.reminder_count,
                       (SELECT COUNT(*) FROM jobs j WHERE j.user_id = u.user_id
                                                    AND j.status = 'done' AND j.style != 'preview') AS done
                FROM users u
                WHERE u.notify_off = 0 AND u.blocked_at IS NULL
                  AND (u.reminded_at IS NULL OR u.reminded_at <= ?)
                  AND u.reminder_count < ?
                  AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.user_id = u.user_id
                                                         AND j.status IN ('pending', 'processing'))
            )
            WHERE (done = 0 AND reminder_count = 0 AND last_seen <= ? AND first_seen >= ?)
               OR (done > 0 AND last_seen <= ? AND last_seen >= ?)
            ORDER BY last_seen DESC LIMIT ?;
            """,
            (
                now - gap_sec, max_unanswered,
                now - first_after_sec, now - first_fresh_sec,
                now - idle_sec, now - idle_max_sec,
                limit,
            ),
        )
        return [(int(r["user_id"]), "idle" if int(r["done"]) else "first") for r in rows]

    async def broadcast_targets(self) -> list[int]:
        """Everyone who started the bot, minus those who turned reminders off or blocked it."""
        rows = await self.fetch_all(
            "SELECT user_id FROM users WHERE notify_off = 0 AND blocked_at IS NULL "
            "ORDER BY last_seen DESC;"
        )
        return [int(r["user_id"]) for r in rows]

    # --- Telegram Stars payments (payments.py) ------------------------------------------------

    async def _give_back_paid(self, where: str, params: tuple) -> int:
        """Failed or cancelled jobs do not use up a bought or bonus video: return it (no commit here)."""
        conn = self._require_conn()
        total = 0
        for flag, balance in (("paid", "paid_videos"), ("bonus", "bonus_videos")):
            cond = f"({where}) AND {flag} = 1"
            async with conn.execute(f"SELECT user_id, COUNT(*) AS n FROM jobs WHERE {cond} GROUP BY user_id;",
                                    params) as cur:
                rows = [(int(r["user_id"]), int(r["n"])) async for r in cur]
            for uid, n in rows:
                await conn.execute(f"UPDATE users SET {balance} = {balance} + ? WHERE user_id = ?;", (n, uid))
            if rows:
                await conn.execute(f"UPDATE jobs SET {flag} = 0 WHERE {cond};", params)
            total += sum(n for _, n in rows)
        return total

    async def get_paid_videos(self, user_id: int) -> int:
        conn = self._require_conn()
        async with conn.execute("SELECT paid_videos FROM users WHERE user_id = ?;", (user_id,)) as cur:
            row = await cur.fetchone()
        return int(row["paid_videos"] or 0) if row else 0

    async def spend_paid_video(self, user_id: int) -> int | None:
        """Take one bought video. Returns how many are left, or None if the user had none."""
        conn = self._require_conn()
        cur = await conn.execute(
            "UPDATE users SET paid_videos = paid_videos - 1 WHERE user_id = ? AND paid_videos > 0;", (user_id,)
        )
        await conn.commit()
        if not cur.rowcount:
            return None
        return await self.get_paid_videos(user_id)

    async def return_paid_video(self, user_id: int) -> None:
        conn = self._require_conn()
        await conn.execute("UPDATE users SET paid_videos = paid_videos + 1 WHERE user_id = ?;", (user_id,))
        await conn.commit()

    async def add_payment(
        self, *, user_id: int, charge_id: str, videos: int, stars: int, payload: str, now: float | None = None,
    ) -> int | None:
        """Store a successful Stars payment and add its videos, once per charge id.

        Returns the user's bought videos now, or None if this charge was already stored.
        """
        conn = self._require_conn()
        ts = time.time() if now is None else now
        try:
            cur = await conn.execute(
                "INSERT OR IGNORE INTO payments (charge_id, user_id, videos, stars, payload, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?);",
                (charge_id, user_id, videos, stars, payload, ts),
            )
            if not cur.rowcount:
                await conn.rollback()
                return None
            await conn.execute(
                "INSERT OR IGNORE INTO users (user_id, first_seen, last_seen) VALUES (?, ?, ?);", (user_id, ts, ts)
            )
            await conn.execute(
                "UPDATE users SET paid_videos = paid_videos + ? WHERE user_id = ?;", (videos, user_id)
            )
            await conn.commit()
        except Exception:
            await conn.rollback()
            raise
        return await self.get_paid_videos(user_id)

    async def get_payment(self, charge_id: str) -> aiosqlite.Row | None:
        conn = self._require_conn()
        async with conn.execute("SELECT * FROM payments WHERE charge_id = ?;", (charge_id,)) as cur:
            return await cur.fetchone()

    async def mark_refunded(self, charge_id: str, *, now: float | None = None) -> tuple[int, int] | None:
        """After Telegram refunded a payment: take its unused videos back.

        Returns (videos taken back, videos left) or None if unknown or already refunded.
        """
        conn = self._require_conn()
        ts = time.time() if now is None else now
        row = await self.get_payment(charge_id)
        if row is None or row["refunded_at"] is not None:
            return None
        user_id, videos = int(row["user_id"]), int(row["videos"])
        taken = min(videos, await self.get_paid_videos(user_id))
        await conn.execute("UPDATE payments SET refunded_at = ? WHERE charge_id = ?;", (ts, charge_id))
        await conn.execute("UPDATE users SET paid_videos = paid_videos - ? WHERE user_id = ?;", (taken, user_id))
        await conn.commit()
        return taken, await self.get_paid_videos(user_id)

    async def recent_payments(self, limit: int = 10, user_id: int | None = None,
                              since: float = 0.0) -> list[aiosqlite.Row]:
        sql = ("SELECT p.*, u.username, u.first_name, u.last_name FROM payments p LEFT JOIN users u ON u.user_id = p.user_id "
               "WHERE p.created_at >= ? " + ("AND p.user_id = ? " if user_id is not None else "")
               + "ORDER BY p.created_at DESC LIMIT ?;")
        params = (since, user_id, limit) if user_id is not None else (since, limit)
        return await self.fetch_all(sql, params)

    async def payment_totals(self, since: float = 0.0) -> dict[str, int]:
        """Counts for /payments: paid (not refunded) count and Stars, refunds, buyers."""
        rows = await self.fetch_all(
            "SELECT COUNT(*) AS n, COALESCE(SUM(stars), 0) AS stars, COUNT(DISTINCT user_id) AS buyers, "
            "COALESCE(SUM(videos), 0) AS videos FROM payments WHERE refunded_at IS NULL AND created_at >= ?;",
            (since,),
        )
        refunds = await self.fetch_all(
            "SELECT COUNT(*) AS n FROM payments WHERE refunded_at IS NOT NULL AND created_at >= ?;", (since,)
        )
        r = rows[0]
        return {"count": int(r["n"]), "stars": int(r["stars"]), "buyers": int(r["buyers"]),
                "videos": int(r["videos"]), "refunds": int(refunds[0]["n"])}
