"""Teleprompter: the words to say scroll on the phone screen while the person films themselves.

The page is docs/teleprompter/index.html in this repository. GitHub Pages serves it over HTTPS
(Settings -> Pages -> Deploy from a branch: main, /docs), and the bot opens it as a Telegram
Mini App: a "📜 Teleprompter" button under the /script answer, or after /teleprompter with any
text. The script travels inside the address after "#tp=", so it never reaches a server: browsers
don't send that part, and the page reads it on the phone.

When the page is not reachable (Pages not switched on yet, no internet, the address too long for
a button), the bot sends the same page as an .html file with the text inside instead, which
opens in Chrome on Android. Telegram on iPhone previews the file without JavaScript, so the
text is also written into it as plain paragraphs (readable, not scrolling).

Settings (.env):
- TELEPROMPTER=0 turns the teleprompter off.
- TELEPROMPTER_URL: the page's https address (default: this repository's GitHub Pages address).
  "off" leaves only the .html file.
- TELEPROMPTER_CHECK=0: show the Mini App button without checking that the page is live.

Payload: JSON {"v": 1, "l": lang, "b": text, "h": [hooks]} as "p" + base64url(JSON), or, when
that would make a long address, "z" + base64url(raw deflate of JSON).
"""

from __future__ import annotations

import asyncio
import base64
import html as html_lib
import json
import logging
import time
import zlib
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_URL = "https://diyorbek-khisabiddinov.github.io/editorbot/teleprompter/"
PAGE_FILE = Path(__file__).resolve().parent / "docs" / "teleprompter" / "index.html"
MARKER = 'name="editorbot-teleprompter"'  # the page's own <meta>, so a 404 page never counts
DATA_SLOT = '<script id="tp-data" type="application/json"></script>'
TEXT_SLOT = '<div id="text"></div>'
NOJS_SLOT = '<p id="nojs"></p>'
PLAIN_MAX_URL = 2000  # up to this length the address carries plain base64 (works on any phone)
DEFAULT_MAX_URL = 3500  # longer addresses go as the .html file instead
MAX_TEXT = 6000
MAX_HOOKS = 5
_OFF = {"0", "off", "no", "false", "none", "-"}

Fetch = Callable[[str], Awaitable[str]]


@dataclass
class TeleprompterSettings:
    enabled: bool = True  # TELEPROMPTER
    url: str = DEFAULT_URL  # TELEPROMPTER_URL; "" = only the .html file
    check: bool = True  # TELEPROMPTER_CHECK: is the page live before showing the Mini App button
    max_url: int = DEFAULT_MAX_URL


def parse_teleprompter_settings(env: Mapping[str, str]) -> TeleprompterSettings:
    enabled = (env.get("TELEPROMPTER") or "1").strip().lower() not in _OFF
    raw = env.get("TELEPROMPTER_URL")
    url = DEFAULT_URL if raw is None or not raw.strip() else raw.strip()
    if url.lower() in _OFF:
        url = ""
    elif not url.lower().startswith("https://"):
        logger.warning("TELEPROMPTER_URL must start with https:// (Telegram opens only those); using the file.")
        url = ""
    url = url.split("#", 1)[0]
    check = (env.get("TELEPROMPTER_CHECK") or "1").strip().lower() not in _OFF
    try:
        max_url = int(env.get("TELEPROMPTER_MAX_URL") or DEFAULT_MAX_URL)
    except ValueError:
        max_url = DEFAULT_MAX_URL
    return TeleprompterSettings(enabled=enabled, url=url, check=check, max_url=max(500, min(16000, max_url)))


def make_payload(text: str, lang: str, hooks: Sequence[str] | None = None) -> dict:
    body = "\n".join(line.strip() for line in (text or "").replace("\r\n", "\n").split("\n")).strip()
    data: dict = {"v": 1, "l": lang, "b": body[:MAX_TEXT]}
    clean = [" ".join(str(h).split()) for h in (hooks or []) if str(h).strip()][:MAX_HOOKS]
    if clean:
        data["h"] = clean
    return data


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def encode_payload(data: Mapping, *, plain_max: int = PLAIN_MAX_URL - 100) -> str:
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    plain = "p" + _b64u(raw)
    if len(plain) <= plain_max:
        return plain
    packer = zlib.compressobj(9, zlib.DEFLATED, -15)
    packed = "z" + _b64u(packer.compress(raw) + packer.flush())
    return packed if len(packed) < len(plain) else plain


def decode_payload(token: str) -> dict:
    """The reverse of encode_payload (the page does the same in JavaScript)."""
    kind, body = token[:1], token[1:]
    raw = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
    if kind == "z":
        raw = zlib.decompress(raw, -15)
    elif kind != "p":
        raise ValueError("unknown teleprompter payload")
    return json.loads(raw.decode("utf-8"))


def webapp_url(base: str, data: Mapping, *, max_len: int = DEFAULT_MAX_URL) -> str | None:
    """The page's address with the text after #tp=, or None when it would be too long for a button."""
    if not base:
        return None
    url = f"{base.split('#', 1)[0]}#tp={encode_payload(data)}"
    return url if len(url) <= max_len else None


def upload_part(info: Mapping) -> str:
    """camera_bot.AppCamera.info_for() as the page reads it after "up="."""
    return _b64u(json.dumps(info, separators=(",", ":")).encode("utf-8"))


def standalone_html(data: Mapping, page_file: Path = PAGE_FILE, notice: str = "") -> bytes | None:
    """The page as one file with the text inside, for phones that can't open the Mini App.

    The text is also written into the page as plain paragraphs, with `notice` above it: Telegram
    on iPhone shows an .html file in a preview that runs no JavaScript, and that preview would
    otherwise be an empty black page."""
    try:
        page = page_file.read_text(encoding="utf-8")
    except OSError:
        logger.warning("Teleprompter page %s is missing.", page_file)
        return None
    if DATA_SLOT not in page:
        return None
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    # Safe inside <script>: no "<", ">" or "&" can end the block early; JSON reads them back.
    blob = blob.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    filled = DATA_SLOT.replace("></script>", f">{blob}</script>")
    esc = lambda s: html_lib.escape(str(s), quote=False)  # noqa: E731
    paras = [f'<p class="hook">{esc(data["h"][0])}</p>'] if data.get("h") else []
    paras += [f"<p>{esc(line)}</p>" for line in str(data.get("b") or "").split("\n") if line.strip()]
    page = page.replace(TEXT_SLOT, '<div id="text">' + "".join(paras) + "</div>", 1)
    if notice:
        page = page.replace(NOJS_SLOT, f'<p id="nojs">{esc(notice)}</p>', 1)
    return page.replace(DATA_SLOT, filled, 1).encode("utf-8")


async def _http_get(url: str) -> str:
    import httpx  # the bot's own HTTP library; imported here so tests never need the network

    async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
        resp = await client.get(url, headers={"User-Agent": "editorbot-teleprompter-check"})
        resp.raise_for_status()
        return resp.text


class PageCheck:
    """Whether the Mini App page is live (has the teleprompter's marker). Cached: 30 min when it
    is, 5 min when it isn't, so the button shows up soon after Pages is switched on."""

    def __init__(self, url: str, fetch: Fetch | None = None, *, ok_ttl: float = 1800.0,
                 fail_ttl: float = 300.0, clock: Callable[[], float] = time.monotonic,
                 on_change: Callable[[bool, str], Awaitable[None]] | None = None) -> None:
        self.url = url
        self._fetch = fetch or _http_get
        self.ok_ttl, self.fail_ttl = ok_ttl, fail_ttl
        self._clock = clock
        self._ok: bool | None = None
        self._at = 0.0
        self._task: asyncio.Task | None = None
        self.last_error = ""
        self._on_change = on_change  # (live, error): told when the page goes down or comes back

    @property
    def known(self) -> bool | None:
        return self._ok

    async def _run(self) -> bool:
        try:
            ok = MARKER in await self._fetch(self.url)
            self.last_error = "" if ok else "no teleprompter page at this address"
        except Exception as exc:  # noqa: BLE001 - any failure means "not live now"
            ok = False
            self.last_error = f"{type(exc).__name__}: {exc}"[:200]
        changed = ok != self._ok
        first = self._ok is None
        if changed:
            logger.info("Teleprompter page %s: %s.", self.url, "live" if ok else f"not live ({self.last_error})")
        self._ok, self._at = ok, self._clock()
        if changed and self._on_change is not None and not (first and ok):
            try:
                await self._on_change(ok, self.last_error)
            except Exception:  # noqa: BLE001 - an alert must never break the check
                logger.debug("Teleprompter alert failed.", exc_info=True)
        return ok

    async def live(self, wait: float = 3.0) -> bool:
        if not self.url:
            return False
        if self._ok is not None and self._clock() - self._at < (self.ok_ttl if self._ok else self.fail_ttl):
            return self._ok
        if self._task is None or self._task.done():
            self._task = asyncio.ensure_future(self._run())
        try:
            return await asyncio.wait_for(asyncio.shield(self._task), wait)
        except asyncio.TimeoutError:
            return bool(self._ok)  # don't keep the user waiting; the check finishes in the background


class Teleprompter:
    """What the bot needs: the Mini App address for a text, or the .html file."""

    def __init__(self, settings: TeleprompterSettings, *, fetch: Fetch | None = None,
                 page_file: Path = PAGE_FILE, clock: Callable[[], float] = time.monotonic,
                 on_change: Callable[[bool, str], Awaitable[None]] | None = None) -> None:
        self.settings = settings
        self.page_file = page_file
        self.check = (PageCheck(settings.url, fetch, clock=clock, on_change=on_change)
                      if settings.url else None)
        # camera_bot.AppCamera.info_for: where this user's filmed video can be sent for editing.
        self.upload_for: Callable[[int], dict | None] | None = None
        # An inline button of the live app: Telegram signs who opened it, so no pass goes into the address.
        self.signed: Callable[[], bool] = lambda: False

    @property
    def enabled(self) -> bool:
        return self.settings.enabled

    async def url_for(self, data: Mapping, user_id: int | None = None) -> str | None:
        """The Mini App address, or None when the file should be used instead."""
        if not self.enabled or not self.settings.url:
            return None
        if self.settings.check and self.check is not None and not await self.check.live():
            return None
        url = webapp_url(self.settings.url, data, max_len=self.settings.max_url)
        info = self.upload_for(user_id) if url and user_id is not None and self.upload_for else None
        if info and self.signed():
            info = {**{k: v for k, v in info.items() if k != "k"}, "t": int(time.time())}
        if info:
            both = f"{url}&up={upload_part(info)}"
            if len(both) <= self.settings.max_url:
                return both
        return url

    def html(self, data: Mapping, notice: str = "") -> bytes | None:
        return standalone_html(data, self.page_file, notice)


def page_alert(url: str, live: bool, error: str) -> str:
    """The admins' message when the Mini App page goes down or comes back."""
    if live:
        return f"✅ Teleprompter sahifasi ishlayapti: {url}\nEndi /script ostida Mini App tugmasi chiqadi."
    return (f"⚠️ Teleprompter sahifasi ochilmayapti: {url}\n{error}\n\n"
            "Shu sababli bot teleprompterni .html fayl qilib yuboryapti, iPhone'da u aylanmaydi.\n"
            "GitHub'da repo → Settings → Pages → «Deploy from a branch», branch main, papka /docs → Save. "
            "Yoqilgach bir necha daqiqada o'zi tuzaladi.")
