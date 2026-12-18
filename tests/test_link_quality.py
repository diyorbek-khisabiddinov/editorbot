"""Link downloads: quality picked to fit Telegram, progress, deno, cookies sent in Telegram,
safe yt-dlp updates, and link videos over 20 MB that can still be edited."""

from __future__ import annotations

import asyncio
import importlib.util
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from downloader import (
    KEEP_DIR,
    LinkDownloader,
    LinkSettings,
    Probe,
    build_command,
    build_format,
    cleanup,
    cleanup_stale_link_dirs,
    delete_cookies,
    find_js_runtime,
    find_kept,
    keep_for_edit,
    parse_cookies,
    parse_link_settings,
    plan_attempts,
    plan_encode,
    save_cookies,
)

FAKE = str(Path(__file__).with_name("fake_ytdlp.py"))
MB = 1024 * 1024

COOKIES = (
    "# Netscape HTTP Cookie File\n"
    ".instagram.com\tTRUE\t/\tTRUE\t1999999999\tsessionid\tabc\n"
    "#HttpOnly_.instagram.com\tTRUE\t/\tTRUE\t1999999999\tcsrftoken\tdef\n"
    ".tiktok.com\tTRUE\t/\tTRUE\t1999999999\tsid_tt\tghi\n"
    ".bank.example\tTRUE\t/\tTRUE\t1999999999\tsecret\tnope\n"
    "not a cookie line\n"
)


def run(coro):  # noqa: ANN001, ANN201
    return asyncio.run(coro)


class FormatTests(unittest.TestCase):
    def test_format_prefers_h264_that_fits(self) -> None:
        f = build_format(48 * MB)
        first = f.split("/")[0]
        self.assertIn("vcodec^=avc1", first)
        self.assertIn("filesize<?48MiB", f)
        self.assertIn("filesize<?43MiB", first)  # video track leaves room for the audio
        self.assertIn("[width>=720][height>=720]", first)  # vertical 1080x1920 counts as HD
        # something always matches in the end
        self.assertTrue(f.endswith("/b"))

    def test_command_uses_upload_limit_js_runtime_and_progress(self) -> None:
        s = LinkSettings()
        att = plan_attempts("youtube", s, impersonate=False)[0]
        cmd = build_command("https://youtu.be/x", Path("/tmp/w"), s, att, max_bytes=2000 * MB,
                            js_runtime="deno:/x/deno", progress=True)
        self.assertIn("filesize<?2000MiB", cmd[cmd.index("-f") + 1])
        self.assertEqual(cmd[cmd.index("--max-filesize") + 1], "2000M")
        self.assertEqual(cmd[cmd.index("--js-runtimes") + 1], "deno:/x/deno")
        self.assertIn("--progress-template", cmd)
        self.assertLess(cmd.index("--js-runtimes"), cmd.index("--"))  # options before the URL
        quiet = build_command("https://youtu.be/x", Path("/tmp/w"), s, att)
        self.assertIn("--no-progress", quiet)
        self.assertNotIn("--js-runtimes", quiet)
        self.assertEqual(quiet[quiet.index("--max-filesize") + 1], "400M")

    @unittest.skipUnless(importlib.util.find_spec("yt_dlp"), "needs yt-dlp")
    def test_yt_dlp_picks_h264_that_fits(self) -> None:
        from yt_dlp import YoutubeDL

        from downloader import SORT

        def fmt(fid, vcodec, w, h, size, ext="mp4", acodec="none"):  # noqa: ANN001, ANN202
            return {"format_id": fid, "vcodec": vcodec, "acodec": acodec, "width": w, "height": h,
                    "filesize": size, "ext": ext, "url": f"https://x/{fid}", "protocol": "https"}

        audio = fmt("aac", "none", None, None, 1 * MB, "m4a", "mp4a.40.2")
        reel = [fmt("vp9", "vp09.00", 1080, 1920, 30 * MB, "webm"), fmt("avc1080", "avc1.64", 1080, 1920, 60 * MB),
                fmt("avc720", "avc1.4d", 720, 1280, 15 * MB), fmt("avc360", "avc1.42", 360, 640, 3 * MB), audio]
        only_vp9 = [fmt("vp9", "vp09.00", 1080, 1920, 30 * MB, "webm"), fmt("avc360", "avc1.42", 360, 640, 3 * MB),
                    audio]

        def pick(formats, limit):  # noqa: ANN001, ANN202
            ydl = YoutubeDL({"quiet": True, "format": build_format(limit), "format_sort": SORT.split(",")})
            info = {"id": "x", "title": "t", "formats": [dict(f) for f in formats], "extractor": "e",
                    "extractor_key": "E", "webpage_url": "https://x", "duration": 30}
            return ydl.process_ie_result(info, download=False)["format_id"]

        self.assertEqual(pick(reel, 48 * MB), "avc720+aac")  # fits 50 MB, no re-encode
        self.assertEqual(pick(reel, 2000 * MB), "avc1080+aac")  # local server: full quality
        self.assertEqual(pick(only_vp9, 48 * MB), "vp9+aac")  # better than 360p; converted later

    def test_download_limit(self) -> None:
        self.assertEqual(LinkSettings().download_limit_mb(48 * MB), 400)
        self.assertEqual(LinkSettings().download_limit_mb(2000 * MB), 2000)
        self.assertEqual(LinkSettings(max_download_mb=150).download_limit_mb(2000 * MB), 150)

    def test_timeout_grows_only_with_big_uploads(self) -> None:
        cloud = LinkDownloader(LinkSettings(timeout_sec=240), tmp_dir=Path("."), max_upload_bytes=48 * MB)
        local = LinkDownloader(LinkSettings(timeout_sec=240), tmp_dir=Path("."), max_upload_bytes=2000 * MB)
        self.assertEqual(cloud._timeout(), 240)
        self.assertEqual(local._timeout(), 3000)

    def test_convert_versus_compress(self) -> None:
        small_vp9 = Probe("vp9", "opus", 1080, 1920, 30.0, 20 * MB, "webm")
        big_vp9 = Probe("vp9", "opus", 1080, 1920, 30.0, 90 * MB, "webm")
        self.assertEqual(plan_encode(small_vp9, 48 * MB).reason, "codec")
        self.assertEqual(plan_encode(big_vp9, 48 * MB).reason, "size")
        self.assertEqual(plan_encode(Probe("h264", "aac", 720, 1280, 30.0, 10 * MB, "mp4"), 48 * MB).action,
                         "send")

    def test_env_defaults(self) -> None:
        s = parse_link_settings({})
        self.assertTrue(s.auto_update)
        self.assertEqual(s.max_download_mb, 0)
        self.assertEqual(s.cookies_dir, Path("data/cookies"))
        self.assertIsNone(parse_link_settings({"YTDLP_COOKIES_DIR": ""}).cookies_dir)
        self.assertFalse(parse_link_settings({"YTDLP_AUTO_UPDATE": "0"}).auto_update)
        self.assertEqual(parse_link_settings({"YTDLP_JS_RUNTIME": "node:/n"}).js_runtime, "node:/n")
        # the plain dataclass never reads the bot's own cookie folder (tests stay the same on any PC)
        self.assertIsNone(LinkSettings().cookies_dir)


class JsRuntimeTests(unittest.TestCase):
    def test_override_wins(self) -> None:
        self.assertEqual(find_js_runtime(LinkSettings(js_runtime="bun:/b")), "bun:/b")

    def test_deno_next_to_python_is_found(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / ("deno.exe" if os.name == "nt" else "deno")
            exe.write_text("")
            with mock.patch.object(sys, "executable", str(Path(tmp) / "python")):
                self.assertEqual(find_js_runtime(LinkSettings()), f"deno:{exe}")

    def test_nothing_found(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(sys, "executable", str(Path(tmp) / "python")), \
                mock.patch("shutil.which", return_value=None), \
                mock.patch.dict(sys.modules, {"deno": None}):
            self.assertIsNone(find_js_runtime(LinkSettings()))


class CookieTests(unittest.TestCase):
    def test_parse_keeps_only_supported_sites(self) -> None:
        found = parse_cookies(COOKIES)
        self.assertEqual(sorted(found), ["instagram", "tiktok"])
        self.assertEqual(len(found["instagram"]), 2)  # #HttpOnly_ lines are cookies too
        self.assertFalse(any("bank" in line for lines in found.values() for line in lines))

    def test_save_used_by_attempts_and_delete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "cookies"
            self.assertEqual(save_cookies(folder, COOKIES), {"instagram": 2, "tiktok": 1})
            text = (folder / "instagram.txt").read_text()
            self.assertTrue(text.startswith("# Netscape HTTP Cookie File"))
            self.assertNotIn("tiktok", text)
            s = LinkSettings(cookies_dir=folder)
            self.assertEqual(s.cookies_for("instagram"), folder / "instagram.txt")
            self.assertIn("cookies", [a.name for a in plan_attempts("instagram", s, False)])
            self.assertIsNone(s.cookies_for("youtube"))
            self.assertTrue(delete_cookies(folder, "instagram"))
            self.assertFalse(delete_cookies(folder, "instagram"))
            self.assertIsNone(s.cookies_for("instagram"))

    def test_nothing_useful(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(save_cookies(Path(tmp) / "c", "hello\tworld\n"), {})
            self.assertFalse((Path(tmp) / "c").exists())


class UpdateTests(unittest.TestCase):
    def test_broken_new_version_is_rolled_back(self) -> None:
        seen: list[list[str]] = []
        state = {"broken": False}

        async def runner(cmd: list[str], timeout: float):  # noqa: ANN202
            seen.append(cmd)
            if "--version" in cmd:
                return (1, "", "Traceback: broken") if state["broken"] else (0, "2026.12.12\n", "")
            if "-U" in cmd:
                state["broken"] = True
            elif any(c.startswith("yt-dlp[") and "==2026.12.12" in c for c in cmd):
                state["broken"] = False
            return 0, "ok", ""

        with tempfile.TemporaryDirectory() as tmp:
            d = LinkDownloader(LinkSettings(), tmp_dir=Path(tmp), max_upload_bytes=1, runner=runner)
            d.version, d.version_checked = "2026.12.12", True
            ok, info = run(d.update())
        self.assertFalse(ok)
        self.assertIn("qaytarildi", info)
        self.assertEqual(d.version, "2026.12.12")
        self.assertTrue(any("yt-dlp[default,curl-cffi]==2026.12.12" in c for c in seen[-2]))

    def test_startup_update_only_when_old(self) -> None:
        calls: list[str] = []
        with tempfile.TemporaryDirectory() as tmp:
            d = LinkDownloader(LinkSettings(), tmp_dir=Path(tmp), max_upload_bytes=1)

            async def fake_update():  # noqa: ANN202
                calls.append("update")
                return True, "ok"

            d.update = fake_update  # type: ignore[method-assign]
            d.version = time.strftime("%Y.%m.%d")
            run(d.startup_update(delay_sec=0))
            self.assertEqual(calls, [])
            d.version = "2026.01.01"
            run(d.startup_update(delay_sec=0))
            self.assertEqual(calls, ["update"])
            d.settings = LinkSettings(auto_update=False)
            run(d.startup_update(delay_sec=0))
            self.assertEqual(calls, ["update"])


class ProgressTests(unittest.TestCase):
    def test_percent_reaches_the_bot_and_stage_is_convert(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"FAKE_YTDLP_MODE": "vp9"}):
            d = LinkDownloader(LinkSettings(ytdlp_cmd=(sys.executable, FAKE)), tmp_dir=Path(tmp),
                               max_upload_bytes=48 * MB)
            stages: list[str] = []
            seen: list[float] = []

            async def on_stage(stage: str) -> None:
                stages.append(stage)

            async def on_progress(pct: float) -> None:
                seen.append(pct)

            result = run(d.fetch("https://www.tiktok.com/@a/video/1", "tiktok", on_stage, on_progress))
            try:
                self.assertEqual(seen, [12.5, 47.0, 100.0])
                self.assertEqual(stages, ["download", "convert"])
                self.assertGreater(result.size, 0)
            finally:
                cleanup(result.workdir)


class KeptFileTests(unittest.TestCase):
    def test_keep_find_and_survive_startup_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "link_abc" / "video.mp4"
            src.parent.mkdir()
            src.write_bytes(b"x" * 100)
            kept = keep_for_edit(root, "UNIQ1", src)
            self.assertIsNotNone(kept)
            self.assertFalse(src.exists())
            self.assertEqual(find_kept(root, "UNIQ1"), kept)
            self.assertIsNone(find_kept(root, "OTHER"))
            self.assertIsNone(find_kept(root, None))
            cleanup_stale_link_dirs(root)  # removes link_* only
            self.assertTrue(kept.exists())
            old = time.time() - 7 * 3600
            os.utime(kept, (old, old))
            self.assertIsNone(find_kept(root, "UNIQ1"))
            other = root / "v2.mp4"
            other.write_bytes(b"y")
            keep_for_edit(root, "UNIQ2", other)  # prunes the expired one
            self.assertFalse(kept.exists())
            self.assertTrue((root / KEEP_DIR).is_dir())

    def test_can_edit_ignores_size_when_kept(self) -> None:
        from link_bot import can_edit

        s = SimpleNamespace(duration_limit_with_grace=130, max_file_bytes=20 * MB)
        self.assertFalse(can_edit(s, 30, 45 * MB))
        self.assertTrue(can_edit(s, 30, 45 * MB, kept=True))
        self.assertFalse(can_edit(s, 300, 1 * MB, kept=True))

    def test_worker_uses_the_kept_file(self) -> None:
        from worker import JobWorker as Worker

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "v.mp4"
            src.write_bytes(b"video" * 10)
            keep_for_edit(root, "UNIQ", src)

            async def no_telegram(*a, **kw):  # noqa: ANN002, ANN003, ANN202
                raise AssertionError("Telegram must not be asked for a kept file")

            fake = SimpleNamespace(settings=SimpleNamespace(tmp_dir=root),
                                   bot=SimpleNamespace(get_file=no_telegram))
            job = SimpleNamespace(file_id="F", file_unique_id="UNIQ", file_size_bytes=45 * MB)
            dest = root / "job" / "input.mp4"
            dest.parent.mkdir()
            run(Worker._download(fake, job, dest))  # type: ignore[arg-type]
            self.assertEqual(dest.read_bytes(), b"video" * 10)


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class EditedOutputSizeTests(unittest.TestCase):
    def test_render_over_the_limit_is_made_to_fit(self) -> None:
        import subprocess

        from editor import VideoEditor

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "out.mp4"
            subprocess.run(
                ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=1080x1920:rate=30:duration=8",
                 "-f", "lavfi", "-i", "sine=frequency=440:duration=8", "-c:v", "libx264", "-preset",
                 "ultrafast", "-b:v", "6000k", "-c:a", "aac", "-shortest", str(path)],
                check=True,
            )
            self.assertGreater(path.stat().st_size, 2 * MB)
            fake = SimpleNamespace(settings=SimpleNamespace(max_output_mb=1, ffmpeg_bin="ffmpeg",
                                                            ffmpeg_preset="ultrafast"))
            run(VideoEditor._fit_size(fake, path, 8.0, 6000, 1))  # type: ignore[arg-type]
            self.assertLessEqual(path.stat().st_size, 1 * MB)


if __name__ == "__main__":
    unittest.main()
