"""The Mini App: the bot's home screen inside Telegram (styles, settings, scripts, balance).

The page is docs/app/index.html in this repository, served by GitHub Pages like the
teleprompter (Settings -> Pages -> Deploy from a branch: main, /docs). The page talks to the
bot on this PC directly (app_api.py) once the owner has switched that on (/camera). Its buttons are
then inline ones, under a message: Telegram signs who opened them, and the bot keeps the address in
them fresh (app_buttons.py). Until it is switched on, everything goes through Telegram:

- bot -> page: a button under the text field ("📱 Ilova") opens the page. What the page shows
  (settings, balance, packs) is in the button's address after "#app=", a part browsers never
  send to the web server. The address is written when the button is, so it carries the time;
  the page says how old the numbers are and never shows old ones as current.
- page -> bot: Telegram.WebApp.sendData, which works only from this kind of button (a reply
  keyboard), takes up to 4096 bytes and closes the page. The bot answers in the chat with a
  new button, so the next opening shows the new state.

Nothing from the page is trusted: every value is checked here, and limits, the channel check
and prices are applied by the same code as without the Mini App. Only what the user changed is
sent, so an old button never overwrites newer settings.

All commands keep working without the page. While it is not live, no button is shown.

Settings (.env): MINI_APP=0 turns it off; MINI_APP_URL=https://... is your own copy of the
page; MINI_APP_CHECK=0 shows the button without checking that the page is live.

`python miniapp.py` writes the style tables (styles.py) and the version of admin.js into the page; a
test fails when they differ.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    User,
    WebAppInfo,
)

from admins import has_unlimited_edits
from app_buttons import encode
from db import JobDatabase, local_day_start
from i18n import LANGS, TOGGLES, guess_lang, norm_lang, settings_block, t
from payments import Pack, invoice_fields, send_pack_invoice
from retention import invite_link, share_text, share_url
from styles import (
    AUDIO_MODES,
    CAPTION_STYLES,
    CLASSIC_PRESETS,
    CUT_PROFILES,
    FONT_CHOICES,
    FORMATS,
    HIGHLIGHT_COLORS,
    LANGUAGES,
    MOTION,
    POSITIONS,
    PRESETS,
    PRO_STYLES,
    TEXT_SIZES,
    EditOptions,
    apply_preset,
    get_preset,
)
from teleprompter import MARKER as PROMPTER_MARKER
from teleprompter import Fetch, PageCheck, _b64u, _http_get

logger = logging.getLogger(__name__)

DEFAULT_URL = "https://diyorbek-khisabiddinov.github.io/editorbot/app/"
PAGE_FILE = Path(__file__).resolve().parent / "docs" / "app" / "index.html"
ADMIN_FILE = PAGE_FILE.with_name("admin.js")  # the admins' section, fetched only by admins
MARKER = 'name="editorbot-app"'
DATA_OPEN, DATA_CLOSE = '<script id="style-data" type="application/json">', "</script>"
MAX_URL = 3500
MAX_DATA_BYTES = 4096  # Telegram's own limit for sendData
MAX_TOPIC = 600
AUTO = "auto"
# The page's own names for its screens; "inv" is the invitation, "cam" the camera, "v12" video 12.
SCREENS = ("home", "vids", "style", "script", "set", "bal", "inv", "cam")
_VIDEO = re.compile(r"v[1-9][0-9]{0,14}")
_OFF = {"0", "off", "no", "false", "none", "-"}

# What the page may set, and to which values. The same choices as on the /settings panel.
FIELDS: dict[str, tuple[str, ...]] = {
    "captions": tuple(CAPTION_STYLES),
    "font": tuple(FONT_CHOICES),
    "size": tuple(TEXT_SIZES),
    "motion": tuple(MOTION),
    "highlight": tuple(HIGHLIGHT_COLORS),
    "position": tuple(POSITIONS),
    "cut": tuple(CUT_PROFILES),
    "audio_mode": tuple(AUDIO_MODES),
    "aspect": tuple(FORMATS),
    "language": tuple(LANGUAGES),
}
# Changing one of these keeps the "Auto" style; anything else means the user styles it themselves.
KEEPS_AUTO = frozenset({"language", "aspect", "audio_mode", "srt", "hook", "sfx"})


@dataclass
class MiniAppSettings:
    enabled: bool = True  # MINI_APP
    url: str = DEFAULT_URL  # MINI_APP_URL
    check: bool = True  # MINI_APP_CHECK


def parse_miniapp_settings(env: Mapping[str, str]) -> MiniAppSettings:
    enabled = (env.get("MINI_APP") or "1").strip().lower() not in _OFF
    url = ((env.get("MINI_APP_URL") or "").strip() or DEFAULT_URL).split("#", 1)[0]
    if not url.lower().startswith("https://"):
        logger.warning("MINI_APP_URL must start with https:// (Telegram opens only those); the Mini App is off.")
        enabled = False
    check = (env.get("MINI_APP_CHECK") or "1").strip().lower() not in _OFF
    return MiniAppSettings(enabled=enabled, url=url, check=check)


# --- Style tables for the page -------------------------------------------------------------

def _rgb(ass: str) -> str:
    """ASS &HAABBGGRR -> #rrggbb."""
    value = ass.removeprefix("&H").zfill(8)
    return f"#{value[6:8]}{value[4:6]}{value[2:4]}".lower()


def _look_mode(key: str) -> str:
    style = CAPTION_STYLES[key]
    if style.mode in ("none", "word"):
        return style.mode
    if style.line_box:
        return "box"
    return {"none": "plain", "keyword": "key", "pill": "pill"}.get(style.active, "color")


def page_data() -> dict:
    """styles.py as the page needs it, so its previews follow the bot's own numbers."""
    shown = ("captions", "highlight", "cut", "zoom", "fillers", "smart_cut", "color", "position", "font", "size", "motion")
    return {
        "pro": list(PRO_STYLES),
        "classic": list(CLASSIC_PRESETS),
        "presets": {k: {f: getattr(p.options, f) for f in shown} for k, p in PRESETS.items()},
        "looks": {k: [s.font_name, s.font_size, _look_mode(k), int(s.uppercase), _rgb(s.primary_color),
                      s.key_scale, s.key_font]
                  for k, s in CAPTION_STYLES.items()},
        "colors": {k: _rgb(c) for k, (_t, c) in HIGHLIGHT_COLORS.items()},
        "fonts": dict(FONT_CHOICES),
        "sizes": dict(TEXT_SIZES),
        "cuts": {k: [c.min_silence_to_trim_sec, c.keep_pause_sec] for k, c in CUT_PROFILES.items()},
    }


def admin_version() -> str:
    """Changes with docs/app/admin.js, so phones don't keep an old one. The same with Windows line ends."""
    return hashlib.sha1(ADMIN_FILE.read_bytes().replace(b"\r\n", b"\n")).hexdigest()[:8]


def page_with_data(page: str) -> str:
    """The page with its style block replaced by page_data() and the admin file's version by today's."""
    start = page.index(DATA_OPEN) + len(DATA_OPEN)
    end = page.index(DATA_CLOSE, start)
    page = page[:start] + json.dumps(page_data(), ensure_ascii=False, separators=(",", ":")) + page[end:]
    return re.sub(r"admin\.js\?v=\w+", f"admin.js?v={admin_version()}", page)


# --- What comes from the page ---------------------------------------------------------------

@dataclass(frozen=True)
class AppRequest:
    action: str  # set | script | buy | invite | state | camera
    preset: str | None = None
    fields: tuple[tuple[str, Any], ...] = ()
    ui_lang: str | None = None
    topic: str = ""
    script_lang: str | None = None  # a language code or "auto"
    videos: int = 0


def parse_app_data(raw: str | None) -> AppRequest | None:
    """The page's message, checked; None when it isn't one. Unknown names and values are dropped."""
    if not raw or len(raw.encode("utf-8", "replace")) > MAX_DATA_BYTES:
        return None
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    action = data.get("a")
    if action in ("invite", "state", "camera"):
        return AppRequest(action)
    if action == "buy":
        videos = data.get("n")
        return AppRequest("buy", videos=videos) if type(videos) is int and 0 < videos <= 1000 else None
    if action == "script":
        topic = data.get("t")
        if not isinstance(topic, str) or not topic.strip():
            return None
        lang = data.get("l")
        # Half of an emoji ("\ud83d" alone) can't be sent to Telegram or saved.
        topic = " ".join(topic.encode("utf-8", "ignore").decode("utf-8").split())[:MAX_TOPIC]
        if not topic:
            return None
        return AppRequest("script", topic=topic,
                          script_lang=lang if lang in (*LANGS, AUTO) else None)
    if action == "set":
        preset, ui, raw_fields = data.get("p"), data.get("ui"), data.get("f")
        fields: list[tuple[str, Any]] = []
        for name, value in (raw_fields if isinstance(raw_fields, dict) else {}).items():
            if (name in FIELDS and isinstance(value, str) and value in FIELDS[name]) or (
                name in TOGGLES and isinstance(value, bool)
            ):
                fields.append((name, value))
        return AppRequest(
            "set",
            preset=preset if isinstance(preset, str) and preset in PRESETS else None,
            fields=tuple(fields),
            ui_lang=ui if isinstance(ui, str) and ui in LANGS else None,
        )
    return None


def apply_changes(current: EditOptions, preset: str | None, fields: Mapping[str, Any]) -> EditOptions:
    """The user's settings after the page's changes, by the rules of the /settings panel."""
    options = apply_preset(preset, current) if preset else current
    if fields:
        auto = options.auto_style and all(name in KEEPS_AUTO for name in fields)
        options = replace(options, auto_style=auto, **fields)
    return options.normalized()


# --- The button -----------------------------------------------------------------------------

class MiniApp:
    """Builds the button with the user's current state in it."""

    def __init__(self, cfg: Any, db: JobDatabase, *, has_ai: bool = False, fetch: Fetch | None = None,
                 clock: Callable[[], float] = time.time, page_file: Path = PAGE_FILE) -> None:
        self.cfg = cfg  # config.Settings
        self.settings: MiniAppSettings = cfg.miniapp
        self.db = db
        self.has_ai = has_ai
        self._clock = clock
        # Set by the routers that own these: script_bot.py and retention.py.
        self.start_script: Callable[[Message, str], Awaitable[None]] | None = None
        self.expect_topic: Callable[[int], None] | None = None  # the next words or voice are a script's topic
        self.send_invite: Callable[[Any, int, User], Awaitable[None]] | None = None
        # bot.py: a video filmed in the app is here -> queue it. camera_bot.py: where the page sends it.
        self.receive_video: Callable[[Any, int, Path, float], Awaitable[dict]] | None = None
        self.upload_for: Callable[[int], dict | None] | None = None
        # camera_bot.py: the bot's address for the live side; None = switched off, "" = not known yet.
        self.address: Callable[[], str | None] = lambda: None
        # The live side of the app (app_api.py): scripts and edits without leaving it.
        self.script_in_app: Callable[..., Awaitable[dict]] | None = None  # script_bot.py
        self.edit_again: Callable[[Any, User, int], Awaitable[str | None]] | None = None  # bot.py
        self.start_waiting: Callable[[Any, User, str], Awaitable[str | None]] | None = None
        self.cancel_queued: Callable[[Any, User], Awaitable[int]] | None = None
        # bot.py: the text of a finished video (subtitle_edit.SubtitleDraft), and the video with it corrected.
        self.has_subtitles: Callable[[Any], bool] = lambda _job: False
        self.subtitles: Callable[[User, int], Awaitable[Any]] | None = None
        self.render_subtitles: Callable[[Any, User, Any], Awaitable[str | None]] | None = None
        # app_links.AppLinks: videos from links; None = link downloads are switched off.
        self.links: Any = None
        self.edit_link: Callable[[Any, User, str], Awaitable[str | None]] | None = None  # bot.py
        # Videos from the app that wait for a credit: token -> (user id, seconds, when).
        self.waiting: dict[str, tuple[int, float, float]] = {}
        self._invoices: dict[tuple[str, int, int], str] = {}
        self._invoice_retry_at = 0.0
        get = fetch or _http_get

        async def look(url: str) -> str:
            # PageCheck looks for the teleprompter's marker; give it that when ours is there.
            return PROMPTER_MARKER if MARKER in await get(url) else ""

        self.check = PageCheck(self.settings.url, look)
        try:
            version = hashlib.sha1(page_file.read_bytes()).hexdigest()[:8]
        except OSError:
            version = "0"
        # A new page gets a new address, so phones don't keep showing the old one.
        self.base = f"{self.settings.url}{'&' if '?' in self.settings.url else '?'}v={version}"

    async def available(self) -> bool:
        if not self.settings.enabled:
            return False
        return not self.settings.check or await self.check.live()

    async def _invoice_link(self, bot: Any, pack: Pack, lang: str) -> str:
        """Telegram's own payment window for a pack; "" when there is none (the bot sends an invoice then).
        The link names only the pack, so one per pack and language serves everyone."""
        key = (lang, pack.videos, pack.stars)
        if key not in self._invoices:
            if time.monotonic() < self._invoice_retry_at:
                return ""  # it just failed: don't keep every message waiting for it
            try:
                link = await asyncio.wait_for(bot.create_invoice_link(**invoice_fields(pack, lang)), 3)
                self._invoices[key] = str(link)
            except Exception:  # noqa: BLE001 - buying in the chat still works
                logger.debug("No invoice link for %s videos.", pack.videos, exc_info=True)
                self._invoice_retry_at = time.monotonic() + 300
                return ""
        return self._invoices[key]

    async def state(self, bot: Any, user: Any, lang: str) -> dict:
        cfg, db, now = self.cfg, self.db, self._clock()
        raw = await db.get_user_prefs(user.id)
        options = EditOptions.from_json(raw) if raw else get_preset("auto").options
        data: dict[str, Any] = {"v": 1, "t": int(now), "l": lang, "o": asdict(options), "ai": int(self.has_ai)}
        data["z"] = cfg.free_day_utc_offset
        data["d"] = cfg.user_daily_limit
        if await has_unlimited_edits(db, cfg.admin_ids, user):
            data["f"] = None
        else:
            used = await db.count_free_videos(user.id, local_day_start(now, cfg.free_day_utc_offset))
            data["f"] = max(0, cfg.user_daily_limit - used)
            if cfg.subscription.enabled:
                data["ch"] = str(cfg.subscription.channel)
        if user.id in cfg.admin_ids:
            data["ad"] = 1  # the page tells an admin how to switch its live side on
        data["b"] = await db.get_bonus_videos(user.id)
        data["p"] = await db.get_paid_videos(user.id)
        if cfg.scripts.enabled and self.has_ai:
            data["sc"] = cfg.scripts.per_day
            data["sl"] = await db.get_script_lang(user.id) or AUTO
        if cfg.teleprompter.enabled and cfg.teleprompter.url:
            data["tp"] = 1
            up = self.upload_for(user.id) if self.upload_for is not None else None
            if up:
                data["up"] = up
        if self.links is not None and self.links.available:
            data["dl"] = 1
        if cfg.payments.enabled:
            links = await asyncio.gather(*(self._invoice_link(bot, p, lang) for p in cfg.payments.packs))
            data["pk"] = [[p.videos, p.stars, link] for p, link in zip(cfg.payments.packs, links)]
        data["rb"] = cfg.retention.referral_bonus
        with contextlib.suppress(Exception):
            name = (await bot.me()).username
            if name:
                data["iv"] = share_url(invite_link(name, user.id), share_text(cfg.retention, lang))
        return data

    def url_for(self, data: Mapping) -> str:
        """The page's address with the state in it. Too long for a button: what the page can do without goes."""
        data = dict(data)
        for drop in (None, "iv", "pk"):
            if drop == "pk" and data.get("pk"):
                data["pk"] = [[videos, stars, ""] for videos, stars, _link in data["pk"]]
            elif drop:
                data.pop(drop, None)
            raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            url = f"{self.base}#app={_b64u(raw)}"
            if len(url) <= MAX_URL:
                break
        return url

    def live_url(self, address: str, go: str = "", lang: str = "") -> str:
        """The page for the menu button and for buttons under messages: the same for everyone, so it
        carries only the bot's address and since when it is so. Who opened it, Telegram signs itself
        (initData); the rest the page asks for. `go`: the screen that opens (SCREENS), `lang`: the words
        on it before the bot has answered."""
        up = encode({"u": address, "t": int(self._clock())})
        words = f"&l={lang}" if lang in LANGS else ""
        return f"{self.base}#up={up}{words}{f'&go={go}' if go in SCREENS or _VIDEO.fullmatch(go) else ''}"

    async def open_button(self, lang: str, go: str = "", text: str = "") -> InlineKeyboardButton | None:
        """A button that opens the app at one of its screens; None while the live side is off."""
        address = self.address()
        if address is None or not await self.available():
            return None
        return InlineKeyboardButton(text=text or t(lang, "app.open_btn"), web_app=WebAppInfo(url=self.live_url(address, go, lang)))

    async def drop_keyboard(self, bot: Any, user_id: int, text: str) -> None:
        """Takes away the large button under the text field, once each time it was put there (while the
        live side was off, right after a restart too). It can't be renewed, and Telegram doesn't sign
        who opened it.

        `text` stays in the chat: a phone shows the keyboard of the newest message that says something
        about it, so with that message deleted the old button comes back."""
        try:
            gone, put = await self.db.last_event(user_id, "app_kb_clear"), await self.db.last_event(user_id, "app_kb_on")
            if gone > put:
                return
            had = put or await self.db.last_event(user_id, "app_btn")  # before "app_kb_on" was written down
            if had:
                await bot.send_message(user_id, text, reply_markup=ReplyKeyboardRemove(), disable_notification=True)
            await self.db.log_event(user_id, "app_kb_clear")
        except Exception:  # noqa: BLE001
            logger.debug("The old app button stays.", exc_info=True)

    async def unlimited(self, user: Any) -> bool:
        return await has_unlimited_edits(self.db, self.cfg.admin_ids, user)

    async def keyboard(self, bot: Any, user: Any, lang: str, go: str = "") -> InlineKeyboardMarkup | ReplyKeyboardMarkup | None:
        """The button that opens the app: under the message, or under the text field while the live
        side is off. None when the page can't be opened now."""
        try:
            if not await self.available():
                return None
            if (button := await self.open_button(lang, go)) is not None:
                await self.drop_keyboard(bot, user.id, t(lang, "app.kb_gone"))
                return InlineKeyboardMarkup(inline_keyboard=[[button]])
            url = self.url_for(await self.state(bot, user, lang))
            await self.db.log_event(user.id, "app_kb_on")
        except Exception:  # noqa: BLE001 - the message matters more than its button
            logger.warning("Could not build the Mini App button.", exc_info=True)
            return None
        return ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text=t(lang, "app.btn"), web_app=WebAppInfo(url=url))]],
            resize_keyboard=True, is_persistent=True, input_field_placeholder=t(lang, "app.field"),
        )


async def answer_with_app(app: MiniApp | None, message: Any, user: Any, lang: str, text: str, go: str = "") -> None:
    """message.answer(text) with a fresh Mini App button when there can be one (private chats only)."""
    markup = None
    if app is not None and getattr(message.chat, "type", None) == "private":
        markup = await app.keyboard(message.bot, user, lang, go)
    if markup is not None:
        try:
            await message.answer(text, parse_mode="HTML", reply_markup=markup)
            with contextlib.suppress(Exception):
                await app.db.log_event(user.id, "app_btn")
            return
        except Exception:  # noqa: BLE001 - Telegram refused the button: the text goes without it
            logger.warning("Telegram refused the Mini App button; sending without it.", exc_info=True)
    await message.answer(text, parse_mode="HTML")


async def introduce_app(app: MiniApp | None, message: Any, user: Any, lang: str) -> None:
    """Once, for people who were here before the Mini App and never got its button: they come with
    a video, not with /start. Never in the way of the video itself."""
    if app is None or getattr(message.chat, "type", None) != "private":
        return
    try:
        if await app.db.count_events(user.id, "app_btn", 0.0) == 0 and await app.available():
            await answer_with_app(app, message, user, lang, t(lang, "app.intro"))
    except Exception:  # noqa: BLE001
        logger.debug("Could not introduce the Mini App.", exc_info=True)


async def save_changes(db: JobDatabase, menu: Any, user_id: int, req: AppRequest, lang: str) -> tuple[EditOptions, str]:
    """Saves what was changed on the page. Returns the settings and the bot language now."""
    if req.ui_lang and req.ui_lang != lang:
        lang = req.ui_lang
        await db.set_ui_lang(user_id, lang)
        if menu is not None:
            await menu.ensure(user_id, user_id, "private", lang=lang)
    raw = await db.get_user_prefs(user_id)
    current = EditOptions.from_json(raw) if raw else get_preset("auto").options
    options = apply_changes(current, req.preset, dict(req.fields))
    if options != current or not raw:
        await db.save_user_prefs(user_id, options.to_json())
    return options, lang


# --- Router ---------------------------------------------------------------------------------

def create_miniapp_router(*, app: MiniApp, menu: Any = None) -> Router:
    """menu: the CommandMenu, which follows the bot language picked in the app."""
    router = Router()
    db, cfg = app.db, app.cfg
    labels = {t(code, "app.btn") for code in LANGS}

    async def _lang(user: Any) -> str:
        return norm_lang(await db.get_ui_lang(user.id) or guess_lang(getattr(user, "language_code", None)))

    async def _log(user_id: int, detail: str) -> None:
        with contextlib.suppress(Exception):
            await db.log_event(user_id, "app", detail)

    @router.message(Command("app", "ilova", "miniapp"))
    @router.message(F.text.in_(labels))  # the button's text itself: an app too old for Mini Apps
    async def cmd_app(message: Message) -> None:
        user = message.from_user
        if user is None:
            return
        lang = await _lang(user)
        if getattr(message.chat, "type", None) != "private":
            await message.answer(t(lang, "app.private"))
            return
        if not await app.available():
            text = t(lang, "app.off")
            if app.settings.enabled and user.id in cfg.admin_ids:
                text += "\n\n" + t(lang, "app.admin_pages", url=app.settings.url)
            await message.answer(text, parse_mode="HTML")
            return
        await answer_with_app(app, message, user, lang, t(lang, "app.open"))

    async def _save(message: Message, user: User, req: AppRequest, lang: str) -> None:
        options, lang = await save_changes(db, menu, user.id, req, lang)
        text = f"{t(lang, 'saved')}\n\n{settings_block(options, lang, has_ai=app.has_ai)}\n\n{t(lang, 'app.next')}"
        await answer_with_app(app, message, user, lang, text)

    @router.message(F.web_app_data)
    async def on_app_data(message: Message) -> None:
        user = message.from_user
        if user is None or message.web_app_data is None:
            return
        lang = await _lang(user)
        req = parse_app_data(message.web_app_data.data)
        if req is None:
            await _log(user.id, "bad")
            await answer_with_app(app, message, user, lang, t(lang, "app.bad"))
            return
        await _log(user.id, req.action)
        if req.action == "set":
            await _save(message, user, req, lang)
        elif req.action == "script" and app.start_script is not None:
            if req.script_lang:
                await db.set_script_lang(user.id, None if req.script_lang == AUTO else req.script_lang)
            await app.start_script(message, req.topic)
        elif req.action == "buy":
            pack = cfg.payments.find(req.videos) if cfg.payments.enabled else None
            if pack is None:  # packs changed since this button was made
                await answer_with_app(app, message, user, lang, t(lang, "pay.gone"))
                return
            await send_pack_invoice(message.bot, message.chat.id, pack, lang)
            with contextlib.suppress(Exception):
                await db.log_event(user.id, "pay_invoice", str(pack.videos))
        elif req.action == "invite" and app.send_invite is not None:
            await app.send_invite(message.bot, message.chat.id, user)
        elif req.action == "camera":  # the page's address for videos was old
            open_ = app.upload_for is not None and app.upload_for(user.id) is not None
            await answer_with_app(app, message, user, lang, t(lang, "app.cam_fresh" if open_ else "app.cam_off"))
        else:  # "state": just a new button with today's numbers
            await answer_with_app(app, message, user, lang, t(
                lang, "app.state", bonus=await db.get_bonus_videos(user.id), paid=await db.get_paid_videos(user.id)))

    return router


if __name__ == "__main__":
    PAGE_FILE.write_text(page_with_data(PAGE_FILE.read_text(encoding="utf-8")), encoding="utf-8", newline="\n")
    print(f"{PAGE_FILE} updated.")
