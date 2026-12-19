"""Upload checks, a single local repair and refusal to send a twice-failed file."""
from __future__ import annotations

import asyncio
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import numpy as np

from config import load_settings
from editor import CaptionPlan, Piece, VideoEditor, VideoProbe, _review_faces, spread_words
from render_check import LayoutError, RenderError, Samples, check_streams
from styles import EditOptions

CFG = load_settings(None, require_token=False)


class IntegrityTests(unittest.TestCase):
    def test_final_dimensions_audio_and_clock(self):
        v = dict(codec_type="video", width=720, height=1280, duration="2.01")
        a = dict(codec_type="audio", duration="2")

        def check(*streams):
            return check_streams({"streams": list(streams)}, (1080, 1920), 2., True, 30.)

        self.assertEqual(check(v, a), (720, 1280))
        for streams in [(v,), (a,), (dict(v, width=960), a), (dict(v, duration=".9"), a),
                        (v, dict(a, start_time=".5")), (v, dict(a, duration="1.2")),
                        (dict(v, sample_aspect_ratio="2:1"), a),
                        (dict(v, side_data_list=[dict(rotation=90)]), a)]:
            with self.subTest(streams=streams), self.assertRaises(RenderError):
                check(*streams)

    def test_overlay_collision_clipping_and_missing_contrast(self):
        guide = np.full((360, 360), 128, np.uint8)
        guide[155:180, 142:218] = 0
        guide[161:174, 150:210] = 255
        pair = np.hstack((guide, guide)).tobytes()
        samples = Samples()
        samples.inspect(pair, 360, 360, True)
        samples.finish()
        self.assertEqual(samples.checked, 1)
        with self.assertRaisesRegex(LayoutError, "face"):
            Samples(faces=lambda frame: [(0, .5, .5, .3, .3, 0)]).inspect(pair, 360, 360, True)
        with self.assertRaisesRegex(LayoutError, "boundary"):
            Samples().inspect(np.hstack((guide, np.roll(guide, 180, axis=1))).tobytes(), 360, 360, True)
        with self.assertRaisesRegex(LayoutError, "note"):
            Samples(diameter=220).inspect(pair, 360, 360, True)
        with self.assertRaisesRegex(LayoutError, "reserved"):
            Samples(protected_height=220).inspect(pair, 360, 360, True)
        missing = Samples()
        missing.inspect(np.hstack((np.zeros_like(guide), guide)).tobytes(), 360, 360, True)
        with self.assertRaisesRegex(LayoutError, "contrast"):
            missing.finish()

    @unittest.skipUnless(shutil.which(CFG.ffmpeg_bin), "FFmpeg required")
    def test_real_face_rechecked_on_decoded_pixels(self):
        src = Path(__file__).resolve().parents[1] / "previews" / "premium.mp4"
        raw = subprocess.check_output([
            CFG.ffmpeg_bin, "-v", "error", "-i", str(src), "-frames:v", "1", "-vf", "scale=360:640",
            "-pix_fmt", "gray", "-f", "rawvideo", "-",
        ])
        frame = np.frombuffer(raw, dtype=np.uint8).reshape(640, 360).copy()
        guide = np.full_like(frame, 128)
        # Put a thin strip of text through the cheek of the bundled portrait.
        frame[286:292, 155:200] = guide[286:292, 155:200] = 255
        with self.assertRaisesRegex(LayoutError, "face"):
            Samples(faces=_review_faces).inspect(np.hstack((frame, guide)).tobytes(), 360, 640, True)

    def test_legacy_top_aligned_disc_is_rejected(self):
        yy, xx = np.ogrid[:640, :360]
        for center in (320, 188):
            frame = np.where(np.hypot(xx - 180, yy - center) < 162, 200, 22).astype("uint8")
            samples = Samples(diameter=324)
            samples.inspect(frame.tobytes(), 360, 640, False)
            if center == 320:
                samples.finish()
            else:
                with self.assertRaises(LayoutError):
                    samples.finish()

    def test_bad_result_does_not_loop_or_silently_drop_captions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ed = VideoEditor(CFG, AsyncMock())
            plan = CaptionPlan(spread_words("Bir ikki", 0, 1), [Piece(0, 1, zoom=True)],
                               1, 0, 0, "uz", None, None, None)
            ed._render = AsyncMock(return_value=(root / "out.mp4", ["note.no_burned_captions"]))
            with self.assertRaisesRegex(LayoutError, "captions"):
                asyncio.run(ed._finish_edit(
                    job_id=4, input_path=root / "input", job_dir=root, probe=VideoProbe(1, 480, 720, True),
                    options=EditOptions(), plan=plan, notes=[], progress=None,
                ))
            self.assertEqual(ed._render.await_count, 2)
            retry = ed._render.await_args.kwargs
            self.assertTrue(retry["require_captions"])
            self.assertFalse(retry["pieces"][0].zoom)
            self.assertTrue(retry["pieces"][0].matte)
            self.assertEqual(retry["options"].motion, "off")

    def test_corrupt_file_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.mp4"
            path.write_bytes(b"not a movie")
            ed = VideoEditor(CFG, AsyncMock())
            with patch("editor._probe_info", side_effect=RuntimeError("unreadable")), self.assertRaises(RenderError):
                asyncio.run(ed._verify_render(path, VideoProbe(1, 720, 720, False),
                                              [Piece(0, 1)], EditOptions(), None, 1))

    @unittest.skipUnless(shutil.which(CFG.ffmpeg_bin) and shutil.which(CFG.ffprobe_bin), "FFmpeg required")
    def test_missing_burn_in_is_repaired_and_the_new_mp4_checked(self):
        if " ass " not in subprocess.check_output([CFG.ffmpeg_bin, "-hide_banner", "-filters"], text=True):
            self.skipTest("libass required")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "in.mp4"
            subprocess.run([CFG.ffmpeg_bin, "-v", "error", "-f", "lavfi", "-i",
                            "color=0x303030:s=320x320:d=1:r=12", "-c:v", "libx264", str(src)], check=True)
            ed = VideoEditor(CFG, AsyncMock())
            original = ed._render
            attempts = []

            async def render(**kwargs):
                attempts.append(kwargs["input_path"])
                if len(attempts) == 1:
                    kwargs["ass_name"] = None  # simulate an encoder silently omitting subtitles
                return await original(**kwargs)

            plan = CaptionPlan(spread_words("Bugun yangi video", 0, 1), [Piece(0, 1)],
                               1, 0, 0, "uz", None, None, None)
            events = AsyncMock()
            with (patch.object(ed, "_render", side_effect=render),
                  patch.object(ed, "_verify_render", wraps=ed._verify_render) as verify,
                  patch.object(ed, "_transcribe") as transcribe):
                result = asyncio.run(ed.process_video(
                    job_id=5, input_path=src, job_dir=root, caption_plan=plan, progress=events,
                    options=EditOptions(aspect="1:1", motion="off"),
                ))
            self.assertEqual(attempts, [src.resolve(), src.resolve()])
            self.assertEqual(verify.await_count, 2)
            transcribe.assert_not_called()
            self.assertTrue(result.caption_plan.pieces[0].matte)
            self.assertEqual(result.caption_plan.words, plan.words)
            self.assertEqual(result.notes, [])
            self.assertEqual(list(dict.fromkeys(c.args[0] for c in events.await_args_list)),
                             ["render", "check", "repair", "recheck"])
