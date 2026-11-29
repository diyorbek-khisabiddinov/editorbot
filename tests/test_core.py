"""Unit tests for core editing, config, styles, and key rotation logic."""

from __future__ import annotations

import asyncio
import sys
import tempfile
import types
import unittest
from pathlib import Path

# Provide a lightweight httpx stub when running in a bare Python environment without deps.
if "httpx" not in sys.modules:
    httpx_stub = types.ModuleType("httpx")
    httpx_stub.TimeoutException = type("TimeoutException", (Exception,), {})
    httpx_stub.NetworkError = type("NetworkError", (Exception,), {})
    httpx_stub.HTTPStatusError = type("HTTPStatusError", (Exception,), {})
    httpx_stub.AsyncClient = object
    sys.modules["httpx"] = httpx_stub

from config import load_settings
from editor import (
    SubtitleCue,
    VideoProbe,
    _build_ffmpeg_filtergraph,
    cleanup_stale_tmp,
    compute_keep_intervals,
    remap_cues,
    remap_timestamp,
    write_ass_subtitles,
)
from key_manager import KeyManager, RetryableKeyError
from styles import STYLES, get_style


class StylesTests(unittest.TestCase):
    def test_presets_exist(self) -> None:
        self.assertIn("reels_dynamic", STYLES)
        self.assertIn("reels_clean", STYLES)
        self.assertIn("stories_natural", STYLES)
        self.assertEqual(get_style("unknown_style").key, "reels_clean")


class EditorLogicTests(unittest.TestCase):
    def test_compute_keep_intervals_preserves_short_pauses(self) -> None:
        style = get_style("reels_clean")  # min_silence_to_trim_sec=0.90
        # Gap between 2.0 and 2.5 is 0.50s (< 0.90s), so it should be merged/preserved
        speech = [(0.5, 2.0), (2.5, 4.0)]
        intervals = compute_keep_intervals(speech, total_duration=5.0, style=style)
        self.assertEqual(len(intervals), 1)
        self.assertLess(intervals[0][0], 0.5)
        self.assertGreater(intervals[0][1], 4.0)

    def test_compute_keep_intervals_trims_long_silence_with_natural_pause(self) -> None:
        style = get_style("reels_dynamic")  # min_silence_to_trim_sec=0.70, keep_pause_sec=0.28
        # Gap between 2.0 and 5.0 is 3.0s (> 0.70s), so it should be split with a natural pause
        speech = [(0.5, 2.0), (5.0, 7.0)]
        intervals = compute_keep_intervals(speech, total_duration=8.0, style=style)
        self.assertEqual(len(intervals), 2)
        # Kept gap = (5.0 - 0.14) - (2.0 + 0.14) -> removed ~2.72s, leaving ~0.28s pause
        self.assertAlmostEqual(intervals[0][1], 2.14, places=2)
        self.assertAlmostEqual(intervals[1][0], 4.86, places=2)

    def test_remap_timestamp_and_cues(self) -> None:
        keep = [(0.0, 2.0), (5.0, 8.0)]
        self.assertAlmostEqual(remap_timestamp(1.5, keep), 1.5, places=3)
        self.assertAlmostEqual(remap_timestamp(6.0, keep), 3.0, places=3)

        cues = [
            SubtitleCue(start=0.5, end=1.8, text="First line"),
            SubtitleCue(start=5.2, end=7.0, text="Second line"),
        ]
        remapped = remap_cues(cues, keep)
        self.assertEqual(len(remapped), 2)
        self.assertAlmostEqual(remapped[1].start, 2.2, places=3)
        self.assertAlmostEqual(remapped[1].end, 4.0, places=3)

    def test_write_ass_subtitles_and_cleanup_stale_tmp(self) -> None:
        style = get_style("stories_natural")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ass_path = tmp_path / "subs.ass"
            write_ass_subtitles(
                [SubtitleCue(start=0.1, end=1.5, text="Hello {world}")],
                style,
                ass_path,
            )
            content = ass_path.read_text(encoding="utf-8")
            self.assertIn("PlayResX: 1080", content)
            self.assertIn("Hello \\{world\\}", content)

            (tmp_path / "job_123").mkdir()
            (tmp_path / "keep_me").mkdir()
            removed = cleanup_stale_tmp(tmp_path)
            self.assertEqual(removed, 1)
            self.assertFalse((tmp_path / "job_123").exists())
            self.assertTrue((tmp_path / "keep_me").exists())

    def test_build_ffmpeg_filtergraph_landscape_vs_portrait(self) -> None:
        landscape = VideoProbe(duration_sec=10.0, width=1920, height=1080, has_audio=True)
        fg_land, v_out, a_out = _build_ffmpeg_filtergraph(
            probe=landscape, keep_intervals=[(0.0, 10.0)], ass_path=None
        )
        self.assertIn("boxblur=20:5", fg_land)
        self.assertEqual(v_out, "[v916]")
        self.assertEqual(a_out, "[aout]")

        portrait = VideoProbe(duration_sec=10.0, width=1080, height=1920, has_audio=False)
        fg_port, v_out2, a_out2 = _build_ffmpeg_filtergraph(
            probe=portrait, keep_intervals=[(0.0, 10.0)], ass_path=None
        )
        self.assertNotIn("boxblur", fg_port)
        self.assertEqual(v_out2, "[v916]")
        self.assertEqual(a_out2, "")


class KeyManagerTests(unittest.TestCase):
    def test_rotation_and_fallback(self) -> None:
        now = 100.0
        km = KeyManager(["key-1", "key-2"], cooldown_sec=60, time_fn=lambda: now)

        seen: list[str] = []

        async def op_second_succeeds(key: str) -> str:
            seen.append(key)
            if key == "key-1":
                raise RetryableKeyError("429 rate limit", status_code=429)
            return f"ok:{key}"

        res = asyncio.run(
            km.execute_with_fallback(op_second_succeeds, lambda: "fallback")
        )
        self.assertEqual(res, "ok:key-2")
        self.assertEqual(seen, ["key-1", "key-2"])
        self.assertEqual(km.available_count(), 1)

        async def op_all_fail(key: str) -> str:
            raise RetryableKeyError("quota exceeded", status_code=429)

        res2 = asyncio.run(km.execute_with_fallback(op_all_fail, lambda: "local-fallback"))
        self.assertEqual(res2, "local-fallback")
        self.assertEqual(km.available_count(), 0)


class ConfigTests(unittest.TestCase):
    def test_load_settings_defaults(self) -> None:
        settings = load_settings(env_file=None, require_token=False)
        self.assertEqual(settings.max_duration_sec, 120)
        self.assertEqual(settings.whisper_compute_type, "int8")


if __name__ == "__main__":
    unittest.main()
