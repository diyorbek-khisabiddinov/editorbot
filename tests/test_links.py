"""Tests for downloading videos from links (downloader.py, link_bot.py). No network: a fake yt-dlp."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import net_tls
from downloader import (
    FINAL_REASONS,
    PLATFORMS,
    RETRY_REASONS,
    Attempt,
    LinkDownloader,
    LinkError,
    LinkSettings,
    Probe,
    build_command,
    classify_error,
    cleanup,
    cleanup_stale_link_dirs,
    find_link,
    normalize_url,
    parse_link_settings,
    plan_attempts,
    plan_encode,
    platform_of,
    version_age_days,
)
from i18n import LANGS, t

FAKE = str(Path(__file__).with_name("fake_ytdlp.py"))
HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def run(coro):
    return asyncio.run(coro)


class FindLinkTests(unittest.TestCase):
    def test_supported_links(self) -> None:
        cases = {
            "https://www.instagram.com/reel/C2gEpnJMC9M/?igsh=abc123": "instagram",
            "Qara buni https://vm.tiktok.com/ZMabc123/ zo'r": "tiktok",
            "https://www.tiktok.com/@user/video/7106594312292453675?is_from_webapp=1": "tiktok",
            "https://youtube.com/shorts/abcDEF12345?si=xyz": "youtube",
            "https://youtu.be/abcDEF12345": "youtube",
            "https://x.com/user/status/123456": "twitter",
            "https://fb.watch/abc/": "facebook",
            "instagram.com/reel/C2gEpnJMC9M": "instagram",
            "www.tiktok.com/@a/video/1": "tiktok",
            "https://pin.it/abc": "pinterest",
        }
        for text, platform in cases.items():
            with self.subTest(text=text):
                found = find_link(text)
                self.assertEqual(found.platform, platform)
                self.assertTrue(found.url.startswith("https://"))

    def test_tracking_parameters_dropped_and_punctuation_trimmed(self) -> None:
        found = find_link("(https://www.instagram.com/reel/C2g/?igsh=abc&utm_source=ig_web).")
        self.assertEqual(found.url, "https://www.instagram.com/reel/C2g/")
        self.assertEqual(
            normalize_url("https://www.youtube.com/watch?v=abc&si=zzz&t=10#frag"),
            "https://www.youtube.com/watch?v=abc&t=10",
        )

    def test_unsupported_or_unsafe(self) -> None:
        for text in (
            "https://example.com/video.mp4",
            "https://instagram.com.evil.com/reel/1",
            "https://user:pass@instagram.com/reel/1",
            "https://instagram.com:8080/reel/1",
            "http://192.168.1.1/admin",
            "ftp://instagram.com/reel/1",
        ):
            with self.subTest(text=text):
                found = find_link(text)
                self.assertIsNone(found.url)
                self.assertTrue(found.any_url)

    def test_plain_text_is_not_a_link(self) -> None:
        for text in ("salom", "Salom.Qalaysan", "narxi 1.5 ming", "pochtam: diyor@gmail.com", ""):
            with self.subTest(text=text):
                self.assertFalse(find_link(text).any_url)

    def test_platform_of(self) -> None:
        self.assertEqual(platform_of("https://m.vk.com/clip-1_2"), "vk")
        self.assertIsNone(platform_of("javascript:alert(1)"))
        self.assertIsNone(platform_of("https://notinstagram.com/reel/1"))


class ErrorTests(unittest.TestCase):
    def test_classify(self) -> None:
        cases = {
            "ERROR: [Instagram] x: Requested content is not available, rate-limit reached or login required": "login",
            "ERROR: [youtube] x: Sign in to confirm you're not a bot": "login",
            "ERROR: [Instagram] x: This account is private": "private",
            "ERROR: [TikTok] x: HTTP Error 429: Too Many Requests": "rate_limited",
            "ERROR: [youtube] x: Video unavailable": "unavailable",
            "ERROR: [Instagram] x: There is no video in this post": "no_video",
            "ERROR: Unsupported URL: https://www.instagram.com/": "unsupported",
            "ERROR: [TikTok] x: Unable to download webpage: The read operation timed out": "network",
            "ERROR: x: File is larger than max-filesize (500 bytes > 400 bytes). Aborting.": "too_big",
            "ERROR: [youtube] x: This live event will begin in 3 hours": "live",
            "ERROR: something strange": "other",
            "": "other",
        }
        for text, reason in cases.items():
            with self.subTest(text=text):
                self.assertEqual(classify_error(text), reason)

    def test_warnings_do_not_decide(self) -> None:
        err = "WARNING: [Instagram] cookies are old\nERROR: [Instagram] x: Video unavailable"
        self.assertEqual(classify_error(err), "unavailable")

    def test_every_reason_has_a_message_in_every_language(self) -> None:
        for reason in FINAL_REASONS | RETRY_REASONS:
            for lang in LANGS:
                with self.subTest(reason=reason, lang=lang):
                    text = t(lang, f"dl.e.{reason}", platform="Instagram", sites="X", max_dur="10:00")
                    self.assertTrue(text)
                    self.assertNotIn("{", text)

    def test_all_link_texts_format(self) -> None:
        for key in ("dl.working", "dl.compress", "dl.btn_edit", "dl.busy", "dl.queue_full", "dl.off"):
            for lang in LANGS:
                self.assertNotIn("{", t(lang, key))
        for lang in LANGS:
            self.assertIn("3", t(lang, "dl.queued", n=3))
            self.assertIn("15", t(lang, "dl.hourly", limit=15, wait=4))
            self.assertIn("TikTok", t(lang, "dl.caption", platform="TikTok"))
            self.assertIn("TikTok", t(lang, "dl.unsupported", sites="TikTok"))


class CommandTests(unittest.TestCase):
    def test_attempt_order(self) -> None:
        s = LinkSettings()
        self.assertEqual([a.name for a in plan_attempts("instagram", s, impersonate=False)], ["plain"])
        self.assertEqual([a.name for a in plan_attempts("tiktok", s, True)], ["plain", "impersonate"])
        with tempfile.NamedTemporaryFile(suffix=".txt", delete=False) as f:
            f.write(b"# Netscape HTTP Cookie File\n")
            cookies = Path(f.name)
        try:
            s2 = LinkSettings(cookies_files={"instagram": cookies})
            self.assertEqual([a.name for a in plan_attempts("instagram", s2, True)],
                             ["plain", "cookies", "impersonate"])
            # cookies for Instagram are never sent to TikTok
            self.assertEqual([a.name for a in plan_attempts("tiktok", s2, False)], ["plain"])
            s3 = LinkSettings(cookies_from_browser="firefox")
            self.assertEqual([a.name for a in plan_attempts("instagram", s3, False)], ["plain", "browser"])
        finally:
            cookies.unlink()

    def test_missing_cookie_file_is_ignored(self) -> None:
        s = LinkSettings(cookies_file=Path("/nonexistent/cookies.txt"))
        self.assertIsNone(s.cookies_for("instagram"))

    def test_build_command(self) -> None:
        s = LinkSettings(max_duration_sec=300, max_download_mb=200, proxy="socks5://127.0.0.1:1080")
        cmd = build_command("https://www.tiktok.com/@a/video/1", Path("/tmp/x"), s,
                            Attempt("cookies", cookies=Path("/c.txt"), impersonate=True), "/opt/ff/ffmpeg")
        self.assertEqual(cmd[-2:], ["--", "https://www.tiktok.com/@a/video/1"])
        joined = " ".join(cmd)
        self.assertIn("--use-extractors default,-generic", joined)
        self.assertIn("--ignore-config", joined)
        self.assertIn("duration <=? 300", joined)
        self.assertIn("--max-filesize 200M", joined)
        self.assertIn(f"--cookies {Path('/c.txt')}", joined)  # a backslash path on Windows
        self.assertIn("--impersonate chrome", joined)
        self.assertIn("--ffmpeg-location /opt/ff/ffmpeg", joined)
        self.assertIn("--proxy socks5://127.0.0.1:1080", joined)
        self.assertEqual(cmd[:3], [sys.executable, str(Path(net_tls.__file__).resolve()), "yt_dlp"])

    def test_settings_from_env(self) -> None:
        env = {
            "LINK_DOWNLOADS": "1", "LINK_MAX_DURATION_SEC": "900", "LINK_CONCURRENCY": "2",
            "LINK_USER_HOURLY_LIMIT": "5", "INSTAGRAM_COOKIES_FILE": "~/ig.txt",
            "YTDLP_COOKIES_FROM_BROWSER": "firefox", "YTDLP_AUTO_UPDATE": "1", "YTDLP_BIN": "C:/yt-dlp.exe",
        }
        s = parse_link_settings(env)
        self.assertTrue(s.enabled and s.auto_update)
        self.assertEqual((s.max_duration_sec, s.concurrency, s.user_hourly_limit), (900, 2, 5))
        self.assertEqual(s.cookies_files["instagram"], Path("~/ig.txt").expanduser())
        self.assertEqual(s.command, ("C:/yt-dlp.exe",))
        self.assertFalse(parse_link_settings({"LINK_DOWNLOADS": "0"}).enabled)
        self.assertEqual(parse_link_settings({}).concurrency, 1)

    def test_version_age(self) -> None:
        self.assertEqual(version_age_days("2026.12.12", date(2026, 12, 16)), 4)
        self.assertEqual(version_age_days("2026.10.01.232659", date(2026, 12, 1)), 61)
        self.assertIsNone(version_age_days("garbage"))
        self.assertIsNone(version_age_days(None))


class EncodePlanTests(unittest.TestCase):
    MB = 1024 * 1024

    def probe(self, **kw) -> Probe:
        base = dict(vcodec="h264", acodec="aac", width=1080, height=1920, duration=30.0,
                    size=10 * self.MB, container="mov,mp4,m4a,3gp,3g2,mj2")
        base.update(kw)
        return Probe(**base)

    def test_send_as_is(self) -> None:
        self.assertEqual(plan_encode(self.probe(), 48 * self.MB).action, "send")

    def test_remux_when_not_mp4(self) -> None:
        self.assertEqual(plan_encode(self.probe(container="matroska,webm"), 48 * self.MB).action, "remux")

    def test_encode_when_codec_not_playable(self) -> None:
        plan = plan_encode(self.probe(vcodec="vp9", acodec="opus"), 48 * self.MB)
        self.assertEqual(plan.action, "encode")

    def test_encode_to_fit(self) -> None:
        plan = plan_encode(self.probe(size=120 * self.MB, duration=300), 48 * self.MB)
        self.assertEqual(plan.action, "encode")
        total = (plan.video_kbps + plan.audio_kbps) * 300 * 1000 / 8
        self.assertLess(total, 48 * self.MB)
        self.assertEqual(plan.max_short_side, 720)

    def test_too_big_even_compressed(self) -> None:
        plan = plan_encode(self.probe(size=900 * self.MB, duration=3 * 3600), 48 * self.MB)
        self.assertEqual(plan.action, "too_big")


class QueueTests(unittest.TestCase):
    def make(self, **kw) -> LinkDownloader:
        self.now = 1000.0
        self.cmds: list[list[str]] = []

        async def runner(cmd: list[str], timeout: float):
            # Never the real yt-dlp or pip: an auto-update here would reach the internet
            # and upgrade the bot's own Python (it made /update's test run hang on a slow network).
            self.cmds.append(list(cmd))
            return (0, "2026.12.20\n", "") if "--version" in cmd else (0, "Successfully installed yt-dlp", "")

        d = LinkDownloader(LinkSettings(**kw), tmp_dir=Path(tempfile.gettempdir()), max_upload_bytes=1,
                           clock=lambda: self.now, runner=runner)
        d.version, d.version_checked = "2026.12.12", True
        return d

    def test_one_active_per_user_and_hourly_limit(self) -> None:
        d = self.make(user_hourly_limit=2)
        self.assertTrue(d.admit(1).allowed)
        self.assertEqual(d.admit(1).reason, "user_busy")
        d.release(1)
        self.assertTrue(d.admit(1).allowed)
        d.release(1)
        refused = d.admit(1)
        self.assertEqual(refused.reason, "hourly")
        self.assertGreater(refused.retry_after_sec, 0)
        self.now += 3601
        self.assertTrue(d.admit(1).allowed)

    def test_unlimited_users_skip_user_limits(self) -> None:
        d = self.make(user_hourly_limit=1)
        for _ in range(3):
            self.assertTrue(d.admit(7, unlimited=True).allowed)

    def test_queue_full_and_positions(self) -> None:
        d = self.make(max_pending=3)
        self.assertEqual(d.admit(1).position, 0)
        self.assertEqual(d.admit(2).position, 1)
        self.assertEqual(d.admit(3).position, 2)
        self.assertEqual(d.admit(4).reason, "queue_full")
        d.release(1)
        self.assertTrue(d.admit(4).allowed)
        self.assertEqual(d.pending, 3)

    def test_off_when_ytdlp_missing(self) -> None:
        d = self.make()
        d.version = None
        self.assertFalse(d.available)
        self.assertEqual(d.admit(1).reason, "off")
        self.assertIn("/ytdlp update", d.version_problem())

    def starting(self, answers: list[tuple[int, str, str]], **kw) -> LinkDownloader:
        """Before the first check; `answers` are what `yt-dlp --version` says, one after another."""
        d = self.make(**kw)
        d.version, d.version_checked = None, False
        fallback = d.run

        async def runner(cmd: list[str], timeout: float):
            self.cmds.append(list(cmd))
            return answers.pop(0) if "--version" in cmd else await fallback(cmd, timeout)

        d.run = runner
        return d

    def test_slow_start_is_not_missing(self) -> None:
        """A PC that was just switched on answers late: no alarm, no pip, links stay on."""
        d = self.starting([(-9, "", ""), (0, "2026.12.20\n", "")])
        self.assertIsNone(run(d.make_ready()))
        self.assertEqual(d.version, "2026.12.20")
        self.assertFalse(any("pip" in cmd for cmd in self.cmds))
        d = self.starting([(-9, "", "")] * 3)
        self.assertIsNone(run(d.make_ready()))
        self.assertTrue(d.available)
        self.assertFalse(any("pip" in cmd for cmd in self.cmds))

    def test_missing_one_is_installed_by_itself(self) -> None:
        missing = (1, "", "No module named yt_dlp")
        d = self.starting([missing, (0, "2026.12.20\n", "")])
        self.assertIsNone(run(d.make_ready()))
        self.assertTrue(d.available)
        self.assertTrue(any("pip" in cmd for cmd in self.cmds))
        d = self.starting([missing, missing])
        self.assertIn("/ytdlp update", run(d.make_ready()))
        self.assertFalse(d.available)
        d = self.starting([missing], auto_update=False)  # the owner doesn't want pip: only say it
        self.assertIn("No module named yt_dlp", run(d.make_ready()))
        self.assertFalse(any("pip" in cmd for cmd in self.cmds))

    def test_old_version_warning(self) -> None:
        d = self.make(max_age_days=30)
        d.version = "2020.01.01"
        self.assertIn("eskirgan", d.version_problem())
        d.version = date.today().strftime("%Y.%m.%d")
        self.assertIsNone(d.version_problem())

    def test_cache(self) -> None:
        d = self.make(cache_hours=1)
        d.remember("u", "FILEID", 12.0, 3000)
        self.assertEqual(d.cached("u").file_id, "FILEID")
        self.now += 3700
        self.assertIsNone(d.cached("u"))

    def test_admins_told_once_when_a_site_keeps_failing(self) -> None:
        sent: list[str] = []

        async def notify(text: str, parse_mode=None) -> None:  # noqa: ANN001
            sent.append(text)

        d = self.make()
        d.notify = notify
        for _ in range(5):
            run(d.record_failure("instagram", "login", "ERROR: login required"))
        self.assertEqual(len(sent), 1)
        self.assertIn("/cookies", sent[0])
        pip = [c for c in self.cmds if "pip" in c]
        self.assertEqual(len(pip), 1)  # the auto-update ran once, through the runner
        self.assertIn("Avto-yangilash: ✅", sent[0])
        for _ in range(3):
            run(d.record_failure("tiktok", "private"))
        self.assertEqual(len(sent), 1)  # a private video is not a problem of the bot
        self.assertIn("Oxirgi xatolar", "\n".join(d.status_lines()))


@unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg + ffprobe")
class FakeYtDlpTests(unittest.TestCase):
    """End to end through the real subprocess runner, with tests/fake_ytdlp.py in yt-dlp's place."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.log = self.tmp / "calls.log"
        self.env = mock.patch.dict(os.environ, {"FAKE_YTDLP_LOG": str(self.log)})
        self.env.start()

    def tearDown(self) -> None:
        self.env.stop()
        self._tmp.cleanup()

    def downloader(self, max_upload_bytes: int = 48 * 1024 * 1024, **kw) -> LinkDownloader:
        settings = LinkSettings(ytdlp_cmd=(sys.executable, FAKE), **kw)
        return LinkDownloader(settings, tmp_dir=self.tmp, max_upload_bytes=max_upload_bytes)

    def calls(self) -> list[list[str]]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def fetch(self, d: LinkDownloader, platform: str = "tiktok", **env: str):
        stages: list[str] = []

        async def on_stage(stage: str) -> None:
            stages.append(stage)

        with mock.patch.dict(os.environ, {f"FAKE_YTDLP_{k.upper()}": v for k, v in env.items()}):
            result = run(d.fetch("https://www.tiktok.com/@a/video/1", platform, on_stage))
        return result, stages

    def test_version_check(self) -> None:
        d = self.downloader()
        self.assertEqual(run(d.check_version()), "2026.12.12")
        self.assertTrue(d.available)

    def test_h264_sent_as_is(self) -> None:
        result, stages = self.fetch(self.downloader(), mode="ok")
        try:
            self.assertEqual(result.path.suffix, ".mp4")
            self.assertFalse(result.compressed)
            self.assertEqual((result.width, result.height), (320, 240))
            self.assertAlmostEqual(result.duration, 3.0, delta=0.3)
            self.assertEqual(stages, ["download"])
            self.assertEqual(len(self.calls()), 1)
        finally:
            cleanup(result.workdir)
        self.assertFalse(result.workdir.exists())

    def test_vp9_reencoded_for_telegram(self) -> None:
        d = self.downloader()
        result, stages = self.fetch(d, mode="vp9")
        try:
            probe = run(d.probe(result.path))
            self.assertEqual(probe.vcodec, "h264")
            self.assertEqual(probe.acodec, "aac")
            self.assertIn("convert", stages)  # small file: only the format changes (🔄), not "🗜"
            self.assertNotIn("compress", stages)
        finally:
            cleanup(result.workdir)

    def test_too_big_is_compressed_to_fit(self) -> None:
        limit = 400 * 1024
        d = self.downloader(max_upload_bytes=limit)
        result, stages = self.fetch(d, mode="ok", seconds="6", size="1280x720")
        try:
            self.assertTrue(result.compressed)
            self.assertLessEqual(result.size, limit)
            self.assertLessEqual(min(result.width, result.height), 720)
        finally:
            cleanup(result.workdir)

    def test_login_then_cookies(self) -> None:
        cookies = self.tmp / "ig.txt"
        cookies.write_text("# Netscape HTTP Cookie File\n")
        d = self.downloader(cookies_files={"instagram": cookies})
        d.impersonate = False
        result, _ = self.fetch(d, platform="instagram", mode="login_unless_cookies")
        cleanup(result.workdir)
        calls = self.calls()
        self.assertEqual(len(calls), 2)
        self.assertNotIn("--cookies", calls[0])
        self.assertIn("--cookies", calls[1])
        self.assertEqual(result.attempt, "cookies")

    def test_all_attempts_fail(self) -> None:
        d = self.downloader()
        d.impersonate = True  # plain + impersonate
        with self.assertRaises(LinkError) as ctx:
            self.fetch(d, platform="instagram", mode="always_login")
        self.assertEqual(ctx.exception.reason, "login")
        self.assertEqual(len(self.calls()), 2)
        self.assertEqual(list(self.tmp.glob("link_*")), [])  # nothing left behind

    def test_private_is_not_retried(self) -> None:
        d = self.downloader()
        d.impersonate = True
        with self.assertRaises(LinkError) as ctx:
            self.fetch(d, mode="private")
        self.assertEqual(ctx.exception.reason, "private")
        self.assertEqual(len(self.calls()), 1)

    def test_filter_skip_means_too_long(self) -> None:
        with self.assertRaises(LinkError) as ctx:
            self.fetch(self.downloader(), mode="filter")
        self.assertEqual(ctx.exception.reason, "too_long")
        self.assertEqual(len(self.calls()), 1)

    def test_hang_is_killed(self) -> None:
        d = self.downloader(timeout_sec=30)
        d.settings = LinkSettings(ytdlp_cmd=(sys.executable, FAKE), timeout_sec=30)
        object.__setattr__(d.settings, "timeout_sec", 1)
        with self.assertRaises(LinkError) as ctx:
            self.fetch(d, mode="hang")
        self.assertEqual(ctx.exception.reason, "timeout")

    def test_update_uses_this_python(self) -> None:
        seen: list[list[str]] = []

        async def runner(cmd: list[str], timeout: float):
            seen.append(cmd)
            if "--version" in cmd:
                return 0, "2026.12.20\n", ""
            return 0, "Successfully installed yt-dlp", ""

        d = LinkDownloader(LinkSettings(), tmp_dir=self.tmp, max_upload_bytes=1, runner=runner)
        d.version, d.version_checked = "2026.12.12", True
        ok, info = run(d.update())
        self.assertTrue(ok)
        self.assertIn("2026.12.12 → 2026.12.20", info)
        self.assertEqual(seen[0][:5], [sys.executable, "-m", "pip", "install", "-U"])

    def test_stale_dirs_removed(self) -> None:
        (self.tmp / "link_dead").mkdir()
        (self.tmp / "job_keep").mkdir()
        self.assertEqual(cleanup_stale_link_dirs(self.tmp), 1)
        self.assertTrue((self.tmp / "job_keep").exists())


class LinkRouterTests(unittest.TestCase):
    """The Telegram handler with fake messages: a link is answered with a video, never an edit job."""

    def setUp(self) -> None:
        try:
            import link_bot  # noqa: F401  (needs aiogram)
        except ImportError as exc:  # pragma: no cover
            self.skipTest(f"aiogram not installed: {exc}")
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def build(self, fetch_result=None, fetch_error: Exception | None = None):  # noqa: ANN001
        import link_bot
        from config import load_settings

        with mock.patch.dict(os.environ, {"BOT_TOKEN": "x", "ADMIN_IDS": "99"}):
            settings = load_settings(env_file=None)
        logged: list[tuple] = []

        class FakeDb:
            async def get_ui_lang(self, user_id):  # noqa: ANN001
                return "uz"

            async def log_event(self, user_id, kind, detail=None, now=None):  # noqa: ANN001
                logged.append((kind, detail))

            async def fetch_all(self, sql, params=()):  # noqa: ANN001
                return []

        d = LinkDownloader(LinkSettings(), tmp_dir=self.tmp, max_upload_bytes=48 * 1024 * 1024)
        d.version, d.version_checked = "2026.12.12", True

        async def fake_fetch(url, platform, on_stage=None, on_progress=None):  # noqa: ANN001
            if on_stage:
                await on_stage("download")
            if fetch_error is not None:
                raise fetch_error
            return fetch_result

        d.fetch = fake_fetch  # type: ignore[method-assign]
        router = link_bot.create_link_router(db=FakeDb(), settings=settings, downloader=d)
        handler = router.message.handlers[-1].callback
        return handler, d, logged, settings

    def message(self, text: str):  # noqa: ANN201
        replies: list[str] = []
        videos: list[dict] = []
        status = SimpleNamespace(text="", edits=[], deleted=False)

        async def edit_text(text, **kw):  # noqa: ANN001
            status.edits.append(text)
            status.text = text

        async def delete():
            status.deleted = True

        status.edit_text, status.delete = edit_text, delete

        async def reply(text, **kw):  # noqa: ANN001
            replies.append(text)
            status.text = text
            return status

        async def send_video(**kw):  # noqa: ANN003
            videos.append(kw)
            return SimpleNamespace(video=SimpleNamespace(file_id="F1", file_size=1000))

        async def reply_video(**kw):  # noqa: ANN003
            videos.append(kw)
            return SimpleNamespace(video=SimpleNamespace(file_id="F1", file_size=1000))

        msg = SimpleNamespace(
            text=text, message_id=5, chat=SimpleNamespace(id=10, type="private"),
            from_user=SimpleNamespace(id=1, is_bot=False, username="u", language_code="uz"),
            reply=reply, reply_video=reply_video, bot=SimpleNamespace(send_video=send_video),
        )
        return msg, replies, videos, status

    async def drain(self) -> None:
        for _ in range(20):
            await asyncio.sleep(0)
        tasks = [t for t in asyncio.all_tasks() if t.get_name() == "link-download"]
        if tasks:
            await asyncio.gather(*tasks)

    def test_link_downloads_and_sends_video_with_edit_button(self) -> None:
        from downloader import Downloaded

        work = self.tmp / "link_x"
        work.mkdir()
        video = work / "video.mp4"
        video.write_bytes(b"0" * 1000)
        result = Downloaded(path=video, workdir=work, platform="instagram", duration=20.0,
                            width=720, height=1280, size=1000)
        handler, d, logged, _ = self.build(fetch_result=result)
        msg, replies, videos, status = self.message("https://www.instagram.com/reel/C2g/?igsh=1")

        async def go() -> None:
            await handler(msg)
            await self.drain()

        run(go())
        self.assertEqual(len(videos), 1)
        self.assertEqual(videos[0]["chat_id"], 10)
        self.assertIsNotNone(videos[0]["reply_markup"])  # 20 s video: "✂️ Montaj qilish" offered
        self.assertTrue(status.deleted)
        self.assertFalse(work.exists())
        self.assertIn(("link_in", "instagram"), logged)
        self.assertIn(("link_ok", "instagram:plain"), logged)
        self.assertEqual(d.pending, 0)
        self.assertEqual(d.cached("https://www.instagram.com/reel/C2g/").file_id, "F1")

        # same link again: resent by file id, no new download
        msg2, _, videos2, _ = self.message("https://www.instagram.com/reel/C2g/")
        run(handler(msg2))
        self.assertEqual(videos2[0]["video"], "F1")
        self.assertIn(("link_ok", "instagram:cache"), logged)

    def test_long_video_has_no_edit_button(self) -> None:
        from downloader import Downloaded

        work = self.tmp / "link_y"
        work.mkdir()
        (work / "v.mp4").write_bytes(b"0")
        result = Downloaded(path=work / "v.mp4", workdir=work, platform="tiktok", duration=400.0,
                            width=720, height=1280, size=1000)
        handler, *_ = self.build(fetch_result=result)
        msg, _, videos, _ = self.message("https://www.tiktok.com/@a/video/1")

        async def go() -> None:
            await handler(msg)
            await self.drain()

        run(go())
        self.assertIsNone(videos[0]["reply_markup"])

    def test_failure_message(self) -> None:
        handler, d, logged, _ = self.build(fetch_error=LinkError("private", "ERROR: private"))
        msg, _, videos, status = self.message("https://www.instagram.com/reel/abc/")

        async def go() -> None:
            await handler(msg)
            await self.drain()

        run(go())
        self.assertEqual(videos, [])
        self.assertIn("🔒", status.edits[-1])
        self.assertIn(("link_fail", "instagram:private"), logged)
        self.assertEqual(d.pending, 0)

    def test_unsupported_and_plain_text(self) -> None:
        handler, d, logged, _ = self.build()
        msg, replies, _, _ = self.message("https://example.com/v.mp4")
        run(handler(msg))
        self.assertIn("Instagram", replies[0])
        self.assertIn(("link_in", "unsupported"), logged)
        msg, replies, _, _ = self.message("salom, qalaysan?")
        run(handler(msg))
        self.assertEqual(replies, [])

    def test_second_link_while_first_runs(self) -> None:
        handler, d, logged, _ = self.build()
        self.assertTrue(d.admit(1).allowed)  # a download of this user is running
        msg, replies, _, _ = self.message("https://www.tiktok.com/@a/video/2")
        run(handler(msg))
        self.assertIn("hali yuklanyapti", replies[0])
        self.assertIn(("link_reject", "user_busy"), logged)


if __name__ == "__main__":
    unittest.main()
