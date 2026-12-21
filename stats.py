"""Numbers for the admin /stats and /fails commands, read from the bot's own SQLite file."""

from __future__ import annotations

import html
import json
import time
from collections import Counter
from dataclasses import dataclass, field

from db import JobDatabase

DAY = 86400.0

# Failure groups, in Uzbek for the admin. Order matters: the first match wins.
_REASONS: list[tuple[str, str]] = [
    ("cancelled by user", "cancelled"),
    ("timed out", "timeout"),
    ("stopped the bot on every attempt", "crash"),
    ("exceeds limit", "too_long"),
    ("No video stream", "no_video"),
    ("file is too big", "too_big"),
    ("FFmpeg render failed", "render"),
    ("Audio extraction failed", "audio"),
    ("ffprobe failed", "bad_file"),
    ("Could not determine video duration", "bad_file"),
]
_STAGE_REASON = {
    "download": "download",
    "audio": "audio",
    "transcribe": "transcribe",
    "analyze": "ai",
    "render": "render",
    "send": "send",
}
REASON_TITLES = {
    "timeout": "Vaqt tugadi (juda uzoq ishladi)",
    "crash": "Bot qotib qoldi (xotira yetmadi)",
    "too_long": "Video juda uzun",
    "no_video": "Faylda video yo'q",
    "too_big": "Telegram limiti: fayl juda katta (bot xatosi emas)",
    "send": "Natijani yuborish (tarmoq)",
    "render": "Montaj (FFmpeg render)",
    "audio": "Ovozni ajratish",
    "bad_file": "Buzuq yoki notanish fayl",
    "download": "Yuklab olish",
    "transcribe": "Nutqni tanish",
    "ai": "AI tahlil",
    "other": "Boshqa",
}
STAGE_TITLES = {
    "download": "yuklash", "audio": "ovoz", "transcribe": "nutq", "analyze": "tahlil", "render": "render",
    "send": "yuborish",
}
KIND_TITLES = {"video": "video", "video_note": "krug", "document": "fayl", None: "noma'lum"}
REJECT_TITLES = {
    "too_big": "juda katta",
    "too_long": "juda uzun",
    "active_limit": "oldingisi tugamagan",
    "hourly_limit": "soatlik limit",
    "daily_limit": "kunlik limit",
    "queue_full": "navbat to'la",
}
MSG_TITLES = {
    "text": "matn", "photo": "rasm", "voice": "ovozli", "audio": "audio", "sticker": "stiker",
    "document": "fayl", "animation": "gif",
}


def classify_failure(error_message: str | None, stage: str | None = None) -> str:
    """Group a failed job by its stored error text and the step it stopped at."""
    text = error_message or ""
    for needle, reason in _REASONS:
        if needle.lower() in text.lower():
            return reason
    return _STAGE_REASON.get(stage or "", "other")


def fmt_secs(sec: float) -> str:
    sec = int(round(max(0.0, sec)))
    if sec < 60:
        return f"{sec} s"
    m, s = divmod(sec, 60)
    if m < 60:
        return f"{m} daq {s} s" if s else f"{m} daq"
    h, m = divmod(m, 60)
    return f"{h} soat {m} daq"


def _top(counter: Counter, titles: dict | None = None, n: int = 6, prefix: str = "") -> str:
    if not counter:
        return "—"
    parts = []
    for key, cnt in counter.most_common(n):
        name = (titles or {}).get(key, key) if titles is not None else key
        parts.append(f"{prefix}{html.escape(str(name))} {cnt}")
    return " · ".join(parts)


@dataclass
class StatsReport:
    days: int
    users_total: int = 0
    new: dict[str, int] = field(default_factory=dict)
    active: dict[str, int] = field(default_factory=dict)
    sub_blocked_users: int = 0
    jobs: Counter = field(default_factory=Counter)  # done / failed / cancelled / waiting
    kinds: Counter = field(default_factory=Counter)
    avg_duration: float = 0.0
    avg_work: float = 0.0
    reasons: Counter = field(default_factory=Counter)
    styles: Counter = field(default_factory=Counter)
    captions: Counter = field(default_factory=Counter)
    aspects: Counter = field(default_factory=Counter)
    languages: Counter = field(default_factory=Counter)
    commands: Counter = field(default_factory=Counter)
    messages: Counter = field(default_factory=Counter)
    rejects: Counter = field(default_factory=Counter)
    videos_in: int = 0
    ui_langs: Counter = field(default_factory=Counter)
    all_time_jobs: int = 0
    all_time_done: int = 0
    all_time_counted: int = 0  # the "#N" users see: done + failed, without previews and cancels
    events_since: float | None = None
    top_users: list = field(default_factory=list)  # (label, videos) for the period, most first
    # Bringing people back (retention.py)
    returning: int = 0  # all time: users with finished videos on 2+ different days
    repeat: int = 0  # in the period: users with a video who also had one before the period
    with_videos: int = 0  # in the period: users with at least one video
    reminders: Counter = field(default_factory=Counter)  # first / idle
    comebacks: int = 0
    ref_joined: int = 0
    ref_rewarded: int = 0
    bonus_used: int = 0
    reedits: int = 0
    notify_off: int = 0
    blocked: int = 0


async def collect(db: JobDatabase, days: int = 7, now: float | None = None) -> StatsReport:
    now = time.time() if now is None else now
    since = now - days * DAY
    r = StatsReport(days=days)

    rows = await db.fetch_all("SELECT COUNT(*) AS n FROM users;")
    r.users_total = int(rows[0]["n"])
    for label, span in (("1", DAY), ("7", 7 * DAY), ("30", 30 * DAY)):
        rows = await db.fetch_all(
            "SELECT SUM(first_seen >= ?) AS new, SUM(last_seen >= ?) AS act FROM users;",
            (now - span, now - span),
        )
        r.new[label] = int(rows[0]["new"] or 0)
        r.active[label] = int(rows[0]["act"] or 0)

    jobs = await db.fetch_all(
        "SELECT status, error_message, fail_stage, media_kind, duration_sec, style, options, "
        "started_at, finished_at FROM jobs WHERE style != 'preview' AND created_at >= ?;",
        (since,),
    )
    durations: list[float] = []
    work: list[float] = []
    for j in jobs:
        status = str(j["status"])
        if status == "failed":
            reason = classify_failure(j["error_message"], j["fail_stage"])
            if reason == "cancelled":
                r.jobs["cancelled"] += 1
                continue
            r.jobs["failed"] += 1
            r.reasons[reason] += 1
        elif status == "done":
            r.jobs["done"] += 1
            if j["started_at"] and j["finished_at"]:
                work.append(float(j["finished_at"]) - float(j["started_at"]))
        else:
            r.jobs["waiting"] += 1
        r.kinds[j["media_kind"]] += 1
        durations.append(float(j["duration_sec"] or 0))
        r.styles[str(j["style"])] += 1
        try:
            opts = json.loads(j["options"]) if j["options"] else {}
        except (TypeError, ValueError):
            opts = {}
        if isinstance(opts, dict):
            for key, counter in (("captions", r.captions), ("aspect", r.aspects), ("language", r.languages)):
                if key in opts:
                    counter[str(opts[key])] += 1
    r.avg_duration = sum(durations) / len(durations) if durations else 0.0
    r.avg_work = sum(work) / len(work) if work else 0.0

    rows = await db.fetch_all("SELECT COUNT(*) AS n, SUM(status = 'done') AS d FROM jobs WHERE style != 'preview';")
    r.all_time_jobs, r.all_time_done = int(rows[0]["n"] or 0), int(rows[0]["d"] or 0)
    r.all_time_counted = await db.counted_videos()

    for e in await db.fetch_all(
        "SELECT kind, detail, user_id FROM events WHERE ts >= ?;", (since,)
    ):
        kind, detail = str(e["kind"]), e["detail"]
        if kind == "cmd":
            r.commands[f"/{detail}"] += 1
        elif kind == "msg":
            r.messages[detail or "?"] += 1
        elif kind == "reject":
            r.rejects[detail or "?"] += 1
        elif kind == "video_in":
            r.videos_in += 1
        elif kind == "remind":
            r.reminders[detail or "?"] += 1
        elif kind == "comeback":
            r.comebacks += 1
        elif kind == "ref_join":
            r.ref_joined += 1
        elif kind == "ref_bonus":
            r.ref_rewarded += 1
        elif kind == "bonus_used":
            r.bonus_used += 1
        elif kind == "reedit":
            r.reedits += 1
    rows = await db.fetch_all(
        "SELECT COUNT(DISTINCT user_id) AS n FROM events WHERE kind = 'sub_block' AND ts >= ?;", (since,)
    )
    r.sub_blocked_users = int(rows[0]["n"] or 0)
    rows = await db.fetch_all("SELECT MIN(ts) AS t FROM events;")
    r.events_since = float(rows[0]["t"]) if rows and rows[0]["t"] is not None else None

    rows = await db.fetch_all(
        "SELECT COUNT(*) AS n FROM (SELECT user_id FROM jobs WHERE style != 'preview' AND status = 'done' "
        "GROUP BY user_id HAVING COUNT(DISTINCT date(created_at, 'unixepoch', 'localtime')) >= 2);"
    )
    r.returning = int(rows[0]["n"] or 0)
    rows = await db.fetch_all(
        "SELECT COUNT(DISTINCT p.user_id) AS n, "
        "COUNT(DISTINCT CASE WHEN EXISTS (SELECT 1 FROM jobs o WHERE o.user_id = p.user_id "
        "AND o.style != 'preview' AND o.created_at < ? AND o.status = 'done') THEN p.user_id END) AS rep "
        "FROM jobs p WHERE p.style != 'preview' AND p.created_at >= ? AND p.status = 'done';",
        (since, since),
    )
    r.with_videos, r.repeat = int(rows[0]["n"] or 0), int(rows[0]["rep"] or 0)
    rows = await db.fetch_all(
        "SELECT COALESCE(SUM(notify_off), 0) AS off, COUNT(blocked_at) AS bl FROM users;"
    )
    r.notify_off, r.blocked = int(rows[0]["off"] or 0), int(rows[0]["bl"] or 0)

    for row in await db.fetch_all("SELECT lang, COUNT(*) AS n FROM user_lang GROUP BY lang;"):
        r.ui_langs[str(row["lang"])] = int(row["n"])

    for row in await db.fetch_all(
        "SELECT j.user_id, COUNT(*) AS n, u.username, u.first_name, u.last_name FROM jobs j "
        "LEFT JOIN users u ON u.user_id = j.user_id WHERE j.style != 'preview' AND j.created_at >= ? "
        "AND COALESCE(j.error_message, '') NOT LIKE '%cancelled by user%' "
        "GROUP BY j.user_id ORDER BY n DESC, MAX(j.created_at) DESC LIMIT 5;",
        (since,),
    ):
        r.top_users.append((user_label(row), int(row["n"])))
    return r


def user_label(row) -> str:  # type: ignore[no-untyped-def]
    """@username, else the Telegram name, else the id. Already HTML-escaped."""
    keys = row.keys() if hasattr(row, "keys") else row
    get = (lambda k: row[k] if k in keys else None)
    username = get("username")
    if username:
        return "@" + html.escape(str(username))
    name = " ".join(str(x) for x in (get("first_name"), get("last_name")) if x)
    if name:
        return html.escape(name)
    return f"id {int(row['user_id'])}"


USERS_DEFAULT = 20
USERS_MAX = 200


@dataclass
class UsersQuery:
    limit: int = USERS_DEFAULT
    order: str = "recent"  # recent | top | new
    search: str | None = None


def parse_users_args(arg: str | None) -> UsersQuery:
    """`/users`, `/users 50`, `/users top`, `/users new 30`, `/users @name` or `/users ali`."""
    q = UsersQuery()
    words: list[str] = []
    for word in (arg or "").split():
        low = word.lower()
        if low.isdigit() and int(low) <= 1000:
            q.limit = max(1, min(USERS_MAX, int(low)))
        elif low in ("top", "faol", "eng"):
            q.order = "top"
        elif low in ("new", "yangi"):
            q.order = "new"
        else:
            words.append(word)
    if words:
        q.search = " ".join(words).lstrip("@")[:64] or None
    return q


async def list_users(db: JobDatabase, q: UsersQuery) -> list:
    """Users with names, first/last seen and how many videos they sent (cancelled ones not counted)."""
    order = {
        "recent": "u.last_seen DESC",
        "new": "u.first_seen DESC",
        "top": "videos DESC, u.last_seen DESC",
    }[q.order]
    where, params = "", []
    if q.search:
        if q.search.isdigit():
            where = "WHERE u.user_id = ?"
            params.append(int(q.search))
        else:
            like = f"%{q.search}%"
            where = ("WHERE u.username LIKE ? OR u.first_name LIKE ? OR u.last_name LIKE ? "
                     "OR (COALESCE(u.first_name, '') || ' ' || COALESCE(u.last_name, '')) LIKE ?")
            params += [like, like, like, like]
    sql = (
        "SELECT u.user_id, u.username, u.first_name, u.last_name, u.first_seen, u.last_seen, "
        "u.profile_checked, "
        "COALESCE(SUM(CASE WHEN j.id IS NOT NULL AND COALESCE(j.error_message, '') "
        "NOT LIKE '%cancelled by user%' THEN 1 ELSE 0 END), 0) AS videos, "
        "COALESCE(SUM(j.status = 'done'), 0) AS done "
        f"FROM users u LEFT JOIN jobs j ON j.user_id = u.user_id AND j.style != 'preview' {where} "
        f"GROUP BY u.user_id ORDER BY {order} LIMIT ?;"
    )
    params.append(q.limit)
    return await db.fetch_all(sql, tuple(params))


def _day(ts: float | None, with_time: bool = False) -> str:
    if not ts:
        return "—"
    return time.strftime("%d.%m.%y %H:%M" if with_time else "%d.%m.%y", time.localtime(float(ts)))


def format_users(rows: list, q: UsersQuery, total: int, limit_chars: int = 3900) -> list[str]:
    """Telegram messages (each under 4096 chars) listing the users, numbered."""
    titles = {"recent": "oxirgi faollik bo'yicha", "new": "yangilari birinchi", "top": "eng ko'p video"}
    head = f"👥 <b>Foydalanuvchilar</b> · {len(rows)} / {total} · {titles[q.order]}"
    if q.search:
        head = f"🔎 <b>«{html.escape(q.search)}»</b> · {len(rows)} ta topildi"
    if not rows:
        return [head + "\n\nHech kim topilmadi."]
    lines: list[str] = []
    for i, row in enumerate(rows, 1):
        label = user_label(row)
        name = " ".join(str(x) for x in (row["first_name"], row["last_name"]) if x)
        extra = f" · {html.escape(name)}" if row["username"] and name else ""
        lines.append(
            f"{i}. <b>{label}</b>{extra} · <code>{int(row['user_id'])}</code>\n"
            f"   🎬 {int(row['videos'])} (✅ {int(row['done'])}) · kelgan {_day(row['first_seen'])}"
            f" · oxirgi {_day(row['last_seen'], True)}"
        )
    foot = "\n/users 50 · /users top · /users new · /users ism"
    messages: list[str] = []
    current = head
    for line in lines:
        if len(current) + len(line) + 2 > limit_chars:
            messages.append(current)
            current = line
        else:
            current += "\n\n" + line
    if len(current) + len(foot) > limit_chars:
        messages.append(current)
        current = foot.strip()
    else:
        current += "\n" + foot
    messages.append(current)
    return messages


def format_report(r: StatsReport, now: float | None = None) -> str:
    now = time.time() if now is None else now
    d = r.days
    finished = r.jobs["done"] + r.jobs["failed"]
    rate = f"{100 * r.jobs['done'] / finished:.0f}%" if finished else "—"
    sent = sum(r.jobs.values())
    lines = [
        f"📊 <b>Bot statistikasi</b> · oxirgi {d} kun",
        "",
        f"👥 <b>Foydalanuvchilar: {r.users_total}</b>",
        f"• Yangi: 24 soat {r.new.get('1', 0)} · 7 kun {r.new.get('7', 0)} · 30 kun {r.new.get('30', 0)}",
        f"• Faol: 24 soat {r.active.get('1', 0)} · 7 kun {r.active.get('7', 0)} · 30 kun {r.active.get('30', 0)}",
    ]
    if r.sub_blocked_users:
        lines.append(f"• Kanalga obuna bo'lmay to'xtaganlar: {r.sub_blocked_users}")
    if r.top_users:
        lines.append("• Eng ko'p video: " + " · ".join(f"{name} {n}" for name, n in r.top_users))
        lines.append("• Ro'yxat: /users")
    lines += [
        "",
        f"🎬 <b>Videolar: {sent}</b>",
        f"• ✅ {r.jobs['done']} tayyor · ❌ {r.jobs['failed']} xato · 🚫 {r.jobs['cancelled']} bekor"
        + (f" · ⏳ {r.jobs['waiting']} navbatda" if r.jobs["waiting"] else ""),
        f"• Muvaffaqiyat: {rate}",
        f"• Turi: {_top(r.kinds, KIND_TITLES)}",
    ]
    if sent:
        lines.append(f"• O'rtacha uzunlik {fmt_secs(r.avg_duration)}"
                     + (f", montaj {fmt_secs(r.avg_work)}" if r.avg_work >= 1 else ""))
    lines.append(f"• Hamma vaqt: {r.all_time_jobs} ta, {r.all_time_done} tayyor")
    lines.append(f"• Videolar raqami (tayyor + xato): #{r.all_time_counted}")

    lines += [
        "",
        "🔁 <b>Qaytish</b>",
        f"• Bir necha kun video qilganlar (hamma vaqt): {r.returning}",
        f"• Shu davrda video qilganlar: {r.with_videos}, shundan oldin ham qilgan: {r.repeat}",
    ]
    if r.reminders or r.comebacks:
        lines.append(
            f"• Eslatma yuborildi: {sum(r.reminders.values())}"
            f" (birinchi video {r.reminders.get('first', 0)} · uzoq jim {r.reminders.get('idle', 0)})"
            f" · eslatmadan keyin qaytdi: {r.comebacks}"
        )
    if r.ref_joined or r.ref_rewarded or r.bonus_used:
        lines.append(f"• Taklif bilan keldi: {r.ref_joined} · bonus berildi: {r.ref_rewarded}"
                     f" · bonus ishlatildi: {r.bonus_used}")
    if r.reedits:
        lines.append(f"• «Boshqa uslubda» bosildi: {r.reedits}")
    lines.append(f"• Eslatmani o'chirgan: {r.notify_off} · botni bloklagan: {r.blocked}")

    lines += ["", "⚠️ <b>Xato sabablari</b>"]
    if r.reasons:
        lines += [f"• {html.escape(REASON_TITLES.get(k, k))} — {n}" for k, n in r.reasons.most_common(6)]
        lines.append("Batafsil: /fails")
    else:
        lines.append("• Xato yo'q 🎉")

    lines += [
        "",
        "📨 <b>So'rovlar</b>",
        f"• Buyruqlar: {_top(r.commands, {})}",
        f"• Videodan boshqa xabarlar: {_top(r.messages, MSG_TITLES)}",
        f"• Rad etilgan videolar: {_top(r.rejects, REJECT_TITLES)}",
    ]
    if r.videos_in and r.events_since is not None and r.events_since <= now - d * DAY + 3600:
        not_started = max(0, r.videos_in - sum(r.rejects.values()) - sent)
        lines.append(f"• Video yuborib, «Boshlash»ni bosmaganlar: {not_started}")
    lines += [
        f"• Uslublar: {_top(r.styles, {})}",
        f"• Subtitr: {_top(r.captions, {})}",
        f"• Format: {_top(r.aspects, {})} · Nutq tili: {_top(r.languages, {})}",
        f"• Bot tili (hammasi): {_top(r.ui_langs, {})}",
    ]
    if r.events_since is None or r.events_since > now - d * DAY + 3600:
        lines += ["", "ℹ️ So'rovlar va faollik shu yangilanishdan beri hisoblanyapti."]
    lines.append("\n/stats 1 · /stats 30 · /fails · /users")
    return "\n".join(lines)


async def recent_failures(db: JobDatabase, limit: int = 10) -> str:
    rows = await db.fetch_all(
        "SELECT id, user_id, media_kind, duration_sec, file_size_bytes, fail_stage, error_message, "
        "finished_at FROM jobs WHERE status = 'failed' AND COALESCE(error_message, '') "
        "NOT LIKE '%cancelled by user%' ORDER BY id DESC LIMIT ?;",
        (limit,),
    )
    if not rows:
        return "✅ Xato bo'lgan video yo'q."
    out = [f"❌ <b>So'nggi {len(rows)} ta xato</b>"]
    for j in rows:
        when = time.strftime("%d.%m %H:%M", time.localtime(float(j["finished_at"] or 0)))
        reason = classify_failure(j["error_message"], j["fail_stage"])
        stage = STAGE_TITLES.get(j["fail_stage"] or "", j["fail_stage"] or "—")
        err = " ".join(str(j["error_message"] or "").split())
        err = err if len(err) <= 160 else err[:159] + "…"
        out.append(
            f"<b>#{j['id']}</b> · {when} · {KIND_TITLES.get(j['media_kind'], j['media_kind'])} · "
            f"{fmt_secs(float(j['duration_sec'] or 0))} · {float(j['file_size_bytes'] or 0) / 1048576:.1f} MB\n"
            f"user <code>{j['user_id']}</code> · bosqich: {html.escape(str(stage))} · "
            f"{html.escape(REASON_TITLES.get(reason, reason))}\n<code>{html.escape(err)}</code>"
        )
    return "\n\n".join(out)[:4000]


def parse_days(arg: str | None, default: int = 7) -> int:
    try:
        return max(1, min(365, int((arg or "").strip())))
    except ValueError:
        return default
