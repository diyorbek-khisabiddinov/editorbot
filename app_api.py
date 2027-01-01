"""The live side of the Mini App: what people do in it happens there, without the chat.

The page asks through the same address and with the same signed pass as for videos (app_upload.py
checks who it is; camera_bot.py opens the address). Every answer is for that user only, and every
limit, price and permission is decided by the code the chat uses. When the address is down, the
page goes back to Telegram's own way (miniapp.py), so nothing depends on this.

    GET  /app/state             settings, balance, packs and the user's recent videos
    GET  /app/jobs              the videos only (asked every few seconds while one is being edited)
    POST /app/set               {"p": style, "f": {...}, "ui": language}
    POST /app/script            {"t": topic, "l": language} or {"id": script, "l": language}: another version
    GET  /app/script            the last answer to that, for a phone that slept while it was written
    POST /app/start             {"v": video}: a video that waited for a credit
    POST /app/again             {"job": number}: the same video in the style that is saved now
    POST /app/job               {"job": number}: one video, also when it is older than the list
    POST /app/subs              {"job": number}: the timed lines of a finished video's text
    POST /app/subfix            {"job": number, "c": {"3": "corrected line"}}: that video with its text corrected
    POST /app/link              {"t": pasted text}: download the video behind a link
    POST /app/linkedit          {"v": video}: edit a downloaded one in the saved style
    POST /app/cancel            videos still in the queue
    POST /app/error             {"e": ["app:12 message"], "on": "android 9.0"}: errors of the pages, for /fails
    POST /app/invite            an invitation Telegram's own "choose a chat" window can send
    POST /app/admin/<name>      the admins' own section (app_admin.py); everyone else is refused here
    GET  /app/video/<signed>    a finished video, to watch or save (works for 6 hours)
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from aiogram.types import InlineQueryResultArticle, InputTextMessageContent, User

from admins import has_unlimited_edits
from app_upload import ADMIN_PATH, APP_KEEP_HOURS, Refused, app_video_id
from downloader import find_kept
from i18n import LANGS, guess_lang, norm_lang, summary, t
from miniapp import AUTO, MiniApp, parse_app_data, save_changes
from retention import invite_link, share_text
from styles import EditOptions
from subtitle_edit import MAX_CHARS, MAX_WORDS
from worker import STAGES

logger = logging.getLogger(__name__)

RECENT = 48 * 3600.0
MAX_JOBS = 12
SUBSCRIBED_WAIT = 2.0  # seconds; Telegram may be slow and the page must not wait for it
MAX_ERRORS_A_DAY = 20  # from one user
MAX_FIXES = 400  # corrected lines at once: more than a video of the longest length has
LINK_SECONDS = 6 * 3600
_JOB_SQL = ("SELECT id, status, duration_sec, created_at, finished_at, options, error_message, file_id, file_unique_id, "
            "file_size_bytes, caption_plan IS NOT NULL AS caption_plan FROM jobs ")


def plain(text: str) -> str:
    """A chat message as plain text for the page."""
    return html.unescape(re.sub(r"<[^>]+>", "", text))


def out_video_id(job_id: int) -> str:
    """The name a finished video is kept under (downloader.keep_for_edit)."""
    return f"out:{job_id}"


class LiveApi:
    def __init__(self, *, app: MiniApp, bot: Any, secret: str, menu: Any = None,
                 progress: Callable[[], dict[int, tuple[str, float]]] = dict,
                 reasons: Callable[[], dict[int, str]] = dict,
                 subscribed: Callable[[int], Awaitable[bool]] | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        self.app, self.db, self.cfg, self.bot, self.menu = app, app.db, app.cfg, bot, menu
        self._progress = progress  # worker.JobWorker.progress: job -> (step, percent)
        self._reasons = reasons  # worker.JobWorker.reasons: failed job -> what the user was told
        self._subscribed = subscribed  # subscription.SubscriptionChecker.is_allowed; None: no channel asked for
        self._clock = clock
        self._key = hashlib.sha256(b"editorbot app video\0" + secret.encode()).digest()
        self.admin: Any = None  # app_admin.AdminApi
        self._scripts: dict[int, dict] = {}  # user -> the last answer, or {"busy": 1}
        self._calls: dict[str, Callable[[User, str, dict], Awaitable[dict]]] = {
            "GET /app/script": self._last_script, "GET /app/state": self._state, "GET /app/jobs": self._jobs_only, "POST /app/set": self._set,
            "POST /app/script": self._script, "POST /app/start": self._start, "POST /app/again": self._again,
            "POST /app/cancel": self._cancel, "POST /app/invite": self._invite,
            "POST /app/subs": self._subs, "POST /app/subfix": self._subfix,
            "POST /app/link": self._link, "POST /app/job": self._one_job, "POST /app/linkedit": self._link_edit,
            "POST /app/error": self._error,
        }

    async def _user(self, user_id: int) -> tuple[User, str]:
        rows = await self.db.fetch_all("SELECT username, first_name FROM users WHERE user_id = ?;", (user_id,))
        user = User(id=user_id, is_bot=False, first_name=(rows[0]["first_name"] if rows else None) or "?",
                    username=rows[0]["username"] if rows else None)
        return user, norm_lang(await self.db.get_ui_lang(user_id) or guess_lang(None))

    async def handle(self, user_id: int, method: str, path: str, body: bytes) -> dict:
        admin = method == "POST" and path.startswith(ADMIN_PATH) and self.admin is not None
        call = self._calls.get(f"{method} {path}")
        if call is None and not admin:
            raise Refused(404, "path")
        # The set itself, at every call: who stops being an admin is out at once.
        if admin and user_id not in self.cfg.admin_ids:
            logger.info("Refused %s to user %s, who is not an admin.", path, user_id)
            raise Refused(403, "admin")
        data: Any = {}
        if body:
            try:
                data = json.loads(body)
            except (ValueError, RecursionError):
                raise Refused(400, "request") from None
        if not isinstance(data, dict):
            raise Refused(400, "request")
        if admin:
            return await self.admin.handle(user_id, path.removeprefix(ADMIN_PATH), data)
        user, lang = await self._user(user_id)
        return await call(user, lang, data)

    # --- Answers ----------------------------------------------------------------------------
    async def _state(self, user: User, lang: str, _data: dict) -> dict:
        data = {**await self.app.state(self.bot, user, lang), "jobs": await self.jobs(user.id, lang)}
        # Only so the page can say it before a video is chosen; the bot still checks it for each free video.
        if self._subscribed is not None and "ch" in data:
            try:
                data["sm"] = int(await asyncio.wait_for(self._subscribed(user.id), SUBSCRIBED_WAIT))
            except Exception:  # noqa: BLE001 - can't tell: the page then says nothing
                logger.debug("The page's subscription check did not answer", exc_info=True)
        return data

    async def _jobs_only(self, user: User, lang: str, _data: dict) -> dict:
        return {"jobs": await self.jobs(user.id, lang)}

    async def _log(self, user_id: int, what: str) -> None:
        try:
            await self.db.log_event(user_id, "app", what)
        except Exception:  # noqa: BLE001
            logger.debug("Could not log an app action.", exc_info=True)

    async def _set(self, user: User, lang: str, data: dict) -> dict:
        req = parse_app_data(json.dumps({**data, "a": "set"}))
        if req is None:
            raise Refused(400, "request")
        await self._log(user.id, "set")
        _options, lang = await save_changes(self.db, self.menu, user.id, req, lang)
        return await self._state(user, lang, {})

    async def _last_script(self, user: User, _lang: str, _data: dict) -> dict:
        return self._scripts.get(user.id, {})

    async def _script(self, user: User, lang: str, data: dict) -> dict:
        last = self._scripts.get(user.id, {})
        if "busy" in last:
            return {"e": "busy", "text": t(lang, "scr.busy")}
        # A browser sends a request again by itself when the connection broke before the answer: "r"
        # names the press, so that one press is never written (and counted) twice.
        press = data.get("r") if isinstance(data.get("r"), str) else ""
        if press and last.get("r") == press[:20]:
            return last
        if len(self._scripts) > 500:
            self._scripts = {uid: d for uid, d in self._scripts.items() if "busy" in d}
        self._scripts[user.id] = {"busy": 1}
        try:
            answer = {**await self._new_script(user, data), "r": press[:20]}
            self._scripts[user.id] = answer
            return answer
        finally:
            if "busy" in self._scripts.get(user.id, {}):
                self._scripts.pop(user.id)

    async def _new_script(self, user: User, data: dict) -> dict:
        if self.app.script_in_app is None:
            raise Refused(404, "off")
        want = data.get("l") if isinstance(data.get("l"), str) and data["l"] in (*LANGS, AUTO) else None
        token = data.get("id")
        if isinstance(token, str) and token:
            await self._log(user.id, "script")
            # The topic too: after a restart the bot has forgotten the script itself.
            topic = parse_app_data(json.dumps({"a": "script", "t": data.get("t")}))
            return await self.app.script_in_app(user, token=token[:20], target=want, topic=topic.topic if topic else "")
        req = parse_app_data(json.dumps({**data, "a": "script"}))
        if req is None:
            raise Refused(400, "request")
        await self._log(user.id, "script")
        if want:
            await self.db.set_script_lang(user.id, None if want == AUTO else want)
        return await self.app.script_in_app(user, topic=req.topic)

    async def _start(self, user: User, lang: str, data: dict) -> dict:
        if self.app.start_waiting is None:
            raise Refused(400, "request")
        return await self._started(user, lang, await self.app.start_waiting(self.bot, user, self._token(data)))

    async def _again(self, user: User, lang: str, data: dict) -> dict:
        job_id = data.get("job")
        if self.app.edit_again is None or type(job_id) is not int:
            raise Refused(400, "request")
        return await self._started(user, lang, await self.app.edit_again(self.bot, user, job_id))

    async def _draft(self, user: User, data: dict) -> Any:
        job_id = data.get("job")
        if self.app.subtitles is None or type(job_id) is not int or not 0 < job_id < 1 << 62:
            raise Refused(400, "request")
        return await self.app.subtitles(user, job_id)

    async def _subs(self, user: User, lang: str, data: dict) -> dict:
        draft = await self._draft(user, data)
        if draft is None:
            return {"text": t(lang, "subedit.unavailable")}
        await self._log(user.id, "subs")
        return {"w": MAX_WORDS, "c": MAX_CHARS,
                "lines": [[round(line.start, 2), round(line.end, 2), line.text] for line in draft.lines]}

    async def _subfix(self, user: User, lang: str, data: dict) -> dict:
        changes = data.get("c")
        if not isinstance(changes, dict) or not 0 < len(changes) <= MAX_FIXES or not all(
                re.fullmatch(r"[0-9]{1,4}", i) and isinstance(text, str) for i, text in changes.items()):
            raise Refused(400, "request")
        draft = await self._draft(user, data)
        if draft is None:
            return {"ok": 0, "text": t(lang, "subedit.unavailable")}
        bad = draft.fix({int(i): text for i, text in changes.items()})
        if bad is not None:
            return {"ok": 0, "bad": bad, "text": t(lang, "subedit.bad_line", words=MAX_WORDS, chars=MAX_CHARS)}
        if not draft.changes or self.app.render_subtitles is None:
            raise Refused(400, "request")
        await self._log(user.id, "subfix")
        return await self._started(user, lang, await self.app.render_subtitles(self.bot, user, draft))

    async def _link(self, user: User, lang: str, data: dict) -> dict:
        text = data.get("t")
        if self.app.links is None or not isinstance(text, str):
            raise Refused(400, "request")
        unlimited = await has_unlimited_edits(self.db, self.cfg.admin_ids, user)
        return await self._started(user, lang, await self.app.links.start(user.id, text[:4000], lang, unlimited=unlimited))

    async def _link_edit(self, user: User, lang: str, data: dict) -> dict:
        if self.app.edit_link is None:
            raise Refused(400, "request")
        return await self._started(user, lang, await self.app.edit_link(self.bot, user, self._token(data)))

    @staticmethod
    def _token(data: dict) -> str:
        token = data.get("v")
        if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{16}", token):
            raise Refused(400, "request")
        return token

    async def _started(self, user: User, lang: str, refused: str | None) -> dict:
        answer = {"ok": int(refused is None), "jobs": await self.jobs(user.id, lang)}
        # Only the reason: the lines after it name commands for the chat (/buy, /invite), and the page has buttons.
        return {**answer, "text": plain(refused).split("\n\n")[0]} if refused else answer

    async def _error(self, user: User, _lang: str, data: dict) -> dict:
        errors, where = data.get("e"), " ".join(str(data.get("on") or "?").split())[:24]
        if not isinstance(errors, list):
            raise Refused(400, "request")
        left = MAX_ERRORS_A_DAY - await self.db.count_events(user.id, "app_error", self._clock() - 86400)
        for text in errors[:max(0, min(5, left))]:
            text = " ".join(str(text).split())[:240]
            logger.warning("Mini App error (%s): %s", where, text)
            await self.db.log_event(user.id, "app_error", f"{where} | {text}")
        return {"ok": 1}

    async def _invite(self, user: User, lang: str, _data: dict) -> dict:
        """WebApp.shareMessage sends it from a window over the app, so nobody is taken to another chat.
        {} when Telegram or this aiogram can't: the page offers the link then."""
        save = getattr(self.bot, "save_prepared_inline_message", None)
        if save is None:
            return {}
        try:
            link = invite_link((await self.bot.me()).username, user.id)
            text = share_text(self.cfg.retention, lang)
            ready = await save(
                user_id=user.id, allow_user_chats=True, allow_group_chats=True, allow_channel_chats=True,
                result=InlineQueryResultArticle(
                    id="invite", title="Editor", input_message_content=InputTextMessageContent(message_text=f"{text}\n{link}")))
            return {"id": str(ready.id)}
        except Exception as exc:  # noqa: BLE001
            logger.warning("Telegram did not prepare an invitation: %s", exc)
            return {}

    async def _cancel(self, user: User, lang: str, _data: dict) -> dict:
        n = await self.app.cancel_queued(self.bot, user) if self.app.cancel_queued is not None else 0
        return {"ok": int(n > 0), "jobs": await self.jobs(user.id, lang)}

    # --- Videos -------------------------------------------------------------------------------
    async def jobs(self, user_id: int, lang: str) -> list[dict]:
        rows = await self.db.fetch_all(
            _JOB_SQL + "WHERE user_id = ? AND style != 'preview' AND created_at > ? ORDER BY id DESC LIMIT ?;",
            (user_id, self._clock() - RECENT, MAX_JOBS))
        # Sent from the app, but a limit or the channel stands in the way (bot.py keeps them a day).
        out: list[dict] = [{"id": token, "st": "need", "v": token, "t": int(at), "d": round(seconds)}
                           for token, (uid, seconds, at) in self.app.waiting.items()
                           if uid == user_id and at > self._clock() - APP_KEEP_HOURS * 3600
                           and find_kept(self.cfg.tmp_dir, app_video_id(user_id, token)) is not None][::-1]
        for row in rows:
            if (job := await self._job(row, user_id, lang)) is not None:
                out.append(job)
        if self.app.links is not None:
            out += self.app.links.rows(user_id, lang, self.sign_link)
            out.sort(key=lambda job: -job["t"])
        return out

    async def _job(self, row: Any, user_id: int, lang: str) -> dict | None:
        job: dict[str, Any] = {"id": int(row["id"]), "t": int(row["created_at"]), "d": round(float(row["duration_sec"] or 0))}
        if row["options"]:
            job["s"] = summary(EditOptions.from_json(row["options"]), lang).split(" · ")[0]  # the style's name
        status = row["status"]
        if status == "pending":
            job |= {"st": "wait", "n": await self.db.get_queue_position(job["id"])}
        elif status == "processing":
            step, percent = self._progress().get(job["id"], ("download", 0.0))
            job |= {"st": "run", "w": t(lang, STAGES.get(step, ("st.other",))[0]), "p": round(percent)}
        elif status == "done":
            job["st"] = "done"
            if find_kept(self.cfg.tmp_dir, out_video_id(job["id"])) is not None:
                job["v"] = self.sign_video(user_id, job["id"])
            if self.app.has_subtitles(row):
                job["c"] = 1
        elif row["error_message"] == "cancelled by user":
            return None
        else:
            job["st"] = "fail"
            if reason := self._reasons().get(job["id"]):
                job["y"] = plain(reason)
        return job

    async def _one_job(self, user: User, lang: str, data: dict) -> dict:
        """The video a button in the chat names; it may be older than the list."""
        job_id = data.get("job")
        if type(job_id) is not int or not 0 < job_id < 1 << 62:
            raise Refused(400, "request")
        rows = await self.db.fetch_all(_JOB_SQL + "WHERE id = ? AND user_id = ? AND style != 'preview';", (job_id, user.id))
        return {"job": await self._job(rows[0], user.id, lang) if rows else None}

    def _sign(self, text: str) -> str:
        return hmac.new(self._key, text.encode(), hashlib.sha256).hexdigest()[:32]

    def sign_link(self, user_id: int, token: str) -> str:
        return self.sign_video(user_id, token)

    def sign_video(self, user_id: int, job_id: int | str) -> str:
        """The end of a finished video's address. A <video> can't send the pass, so the address
        itself carries who may see which video, and until when."""
        # Whole hours, so the address stays the same for a while and a playing video isn't reloaded.
        until = (int(self._clock()) // 3600) * 3600 + LINK_SECONDS
        text = f"{user_id}.{job_id}.{until}"
        return f"{text}.{self._sign(text)}"

    def video(self, signed: str) -> tuple[Path, str] | None:
        """(file, name for saving) behind a signed address, or None."""
        text, _, sign = signed.rpartition(".")
        if not sign.isascii() or not hmac.compare_digest(self._sign(text), sign):
            return None
        user_id, job_id, until = text.split(".")
        if int(until) < self._clock():
            return None
        if len(job_id) == 16:  # a video from a link: its token (job numbers never get that long)
            path = find_kept(self.cfg.tmp_dir, app_video_id(int(user_id), job_id))
            return (path, "video.mp4") if path is not None else None
        path = find_kept(self.cfg.tmp_dir, out_video_id(int(job_id)))
        return (path, f"video-{job_id}.mp4") if path is not None else None
