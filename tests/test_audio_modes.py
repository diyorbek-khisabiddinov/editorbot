"""Audio preferences and end-to-end preservation of original sound."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import editor
from ai_router import AiRouter
from bot import PendingSelection, create_router, render_panel
from config import load_settings
from editor import Piece, VideoEditor, audio_post_chain, probe_video
from i18n import LANGS, option_title
from styles import AUDIO_MODES, PRESETS, EditOptions


class AudioModeTests(unittest.TestCase):
    def test_defaults_and_old_preferences(self):
        for preset in PRESETS.values():
            self.assertEqual(preset.options.audio_mode, "natural")
        for raw in (None, '{}', '{"audio_fix":true}', '{"audio_mode":"invalid"}'):
            self.assertEqual(EditOptions.from_json(raw).audio_mode, "natural")
        self.assertEqual(EditOptions.from_json('{"audio_fix":false}').audio_mode, "original")
        for mode in AUDIO_MODES:
            options = EditOptions(audio_mode=mode)
            self.assertEqual(EditOptions.from_json(options.to_json()), options)

    def test_picker_and_saved_mode(self):
        item = PendingSelection(7, 7, None, None, 0, 0, 0, EditOptions())
        for lang in LANGS:
            item.lang = lang
            item.screen = "more"
            text, markup = render_panel("x", item, has_ai=False)
            self.assertIn(option_title(lang, "audio_mode", "natural"), text)
            self.assertIn("m:x:pick:audio_mode", [b.callback_data for row in markup.inline_keyboard for b in row])
            item.screen = "pick:audio_mode"
            text, markup = render_panel("x", item, has_ai=False)
            buttons = [b for row in markup.inline_keyboard for b in row]
            for mode in AUDIO_MODES:
                self.assertIn(option_title(lang, "audio_mode", mode), text)
                button = next(b for b in buttons if b.callback_data == f"s:x:audio_mode:{mode}")
                self.assertEqual(button.text.startswith("✅"), mode == "natural")

        async def scenario():
            db = AsyncMock()
            router = create_router(db=db, settings=load_settings(None, require_token=False), pending={"x": item})
            handlers = {h.callback.__name__: h.callback for h in router.callback_query.handlers}
            cb = SimpleNamespace(from_user=SimpleNamespace(id=7), message=AsyncMock(), answer=AsyncMock())
            for cb.data in ("s:x:audio_mode:original", "p:x:pro"):
                await handlers["handle_option"](cb)
                self.assertEqual(item.options.audio_mode, "original")
            cb.data = "go:x"
            await handlers["handle_go"](cb)
            db.save_user_prefs.assert_awaited_once_with(7, item.options.to_json())

        asyncio.run(scenario())

    def test_natural_is_light_and_original_bypasses_every_filter(self):
        for level in ("full", "basic", "plain"):
            self.assertEqual(audio_post_chain(EditOptions(audio_mode="original"), level=level), "")
        self.assertEqual(audio_post_chain(EditOptions(), noise_floor_db=-70), "aresample=48000")
        chain = audio_post_chain(EditOptions(), noise_floor_db=-45, loudness={"input_i": -25})
        self.assertEqual(chain, "afftdn=nf=-43:nr=5,aresample=48000")
        with patch("editor.filter_usable", return_value=False):
            self.assertEqual(audio_post_chain(EditOptions(), noise_floor_db=-45), "aresample=48000")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs FFmpeg")
class OriginalRenderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        settings = load_settings(None, require_token=False)
        self.ed = VideoEditor(settings, AiRouter(settings.ai))
        self.src = self.root / "in.mp4"

    def ffmpeg(self, *args):
        return subprocess.check_output([self.ed.settings.ffmpeg_bin, "-v", "error", *args])

    def render(self, pieces, codec="aac", mode="original"):
        self.ffmpeg("-f", "lavfi", "-i", "color=size=128x128:rate=25:duration=2",
                    "-f", "lavfi", "-i", "aevalsrc=0.2*sin(900*t)|0.1*cos(630*t):s=44100:d=2",
                    "-c:v", "libx264", "-c:a", codec, str(self.src))
        probe = asyncio.run(probe_video(self.src, self.ed.settings.ffprobe_bin))
        with patch.object(self.ed, "_measure_loudness", side_effect=AssertionError("unexpected normalization")):
            output, notes = asyncio.run(self.ed._render(
                job_id=1, input_path=self.src, job_dir=self.root, probe=probe, pieces=pieces,
                options=EditOptions(audio_mode=mode, aspect="1:1"), ass_name=None,
                duration=sum(p.end - p.start for p in pieces), noise_floor_db=-40, progress=None,
            ))
        self.assertEqual(notes, [])
        return output

    def test_uncut_aac_packets_are_identical_even_with_zoom(self):
        out = self.render([Piece(0, 1), Piece(1, 2, zoom=True)])
        def packets(path):
            return self.ffmpeg("-i", str(path), "-map", "0:a:0", "-c:a", "copy", "-f", "data", "-")
        self.assertEqual(packets(self.src), packets(out))

    def test_cut_keeps_exact_stereo_samples_without_fades_or_resampling(self):
        pieces = [Piece(0.2, 0.8, fade_out=True), Piece(1.2, 1.8, fade_in=True)]
        out = self.render(pieces, codec="alac")

        def samples(path):
            return self.ffmpeg("-i", str(path), "-map", "0:a:0", "-f", "s24le", "-")

        original = samples(self.src)
        tenth = 4410 * 2 * 3  # 44.1 kHz, stereo, 24-bit
        self.assertEqual(samples(out), original[2 * tenth:8 * tenth] + original[12 * tenth:18 * tenth])

    def test_aac_cuts_preserve_sample_count_and_signal_at_24_bit_precision(self):
        import numpy as np

        out = self.render([Piece(0, 0.8, fade_out=True), Piece(1.2, 1.6, fade_in=True)])

        def samples(path):
            raw = self.ffmpeg("-i", str(path), "-map", "0:a:0", "-f", "f32le", "-")
            return np.frombuffer(raw, dtype="<f4").reshape(-1, 2)

        source = samples(self.src)
        expected = np.concatenate([source[:35280], source[52920:70560]])
        np.testing.assert_allclose(samples(out), expected, rtol=0, atol=2 ** -23)

    def test_incompatible_container_falls_back_to_lossless(self):
        render = editor._run_ffmpeg_with_progress
        codecs = []

        async def reject_copy(cmd, **kwargs):
            codecs.append(cmd[cmd.index("-c:a") + 1])
            if codecs[-1] == "copy":
                return 1, "Could not find tag for codec"
            return await render(cmd, **kwargs)

        with patch("editor._run_ffmpeg_with_progress", reject_copy):
            self.render([Piece(0, 2)])
        self.assertEqual(codecs, ["copy", "alac"])

    def test_natural_renders_without_studio_normalization(self):
        out = self.render([Piece(0, 2)], mode="natural")
        self.assertTrue(asyncio.run(probe_video(out, self.ed.settings.ffprobe_bin)).has_audio)

    def test_upload_retries_never_recompress_original_sound(self):
        path = self.root / "output.mp4"
        path.write_bytes(b"video")
        fake = SimpleNamespace(settings=SimpleNamespace(max_output_mb=0, ffmpeg_bin="ffmpeg",
                                                       ffprobe_bin="ffprobe", ffmpeg_preset="fast"))
        calls = []
        async def run(cmd):
            calls.append(cmd)
            return 0, "400000", ""
        with patch("editor._run_subprocess", run):
            asyncio.run(VideoEditor._fit_size(fake, path, 2, 3000, 1, preserve_audio=True))
        self.assertEqual(len(calls), 3)
        for cmd in calls[1:]:
            self.assertEqual(cmd[cmd.index("-c:a") + 1], "copy")
