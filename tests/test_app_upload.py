"""Videos filmed in the Mini App: the receiver, the tunnel, the admin's switch and the queue
(app_upload.py, tunnel.py, camera_bot.py, bot.py). Nothing here needs the internet or cloudflared."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app_upload import (
    AHEAD_SECONDS,
    APP_VIDEO,
    MANY,
    MAX_AHEAD_PER_DAY,
    MAX_NEW_PER_DAY,
    MAX_OPEN_PER_USER,
    PASS_SECONDS,
    AppUploads,
    AppUploadSettings,
    Refused,
    app_video_id,
    clean_video,
    container_of,
    parse_app_upload_settings,
    serve,
)
from bot import create_router
from camera_bot import OFFER, AppCamera, create_camera_router
from config import Settings
from db import JobDatabase
from downloader import find_kept
from i18n import t
from menu import ADMIN_COMMANDS, USER_COMMANDS
from miniapp import MiniApp, MiniAppSettings, introduce_app
from teleprompter import PAGE_FILE, Teleprompter, TeleprompterSettings, make_payload
from tests.test_miniapp import FakeBot, app_button, config, handler, live, message, run, state_of, user
from tunnel import DOWNLOAD, Gone, Tunnel, asset_name, release_file

PAGE_ORIGIN = "https://pages.example"


def uploads(tmp: str, **over) -> AppUploads:  # type: ignore[no-untyped-def]
    async def on_video(user_id: int, path: Path, seconds: float) -> dict:
        got.append((user_id, path.read_bytes(), seconds))
        return {"ok": 1}

    async def clean(src: Path, dst: Path) -> float:
        shutil.copyfile(src, dst)
        return 7.0

    got: list = []
    data = dict(secret="token", tmp_dir=Path(tmp), max_mb=10, on_video=on_video, clean=clean, origins=[PAGE_ORIGIN],
                free_disk=lambda p: 10**12)
    data.update(over)
    up = AppUploads(**data)
    up.got = got  # type: ignore[attr-defined]
    return up


async def ask(up: AppUploads, method: str, path: str, body: bytes = b"", *, who: str | None = None, o: str = "",
              at: str | None = None):  # type: ignore[no-untyped-def]
    async def read(limit: int) -> bytes:
        if len(body) > limit:
            raise Refused(413, "big")
        return body

    return await up.handle(method, path, upload_pass=who, offset=o, at=at, length=len(body), read=read)


def start_body(size: int, name: str = "abcdef12", **over) -> bytes:  # type: ignore[no-untyped-def]
    return json.dumps({"id": name, "size": size, "type": "video/mp4", **over}).encode()


class SettingsTests(unittest.TestCase):
    def test_values(self) -> None:
        self.assertEqual(parse_app_upload_settings({}), AppUploadSettings())
        own = parse_app_upload_settings({"APP_UPLOAD_URL": "https://up.example/ ", "APP_UPLOAD_PORT": "9000", "APP_UPLOAD_MAX_MB": "x"})
        self.assertEqual((own.url, own.port, own.max_mb), ("https://up.example", 9000, 400))
        self.assertEqual(parse_app_upload_settings({"APP_UPLOAD_URL": "http://up.example"}).url, "")
        self.assertFalse(parse_app_upload_settings({"APP_UPLOAD": "0"}).enabled)


class PassTests(unittest.TestCase):
    def test_only_our_own_and_only_for_a_day(self) -> None:
        now = [1_000_000.0]
        with tempfile.TemporaryDirectory() as tmp:
            up = uploads(tmp, clock=lambda: now[0])
            good = up.make_pass(77)
            self.assertEqual(up.read_pass(good), 77)
            user_id, until, sign = good.split(".")
            for bad in (None, "", ".", "x", f"78.{until}.{sign}", f"77.{int(until) + 9}.{sign}", good[:-1], good + "0",
                        f"77.{until}.é", uploads(tmp, secret="other").make_pass(77)):
                with self.assertRaises(Refused, msg=bad):
                    up.read_pass(bad)
            now[0] += PASS_SECONDS + 1
            with self.assertRaises(Refused):
                up.read_pass(good)

    def test_the_token_is_not_in_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertNotIn("secret-part", uploads(tmp, secret="123:secret-part").make_pass(5))


class ReceiverTests(unittest.TestCase):
    def test_a_video_in_pieces_with_a_lost_answer(self) -> None:
        async def go(tmp: str) -> None:
            up = uploads(tmp)
            who, video = up.make_pass(5), bytes(range(256)) * 40
            self.assertEqual((await ask(up, "POST", "/up/new", start_body(len(video)), who=who))[1]["o"], 0)
            path = "/up/abcdef12"
            self.assertEqual(await ask(up, "PUT", path, video[:4000], who=who, o="0"), (200, {"o": 4000}))
            # The answer got lost and the page sends the same piece again: nothing is written twice.
            self.assertEqual(await ask(up, "PUT", path, video[:4000], who=who, o="0"), (409, {"o": 4000}))
            # The page was closed and opened again: it goes on from what is here.
            self.assertEqual((await ask(up, "POST", "/up/new", start_body(len(video)), who=who))[1]["o"], 4000)
            self.assertEqual((await ask(up, "POST", path + "/end", who=who))[0], 400)  # not all here yet
            self.assertEqual(await ask(up, "PUT", path, video[4000:], who=who, o="4000"), (200, {"o": len(video)}))
            self.assertEqual(await ask(up, "POST", path + "/end", who=who), (200, {"ok": 1}))
            self.assertEqual(await ask(up, "POST", path + "/end", who=who), (200, {"ok": 1}))  # asked twice
            self.assertEqual(up.got, [(5, video, 7.0)])  # type: ignore[attr-defined] # edited (and counted) once
            self.assertEqual(list(up.folder.iterdir()), [])

        with tempfile.TemporaryDirectory() as tmp:
            run(go(tmp))

    def test_several_pieces_at_once_in_any_order(self) -> None:
        async def go(tmp: str) -> None:
            up = uploads(tmp)
            who, video, path = up.make_pass(5), bytes(range(256)) * 40, "/up/abcdef12"
            first = (await ask(up, "POST", "/up/new", start_body(len(video)), who=who))[1]
            self.assertEqual((first["many"], first["have"]), (MANY, []))
            for a in (6000, 2000, 6000):  # the last one: its answer got lost, it comes again
                self.assertEqual(await ask(up, "PUT", path, video[a:a + 2000], who=who, at=str(a)), (200, {"o": 0}))
            self.assertEqual((await ask(up, "POST", path + "/end", who=who))[0], 400)  # holes
            self.assertEqual((await ask(up, "POST", "/up/new", start_body(len(video)), who=who))[1]["have"], [(2000, 4000), (6000, 8000)])
            # A page from before goes on with the same video in its own way.
            self.assertEqual(await ask(up, "PUT", path, video[:2000], who=who, o="0"), (200, {"o": 4000}))
            self.assertEqual(await ask(up, "PUT", path, video[2000:4000], who=who, o="2000"), (409, {"o": 4000}))
            await asyncio.gather(*(ask(up, "PUT", path, video[a:b], who=who, at=str(a)) for a, b in ((8000, 10240), (4000, 6000))))
            for bad in ("", "-1", "1e3", "²", "9" * 40, "10240", "10239"):
                self.assertEqual((await ask(up, "PUT", path, b"xy", who=who, at=bad))[0], 400, bad)
            self.assertEqual(await ask(up, "POST", path + "/end", who=who), (200, {"ok": 1}))
            self.assertEqual(up.got, [(5, video, 7.0)])  # type: ignore[attr-defined]
            self.assertEqual((await ask(up, "POST", "/up/new", start_body(len(video)), who=who))[1]["have"], [(0, len(video))])
            # The same name with another size starts anew and leaves no file behind.
            await ask(up, "POST", "/up/new", start_body(20, "other123"), who=who)
            await ask(up, "PUT", "/up/other123", b"x" * 20, who=who, at="0")
            self.assertEqual((await ask(up, "POST", "/up/new", start_body(30, "other123"), who=who))[1]["have"], [])
            self.assertEqual(len(list(up.folder.iterdir())), 1)

        with tempfile.TemporaryDirectory() as tmp:
            run(go(tmp))

    def test_one_person_cannot_take_every_place(self) -> None:
        async def go(tmp: str) -> None:
            up, gate = uploads(tmp), asyncio.Event()
            who = up.make_pass(5)
            await ask(up, "POST", "/up/new", start_body(100), who=who)

            async def slow(limit: int) -> bytes:
                await gate.wait()
                return b"x"

            def put(user: str):  # type: ignore[no-untyped-def]
                return asyncio.create_task(up.handle("PUT", "/up/abcdef12", upload_pass=user, at="0", length=1, read=slow))

            waiting = [put(who) for _ in range(2 * MANY)]
            await asyncio.sleep(0)
            self.assertEqual(await put(who), (429, {"e": "busy"}))
            gate.set()
            self.assertTrue(all(status == 200 for status, _ in await asyncio.gather(*waiting)))
            self.assertEqual(up._sending, {})

        with tempfile.TemporaryDirectory() as tmp:
            run(go(tmp))

    def test_sent_ahead_while_filming(self) -> None:
        async def go(tmp: str) -> None:
            now = [1000.0]
            up = uploads(tmp, clock=lambda: now[0])
            who, video, path = up.make_pass(5), b"abcdefghij" * 100, "/up/abcdef12"
            opened = start_body(0, ahead=True)
            for bad in (start_body(0), start_body(0, ahead=1), start_body(-1, ahead=True), start_body(False, ahead=True)):
                self.assertEqual((await ask(up, "POST", "/up/new", bad, who=who))[0], 400, bad)
            self.assertEqual((await ask(up, "POST", "/up/new", opened, who=who))[1]["have"], [])
            await ask(up, "PUT", path, video[:400], who=who, at="0")
            await ask(up, "PUT", path, video[400:], who=who, at="400")
            # All of it is here, but the person did not press "send": nothing is edited or counted.
            self.assertEqual((await ask(up, "POST", path + "/end", who=who))[0], 400)
            self.assertEqual((up.got, up._new), ([], {}))  # type: ignore[attr-defined]
            self.assertEqual((await ask(up, "PUT", path, b"x", who=who, at=str(up.max_bytes)))[0], 400)
            self.assertEqual((await ask(up, "POST", "/up/new", start_body(1000), who=who))[1]["have"], [(0, 1000)])
            self.assertEqual(await ask(up, "POST", path + "/off", who=who), (200, {"ok": 1}))  # too late: it was sent
            self.assertEqual(await ask(up, "POST", path + "/end", who=who), (200, {"ok": 1}))
            self.assertEqual(up.got, [(5, video, 7.0)])  # type: ignore[attr-defined]

            # Filmed again: what was sent ahead is deleted at once. Forgotten: after an hour.
            await ask(up, "POST", "/up/new", start_body(0, "retake01", ahead=True), who=who)
            self.assertEqual((await ask(up, "POST", "/up/retake01/off", who=up.make_pass(6)))[0], 404)
            self.assertEqual((await ask(up, "POST", "/up/retake01/off", who=who))[0], 200)
            self.assertEqual((await ask(up, "PUT", "/up/retake01", b"x", who=who, at="0"))[0], 404)
            await ask(up, "POST", "/up/new", start_body(0, "forgot01", ahead=True), who=who)
            self.assertEqual(len(list(up.folder.iterdir())), 1)
            now[0] += AHEAD_SECONDS + 1
            up.prune()
            self.assertEqual(list(up.folder.iterdir()), [])

            # Videos that are done do not stand in its way.
            for i in range(MAX_OPEN_PER_USER):
                await ask(up, "POST", "/up/new", start_body(1, f"done{i:05}"), who=who)
                await ask(up, "PUT", f"/up/done{i:05}", b"x", who=who, at="0")
                await ask(up, "POST", f"/up/done{i:05}/end", who=who)
            self.assertEqual((await ask(up, "POST", "/up/new", start_body(0, "fourth01", ahead=True), who=who))[0], 200)
            self.assertEqual((await ask(up, "POST", "/up/fourth01/off", who=who))[0], 200)

            # It never pushes out videos that wait to be sent on, and it is limited too.
            for i in range(MAX_OPEN_PER_USER):
                await ask(up, "POST", "/up/new", start_body(10, f"video{i:04}"), who=who)
            self.assertEqual((await ask(up, "POST", "/up/new", opened, who=who))[0], 429)
            other = up.make_pass(6)
            last = [(await ask(up, "POST", "/up/new", start_body(0, f"ahead{i:04}", ahead=True), who=other))[0]
                    for i in range(MAX_AHEAD_PER_DAY + 1)]
            self.assertEqual((last[-2], last[-1]), (200, 429))
            self.assertLessEqual(len([k for k in up.uploads if k[0] == 6]), MAX_OPEN_PER_USER)
            self.assertEqual((await ask(up, "POST", "/up/new", start_body(10), who=other))[0], 200)  # sending still works

        with tempfile.TemporaryDirectory() as tmp:
            run(go(tmp))

    def test_other_people_and_wrong_requests(self) -> None:
        async def go(tmp: str) -> None:
            up = uploads(tmp)
            mine, other = up.make_pass(5), up.make_pass(6)
            await ask(up, "POST", "/up/new", start_body(100), who=mine)
            self.assertEqual((await ask(up, "PUT", "/up/abcdef12", b"x", who=other, o="0"))[0], 404)
            self.assertEqual((await ask(up, "PUT", "/up/abcdef12", b"x", o="0"))[0], 401)
            self.assertEqual((await ask(up, "PUT", "/up/abcdef12", b"x" * 101, who=mine, o="0"))[0], 400)
            for o in ("", "-1", "1e3", "9" * 40):
                self.assertEqual((await ask(up, "PUT", "/up/abcdef12", b"x", who=mine, o=o))[0], 409, o)
            for path in ("/", "/up/", "/up/../bot.py", "/up/ABCDEF12", "/up/abcdef12/other"):
                self.assertEqual((await ask(up, "PUT", path, b"x", who=mine, o="0"))[0], 404, path)
            for body in (b"", b"[]", b"{", b'{"id":"abcdef12"}', start_body(0), start_body(-5), start_body(5, "../../x"),
                         start_body(5, "abcdef12\n"), json.dumps({"id": "abcdef12", "size": True}).encode(),
                         json.dumps({"id": 5, "size": 5}).encode()):
                self.assertEqual((await ask(up, "POST", "/up/new", body, who=mine))[0], 400, body)
            self.assertEqual(await ask(up, "POST", "/up/new", start_body(11 * 1024 * 1024), who=mine), (413, {"e": "big"}))

        with tempfile.TemporaryDirectory() as tmp:
            run(go(tmp))

    def test_limits(self) -> None:
        async def go(tmp: str) -> None:
            now = [1000.0]
            up = uploads(tmp, clock=lambda: now[0])
            who = up.make_pass(5)
            for i in range(MAX_OPEN_PER_USER + 2):
                now[0] += 1
                self.assertEqual((await ask(up, "POST", "/up/new", start_body(10, f"video{i:04}"), who=who))[0], 200)
            self.assertEqual(sorted(k[1] for k in up.uploads), ["video0002", "video0003", "video0004"])
            self.assertEqual(len(list(up.folder.iterdir())), MAX_OPEN_PER_USER)
            for i in range(MAX_NEW_PER_DAY):
                last = await ask(up, "POST", "/up/new", start_body(10, f"again{i:04}"), who=who)
            self.assertEqual(last, (429, {"e": "busy"}))
            now[0] += 86401  # the next day; yesterday's unfinished ones are gone
            who = up.make_pass(5)
            self.assertEqual((await ask(up, "POST", "/up/new", start_body(10, "tomorrow1"), who=who))[0], 200)
            self.assertEqual(len(list(up.folder.iterdir())), 1)

            full = uploads(tmp, free_disk=lambda p: 1024)
            self.assertEqual((await ask(full, "POST", "/up/new", start_body(10), who=full.make_pass(5)))[0], 507)

        with tempfile.TemporaryDirectory() as tmp:
            run(go(tmp))

    def test_a_refused_video_can_be_sent_again(self) -> None:
        async def go(tmp: str) -> None:
            answers = [Refused(415, "bad"), RuntimeError("queue")]

            async def clean(src: Path, dst: Path) -> float:
                if answers:
                    raise answers.pop(0)
                shutil.copyfile(src, dst)
                return 3.0

            up = uploads(tmp, clean=clean)
            who = up.make_pass(5)
            await ask(up, "POST", "/up/new", start_body(3), who=who)
            await ask(up, "PUT", "/up/abcdef12", b"abc", who=who, o="0")
            self.assertEqual(await ask(up, "POST", "/up/abcdef12/end", who=who), (415, {"e": "bad"}))
            with self.assertLogs("app_upload", "ERROR"):
                self.assertEqual((await ask(up, "POST", "/up/abcdef12/end", who=who))[0], 500)
            self.assertEqual(await ask(up, "POST", "/up/abcdef12/end", who=who), (200, {"ok": 1}))

        with tempfile.TemporaryDirectory() as tmp:
            run(go(tmp))

    def test_only_our_page_from_a_browser(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            up = uploads(tmp)
            self.assertEqual(up.cors(PAGE_ORIGIN)["Access-Control-Allow-Origin"], PAGE_ORIGIN)
            for origin in (None, "", "null", "https://evil.example", PAGE_ORIGIN + ".evil.example"):
                self.assertNotIn("Access-Control-Allow-Origin", up.cors(origin))

    @unittest.skipUnless(importlib.util.find_spec("aiohttp"), "aiohttp (comes with aiogram) is not installed")
    def test_over_real_http(self) -> None:
        async def go(tmp: str) -> None:
            import aiohttp

            up = uploads(tmp)
            runner, port = await serve(up)
            head = {"X-App-Pass": up.make_pass(5), "Origin": PAGE_ORIGIN}
            base, video = f"http://127.0.0.1:{port}", b"v" * 300_000
            try:
                async with aiohttp.ClientSession(trust_env=False) as web:
                    async with web.options(base + "/up/new", headers={"Origin": PAGE_ORIGIN}) as r:
                        self.assertEqual(r.status, 200)
                        self.assertIn("X-App-Pass, X-App-At", r.headers["Access-Control-Allow-Headers"])
                    async with web.get(base + "/up/ping") as r:
                        self.assertEqual((await r.json())["id"], up.instance)
                    async with web.post(base + "/up/new", data=start_body(len(video)), headers=head) as r:
                        self.assertEqual((await r.json())["o"], 0)
                    async with web.put(base + "/up/abcdef12", data=video[200_000:], headers=head | {"X-App-At": "200000"}) as r:
                        self.assertEqual((r.status, await r.json()), (200, {"o": 0}))
                    async with web.put(base + "/up/abcdef12?o=0", data=video[:200_000], headers=head) as r:
                        self.assertEqual((r.status, await r.json()), (200, {"o": len(video)}))
                    async with web.post(base + "/up/abcdef12/end", headers=head) as r:
                        self.assertEqual((r.status, await r.json()), (200, {"ok": 1}))
                        self.assertEqual(r.headers["Access-Control-Allow-Origin"], PAGE_ORIGIN)
                    async with web.post(base + "/up/new", data=b"x" * 5000, headers=head) as r:
                        self.assertEqual(r.status, 413)
                    async with web.get(base + "/etc/passwd") as r:
                        self.assertEqual(r.status, 401)
                    # A finished video for the app: whole, a part of it (iPhone's player), as a file.
                    shown = Path(tmp) / "shown.mp4"
                    shown.write_bytes(bytes(range(200)))
                    up.video = lambda signed: (shown, "video-7.mp4") if signed == "5.7.99.abc" else None
                    async with web.get(base + "/app/video/5.7.99.abc", headers={"Range": "bytes=10-19"}) as r:
                        self.assertEqual((r.status, await r.read()), (206, bytes(range(10, 20))))
                        self.assertEqual(r.headers["Content-Type"], "video/mp4")
                    async with web.get(base + "/app/video/5.7.99.abc?save") as r:
                        self.assertEqual((r.status, len(await r.read())), (200, 200))
                        self.assertEqual(r.headers["Content-Disposition"], 'attachment; filename="video-7.mp4"')
                    async with web.get(base + "/app/video/5.8.99.abc") as r:
                        self.assertEqual(r.status, 404)

                    async def api(user_id: int, method: str, path: str, body: bytes) -> dict:
                        return {"who": user_id, "call": f"{method} {path}", "body": body.decode()}

                    up.api = api
                    async with web.post(base + "/app/set", data=b'{"ui":"uz"}', headers=head) as r:
                        self.assertEqual(await r.json(), {"who": 5, "call": "POST /app/set", "body": '{"ui":"uz"}'})
                        self.assertEqual(r.headers["Access-Control-Allow-Origin"], PAGE_ORIGIN)
            finally:
                await runner.cleanup()
            self.assertEqual(up.got, [(5, video, 7.0)])  # type: ignore[attr-defined]

        with tempfile.TemporaryDirectory() as tmp:
            run(go(tmp))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs FFmpeg")
class CleanTests(unittest.TestCase):
    @staticmethod
    def _make(path: Path, *args: str) -> None:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=180x320:r=10:d=2",
                        "-f", "lavfi", "-i", "sine=d=2", *args, str(path)], check=True, timeout=60)

    def _clean(self, src: Path, limit: float = 60) -> tuple[float, dict]:
        dst = src.with_suffix(".out")
        seconds = run(clean_video(src, dst, ffmpeg="ffmpeg", ffprobe="ffprobe", max_seconds=limit))
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type:format=duration", "-of", "json",
                              str(dst)], capture_output=True, text=True, timeout=60).stdout
        return seconds, json.loads(out)

    def test_what_phones_record(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # iPhone and new Chrome: .mp4 in fragments. Android's fallback: .webm without a length.
            mp4, webm = Path(tmp) / "a.part", Path(tmp) / "b.part"
            self._make(mp4, "-c:v", "mpeg4", "-c:a", "aac", "-movflags", "frag_keyframe+empty_moov", "-f", "mp4")
            self._make(webm, "-c:v", "libvpx", "-b:v", "200k", "-c:a", "libopus", "-live", "1", "-f", "webm")
            for src in (mp4, webm):
                seconds, info = self._clean(src)
                self.assertAlmostEqual(seconds, 2.0, delta=0.3)
                self.assertEqual({s["codec_type"] for s in info["streams"]}, {"video", "audio"})
            with self.assertRaises(Refused) as long:
                self._clean(mp4, limit=1)
            self.assertEqual(long.exception.code, "long")

    def test_mp4_with_opus_and_mov_with_pcm(self) -> None:
        """Chrome on Android puts Opus sound into .mp4, some iPhone apps PCM into .mov: each fits only one of FFmpeg's two writers."""
        with tempfile.TemporaryDirectory() as tmp:
            android, iphone = Path(tmp) / "a.part", Path(tmp) / "b.part"
            self._make(android, "-c:v", "mpeg4", "-c:a", "libopus", "-strict", "-2", "-movflags", "frag_keyframe+empty_moov", "-f", "mp4")
            self._make(iphone, "-c:v", "mpeg4", "-c:a", "pcm_s16le", "-f", "mov")
            self.assertEqual(iphone.read_bytes()[8:12], b"qt  ")
            for src in (android, iphone):
                seconds, info = self._clean(src)
                self.assertAlmostEqual(seconds, 2, delta=0.3)
                self.assertEqual({s["codec_type"] for s in info["streams"]}, {"video", "audio"})

    def test_not_a_video(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            secret = Path(tmp) / "secret.txt"
            secret.write_text("x")
            src = Path(tmp) / "c.part"
            for body in (b"", b"#EXTM3U\n" + str(secret).encode(), b"ffconcat version 1.0\nfile secret.txt",
                         b"\0\0\0\x18ftypisom" + b"\0" * 500, b"\x1a\x45\xdf\xa3" + b"\0" * 500):
                src.write_bytes(body)
                with self.assertRaises(Refused, msg=body[:12]) as bad:
                    self._clean(src)
                self.assertEqual(bad.exception.code, "bad")
            self.assertIsNone(container_of(b"#EXTM3U\n#EXT"))


FAKE_CLOUDFLARED = """
import sys, time
print("2026-12-27T10:00:00Z INF Requesting new quick Tunnel on trycloudflare.com... https://api.trycloudflare.com", file=sys.stderr, flush=True)
if sys.argv[1] == "refuse":
    print("2026-12-27T10:00:00Z ERR failed to request quick Tunnel: 429 Too Many Requests", file=sys.stderr, flush=True)
    sys.exit(1)
print("INF |  https://quiet-river-42.trycloudflare.com  |", file=sys.stderr, flush=True)
print("INF Registered tunnel connection connIndex=0", file=sys.stderr, flush=True)
time.sleep(60)
"""


class TunnelTests(unittest.TestCase):
    def _tunnel(self, tmp: str, mode: str = "ok", ping=None) -> Tunnel:  # type: ignore[no-untyped-def]
        script = Path(tmp) / "fake.py"
        script.write_text(FAKE_CLOUDFLARED, encoding="utf-8")

        async def pong(url: str) -> str:
            self.pings.append(url)
            return "me"

        async def download(folder: Path) -> Path:
            self.downloads += 1
            return script

        self.pings: list[str] = []
        self.downloads = 0
        tunnel = Tunnel(Path(tmp) / "cloudflared", port=1234, instance="me", ping=ping or pong, download=download,
                        command=lambda program, port: [sys.executable, str(script), mode], settle=0.01)
        tunnel.program = lambda: None  # type: ignore[method-assign] # whatever this PC has installed
        return tunnel

    async def _until(self, tunnel: Tunnel, *states: str) -> None:
        end = time.monotonic() + 20
        while tunnel.state not in states and time.monotonic() < end:
            await asyncio.sleep(0.02)
        self.assertIn(tunnel.state, states, tunnel.error)

    def test_nothing_happens_before_the_owner_agrees(self) -> None:
        async def go(tmp: str) -> None:
            tunnel = self._tunnel(tmp)
            tunnel.start()
            await asyncio.sleep(0.05)
            self.assertEqual((tunnel.state, tunnel.url, self.downloads, tunnel.accepted), ("off", "", 0, False))

        with tempfile.TemporaryDirectory() as tmp:
            run(go(tmp))

    def test_on_off_and_remembered(self) -> None:
        async def go(tmp: str) -> None:
            tunnel = self._tunnel(tmp)
            await tunnel.turn_on(9)
            await self._until(tunnel, "on")
            self.assertEqual(tunnel.url, "https://quiet-river-42.trycloudflare.com")
            self.assertEqual(self.pings[0], tunnel.url)
            await tunnel.stop()  # the bot restarts
            self.assertEqual((tunnel.url, tunnel.state), ("", "off"))
            again = self._tunnel(tmp)
            again.start()
            await self._until(again, "on")
            await again.turn_off(9)
            self.assertFalse(self._tunnel(tmp).accepted)
            self.assertEqual(json.loads((Path(tmp) / "cloudflared" / "accepted.json").read_text())["by"], 9)

        with tempfile.TemporaryDirectory() as tmp:
            run(go(tmp))

    def test_the_address_survives_a_restart_of_the_bot(self) -> None:
        async def go(tmp: str) -> None:
            tunnel = self._tunnel(tmp)
            await tunnel.turn_on(9)
            await self._until(tunnel, "on")
            pid, url = tunnel._pid, tunnel.url
            await tunnel.stop(keep=True)
            self.assertIsNone(tunnel._proc.poll())  # type: ignore[union-attr]
            try:
                # The next bot: the same port, the same address, no new cloudflared.
                again = self._tunnel(tmp)
                self.assertEqual(again.last_port(), 1234)
                again._ours = lambda p: p == pid  # type: ignore[method-assign] # its name here is python
                told: list[str] = []
                again.on_url = told.append
                again.start()
                await self._until(again, "on")
                self.assertEqual((again.url, again._pid, again._proc), (url, pid, None))
                self.assertEqual(told, [url])
                await again.stop(keep=True)
                # Another port, or it leads elsewhere now: that one is ended and a new one started.
                for port, ping in ((4321, None), (1234, "someone else")):
                    async def pong(url: str, answers: list = [ping] if ping else []) -> str:  # noqa: B006
                        return answers.pop() if answers else "me"

                    other, ended = self._tunnel(tmp, ping=pong), []
                    other.port, other._end = port, ended.append  # type: ignore[method-assign]
                    other._ours = lambda p: True  # type: ignore[method-assign]
                    before = other._run_info()["pid"]
                    other.start()
                    while other.state != "on" or other._proc is None:
                        await asyncio.sleep(0.02)
                    self.assertEqual(ended, [before])
                    self.assertNotEqual(other._pid, before)
                    await other.stop()
                    self.assertEqual(other.last_port(), 0)
                    other._pid, other.port = pid, 1234
                    other._remember(url)
            finally:
                tunnel._proc.kill()  # type: ignore[union-attr]
                tunnel._proc.wait()  # type: ignore[union-attr]

        with tempfile.TemporaryDirectory() as tmp:
            run(asyncio.wait_for(go(tmp), 60))

    def test_refused_or_leading_elsewhere(self) -> None:
        async def wrong(url: str) -> str:
            return "someone else"

        async def closed(url: str) -> str:
            raise Gone("HTTP 530")

        async def go(tmp: str) -> None:
            for mode, ping, words in (("refuse", None, "429"), ("ok", wrong, "somewhere else"), ("ok", closed, "530")):
                tunnel = self._tunnel(tmp, mode, ping)
                with self.assertLogs("tunnel", "WARNING"):
                    await tunnel.turn_on(9)
                    await self._until(tunnel, "failed")
                self.assertEqual(tunnel.url, "")
                self.assertIn(words, tunnel.error)
                await tunnel.stop()

        with tempfile.TemporaryDirectory() as tmp:
            run(go(tmp))

    def test_this_pc_cannot_look_the_name_up_yet(self) -> None:
        async def offline(url: str) -> str:
            raise OSError("getaddrinfo failed")

        async def go(tmp: str) -> None:
            tunnel = self._tunnel(tmp, ping=offline)
            await tunnel.turn_on(9)
            await self._until(tunnel, "on")  # Cloudflare says it is connected; phones ask other servers
            await tunnel.stop()

        with tempfile.TemporaryDirectory() as tmp:
            run(go(tmp))

    def test_which_file_from_the_release(self) -> None:
        self.assertEqual(asset_name("win32", "AMD64"), "cloudflared-windows-amd64.exe")
        self.assertEqual(asset_name("linux", "aarch64"), "cloudflared-linux-arm64")
        self.assertIsNone(asset_name("darwin", "arm64"))
        name, sha = "cloudflared-windows-amd64.exe", hashlib.sha256(b"x").hexdigest()
        url = DOWNLOAD + "2026.12.0/" + name
        asset = {"name": name, "browser_download_url": url}
        self.assertEqual(release_file({"assets": [{**asset, "digest": "sha256:" + sha}]}, name), (url, sha))
        self.assertEqual(release_file({"assets": [asset], "body": f"### SHA256 Checksums:\n```\n{name}: {sha}\n```"}, name), (url, sha))
        for bad in ({"assets": []}, {"assets": [asset]}, {"assets": [{**asset, "digest": "sha256:" + sha, "browser_download_url": "https://evil.example/x"}]}):
            with self.assertRaises(ValueError):
                release_file(bad, name)


def camera_config(tmp: str, **over) -> SimpleNamespace:  # type: ignore[no-untyped-def]
    return config(app_upload=AppUploadSettings(**over), bot_token="1:x", tmp_dir=Path(tmp) / "tmp", ffmpeg_bin="ffmpeg",
                  ffprobe_bin="ffprobe", max_duration_sec=120, duration_limit_with_grace=122.0)


class CameraTests(unittest.TestCase):
    @staticmethod
    def _camera(tmp: str, **over) -> AppCamera:  # type: ignore[no-untyped-def]
        async def on_video(user_id: int, path: Path, seconds: float) -> dict:
            return {"ok": 1}

        return AppCamera(camera_config(tmp, **over), data_dir=Path(tmp), on_video=on_video)

    def test_admin_switch(self) -> None:
        async def go(tmp: str) -> None:
            calls: list[tuple[str, int]] = []

            class FakeTunnel:
                accepted, state, url, error = False, "off", "", "<b>"
                changed = asyncio.Event()

                async def turn_on(self, user_id: int) -> None:
                    calls.append(("on", user_id))
                    self.accepted, self.state, self.url = True, "on", "https://x-y.trycloudflare.com"

                async def turn_off(self, user_id: int) -> None:
                    calls.append(("off", user_id))
                    self.accepted, self.state, self.url = False, "off", ""

            camera = self._camera(tmp)
            camera._runner, camera.tunnel = object(), FakeTunnel()  # type: ignore[assignment]
            router = create_camera_router(camera=camera, admin_ids={5})
            msg = message(FakeBot())
            await handler(router.message, "cmd_camera")(msg)
            text, kw = msg.replies[0]
            self.assertEqual(text, OFFER)
            links = [b.url for row in kw["reply_markup"].inline_keyboard for b in row if b.url]
            self.assertTrue(all("cloudflare.com/" in u for u in links) and len(links) == 3, links)
            self.assertIsNone(camera.info_for(5))
            self.assertIsNotNone(camera.hint())
            self.assertIsNone(camera.hint())  # told once

            stranger = message(FakeBot())
            stranger.from_user = user(99)
            await handler(router.message, "cmd_camera")(stranger)
            self.assertEqual(stranger.replies, [])

            shown: list[str] = []

            def press(data: str, uid: int = 5) -> SimpleNamespace:
                async def answer(*a, **kw):  # type: ignore[no-untyped-def]
                    pass

                async def edit_text(text, **kw):  # type: ignore[no-untyped-def]
                    shown.append(text)

                return SimpleNamespace(from_user=user(uid), data=data, answer=answer, message=SimpleNamespace(edit_text=edit_text))

            tap = handler(router.callback_query, "handle_camera")
            await tap(press("cam:on", uid=99))
            self.assertEqual(calls, [])
            await tap(press("cam:on"))
            await tap(press("cam:on"))  # a double tap starts nothing twice
            self.assertEqual(calls, [("on", 5)])
            self.assertIn("Yoqilgan", shown[-1])
            info = camera.info_for(5)
            assert info is not None
            self.assertEqual((info["u"], info["s"], camera.uploads.read_pass(info["k"])), ("https://x-y.trycloudflare.com", 120, 5))
            camera.tunnel.state = "failed"  # type: ignore[union-attr]
            self.assertIn("&lt;b&gt;", camera.status_text())
            await tap(press("cam:off"))
            self.assertEqual(shown[-1], OFFER)
            self.assertIsNone(camera.info_for(5))

        with tempfile.TemporaryDirectory() as tmp:
            run(go(tmp))

    def test_listens_where_it_did_before(self) -> None:
        async def go(tmp: str) -> None:
            ports: list[int] = []

            async def fake_serve(uploads, port=0):  # type: ignore[no-untyped-def]
                ports.append(port)
                if port == 5001:
                    raise OSError("taken")
                return SimpleNamespace(cleanup=lambda: asyncio.sleep(0)), port or 6000

            for before, tried, now in ((0, [0], 6000), (5000, [5000], 5000), (5001, [5001, 0], 6000)):
                ports.clear()
                camera = self._camera(tmp)
                kept: list[bool] = []

                async def stop(*, keep: bool = False) -> None:
                    kept.append(keep)

                tunnel = SimpleNamespace(last_port=lambda: before, accepted=True, url="", start=lambda: None, stop=stop)
                camera._make_tunnel = lambda folder, **kw: tunnel  # type: ignore[assignment, return-value]
                with patch("camera_bot.serve", fake_serve):
                    self.assertIsNone(camera.app_address)
                    await camera.start()
                self.assertEqual((ports, tunnel.port, camera.app_address), (tried, now, ""))
                await camera.stop(restart=True)
                self.assertEqual(kept, [True])

        with tempfile.TemporaryDirectory() as tmp:
            run(go(tmp))

    def test_commands_and_origins(self) -> None:
        self.assertIn("camera", ADMIN_COMMANDS)
        self.assertNotIn("camera", USER_COMMANDS)
        with tempfile.TemporaryDirectory() as tmp:
            origins = self._camera(tmp).uploads.origins
        self.assertEqual(origins, {"https://app.example", "https://diyorbek-khisabiddinov.github.io"})

    def test_switched_off_in_env(self) -> None:
        async def go(tmp: str) -> None:
            camera = self._camera(tmp, enabled=False)
            await camera.start()
            self.assertEqual((camera.address, camera.info_for(5), camera.hint()), ("", None, None))
            self.assertIn("APP_UPLOAD=0", camera.status_text())
            await camera.stop()

        with tempfile.TemporaryDirectory() as tmp:
            run(go(tmp))


INFO = {"u": "https://x-y.trycloudflare.com", "k": "5.1.aa", "s": 120, "m": 400}


class ButtonTests(unittest.TestCase):
    def test_both_buttons_know_where_the_video_goes(self) -> None:
        async def go(tmp: str) -> None:
            db = JobDatabase(Path(tmp) / "b.db")
            await db.connect()
            try:
                app = MiniApp(config(), db, has_ai=True, fetch=live)
                app.upload_for = lambda uid: {**INFO, "k": f"{uid}.1.aa"}
                self.assertEqual((await app.state(FakeBot(), user(), "uz"))["up"]["k"], "5.1.aa")
                self.assertEqual(state_of(app.url_for(await app.state(FakeBot(), user(), "uz")))["up"]["u"], INFO["u"])
                app.upload_for = lambda uid: None
                self.assertNotIn("up", await app.state(FakeBot(), user(), "uz"))
            finally:
                await db.close()
            prompter = Teleprompter(TeleprompterSettings(url="https://tp.example/", check=False))
            data = make_payload("Salom", "uz")
            plain = await prompter.url_for(data, 5)
            prompter.upload_for = lambda uid: INFO
            both = await prompter.url_for(data, 5)
            assert plain is not None and both is not None
            self.assertTrue(both.startswith(plain + "&up="))
            self.assertEqual(await prompter.url_for(data), plain)  # nobody in particular: no pass
            prompter.settings.max_url = len(plain) + 10
            self.assertEqual(await prompter.url_for(data, 5), plain)  # the text matters more

        with tempfile.TemporaryDirectory() as tmp:
            run(go(tmp))

    def test_introduced_once(self) -> None:
        async def go(tmp: str) -> None:
            db = JobDatabase(Path(tmp) / "b.db")
            await db.connect()
            try:
                app = MiniApp(config(), db, fetch=live)
                msg = message(FakeBot())
                await introduce_app(app, msg, user(), "uz")
                await introduce_app(app, msg, user(), "uz")
                self.assertEqual([r[0] for r in msg.replies], [t("uz", "app.intro")])
                self.assertIsNotNone(app_button(msg.replies[0][1]))
                off = message(FakeBot())
                await introduce_app(MiniApp(config(miniapp=MiniAppSettings(enabled=False)), db), off, user(8), "uz")
                await introduce_app(app, message(FakeBot(), chat_type="group"), user(8), "uz")
                await introduce_app(None, off, user(8), "uz")
                self.assertEqual(off.replies, [])
            finally:
                await db.close()

        with tempfile.TemporaryDirectory() as tmp:
            run(go(tmp))


class QueueTests(unittest.TestCase):
    """"Send to editing": straight into the queue with the saved settings, by the usual limits."""

    def _run(self, body) -> None:  # type: ignore[no-untyped-def]
        async def go(tmp: str) -> None:
            db = JobDatabase(Path(tmp) / "b.db")
            await db.connect()
            sent: list[tuple[str, dict]] = []
            edits: list[str] = []

            async def send_message(chat_id, text, **kw):  # type: ignore[no-untyped-def]
                sent.append((text, kw))

                async def edit_text(text, **kw):  # type: ignore[no-untyped-def]
                    edits.append(text)

                return SimpleNamespace(message_id=len(sent), edit_text=edit_text)

            settings = Settings(bot_token="x", tmp_dir=Path(tmp), user_daily_limit=1, user_max_active_jobs=5, user_hourly_limit=9)
            app = MiniApp(config(), db, fetch=live)
            router = create_router(db=db, settings=settings, pending={}, app=app)
            await db.set_ui_lang(5, "uz")
            try:
                await body(SimpleNamespace(db=db, sent=sent, edits=edits, settings=settings, app=app, router=router,
                                           bot=SimpleNamespace(send_message=send_message), tmp=Path(tmp)))
            finally:
                await db.close()

        with tempfile.TemporaryDirectory() as tmp:
            run(go(tmp))

    @staticmethod
    def _video(env, name: str = "v") -> Path:  # type: ignore[no-untyped-def]
        path = env.tmp / f"{name}.clean"
        path.write_bytes(b"video " + name.encode())
        return path

    def test_queued_with_the_saved_style(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            from styles import PRESETS

            await env.db.save_user_prefs(5, PRESETS["viral"].options.to_json())
            self.assertEqual(await env.app.receive_video(env.bot, 5, self._video(env), 21.5), {"ok": 1})
            job = await env.db.claim_next_job()
            self.assertTrue(job.file_id.startswith(APP_VIDEO))
            self.assertEqual((job.user_id, job.chat_id, job.duration_sec, job.style), (5, 5, 21.5, "viral"))
            kept = find_kept(env.tmp, job.file_unique_id)
            assert kept is not None
            self.assertEqual(kept.read_bytes(), b"video v")
            self.assertGreater(kept.stat().st_mtime, time.time() + 17 * 3600)  # 24 hours, not 6
            self.assertEqual(len(env.sent), 1)
            self.assertIn("Navbatda", env.edits[0])

        self._run(body)

    def test_limit_reached_keeps_the_video_behind_a_button(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            await env.app.receive_video(env.bot, 5, self._video(env, "one"), 5.0)
            self.assertEqual(await env.app.receive_video(env.bot, 5, self._video(env, "two"), 6.0), {"ok": 1, "wait": 1})
            text, kw = env.sent[-1]
            self.assertEqual(text, t("uz", "app.cam_wait"))
            data = kw["reply_markup"].inline_keyboard[0][0].callback_data
            self.assertLessEqual(len(data.encode()), 64)

            alerts: list = []
            taken: list = []

            def press(uid: int = 5) -> SimpleNamespace:
                async def answer(text=None, **kw):  # type: ignore[no-untyped-def]
                    if text:
                        alerts.append(text)

                async def reply(text, **kw):  # type: ignore[no-untyped-def]
                    return await env.bot.send_message(uid, text, **kw)

                async def edit_reply_markup(reply_markup=None):  # type: ignore[no-untyped-def]
                    taken.append(reply_markup)

                return SimpleNamespace(from_user=user(uid), data=data, answer=answer,
                                       message=SimpleNamespace(answer=reply, edit_reply_markup=edit_reply_markup))

            tap = handler(env.router.callback_query, "handle_app_video")
            await tap(press(uid=6))  # someone else's button
            self.assertEqual(alerts, [t("uz", "app.cam_gone")])
            await tap(press())  # still no credit
            self.assertEqual(taken, [])
            await env.db.add_payment(user_id=5, charge_id="c", videos=4, stars=100, payload="p")
            await asyncio.gather(tap(press()), tap(press()))  # a double tap
            self.assertEqual(await env.db.get_paid_videos(5), 3)
            self.assertEqual(taken, [None])

        self._run(body)

    def test_gone_after_a_day(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            job = {"file_id": app_video_id(5, "aa"), "file_unique_id": app_video_id(5, "aa"), "file_size_bytes": 5, "duration_sec": 5.0,
                   "media_kind": "video"}

            async def get_job(job_id: int, user_id: int) -> dict:
                return job

            env.db.get_job_for_user = get_job
            msg = message(env.bot)
            msg.reply = msg.answer

            async def answer(*a, **kw):  # type: ignore[no-untyped-def]
                pass

            await handler(env.router.callback_query, "handle_reedit")(
                SimpleNamespace(from_user=user(), data="re:1", answer=answer, message=msg, bot=env.bot))
            self.assertEqual(msg.replies[0][0], t("uz", "app.cam_gone"))

        self._run(body)


class PageTests(unittest.TestCase):
    def test_page_and_receiver_speak_the_same(self) -> None:
        page = PAGE_FILE.read_text(encoding="utf-8")
        for part in ('"X-App-Pass"', '"/up/new"', '"/end"', '"X-App-At"', '"/off"', '"?o="', "ahead: true", "editor-takes", 'JSON.stringify({ a: "camera" })', "width: { ideal: 1920 }"):
            self.assertIn(part, page)
        app = (PAGE_FILE.parent.parent / "app" / "index.html").read_text(encoding="utf-8")
        self.assertIn('"&up=" + b64(', app)
        for text in (page, app):  # nothing waits for Telegram's script
            self.assertIn('<script async id="tgjs"', text)

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_texts_in_all_languages(self) -> None:
        page = PAGE_FILE.read_text(encoding="utf-8")
        table = re.search(r"  var L = (\{[\s\S]*?\n  \});", page)
        assert table is not None
        out = subprocess.run([shutil.which("node"), "-e", f"process.stdout.write(JSON.stringify({table[1]}))"],
                             capture_output=True, text=True, encoding="utf-8", timeout=30)
        texts = json.loads(out.stdout)
        self.assertEqual(set(texts), {"uz", "ru", "kk", "en"})
        for lang, words in texts.items():
            self.assertEqual(set(words), set(texts["uz"]), lang)
            for key, word in words.items():
                self.assertTrue(word.strip(), (lang, key))
                self.assertEqual("{n}" in word, "{n}" in texts["uz"][key], (lang, key))
        for name in set(re.findall(r"\bT\.(\w+)", page)) | set(re.findall(r'say\("(\w+)"', page)):
            self.assertIn(name, texts["uz"])


if __name__ == "__main__":
    unittest.main()
