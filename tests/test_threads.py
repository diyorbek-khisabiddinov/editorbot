"""Threads links: yt-dlp can't open them, so the bot reads the post page itself (threads_dl.py)."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import threads_dl
from downloader import LinkDownloader, LinkError, LinkSettings, find_link
from threads_dl import Http, Page, ThreadsError

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
CDN = "https://scontent-arn2-1.cdninstagram.com/o1/v/t16/f2/m69/clip.mp4?efg=abc&oh=1"
CDN_SMALL = "https://scontent-arn2-1.cdninstagram.com/o1/v/t16/f2/m69/small.mp4?oh=2"


def post(code: str, *, videos: list | None = None, carousel: list | None = None,
         text: str = "Кезінде димда осы әннің") -> dict:
    p: dict = {"code": code, "caption": {"text": text}, "user": {"username": "nazeka.st"},
               "image_versions2": {"candidates": [{"url": "https://scontent.cdninstagram.com/i.jpg"}]},
               "video_versions": videos, "original_width": 720, "original_height": 1280}
    if videos:
        p["video_duration"] = 12.5
    if carousel is not None:
        p["carousel_media"] = carousel
    return p


def page(*posts: dict, extra: str = "") -> str:
    """A Threads page as the site sends it: the data sits in data-sjs JSON scripts."""
    data = {"require": [["ScheduledServerJS", "handle", None, [{"__bbox": {"require": [[
        "RelayPrefetchedStreamCache", "next", [], ["adp_BarcelonaPostPage", {"__bbox": {
            "complete": True, "result": {"data": {"data": {"edges": [{"node": {
                "thread_items": [{"post": p} for p in posts]}}]}}}}}]]]}}]]]}
    return ("<html><head><meta property=\"og:title\" content=\"x\"></head><body>"
            '<script type="application/json" data-content-len="10" data-sjs>{"other":1}</script>'
            f'<script type="application/json" data-content-len="99" data-sjs>{json.dumps(data)}</script>'
            f"{extra}</body></html>")


VIDEOS = [{"type": 101, "url": CDN_SMALL, "width": 360, "height": 640},
          {"type": 102, "url": CDN, "width": 720, "height": 1280}]


class FakeHttp(Http):
    def __init__(self, pages: dict[str, Page], body: bytes = b"\0" * 1000,
                 login_without_cookies: bool = False) -> None:
        self.pages = pages
        self.body = body
        self.login_without_cookies = login_without_cookies
        self.opened: list[str] = []
        self.downloaded: list[str] = []

    def get_page(self, url: str, cookies: dict[str, str]) -> Page:
        self.opened.append(url)
        if self.login_without_cookies and not cookies:
            return Page(200, url, "", "<html><body>Log in</body></html>")
        return self.pages.get(url) or Page(404, url, "", "")

    def download(self, url, dest, max_bytes, on_chunk=None):  # noqa: ANN001
        self.downloaded.append(url)
        return threads_dl._copy([self.body[:500], self.body[500:]], dest, max_bytes,
                                len(self.body), on_chunk)


POST_URL = "https://www.threads.com/@nazeka.st/post/DSabc123"
SHARE_URL = "https://www.threads.com/share/EeAIF16zd"


class AddressTests(unittest.TestCase):
    def test_share_link_is_threads(self) -> None:
        found = find_link("https://www.threads.com/share/EeAIF16zd")
        self.assertEqual(found.platform, "threads")
        self.assertEqual(find_link("threads.net/@a/post/X1").platform, "threads")

    def test_post_code(self) -> None:
        self.assertEqual(threads_dl.post_code(POST_URL), "DSabc123")
        self.assertEqual(threads_dl.post_code("https://www.threads.com/@a.b/post/X_1-2/media"), "X_1-2")
        self.assertEqual(threads_dl.post_code("https://www.threads.net/t/CuXyz"), "CuXyz")
        self.assertIsNone(threads_dl.post_code(SHARE_URL))
        self.assertIsNone(threads_dl.post_code("https://www.threads.com/@someone"))

    def test_hosts(self) -> None:
        self.assertTrue(threads_dl.is_threads_url("https://threads.net/@a/post/1"))
        self.assertFalse(threads_dl.is_threads_url("http://www.threads.com/@a/post/1"))
        self.assertFalse(threads_dl.is_threads_url("https://threads.com.evil.example/x"))
        self.assertTrue(threads_dl.is_media_url(CDN))
        self.assertTrue(threads_dl.is_media_url("https://video-arn2-1.xx.fbcdn.net/v/a.mp4"))
        self.assertFalse(threads_dl.is_media_url("https://cdninstagram.com.evil.example/a.mp4"))
        self.assertFalse(threads_dl.is_media_url("https://192.168.1.1/a.mp4"))


class PageTests(unittest.TestCase):
    def test_best_version_of_the_right_post(self) -> None:
        html = page(post("Other1", videos=[{"url": CDN_SMALL, "width": 100, "height": 100}]),
                    post("DSabc123", videos=VIDEOS))
        v = threads_dl.find_video(html, "DSabc123")
        self.assertEqual((v.url, v.width, v.height, v.duration), (CDN, 720, 1280, 12.5))
        self.assertTrue(v.title.startswith("Кезінде"))

    def test_carousel_video(self) -> None:
        html = page(post("C1", carousel=[{"image_versions2": {}},
                                         {"video_versions": VIDEOS, "video_duration": 3}]))
        v = threads_dl.find_video(html, "C1")
        self.assertEqual((v.url, v.duration), (CDN, 3.0))

    def test_text_or_photo_post(self) -> None:
        with self.assertRaises(ThreadsError) as ctx:
            threads_dl.find_video(page(post("T1")), "T1")
        self.assertEqual(ctx.exception.reason, "no_video")

    def test_empty_shell_or_login_wall(self) -> None:
        with self.assertRaises(ThreadsError) as ctx:
            threads_dl.find_video("<html><body>Log in to Threads</body></html>", "X")
        self.assertEqual(ctx.exception.reason, "login")

    def test_video_off_meta_cdn_refused(self) -> None:
        html = page(post("E1", videos=[{"url": "https://192.168.0.1/a.mp4"}]))
        with self.assertRaises(ThreadsError) as ctx:
            threads_dl.find_video(html, "E1")
        self.assertEqual(ctx.exception.reason, "unsupported")

    def test_og_video_fallback(self) -> None:
        html = f'<html><meta property="og:video" content="{CDN.replace("&", "&amp;")}"></html>'
        self.assertEqual(threads_dl.find_video(html, "Z").url, CDN)


class FetchTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dest = Path(self._tmp.name) / "v.mp4"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_share_link_redirect(self) -> None:
        http = FakeHttp({
            SHARE_URL: Page(302, SHARE_URL, POST_URL + "?xmt=AQF", ""),
            POST_URL + "?xmt=AQF": Page(200, POST_URL, "", page(post("DSabc123", videos=VIDEOS))),
        })
        v = threads_dl.fetch_video(http, SHARE_URL, self.dest, 10_000, {})
        self.assertEqual(v.code, "DSabc123")
        self.assertEqual(http.downloaded, [CDN])
        self.assertEqual(self.dest.stat().st_size, 1000)

    def test_share_page_without_redirect(self) -> None:
        canonical = f'<link rel="canonical" href="{POST_URL}">'
        http = FakeHttp({
            SHARE_URL: Page(200, SHARE_URL, "", f"<html>{canonical}</html>"),
            POST_URL: Page(200, POST_URL, "", page(post("DSabc123", videos=VIDEOS))),
        })
        threads_dl.fetch_video(http, SHARE_URL, self.dest, 10_000, {})
        self.assertEqual(http.opened, [SHARE_URL, POST_URL])

    def test_share_page_with_data(self) -> None:
        http = FakeHttp({SHARE_URL: Page(200, SHARE_URL, "", page(post("DSabc123", videos=VIDEOS)))})
        self.assertEqual(threads_dl.fetch_video(http, SHARE_URL, self.dest, 10_000, {}).code, "DSabc123")

    def test_redirect_off_threads_refused(self) -> None:
        http = FakeHttp({SHARE_URL: Page(302, SHARE_URL, "http://192.168.1.1/admin", "")})
        with self.assertRaises(ThreadsError) as ctx:
            threads_dl.fetch_video(http, SHARE_URL, self.dest, 10_000, {})
        self.assertEqual(ctx.exception.reason, "unsupported")
        self.assertEqual(http.opened, [SHARE_URL])

    def test_login_redirect(self) -> None:
        http = FakeHttp({POST_URL: Page(302, POST_URL, "/login?next=%2F", "")})
        with self.assertRaises(ThreadsError) as ctx:
            threads_dl.fetch_video(http, POST_URL, self.dest, 10_000, {})
        self.assertEqual(ctx.exception.reason, "login")

    def test_deleted_post(self) -> None:
        with self.assertRaises(ThreadsError) as ctx:
            threads_dl.fetch_video(FakeHttp({}), POST_URL, self.dest, 10_000, {})
        self.assertEqual(ctx.exception.reason, "unavailable")

    def test_size_cap(self) -> None:
        http = FakeHttp({POST_URL: Page(200, POST_URL, "", page(post("DSabc123", videos=VIDEOS)))})
        with self.assertRaises(ThreadsError) as ctx:
            threads_dl.fetch_video(http, POST_URL, self.dest, 600, {})
        self.assertEqual(ctx.exception.reason, "too_big")

    def test_cookies_tried_after_login_wall(self) -> None:
        http = FakeHttp({POST_URL: Page(200, POST_URL, "", page(post("DSabc123", videos=VIDEOS)))},
                        login_without_cookies=True)
        _, attempt = threads_dl.fetch_with_fallback([http], POST_URL, self.dest, 10_000,
                                                    [{}, {"sessionid": "s"}])
        self.assertEqual(attempt, "cookies+chrome")
        self.assertEqual(len(http.opened), 2)

    def test_final_reason_stops(self) -> None:
        a, b = FakeHttp({}), FakeHttp({})
        with self.assertRaises(ThreadsError):
            threads_dl.fetch_with_fallback([a, b], POST_URL, self.dest, 10_000, [{}, {"s": "1"}])
        self.assertEqual((len(a.opened), len(b.opened)), (1, 0))

    def test_cookies_file(self) -> None:
        path = Path(self._tmp.name) / "threads.txt"
        path.write_text("# Netscape HTTP Cookie File\n"
                        "#HttpOnly_.threads.com\tTRUE\t/\tTRUE\t2000000000\tsessionid\tabc\n"
                        ".threads.com\tTRUE\t/\tTRUE\t2000000000\tcsrftoken\tdef\n"
                        ".example.com\tTRUE\t/\tTRUE\t2000000000\tother\tx\n", encoding="utf-8")
        self.assertEqual(threads_dl.load_cookies(path), {"sessionid": "abc", "csrftoken": "def"})
        self.assertEqual(threads_dl.load_cookies(None), {})


@unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg + ffprobe")
class DownloaderThreadsTests(unittest.TestCase):
    """The whole link path: no yt-dlp call, the file from the page, then the usual size check."""

    def test_fetch_threads_link(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "clip.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=320x568:d=1:r=15",
                            "-f", "lavfi", "-i", "sine=d=1", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                            "-c:a", "aac", "-shortest", str(clip)], check=True)
            http = FakeHttp({SHARE_URL: Page(302, SHARE_URL, POST_URL, ""),
                             POST_URL: Page(200, POST_URL, "", page(post("DSabc123", videos=VIDEOS)))},
                            body=clip.read_bytes())
            called: list[list[str]] = []

            async def runner(cmd, timeout):  # noqa: ANN001 - ffprobe/ffmpeg only, never yt-dlp
                called.append(cmd)
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
                return proc.returncode, proc.stdout, proc.stderr

            d = LinkDownloader(LinkSettings(), tmp_dir=Path(tmp), max_upload_bytes=48 * 1048576,
                               runner=runner)
            d.threads_clients = lambda: [http]
            seen: list[float] = []

            async def on_progress(pct: float) -> None:
                seen.append(pct)

            async def go():  # noqa: ANN202
                result = await d.fetch(SHARE_URL, "threads", on_progress=on_progress)
                await asyncio.sleep(0)
                return result

            result = asyncio.run(go())
            self.assertEqual(result.platform, "threads")
            self.assertEqual((result.width, result.height), (320, 568))
            self.assertFalse(result.compressed)
            self.assertTrue(result.title.startswith("Кезінде"))
            self.assertFalse(any("yt_dlp" in " ".join(c) or "yt-dlp" in " ".join(c) for c in called))
            self.assertTrue(seen and seen[-1] == 100.0)

    def test_threads_error_reason(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            http = FakeHttp({POST_URL: Page(200, POST_URL, "", page(post("DSabc123")))})
            d = LinkDownloader(LinkSettings(), tmp_dir=Path(tmp), max_upload_bytes=48 * 1048576)
            d.threads_clients = lambda: [http]
            with self.assertRaises(LinkError) as ctx:
                asyncio.run(d.fetch(POST_URL, "threads"))
            self.assertEqual(ctx.exception.reason, "no_video")
            self.assertEqual(list(Path(tmp).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
