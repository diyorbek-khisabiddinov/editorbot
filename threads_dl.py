"""Threads (threads.com / threads.net) video download.

yt-dlp has no Threads extractor, so the bot reads the post page itself: every public post page
carries its data as JSON in `<script type="application/json" data-sjs>` blocks, with the video
addresses in `video_versions`. The video file itself comes from Meta's CDN.

Short share links (`threads.com/share/<id>`) are opened first and their redirects followed, but
only while they stay on Threads' own sites; the video is only taken from Meta's CDN hosts. That
keeps a link from making the bot open some other address.

Blocking network code; `ThreadsFetcher.fetch` runs it in a worker thread.
"""

from __future__ import annotations

import html as html_lib
import http.cookiejar
import importlib.util
import json
import logging
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlsplit

logger = logging.getLogger(__name__)

THREADS_HOSTS = ("threads.com", "threads.net")
# Meta's CDN for Instagram/Threads media (scontent-xxx.cdninstagram.com, video-xxx.fbcdn.net).
MEDIA_HOSTS = ("cdninstagram.com", "fbcdn.net")
MAX_REDIRECTS = 5
MAX_PAGE_BYTES = 8 * 1048576

USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/131.0.0.0 Safari/537.36")
# Without the Sec-Fetch-* headers Threads answers with an empty page shell.
PAGE_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
}
MEDIA_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.threads.com/",
    "Sec-Fetch-Dest": "video",
    "Sec-Fetch-Mode": "no-cors",
    "Sec-Fetch-Site": "cross-site",
}

_POST_PATH = re.compile(r"^/@[\w.]+/post/([A-Za-z0-9_-]+)")
_T_PATH = re.compile(r"^/t/([A-Za-z0-9_-]+)")
_SJS = re.compile(r'<script\b[^>]*type="application/json"[^>]*\bdata-sjs\b[^>]*>(.*?)</script>', re.S)
_POST_LINK = re.compile(r'https?://(?:www\.)?threads\.(?:com|net)/@[\w.]+/post/[A-Za-z0-9_-]+')
_OG_VIDEO = re.compile(
    r'<meta\b[^>]*property="og:video(?::secure_url|:url)?"[^>]*content="([^"]+)"', re.I)


class ThreadsError(Exception):
    """`reason` is one of downloader's reasons (dl.e.<reason> messages)."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail[:300]}")
        self.reason = reason
        self.detail = detail


# --- addresses --------------------------------------------------------------------------------

def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def _on(host: str, domains: tuple[str, ...]) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def is_threads_url(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "https" and not parts.username and _on(_host(url), THREADS_HOSTS) \
        and parts.port in (None, 443)


def is_media_url(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "https" and not parts.username and _on(_host(url), MEDIA_HOSTS) \
        and parts.port in (None, 443)


def post_code(url: str) -> str | None:
    """The post's code from /@user/post/CODE or /t/CODE, else None (a share link, a profile)."""
    path = urlsplit(url).path
    m = _POST_PATH.match(path) or _T_PATH.match(path)
    return m.group(1) if m else None


def canonical_post_url(page_html: str) -> str | None:
    """A share page that isn't redirected names its post in a link (canonical, og:url)."""
    for m in _POST_LINK.finditer(page_html or ""):
        return m.group(0)
    return None


# --- the post's data --------------------------------------------------------------------------

@dataclass(frozen=True)
class ThreadsVideo:
    url: str
    width: int = 0
    height: int = 0
    duration: float = 0.0
    title: str = ""
    code: str = ""


def _json_blocks(page_html: str) -> Iterator[object]:
    for m in _SJS.finditer(page_html or ""):
        raw = m.group(1).strip()
        if "video_versions" not in raw and "thread_items" not in raw and '"code"' not in raw:
            continue
        try:
            yield json.loads(raw)
        except ValueError:
            continue


def _walk(node: object) -> Iterator[dict]:
    stack = [node]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            yield item
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(reversed(item))


def _is_post(d: dict) -> bool:
    return isinstance(d.get("code"), str) and (
        "video_versions" in d or "image_versions2" in d or "carousel_media" in d
        or "text_post_app_info" in d or "caption" in d)


def _best(versions: object) -> dict | None:
    if not isinstance(versions, list):
        return None
    good = [v for v in versions if isinstance(v, dict) and isinstance(v.get("url"), str) and v["url"]]
    if not good:
        return None
    return max(good, key=lambda v: (int(v.get("width") or 0) * int(v.get("height") or 0)))


def _post_video(post: dict) -> tuple[dict, dict] | None:
    """(the version to download, the media item it belongs to) for a post or its first video."""
    best = _best(post.get("video_versions"))
    if best is not None:
        return best, post
    for item in post.get("carousel_media") or []:
        if isinstance(item, dict):
            best = _best(item.get("video_versions"))
            if best is not None:
                return best, item
    return None


def _caption(post: dict) -> str:
    cap = post.get("caption")
    text = cap.get("text") if isinstance(cap, dict) else ""
    return (text or "").strip()[:200]


def find_video(page_html: str, code: str | None) -> ThreadsVideo:
    """The video of post `code` (or of the page's first post) in a Threads page. ThreadsError if none."""
    posts: list[dict] = []
    for block in _json_blocks(page_html):
        posts.extend(d for d in _walk(block) if _is_post(d))
    chosen: list[dict]
    if code:
        chosen = [p for p in posts if p.get("code") == code]
    else:
        chosen = posts[:1]
    for post in chosen:
        found = _post_video(post)
        if found is None:
            continue
        version, media = found
        if not is_media_url(version["url"]):
            raise ThreadsError("unsupported", "video is not on Meta's CDN: " + _host(version["url"]))
        return ThreadsVideo(
            url=version["url"],
            width=int(version.get("width") or media.get("original_width") or 0),
            height=int(version.get("height") or media.get("original_height") or 0),
            duration=float(media.get("video_duration") or 0.0),
            title=_caption(post),
            code=str(post.get("code") or ""),
        )
    if chosen:
        raise ThreadsError("no_video", "the post has no video (text or photos only)")
    # Some pages only carry the video in an og:video tag.
    for m in _OG_VIDEO.finditer(page_html or ""):
        url = html_lib.unescape(m.group(1))
        if is_media_url(url):
            return ThreadsVideo(url=url, code=code or "")
    if posts:
        raise ThreadsError("unavailable", "the post was not found on the page")
    raise ThreadsError("login", "the page has no post data (login wall or empty page)")


# --- HTTP -------------------------------------------------------------------------------------

@dataclass
class Page:
    status: int
    url: str
    location: str
    text: str


class Http:
    """The two requests Threads needs. Tests replace it with a fake."""

    def get_page(self, url: str, cookies: dict[str, str]) -> Page:  # one hop, no redirects
        raise NotImplementedError

    def download(self, url: str, dest: Path, max_bytes: int,
                 on_chunk: Callable[[int, int], None] | None = None) -> int:
        raise NotImplementedError


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        return None


class UrllibHttp(Http):
    """Standard library client: uses the bot's certificate setup (net_tls), so it also works on
    networks that inspect HTTPS, where curl_cffi's own certificate list fails."""

    def __init__(self, timeout: float = 25.0) -> None:
        self.timeout = timeout
        self._opener = urllib.request.build_opener(_NoRedirect())

    def get_page(self, url: str, cookies: dict[str, str]) -> Page:
        headers = dict(PAGE_HEADERS)
        if cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
        request = urllib.request.Request(url, headers=headers)
        try:
            with self._opener.open(request, timeout=self.timeout) as resp:
                body = resp.read(MAX_PAGE_BYTES)
                return Page(resp.status, resp.geturl(), "", body.decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            location = e.headers.get("Location", "") if e.headers else ""
            body = b""
            try:
                body = e.read(MAX_PAGE_BYTES)
            except Exception:  # noqa: BLE001 - only the status matters then
                pass
            return Page(e.code, url, location, body.decode("utf-8", "replace"))

    def download(self, url: str, dest: Path, max_bytes: int,
                 on_chunk: Callable[[int, int], None] | None = None) -> int:
        request = urllib.request.Request(url, headers=MEDIA_HEADERS)
        with self._opener.open(request, timeout=self.timeout) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            if total and total > max_bytes:
                raise ThreadsError("too_big", f"file is larger than max-filesize ({total} bytes)")
            return _copy(iter(lambda: resp.read(1 << 16), b""), dest, max_bytes, total, on_chunk)


class CurlHttp(Http):
    """curl_cffi, which looks like a real Chrome to the site (comes with yt-dlp[curl-cffi])."""

    def __init__(self, timeout: float = 25.0) -> None:
        from curl_cffi import requests as curl_requests  # type: ignore[import-not-found]

        self.timeout = timeout
        self._session = curl_requests.Session(impersonate="chrome")

    def get_page(self, url: str, cookies: dict[str, str]) -> Page:
        resp = self._session.get(url, headers=PAGE_HEADERS, cookies=cookies or None,
                                 allow_redirects=False, timeout=self.timeout)
        text = resp.content[:MAX_PAGE_BYTES].decode("utf-8", "replace")
        return Page(resp.status_code, url, resp.headers.get("location", "") or "", text)

    def download(self, url: str, dest: Path, max_bytes: int,
                 on_chunk: Callable[[int, int], None] | None = None) -> int:
        resp = self._session.get(url, headers=MEDIA_HEADERS, stream=True, allow_redirects=True,
                                 timeout=self.timeout)
        try:
            if resp.status_code >= 400:
                raise ThreadsError("unavailable" if resp.status_code in (403, 404, 410) else "network",
                                   f"video HTTP {resp.status_code}")
            if not is_media_url(str(resp.url)):
                raise ThreadsError("unsupported", "video moved off Meta's CDN")
            total = int(resp.headers.get("content-length") or 0)
            if total and total > max_bytes:
                raise ThreadsError("too_big", f"file is larger than max-filesize ({total} bytes)")
            return _copy(resp.iter_content(chunk_size=1 << 16), dest, max_bytes, total, on_chunk)
        finally:
            resp.close()


def _copy(chunks, dest: Path, max_bytes: int, total: int,  # type: ignore[no-untyped-def]
          on_chunk: Callable[[int, int], None] | None) -> int:
    done = 0
    with dest.open("wb") as fh:
        for chunk in chunks:
            if not chunk:
                continue
            done += len(chunk)
            if done > max_bytes:
                raise ThreadsError("too_big", "file is larger than max-filesize")
            fh.write(chunk)
            if on_chunk is not None:
                on_chunk(done, total)
    if done == 0:
        raise ThreadsError("no_video", "empty video file")
    return done


def default_clients(timeout: float = 25.0) -> list[Http]:
    """curl_cffi first (harder to block), then the standard library (bot's certificates)."""
    clients: list[Http] = []
    if importlib.util.find_spec("curl_cffi") is not None:
        try:
            clients.append(CurlHttp(timeout))
        except Exception as e:  # noqa: BLE001 - broken install: use the other one
            logger.warning("curl_cffi unusable for Threads: %s", e)
    clients.append(UrllibHttp(timeout))
    return clients


def load_cookies(path: Path | None) -> dict[str, str]:
    """name -> value of the Threads cookies in a Netscape cookies.txt."""
    if path is None:
        return {}
    jar = http.cookiejar.MozillaCookieJar()
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
        # MozillaCookieJar skips #HttpOnly_ lines; they are real cookies.
        tmp = path.with_name(path.name + ".threads.tmp")
        tmp.write_text(text.replace("#HttpOnly_", ""), encoding="utf-8")
        try:
            jar.load(str(tmp), ignore_discard=True, ignore_expires=True)
        finally:
            tmp.unlink(missing_ok=True)
    except (OSError, http.cookiejar.LoadError) as e:
        logger.warning("Threads cookies unreadable: %s", e)
        return {}
    return {c.name: c.value or "" for c in jar if _on(c.domain.lstrip(".").lower(), THREADS_HOSTS)}


# --- the whole fetch --------------------------------------------------------------------------

def _classify_exception(e: Exception) -> ThreadsError:
    if isinstance(e, ThreadsError):
        return e
    text = f"{type(e).__name__}: {e}"
    low = text.lower()
    if "certificate" in low or "ssl" in low:
        return ThreadsError("network", text)
    if "timed out" in low or "timeout" in low:
        return ThreadsError("timeout", text)
    return ThreadsError("network", text)


def open_post(http: Http, url: str, cookies: dict[str, str]) -> tuple[str, Page]:
    """Follow redirects while they stay on Threads; returns (final url, page)."""
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        if not is_threads_url(current):
            if "login" in urlsplit(current).path.lower():
                raise ThreadsError("login", "Threads asks to log in")
            raise ThreadsError("unsupported", "link leads off Threads: " + _host(current))
        page = http.get_page(current, cookies)
        if page.status in (301, 302, 303, 307, 308) and page.location:
            current = urljoin(current, page.location)
            path = urlsplit(current).path
            if path.startswith(("/login", "/accounts/login")):
                raise ThreadsError("login", "Threads asks to log in")
            continue
        if page.status in (404, 410):
            raise ThreadsError("unavailable", f"HTTP {page.status}")
        if page.status == 429:
            raise ThreadsError("rate_limited", "HTTP 429")
        if page.status >= 500:
            raise ThreadsError("network", f"HTTP {page.status}")
        if page.status >= 400:
            raise ThreadsError("login", f"HTTP {page.status}")
        return current, page
    raise ThreadsError("unavailable", "too many redirects")


def fetch_video(http: Http, url: str, dest: Path, max_bytes: int, cookies: dict[str, str],
                on_chunk: Callable[[int, int], None] | None = None) -> ThreadsVideo:
    """Open the link (share links too), find the post's video, download it to `dest`."""
    final, page = open_post(http, url, cookies)
    code = post_code(final)
    if code is None:
        # A share page that wasn't redirected: its data, or a link to the post, is on the page.
        try:
            video = find_video(page.text, None)
        except ThreadsError:
            target = canonical_post_url(page.text)
            if not target:
                raise ThreadsError("unsupported", "no Threads post behind this link") from None
            final, page = open_post(http, target, cookies)
            code = post_code(final)
            video = find_video(page.text, code)
    else:
        video = find_video(page.text, code)
    http.download(video.url, dest, max_bytes, on_chunk)
    return video


def fetch_with_fallback(clients: list[Http], url: str, dest: Path, max_bytes: int,
                        cookie_sets: list[dict[str, str]],
                        on_chunk: Callable[[int, int], None] | None = None) -> tuple[ThreadsVideo, str]:
    """Each client, without and then with cookies, until one works. Returns (video, attempt name)."""
    last = ThreadsError("other", "no client")
    final_reasons = {"unavailable", "no_video", "too_big", "unsupported", "private"}
    for client in clients:
        for i, cookies in enumerate(cookie_sets):
            name = ("cookies" if i else "plain") + ("" if isinstance(client, UrllibHttp) else "+chrome")
            started = time.monotonic()
            try:
                video = fetch_video(client, url, dest, max_bytes, cookies, on_chunk)
                logger.info("Threads link downloaded (%s, %.1f s).", name, time.monotonic() - started)
                return video, name
            except Exception as e:  # noqa: BLE001 - grouped into a reason below
                last = _classify_exception(e)
                logger.warning("Threads try %s failed: %s", name, last)
                with_suppress_unlink(dest)
                if last.reason in final_reasons:
                    raise last from None
                if last.reason != "login":
                    break  # cookies won't fix a network problem: try the other client
    raise last


def with_suppress_unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass

