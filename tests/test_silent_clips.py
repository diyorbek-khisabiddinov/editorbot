"""Muted video notes, silent and very short clips must render on the first try."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import editor
from ai_router import AiRouter
from config import load_settings
from editor import Piece, VideoEditor, audio_post_chain, loudnorm_input_silent, probe_video
from styles import get_preset

FFMPEG = shutil.which("ffmpeg")


class SilenceDetectionTests(unittest.TestCase):
    def test_inf_and_quiet_are_silent(self) -> None:
        self.assertTrue(loudnorm_input_silent('x {"input_i" : "-inf", "input_tp" : "-inf"}'))
        self.assertTrue(loudnorm_input_silent('{"input_i" : "-91.5"}'))

    def test_speech_and_garbage_are_not(self) -> None:
        self.assertFalse(loudnorm_input_silent('{"input_i" : "-23.4"}'))
        self.assertFalse(loudnorm_input_silent("no json here"))
        self.assertFalse(loudnorm_input_silent('{"other": 1}'))

    def test_chain_without_normalize_has_no_loudnorm(self) -> None:
        options = get_preset("reels_dynamic").options
        for level in ("full", "basic"):
            self.assertNotIn("loudnorm", audio_post_chain(options, level=level, normalize=False))
            self.assertIn("loudnorm", audio_post_chain(options, level=level))


@unittest.skipUnless(FFMPEG, "ffmpeg is not installed")
class SilentClipRenderTests(unittest.TestCase):
    """A 384x384 round video note with a silent track, cut to under 3 s, used to fail in AAC."""

    def setUp(self) -> None:
        editor.set_unusable_filters(set())
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.src = self.tmp / "input.mp4"
        subprocess.run(
            [FFMPEG, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
             "testsrc2=size=384x384:rate=30:duration=2", "-f", "lavfi", "-i",
             "anullsrc=r=48000:cl=mono", "-t", "2", "-c:v", "libx264", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-shortest", str(self.src)],
            check=True,
        )
        settings = load_settings(env_file=None, require_token=False)
        self.ed = VideoEditor(settings, AiRouter(settings.ai))
        self.probe = asyncio.run(probe_video(self.src, settings.ffprobe_bin))

    def test_short_silence_renders_on_first_attempt(self) -> None:
        options = get_preset("reels_dynamic").options
        pieces = [Piece(0.2, 1.4)]
        _stats, silent = asyncio.run(self.ed._measure_loudness(self.src, pieces, options, None))
        self.assertTrue(silent)
        with self.assertNoLogs(editor.logger, level="ERROR"):
            out, notes = asyncio.run(self.ed._render(
                job_id=1, input_path=self.src, job_dir=self.tmp, probe=self.probe, pieces=pieces,
                options=options, ass_name=None, duration=1.2, noise_floor_db=None, progress=None,
            ))
        self.assertTrue(out.exists())
        self.assertEqual(notes, [])


if __name__ == "__main__":
    unittest.main()
