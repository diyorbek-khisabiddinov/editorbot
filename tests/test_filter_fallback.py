"""A missing or broken FFmpeg filter must not fail the video (old FFmpeg builds, odd paths)."""

from __future__ import annotations

import asyncio
import dataclasses
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import editor
from ai_router import AiRouter
from config import load_settings
from editor import (
    DENOISE_MODEL_PATH,
    Piece,
    VideoEditor,
    _filter_path,
    _short_ffmpeg_error,
    audio_post_chain,
    denoise_filter,
    probe_audio_filters,
    set_unusable_filters,
)
from styles import EditOptions

HAS_FFMPEG = shutil.which("ffmpeg") is not None


class FilterSupportTests(unittest.TestCase):
    def tearDown(self) -> None:
        set_unusable_filters([])

    def test_missing_filters_are_left_out_of_the_chain(self) -> None:
        set_unusable_filters({"arnndn", "deesser"})
        dn = denoise_filter(-45.0, Path("m.rnnn"))
        self.assertTrue(dn and dn.startswith("afftdn"))  # RNNoise unusable -> FFT denoiser
        chain = audio_post_chain(EditOptions(audio_mode="studio"), noise_floor_db=-45.0)
        self.assertNotIn("deesser", chain)
        self.assertNotIn("arnndn", chain)
        self.assertIn("dynaudnorm", chain)
        self.assertIn("loudnorm", chain)

    def test_no_denoiser_at_all_when_both_are_unusable(self) -> None:
        set_unusable_filters({"arnndn", "afftdn"})
        self.assertIsNone(denoise_filter(-40.0, Path("m.rnnn")))

    def test_fallback_levels(self) -> None:
        stats = {"input_i": -20.0, "input_tp": -3.0, "input_lra": 5.0, "input_thresh": -30.0, "target_offset": 0.1}
        basic = audio_post_chain(EditOptions(audio_mode="studio"), noise_floor_db=-45.0, loudness=stats, level="basic")
        self.assertEqual(basic, "highpass=f=70,loudnorm=I=-14:TP=-1.5:LRA=9,aresample=48000")
        self.assertEqual(audio_post_chain(EditOptions(audio_mode="studio"), level="plain"), "aresample=48000")

    def test_short_ffmpeg_error_picks_the_reason(self) -> None:
        err = "ffmpeg version 4.2.7\n  built with gcc\nInput #0, mov\n[AVFilterGraph @ 0x1] No such filter: 'deesser'\n"
        self.assertEqual(_short_ffmpeg_error(err), "[AVFilterGraph @ 0x1] No such filter: 'deesser'")


@unittest.skipIf(sys.platform == "win32", "fake ffmpeg is a shell script")
class ProbeTests(unittest.TestCase):
    def tearDown(self) -> None:
        set_unusable_filters([])

    def test_probe_marks_filters_an_old_ffmpeg_lacks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "ffmpeg"
            fake.write_text(
                "#!/bin/sh\nfor a in \"$@\"; do case \"$a\" in *deesser*|*arnndn*)\n"
                "  echo \"[AVFilterGraph @ 0x1] No such filter: 'x'\" >&2; exit 1;; esac; done\nexit 0\n"
            )
            fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
            results = probe_audio_filters(str(fake), rnn_model=Path(tmp) / "m.rnnn")
        self.assertIn("No such filter", results["deesser"])
        self.assertIn("No such filter", results["arnndn"])
        self.assertEqual(results["dynaudnorm"], "ok")
        self.assertFalse(editor.filter_usable("deesser"))
        self.assertTrue(editor.filter_usable("loudnorm"))

    def test_probe_survives_a_missing_binary(self) -> None:
        results = probe_audio_filters("/nonexistent/ffmpeg")
        self.assertTrue(all(r != "ok" for r in results.values()))


@unittest.skipUnless(HAS_FFMPEG and DENOISE_MODEL_PATH.is_file() and sys.platform != "win32",
                     "needs ffmpeg and a POSIX file system")
class OddPathTests(unittest.TestCase):
    def tearDown(self) -> None:
        set_unusable_filters([])

    def test_rnnoise_model_in_a_folder_with_colon_space_and_apostrophe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "C:" / "Users" / "O'zbek aka" / "models"
            folder.mkdir(parents=True)
            model = folder / "rnnoise_speech.rnnn"
            shutil.copyfile(DENOISE_MODEL_PATH, model)
            self.assertIn("\\:", _filter_path(str(model)))
            results = probe_audio_filters("ffmpeg", rnn_model=model)
        self.assertEqual(results["arnndn"], "ok")


def _make_clip(path: Path, seconds: float = 3.0) -> None:
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s=640x360:r=30:d={seconds}",
         "-f", "lavfi", "-i", f"sine=f=220:d={seconds}", "-c:v", "libx264", "-preset", "ultrafast",
         "-c:a", "aac", "-shortest", str(path)],
        check=True,
    )


@unittest.skipUnless(HAS_FFMPEG, "ffmpeg not installed")
class RenderLadderTests(unittest.TestCase):
    def _render(self, broken: str, ass: bool) -> tuple[Path, list[str], list[str]]:
        real = editor._run_ffmpeg_with_progress
        graphs: list[str] = []

        async def picky(cmd, **kw):  # type: ignore[no-untyped-def]
            graph = cmd[cmd.index("-filter_complex") + 1]
            graphs.append(graph)
            if broken in graph:
                return 1, f"[AVFilterGraph @ 0x1] No such filter: '{broken}'\nError initializing complex filters."
            return await real(cmd, **kw)

        async def scenario(tmp: Path) -> tuple[Path, list[str]]:
            src = tmp / "in.mp4"
            _make_clip(src)
            ass_name = None
            if ass:
                (tmp / "captions.ass").write_text(
                    "[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\n\n[V4+ Styles]\n"
                    "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
                    "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
                    "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
                    "Style: Default,Arial,60,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,10,10,10,1\n\n"
                    "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                    "Dialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,Salom\n",
                    encoding="utf-8",
                )
                ass_name = "captions.ass"
            settings = load_settings(env_file=None, require_token=False)
            ed = VideoEditor(settings, AiRouter(settings.ai))
            probe = await editor.probe_video(src)
            pieces = [Piece(0.0, 1.4, fade_out=True), Piece(1.6, 3.0, zoom=True, fade_in=True)]
            with mock.patch.object(editor, "_run_ffmpeg_with_progress", picky):
                out, notes = await ed._render(
                    job_id=1, input_path=src, job_dir=tmp, probe=probe, pieces=pieces,
                    options=EditOptions(audio_mode="studio", zoom=True, color=True), ass_name=ass_name, duration=2.8,
                    noise_floor_db=-45.0, progress=None,
                )
            self.assertTrue(out.exists() and out.stat().st_size > 0)
            return out, notes

        with tempfile.TemporaryDirectory() as tmp:
            out, notes = asyncio.run(scenario(Path(tmp)))
        return out, notes, graphs

    def test_broken_audio_filter_falls_back_to_basic_audio(self) -> None:
        _out, notes, graphs = self._render("deesser", ass=False)
        self.assertEqual(len(graphs), 3)  # full, safe, safe + basic audio
        self.assertNotIn("deesser", graphs[-1])
        self.assertIn("loudnorm", graphs[-1])
        self.assertEqual(notes, [])

    def test_broken_captions_still_deliver_the_video(self) -> None:
        _out, notes, graphs = self._render("ass=filename", ass=True)
        self.assertNotIn("ass=filename", graphs[-1])
        self.assertEqual(notes, ["note.no_burned_captions"])


class WorkerErrorReportTests(unittest.TestCase):
    def _run_failing_job(self, user_id: int, admins: set[int]) -> tuple[list[tuple[int, str]], list[str]]:
        from db import Job
        from worker import JobWorker, short_error

        sent: list[tuple[int, str]] = []
        statuses: list[str] = []

        class FakeBot:
            async def get_file(self, file_id, **_kw):  # type: ignore[no-untyped-def]
                return SimpleNamespace(file_path="videos/x.mp4")

            async def download_file(self, path, destination, **_kw):  # type: ignore[no-untyped-def]
                Path(destination).write_bytes(b"0")

            async def edit_message_text(self, *, text, **kw):  # type: ignore[no-untyped-def]
                statuses.append(text)

            async def send_message(self, chat_id, text, **kw):  # type: ignore[no-untyped-def]
                sent.append((chat_id, text))

        class FakeDb:
            async def get_ui_lang(self, user_id):  # type: ignore[no-untyped-def]
                return "uz"

            async def mark_failed(self, job_id, msg, stage=None):  # type: ignore[no-untyped-def]
                pass

        class FailingEditor:
            async def process_video(self, **kw):  # type: ignore[no-untyped-def]
                await kw["progress"]("render", 0.1)
                raise RuntimeError("FFmpeg render failed: #1: No such filter: 'deesser'")

        with tempfile.TemporaryDirectory() as tmp:
            settings = load_settings(env_file=None, require_token=False)
            settings = dataclasses.replace(settings, tmp_dir=Path(tmp), admin_ids=admins)
            worker = JobWorker(bot=FakeBot(), db=FakeDb(), editor=FailingEditor(), settings=settings)  # type: ignore[arg-type]
            job = Job(id=7, user_id=user_id, chat_id=user_id, status_message_id=55, file_id="f",
                      file_unique_id=None, file_size_bytes=1, duration_sec=5.0, style="reels_dynamic",
                      status="processing", error_message=None, created_at=0.0, started_at=0.0, finished_at=None)
            asyncio.run(worker._execute_job(job))
        self.assertIn("RuntimeError", short_error(RuntimeError("x")))
        return sent, statuses

    def test_admins_get_the_real_reason_users_get_a_friendly_text(self) -> None:
        sent, statuses = self._run_failing_job(user_id=100, admins={1})
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0], 1)
        self.assertIn("No such filter", sent[0][1])
        self.assertIn("bosqich: render", sent[0][1])
        self.assertNotIn("No such filter", statuses[-1])  # the user sees only the friendly message

    def test_admin_sender_sees_the_reason_in_the_status(self) -> None:
        sent, statuses = self._run_failing_job(user_id=1, admins={1})
        self.assertEqual(sent, [])  # no duplicate private alert
        self.assertIn("No such filter", statuses[-1])


if __name__ == "__main__":
    unittest.main()
