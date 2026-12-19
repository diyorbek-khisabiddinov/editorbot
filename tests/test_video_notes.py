"""Video notes stay centred across cuts, caption corrections and output shapes."""

import asyncio
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import numpy as np

from config import load_settings
from editor import (
    Piece, VideoProbe, build_cues, build_filtergraph, face_zones, note_crop,
    spread_words, write_ass_subtitles,
)
from styles import FORMATS, POSITIONS, PRO_STYLES, EditOptions

FFMPEG = load_settings(None, require_token=False).ffmpeg_bin


class VideoNoteTests(unittest.TestCase):
    def test_telegram_metadata_and_saved_circle(self):
        square = VideoProbe(1, 384, 384, True)
        y, x = np.ogrid[:128, :128]
        inside = np.hypot(y - 63.5, x - 63.5) < 64

        def detect(probe, native=False):
            return asyncio.run(note_crop(Path("clip.mp4"), probe, FFMPEG, native))

        with patch("editor._run_binary", new_callable=AsyncMock) as sample:
            self.assertEqual(detect(square, True), (0, 0, 384))
            sample.assert_not_awaited()
            flat = bytes([180]) * 128 * 128
            for bg in (0, 255):
                circle = np.where(inside, 130, bg).astype("uint8").tobytes()
                sample.return_value = (0, flat + circle * 2, "")
                self.assertEqual(detect(square), (0, 0, 384))
                self.assertEqual(detect(VideoProbe(1, 1080, 1920, True)), (0, 26, 1080))
                sample.return_value = (0, circle + flat * 2, "")
                self.assertIsNone(detect(square))
            sample.return_value = (1, b"", "unavailable")
            self.assertIsNone(detect(square))

    def test_text_is_outside_the_circle(self):
        probe = VideoProbe(2, 384, 384, True, note_crop=(0, 0, 384))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "note.ass"
            for aspect, (_, w, h) in FORMATS.items():
                zones = face_zones([Piece(0, 2, zoom=True, matte=True)], probe, w, h)
                _, _, top, bottom = zones[0]
                self.assertEqual(top + bottom, h)
                for key in PRO_STYLES:
                    style = EditOptions(captions=key, size="large", motion="rise").caption_style
                    cues = build_cues(spread_words("Bugun ikki kunlik uchrashuvga boramiz", 0, 2), style, 2)
                    for position in POSITIONS:
                        with self.subTest(aspect=aspect, style=key, position=position):
                            conflicts = write_ass_subtitles(
                                cues, style, path, width=w, height=h, position=position,
                                avoid=zones, title="Bugun",
                            )
                            self.assertFalse(conflicts)
                            rows = [s for s in path.read_text(encoding="utf-8").splitlines()
                                    if s.startswith("Dialogue: 1")]
                            self.assertTrue(rows)
                            for row in rows:
                                y = int(re.search(r"\\(?:pos|move)\(\d+,(\d+)", row)[1])
                                self.assertTrue(y < top if position == "top" else y > bottom)

    @unittest.skipUnless(shutil.which(FFMPEG), "FFmpeg required")
    def test_recover_resized_legacy_exports(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "export.mkv"
            for h, crop in [(640, (0, 8, 360)), (450, (28, 0, 302)), (360, (58, 0, 242))]:
                with self.subTest(height=h):
                    x, y, side = crop
                    yy, xx = np.ogrid[:side, :side]
                    frame = np.full((h, 360), 12, dtype=np.uint8)
                    frame[y:y+side, x:x+side] = np.where(
                        np.hypot(xx - side / 2, yy - side / 2) < side / 2, 90, 250,
                    )
                    subprocess.run([
                        FFMPEG, "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gray",
                        "-s", f"360x{h}", "-r", "3", "-i", "-", "-c:v", "ffv1", str(path),
                    ], check=True, input=frame.tobytes() * 3)
                    probe = VideoProbe(1, 360, h, False)
                    self.assertEqual(asyncio.run(note_crop(path, probe, FFMPEG, False)), crop)

    @unittest.skipUnless(shutil.which(FFMPEG), "FFmpeg required")
    def test_rendered_circle_is_centred_and_stable_after_cuts(self):
        # An old caption plan can request both a punch-in and a top matte.
        probe = VideoProbe(1, 320, 320, False, note_crop=(0, 0, 320))
        for aspect, (_, w, h) in FORMATS.items():
            with self.subTest(aspect=aspect):
                graph, label, _ = build_filtergraph(
                    probe=probe, pieces=[Piece(0, .25, zoom=True), Piece(.5, .75, matte=True)],
                    options=EditOptions(aspect=aspect, captions="none"), ass_name=None, fonts_dir=None,
                )
                raw = subprocess.check_output([
                    FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=white:s=320x320:r=4:d=1",
                    "-filter_complex", graph, "-map", label, "-pix_fmt", "gray", "-f", "rawvideo", "-",
                ])
                frames = np.frombuffer(raw, np.uint8).reshape(-1, h, w)
                self.assertEqual(len(frames), 2)
                for frame in frames:
                    xs = np.flatnonzero(frame[h // 2, :] > 200)
                    ys = np.flatnonzero(frame[:, w // 2] > 200)
                    self.assertAlmostEqual(xs.mean(), (w - 1) / 2, delta=1)
                    self.assertAlmostEqual(ys.mean(), (h - 1) / 2, delta=1)
                    self.assertAlmostEqual(len(xs), len(ys), delta=2)
                    self.assertGreater(len(xs), .85 * w)
                    self.assertLess(frame[h // 2 - 400, w // 2 - 400], 180)
