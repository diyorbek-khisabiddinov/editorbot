"""Correcting subtitles and downloading links inside the Mini App."""

from __future__ import annotations

import asyncio
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app_links import KEEP_VIDEOS, AppLinks
from app_upload import APP_KEEP_HOURS, app_video_id
from config import Settings
from downloader import Admission, Downloaded, LinkError, keep_for_a_day
from editor import CaptionPlan, Piece, Word
from i18n import LANGS, t
from tests.test_app_api import Base

TIKTOK = "https://www.tiktok.com/@a/video/12345"


def plan() -> CaptionPlan:
    return CaptionPlan(
        words=[Word(0.1, 0.4, "Narxi"), Word(0.4, 0.8, "yuz."), Word(1.0, 1.4, "Salom!")],
        pieces=[Piece(0, 1.6)], duration=1.6, cut_count=0, removed_sentences=0, language="uz",
        title=None, emphasis=None, noise_floor_db=None)


class SubtitlesTests(Base):
    async def edited(self, env, user_id: int = 5) -> int:  # type: ignore[no-untyped-def]
        return await self.job(env, user_id=user_id, caption_plan_json=plan().to_json())

    def test_the_lines_are_shown_and_corrected(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            job = await self.edited(env)
            plain = await self.job(env)
            rows = {j["id"]: j for j in (await env.ask("GET", "/app/jobs"))[1]["jobs"]}
            self.assertEqual((rows[job].get("c"), rows[plain].get("c")), (1, None))
            status, got = await env.ask("POST", "/app/subs", {"job": job})
            self.assertEqual((status, got["lines"]), (200, [[0.1, 0.8, "Narxi yuz."], [1.0, 1.4, "Salom!"]]))

            await env.db._require_conn().execute("DELETE FROM jobs WHERE id = ?;", (plain,))  # two free videos a day here
            self.assertEqual(env.sent, [])
            _status, done = await env.ask("POST", "/app/subfix", {"job": job, "c": {"0": "  Narxi   yuz ming. ", "1": "Salom!"}})
            self.assertEqual(done["ok"], 1, done)
            self.assertEqual(done["jobs"][0]["st"], "wait")
            row = (await env.db.fetch_all("SELECT * FROM jobs ORDER BY id DESC LIMIT 1;"))[0]
            self.assertEqual((row["status"], row["file_id"], row["chat_id"], row["style"]), ("pending", "f", 5, "viral"))
            words = CaptionPlan.from_json(row["caption_plan"]).words
            self.assertEqual([w.text for w in words], ["Narxi", "yuz", "ming.", "Salom!"])
            self.assertEqual((words[0].start, words[-1]), (0.1, Word(1.0, 1.4, "Salom!")))
            self.assertEqual(len(env.sent), 1)  # "in the queue", like every other edit
            # The first video keeps its own text.
            self.assertEqual((await env.ask("POST", "/app/subs", {"job": job}))[1]["lines"][0][2], "Narxi yuz.")

        self.go(body)

    def test_one_video_by_its_number(self) -> None:
        """The button under a finished video names it, however old it is."""
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            job, theirs = await self.edited(env), await self.edited(env, 6)
            await env.db._require_conn().execute("UPDATE jobs SET created_at = 5;")  # long out of the list
            self.assertEqual((await env.ask("GET", "/app/jobs"))[1]["jobs"], [])
            got = (await env.ask("POST", "/app/job", {"job": job}))[1]["job"]
            self.assertEqual((got["id"], got["st"], got["c"], "v" in got), (job, "done", 1, False))
            for number in (theirs, 999):
                self.assertEqual(await env.ask("POST", "/app/job", {"job": number}), (200, {"job": None}))
            for bad in ({}, {"job": str(job)}, {"job": True}, {"job": 0}, {"job": 1 << 80}):
                self.assertEqual((await env.ask("POST", "/app/job", bad))[0], 400, str(bad))

        self.go(body)

    def test_what_does_not_fit_is_refused(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            job, theirs = await self.edited(env), await self.edited(env, 6)
            for bad in ({}, {"job": job}, {"job": job, "c": {}}, {"job": job, "c": []}, {"job": job, "c": {"0": 5}}, {"job": job, "c": {"-1": "a"}},
                        {"job": job, "c": {"x": "a"}}, {"job": str(job), "c": {"0": "a"}}, {"job": True, "c": {"0": "a"}}, {"job": 1 << 80, "c": {"0": "a"}},
                        {"job": job, "c": {str(i): "a" for i in range(500)}}, {"job": job, "c": {"0": "Narxi yuz."}}):  # the last one changes nothing
                self.assertEqual((await env.ask("POST", "/app/subfix", bad))[0], 400, str(bad)[:80])
            for changes, line in (({"0": " "}, 0), ({"1": "a " * 21}, 1), ({"0": "ok", "1": "x" * 241}, 1), ({"7": "yo'q"}, 7)):
                _status, got = await env.ask("POST", "/app/subfix", {"job": job, "c": changes})
                self.assertEqual((got["ok"], got["bad"]), (0, line))
                self.assertIn("20", got["text"])
            for path, more in (("/app/subs", {}), ("/app/subfix", {"c": {"0": "a"}})):
                for number in (theirs, 999):
                    _status, got = await env.ask("POST", path, {"job": number, **more})
                    self.assertEqual(got["text"], t("uz", "subedit.unavailable"))
                    self.assertNotIn("lines", got)
            self.assertEqual(env.sent, [])
            self.assertEqual(len(await env.db.fetch_all("SELECT id FROM jobs;")), 2)

        self.go(body)

    def test_limits_hold_and_nothing_is_written_to_the_chat(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            job = await self.edited(env)
            await self.job(env)  # two free videos a day here
            _status, got = await env.ask("POST", "/app/subfix", {"job": job, "c": {"0": "Boshqa gap."}})
            self.assertEqual(got["ok"], 0)
            self.assertTrue(got["text"])
            self.assertEqual(env.sent, [])

        self.go(body)

    def test_gone_when_the_upload_is_gone(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            name = app_video_id(5, "a" * 16)
            job = await self.edited(env)
            await env.db._require_conn().execute("UPDATE jobs SET file_id = ?, file_unique_id = ? WHERE id = ?;", (name, name, job))
            self.assertNotIn("c", (await env.ask("GET", "/app/jobs"))[1]["jobs"][0])
            src = env.tmp / "v.mp4"
            src.write_bytes(b"video")
            keep_for_a_day(env.tmp, name, src, APP_KEEP_HOURS)
            self.assertEqual((await env.ask("GET", "/app/jobs"))[1]["jobs"][0]["c"], 1)
            await env.db._require_conn().execute("UPDATE jobs SET finished_at = ? WHERE id = ?;", (time.time() - 8 * 86400, job))
            self.assertIn("text", (await env.ask("POST", "/app/subs", {"job": job}))[1])

        self.go(body)


class FakeDownloader:
    def __init__(self, tmp: Path) -> None:
        self.tmp, self.available, self.active, self.failures = tmp, True, 0, []
        self.settings = SimpleNamespace(max_duration_sec=600, user_hourly_limit=15)
        self.admission = Admission(True)
        self.error: Exception | None = None
        self.seconds = 20.0
        self.go = asyncio.Event()
        self.calls: list[str] = []

    def admit(self, user_id: int, unlimited: bool = False) -> Admission:
        if self.admission.allowed:
            self.active += 1
        return self.admission

    def release(self, user_id: int) -> None:
        self.active -= 1

    async def fetch(self, url, platform, on_stage, on_progress):  # type: ignore[no-untyped-def]
        self.calls.append(url)
        await on_stage("download")
        await on_progress(40.0)
        await self.go.wait()
        if self.error is not None:
            raise self.error
        work = self.tmp / f"link_{len(self.calls)}"
        work.mkdir()
        (work / "v.mp4").write_bytes(b"video %d" % len(self.calls))
        return Downloaded(work / "v.mp4", work, platform, self.seconds, 720, 1280, 7)

    async def record_failure(self, *a) -> None:  # type: ignore[no-untyped-def]
        self.failures.append(a)


class LinkTests(Base):
    def links(self, env) -> FakeDownloader:  # type: ignore[no-untyped-def]
        d = FakeDownloader(env.tmp)
        env.app.links = AppLinks(downloader=d, settings=Settings(bot_token="1:x", tmp_dir=env.tmp, max_duration_sec=60),  # type: ignore[arg-type]
                                 log=env.db.log_event, in_use=env.db.file_in_use)
        return d

    @staticmethod
    async def settle(env) -> None:  # type: ignore[no-untyped-def]
        await asyncio.gather(*list(env.app.links._tasks), return_exceptions=True)

    def test_a_link_becomes_a_video_in_the_app(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            self.assertNotIn("dl", (await env.ask("GET", "/app/state"))[1])
            d = self.links(env)
            self.assertEqual((await env.ask("GET", "/app/state"))[1]["dl"], 1)
            _status, got = await env.ask("POST", "/app/link", {"t": f"mana: {TIKTOK} zo'r"})
            self.assertEqual((got["ok"], got["jobs"][0]["st"]), (1, "get"))
            await asyncio.sleep(0)
            row = (await env.ask("GET", "/app/jobs"))[1]["jobs"][0]
            self.assertEqual((row["st"], row["p"], row["w"], row["s"]), ("get", 40, "Yuklab olyapman", "TikTok"))
            # The same link again, from an impatient tap: still one download.
            self.assertEqual((await env.ask("POST", "/app/link", {"t": TIKTOK}))[1]["ok"], 1)
            d.go.set()
            await self.settle(env)
            rows = (await env.ask("GET", "/app/jobs"))[1]["jobs"]
            self.assertEqual(([r["st"] for r in rows], rows[0]["d"], rows[0]["x"], len(d.calls), d.active), (["got"], 20, 1, 1, 0))
            path, name = env.api.video(rows[0]["v"])
            self.assertEqual((path.read_bytes(), name), (b"video 1", "video.mp4"))
            for other in (rows[0]["v"].replace("5.", "6.", 1), rows[0]["v"][:-1] + "x"):
                self.assertIsNone(env.api.video(other))
            self.assertEqual((env.sent, list(env.tmp.glob("link_*"))), ([], []))
            kinds = [r["kind"] for r in await env.db.fetch_all("SELECT kind FROM events WHERE kind LIKE 'link%' ORDER BY rowid;")]
            self.assertEqual(kinds, ["link_in", "link_ok"])

            _status, got = await env.ask("POST", "/app/linkedit", {"v": rows[0]["id"]})
            self.assertEqual(got["ok"], 1, got)
            states = {r["st"]: r for r in got["jobs"]}
            self.assertEqual((set(states), states["got"]["x"]), ({"wait", "got"}, 2))
            self.assertEqual((await env.ask("POST", "/app/linkedit", {"v": rows[0]["id"]}))[1]["ok"], 0)  # a double tap
            job = (await env.db.fetch_all("SELECT * FROM jobs;"))
            self.assertEqual((len(job), job[0]["file_id"], job[0]["duration_sec"]), (1, app_video_id(5, rows[0]["id"]), 20.0))

        self.go(body)

    def test_nobody_elses(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            d = self.links(env)
            d.go.set()
            await env.app.links.start(6, TIKTOK, "uz")
            await self.settle(env)
            token = env.app.links.of(6)[0][0]
            self.assertEqual((await env.ask("GET", "/app/jobs"))[1]["jobs"], [])
            self.assertEqual((await env.ask("POST", "/app/linkedit", {"v": token}))[1]["ok"], 0)

        self.go(body)

    def test_why_not(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            self.assertEqual((await env.ask("POST", "/app/link", {"t": TIKTOK}))[0], 400)  # links are switched off
            d = self.links(env)
            for text, key in (("salom", "dl.no_link"), ("", "dl.no_link"), ("https://example.com/v", "dl.unsupported")):
                got = (await env.ask("POST", "/app/link", {"t": text}))[1]
                self.assertEqual((got["ok"], got["text"][:12]), (0, t("uz", key, sites="").split("\n")[0][:12]))
            for bad in ({}, {"t": 5}, {"t": [TIKTOK]}):
                self.assertEqual((await env.ask("POST", "/app/link", bad))[0], 400)
            for bad in ({}, {"v": "../x"}, {"v": 5}):
                self.assertEqual((await env.ask("POST", "/app/linkedit", bad))[0], 400)
            for reason in ("user_busy", "hourly", "queue_full", "off"):
                d.admission = Admission(False, reason, retry_after_sec=100)
                got = (await env.ask("POST", "/app/link", {"t": TIKTOK}))[1]
                self.assertEqual((got["ok"], bool(got["text"]), got["jobs"], d.active), (0, True, [], 0), reason)
            d.admission = Admission(True)
            d.go.set()
            for error, reason in ((LinkError("private", "x"), "private"), (RuntimeError("boom"), "other")):
                d.error = error
                await env.ask("POST", "/app/link", {"t": TIKTOK})
                await self.settle(env)
                rows = (await env.ask("GET", "/app/jobs"))[1]["jobs"]
                self.assertEqual(([r["st"] for r in rows], d.active), (["bad"], 0))  # the older failure is gone from the list
                self.assertEqual(rows[0]["y"], t("uz", f"dl.e.{reason}", platform="TikTok", sites="", max_dur=""))
            self.assertEqual([f[1] for f in d.failures], ["private"])
            self.assertEqual(env.sent, [])

        self.go(body)

    def test_too_long_to_edit_and_room_for_new_ones(self) -> None:
        async def body(env) -> None:  # type: ignore[no-untyped-def]
            d = self.links(env)
            d.go.set()
            d.seconds = 500.0
            for i in range(KEEP_VIDEOS + 1):
                await env.app.links.start(5, f"{TIKTOK}{i}", "uz")
                await self.settle(env)
                if i == 0:
                    first, video = env.app.links.of(5)[0]
                    self.assertFalse(video.editable)
                    kept = env.app.links.path(5, first)
                    name = app_video_id(5, first)
                    await env.db.enqueue_job(user_id=5, chat_id=5, file_id=name, file_unique_id=name, file_size_bytes=1,
                                             duration_sec=5, style="x", options_json="{}")
            self.assertTrue(kept.is_file())  # the oldest is in the queue: it stays
            await env.db._require_conn().execute("UPDATE jobs SET status = 'done';")
            await env.app.links._make_room(5)
            self.assertFalse(kept.exists())
            self.assertEqual(len(env.app.links.of(5)), KEEP_VIDEOS)
            with patch("app_links.shutil.disk_usage", return_value=SimpleNamespace(free=1024**3)):
                await env.app.links._make_room(5)
            self.assertEqual(len(env.app.links.of(5)), 1)

        self.go(body)

    def test_texts(self) -> None:
        for lang in LANGS:
            for stage in ("queued", "download", "convert", "compress"):
                self.assertTrue(t(lang, f"dl.app_{stage}"))


if __name__ == "__main__":
    unittest.main()
