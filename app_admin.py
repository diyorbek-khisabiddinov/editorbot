"""The admin section of the Mini App (docs/app/admin.js): numbers, people, bonuses, messages to everyone.

The same figures and the same steps as the chat commands /stats, /fails, /users, /invites,
/payments, /bonus and /broadcast: this module only asks the code behind them and answers in short
JSON. Those commands keep working.

Who: the repository and the page are public, so a hidden button protects nothing. Every call goes
through two checks before it gets here, each time:
- app_upload.py: Telegram's own signature (initData), not the pass the bot writes into buttons;
- app_api.py: that person is in settings.admin_ids, the live set every admin command looks at.

What reaches people (a bonus, a message to everyone) takes two calls. The first only works it out
and gives a key; nothing happens before the second one brings that key, and a key works once. A
phone that sends the second one again, because the answer got lost, hears what already happened.

All calls are POST /app/admin/<name> with a JSON body:

    stats      {"d": 1 | 7 | 30}              the figures of today, 7 or 30 days and their chart
    fails      {"d": ...}                     failed videos, and errors of the app's pages
    invites    {"d": ...}                     who brought friends
    pays       {"d": ...}                     Stars payments
    users      {"q": text, "o": "recent" | "new" | "top", "n": how many}
    user       {"id": number}
    bonus      {"id": number} or {"all": 1}, "n": videos, "why": text -> {"k": key} and the preview
    bonusgo    {"k": key}                     gives them and sends the messages
    bonusnow   {"k": key}                     how many messages have arrived
    words      {"t": text}                    one message in the bot's four languages (AI)
    cast       {"texts": {"uz": ...}}         checks the message -> {"k": key, "n": people}
    castgo     {"k": key}                     sends it
    castnow    {}                             how far it is
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from typing import Any

from ai_router import AiRouter
from ai_tasks import translate_broadcast
from app_api import plain
from app_upload import Refused
from bonus_bot import MAX_REASON, MAX_VIDEOS, BonusRequest, Gifts, plan_gift
from db import JobDatabase, local_day_start
from i18n import LANGS, norm_lang
from retention import AI_WAIT, Broadcasts, PendingBroadcast
from stats import (
    DAY,
    USERS_MAX,
    InvitesQuery,
    UsersQuery,
    classify_failure,
    collect,
    collect_invites,
    failed_jobs,
    list_users,
    page_errors,
)

logger = logging.getLogger(__name__)

PERIODS = (1, 7, 30)
MAX_CAST = 4000  # characters in one language, as in /broadcast
LIST = 40
CUT_SHORT_SEC = 2 * DAY  # so long the admin is told that a restart cut a message to everyone short


def person(row: Any) -> dict[str, Any]:
    """Who it is, as plain text: the page escapes it."""
    name = " ".join(str(x) for x in (row["first_name"], row["last_name"]) if x)[:60]
    return {"id": int(row["user_id"]), "u": str(row["username"] or ""), "name": name}


class AdminApi:
    def __init__(self, *, db: JobDatabase, cfg: Any, bot: Any, gifts: Gifts, casts: Broadcasts,
                 ai: AiRouter | None = None, clock: Callable[[], float] = time.time) -> None:
        self.db, self.cfg, self.bot, self.ai = db, cfg, bot, ai
        self.gifts, self.casts = gifts, casts
        self._clock = clock
        self.calls: dict[str, Callable[[int, dict], Awaitable[dict]]] = {
            "stats": self._stats, "fails": self._fails, "invites": self._invites, "pays": self._pays,
            "users": self._users, "user": self._user,
            "bonus": self._bonus, "bonusgo": self._bonus_go, "bonusnow": self._bonus_now,
            "words": self._words, "cast": self._cast, "castgo": self._cast_go, "castnow": self._cast_now,
        }

    async def handle(self, admin_id: int, name: str, data: dict) -> dict:
        """One call. The caller has already checked that this is an admin (app_api.LiveApi.handle)."""
        call = self.calls.get(name)
        if call is None:
            raise Refused(404, "path")
        return await call(admin_id, data)

    # --- Figures ------------------------------------------------------------------------------
    def _period(self, data: dict) -> tuple[int, float]:
        """(days, since): today and the days before it, by the clock free videos go by."""
        days = data.get("d", 7)
        if type(days) is not int or days not in PERIODS:
            raise Refused(400, "request")
        return days, local_day_start(self._clock(), self.cfg.free_day_utc_offset) - (days - 1) * DAY

    async def _stats(self, _admin: int, data: dict) -> dict:
        days, since = self._period(data)
        now = self._clock()
        r = await collect(self.db, days, now, since)
        inv = await collect_invites(self.db, InvitesQuery(limit=0), now, since)
        pays = await self.db.payment_totals(since)
        # The same stretch of time before this one: today until now against yesterday until this hour.
        was_from, was_to = since - days * DAY, now - days * DAY
        was = (await self.db.fetch_all(
            "SELECT (SELECT COUNT(*) FROM users WHERE first_seen >= ? AND first_seen < ?) AS new, "
            "(SELECT COUNT(*) FROM jobs WHERE style != 'preview' AND status = 'done' AND created_at >= ? AND created_at < ?) AS done;",
            (was_from, was_to) * 2))[0]
        return {
            "d": days, "t": int(now), "z": self.cfg.free_day_utc_offset,
            "done": r.jobs["done"], "was": int(was["done"]), "fail": r.jobs["failed"], "wait": r.jobs["waiting"],
            "off": r.jobs["cancelled"], "why": r.reasons.most_common(3), "bars": await self._bars(days, since),
            "all": r.users_total, "new": r.new["period"], "newWas": int(was["new"]), "act": r.active["period"],
            "blocked": r.blocked, "quiet": r.notify_off,
            "inv": [inv.joined, inv.made_video], "pay": [pays["count"], pays["stars"], pays["buyers"]],
        }

    async def _bars(self, days: int, since: float) -> list[list[int]]:
        """[start, finished, failed] for every day; for today every 3 hours."""
        step, n = (DAY / 8, 8) if days == 1 else (DAY, days)
        bars = [[int(since + i * step), 0, 0] for i in range(n)]
        for row in await self.db.fetch_all(
            "SELECT CAST((created_at - ?) / ? AS INTEGER) AS i, status, COUNT(*) AS n FROM jobs "
            "WHERE style != 'preview' AND created_at >= ? AND status IN ('done', 'failed') "
            "AND COALESCE(error_message, '') NOT LIKE '%cancelled by user%' GROUP BY 1, 2;", (since, step, since)):
            if 0 <= int(row["i"]) < n:
                bars[int(row["i"])][1 if row["status"] == "done" else 2] += int(row["n"])
        return bars

    async def _fails(self, _admin: int, data: dict) -> dict:
        _days, since = self._period(data)
        rows = await failed_jobs(self.db, LIST, since)
        return {
            "rows": [{**person(j), "job": int(j["id"]), "t": int(j["finished_at"] or 0), "s": round(float(j["duration_sec"] or 0)),
                      "why": classify_failure(j["error_message"], j["fail_stage"]),
                      "err": " ".join(str(j["error_message"] or "").split())[:300]} for j in rows],
            "pages": [{"t": int(p["at"]), "n": int(p["n"]), "err": str(p["detail"])}
                      for p in await page_errors(self.db, now=self._clock())],
        }

    async def _invites(self, _admin: int, data: dict) -> dict:
        _days, since = self._period(data)
        r = await collect_invites(self.db, InvitesQuery(limit=LIST), self._clock(), since)
        names = await self._names([row.user_id for row in r.rows])
        return {"n": r.joined, "made": r.made_video, "bonus": r.bonus_to_inviters + r.bonus_to_friends,
                "rows": [{**names.get(row.user_id, {"id": row.user_id, "u": "", "name": ""}),
                          "n": row.joined, "made": row.made_video, "bonus": row.bonus_earned} for row in r.rows]}

    async def _names(self, ids: list[int]) -> dict[int, dict]:
        if not ids:
            return {}
        rows = await self.db.fetch_all(
            f"SELECT user_id, username, first_name, last_name FROM users WHERE user_id IN ({','.join('?' * len(ids))});", tuple(ids))
        return {int(row["user_id"]): person(row) for row in rows}

    async def _pays(self, _admin: int, data: dict) -> dict:
        _days, since = self._period(data)
        now, ever = await self.db.payment_totals(since), await self.db.payment_totals()
        rows = await self.db.recent_payments(LIST, since=since)
        return {"stars": now["stars"], "n": now["count"], "ever": ever["stars"], "everN": ever["count"],
                "rows": [{**person(p), "t": int(p["created_at"]), "v": int(p["videos"]), "stars": int(p["stars"]),
                          "back": int(p["refunded_at"] is not None)} for p in rows]}

    # --- People -------------------------------------------------------------------------------
    async def _users(self, _admin: int, data: dict) -> dict:
        search, order, limit = data.get("q", ""), data.get("o", "recent"), data.get("n", LIST)
        if not isinstance(search, str) or order not in ("recent", "new", "top") or type(limit) is not int:
            raise Refused(400, "request")
        limit = max(1, min(USERS_MAX, limit))
        rows = await list_users(self.db, UsersQuery(
            limit=limit + 1, order=order, search=" ".join(search.split()).lstrip("@")[:64] or None))
        total = (await self.db.fetch_all("SELECT COUNT(*) AS n FROM users;"))[0]["n"]
        return {"all": int(total), "more": int(len(rows) > limit and limit < USERS_MAX),
                "rows": [{**person(r), "v": int(r["done"]), "first": int(r["first_seen"]), "last": int(r["last_seen"])}
                         for r in rows[:limit]]}

    async def _user(self, _admin: int, data: dict) -> dict:
        user_id = self._id(data)
        rows = await self.db.fetch_all("SELECT * FROM users WHERE user_id = ?;", (user_id,))
        if not rows:
            raise Refused(404, "nobody")
        row = rows[0]
        jobs = (await self.db.fetch_all(
            "SELECT COALESCE(SUM(status = 'done'), 0) AS done, COALESCE(SUM(status = 'failed' AND "
            "COALESCE(error_message, '') NOT LIKE '%cancelled by user%'), 0) AS fail "
            "FROM jobs WHERE user_id = ? AND style != 'preview';", (user_id,)))[0]
        stars = (await self.db.fetch_all(
            "SELECT COALESCE(SUM(stars), 0) AS n FROM payments WHERE user_id = ? AND refunded_at IS NULL;", (user_id,)))[0]
        friends, _done = await self.db.referral_counts(user_id)
        return {**person(row), "l": norm_lang(await self.db.get_ui_lang(user_id)), "first": int(row["first_seen"]),
                "last": int(row["last_seen"]), "done": int(jobs["done"]), "fail": int(jobs["fail"]),
                "bonus": int(row["bonus_videos"] or 0), "paid": int(row["paid_videos"] or 0), "stars": int(stars["n"]),
                "friends": friends, "blocked": int(row["blocked_at"] is not None), "quiet": int(row["notify_off"] or 0)}

    @staticmethod
    def _id(data: dict) -> int:
        user_id = data.get("id")
        if type(user_id) is not int or not 0 < user_id < 1 << 62:
            raise Refused(400, "request")
        return user_id

    @staticmethod
    def _key(data: dict) -> str:
        key = data.get("k")
        if not isinstance(key, str) or not 0 < len(key) <= 40:
            raise Refused(400, "request")
        return key

    @staticmethod
    def _text(value: object, most: int) -> str:
        """Text typed on the page; half of an emoji can't be sent to Telegram or saved."""
        if not isinstance(value, str):
            raise Refused(400, "request")
        text = value.encode("utf-8", "ignore").decode("utf-8").strip()
        if not text or len(text) > most:
            raise Refused(400, "text")
        return text

    # --- Bonus videos ---------------------------------------------------------------------------
    async def _bonus(self, admin_id: int, data: dict) -> dict:
        videos, why = data.get("n"), self._text(data.get("why"), MAX_REASON)
        if type(videos) is not int or not 1 <= videos <= MAX_VIDEOS:
            raise Refused(400, "request")
        everyone = data.get("all") == 1
        gift = await plan_gift(self.db, self.bot, self.ai, BonusRequest(
            everyone=everyone, targets=() if everyone else (str(self._id(data)),), videos=videos, reason=why))
        if not gift.ids:
            raise Refused(404, "nobody")
        count = Counter(gift.langs.values())
        answer: dict[str, Any] = {
            "k": self.gifts.hold(gift, admin_id), "n": len(gift.ids), "v": videos, "raw": int(gift.untranslated),
            "msg": [[lang, count[lang], plain(gift.text(lang))] for lang in gift.used]}
        if gift.people:
            row = gift.people[0]
            answer |= {"who": person(row), "have": int(row["bonus_videos"] or 0), "blocked": int(row["blocked_at"] is not None)}
        return answer

    async def _bonus_go(self, admin_id: int, data: dict) -> dict:
        key = self._key(data)
        if self.gifts.waits_for(key) != admin_id or (item := self.gifts.take(key)) is None:
            return await self._bonus_now(admin_id, data)  # given already, or too old
        await self.gifts.give(key, item, admin_id)
        self.gifts.tell(self.bot, key, None)
        return await self._bonus_now(admin_id, data)

    async def _bonus_now(self, admin_id: int, data: dict) -> dict:
        rows = await self.db.fetch_all(
            "SELECT status, COUNT(*) AS n FROM bonus_gifts WHERE batch = ? AND admin_id = ? GROUP BY status;",
            (self._key(data), admin_id))
        if not rows:
            raise Refused(404, "old")
        by = {str(row["status"]): int(row["n"]) for row in rows}
        return {"ok": 1, "n": sum(by.values()), "sent": by.get("ok", 0), "blocked": by.get("blocked", 0),
                "error": by.get("error", 0), "wait": by.get("pending", 0)}

    # --- A message to everyone --------------------------------------------------------------------
    async def _words(self, _admin: int, data: dict) -> dict:
        text = self._text(data.get("t"), MAX_CAST)
        texts = None
        if self.ai is not None and self.ai.enabled("light"):
            try:
                texts = await asyncio.wait_for(translate_broadcast(self.ai, text), AI_WAIT)
            except Exception:  # noqa: BLE001 - the admin writes the other languages then
                logger.warning("Translating a message to everyone failed.", exc_info=True)
        return {"texts": texts}

    async def _cast(self, admin_id: int, data: dict) -> dict:
        raw = data.get("texts")
        if not isinstance(raw, dict):
            raise Refused(400, "request")
        texts = {lang: self._text(raw.get(lang), MAX_CAST) for lang in LANGS}
        # Each in the language they will get it in (retention.user_lang).
        rows = await self.db.fetch_all(
            "SELECT l.lang AS lang, COUNT(*) AS n FROM users u LEFT JOIN user_lang l ON l.user_id = u.user_id "
            "WHERE u.notify_off = 0 AND u.blocked_at IS NULL GROUP BY l.lang;")
        by: Counter = Counter()
        for row in rows:
            by[norm_lang(row["lang"])] += int(row["n"])
        if not by:
            raise Refused(404, "nobody")
        key = self.casts.hold(PendingBroadcast(admin_id, time.time(), texts))
        return {"k": key, "n": sum(by.values()), "by": {lang: by[lang] for lang in LANGS if by[lang]}}

    async def _cast_go(self, admin_id: int, data: dict) -> dict:
        key, last = self._key(data), self.casts.last
        if last is not None and last.token == key:
            return await self._cast_now(admin_id, data)  # the same press again
        draft = self.casts.draft(key)
        if draft is None or draft.admin_id != admin_id:
            raise Refused(404, "old")
        if self.casts.start(self.bot, key) is None:
            raise Refused(409, "busy")
        return await self._cast_now(admin_id, data)

    async def _cast_now(self, admin_id: int, _data: dict) -> dict:
        now = self.casts.last
        if now is not None:
            return {"st": now.state, "t": int(now.started), "n": now.total, **now.counts}
        # Nothing since the bot started. Was the last one still going out when it stopped?
        rows = await self.db.fetch_all(
            "SELECT kind, detail, ts FROM events WHERE ts >= ? AND kind IN ('broadcast', 'broadcast_on') ORDER BY id DESC LIMIT 1;",
            (self._clock() - CUT_SHORT_SEC,))
        if rows and rows[0]["kind"] == "broadcast_on":
            return {"st": "cut", "t": int(rows[0]["ts"]), "n": int(rows[0]["detail"] or 0)}
        return {"st": ""}

