"""Professional presets, face-safe placement, bot controls and selective audio review."""

from __future__ import annotations

import asyncio
import re
import shutil
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import numpy as np

from ai_tasks import EditPlan, _clean_lines, edit_transcript
from bot import PICK_FIELDS, PendingSelection, create_router, matching_preset, render_panel
from config import load_settings
from editor import (
    _filter_path,
    CaptionPlan,
    Piece,
    VideoEditor,
    VideoProbe,
    _free_top,
    _unique_faces,
    build_cues,
    detect_face_track,
    face_zones,
    frame_pieces,
    gap_sentences,
    probe_video,
    split_sentences,
    spread_words,
    write_ass_subtitles,
)
from i18n import LANGS, t
from styles import CLASSIC_PRESETS, FORMATS, PRESETS, PRO_STYLES, EditOptions, apply_preset, choose_style
from textfit import supported_font

ROOT = Path(__file__).resolve().parents[1]
CFG = load_settings(None, require_token=False)


class SettingsTests(unittest.TestCase):
    def test_all_presets_and_local_selection(self):
        self.assertEqual(len(PRO_STYLES), 8)
        self.assertEqual(len(CLASSIC_PRESETS), 6)
        for key, preset in PRESETS.items():
            opts = EditOptions.from_json(preset.options.to_json())
            self.assertEqual(matching_preset(opts), key)
            self.assertGreater((ROOT / "previews" / f"{key}.mp4").stat().st_size, 1000)
            for lang in LANGS:
                self.assertTrue(t(lang, f"prd.{key}"))
        self.assertEqual(choose_style(["Suhbat."], 60), "podcast")
        self.assertEqual(choose_style(["Бизнес"], 5), "business")
        self.assertEqual(choose_style(["Bir"] * 35, 10), "viral")
        self.assertEqual(choose_style([], 20), "cinematic")
        opts = EditOptions(language="kk", aspect="4:5", audio_mode="original", srt=True, hook=False)
        for key in PRESETS:
            result = apply_preset(key, opts)
            self.assertEqual(
                (result.language, result.aspect, result.audio_mode, result.srt, result.hook),
                ("kk", "4:5", "original", True, False),
            )

    def test_panels_fit_and_are_translated(self):
        for lang in LANGS:
            item = PendingSelection(1, 1, "file", None, 0, 45, 0, PRESETS["auto"].options, lang=lang)
            for screen in (
                "main",
                "classic",
                "more",
                "text",
                "extras",
                "uilang",
                *("pick:" + f for f in PICK_FIELDS),
            ):
                item.screen = screen
                text, keys = render_panel("12345678", item, has_ai=True)
                self.assertLess(len(text), 1200)
                buttons = [b.callback_data for row in keys.inline_keyboard for b in row]
                self.assertTrue(all(0 < len(b.encode()) <= 64 for b in buttons))
                if screen in ("main", "classic"):
                    expected = set(CLASSIC_PRESETS if screen == "classic" else [*PRO_STYLES, "auto"])
                    self.assertEqual({b.split(":")[-1] for b in buttons if b.startswith("p:")}, expected)
                    self.assertIn("demo:12345678", buttons)

    def test_callback_preview_owner_and_manual_override(self):
        async def scenario():
            pending = PendingSelection(2, 2, "file", None, 0, 20, 0, EditOptions())
            router = create_router(db=AsyncMock(), settings=CFG, pending={"x": pending})
            handlers = {h.callback.__name__: h.callback for h in router.callback_query.handlers}
            cb = SimpleNamespace(from_user=SimpleNamespace(id=2), message=AsyncMock(), answer=AsyncMock())
            for cb.data in ("p:x:auto", "s:x:aspect:4:5", "s:x:audio_mode:studio"):
                await handlers["handle_option"](cb)
            self.assertTrue(pending.options.auto_style)
            cb.data = "s:x:position:top"
            await handlers["handle_option"](cb)
            self.assertFalse(pending.options.auto_style)
            cb.data = "p:x:luxury"
            await handlers["handle_option"](cb)
            self.assertEqual(pending.options.aspect, "4:5")
            self.assertEqual(pending.options.audio_mode, "studio")
            cb.data = "demo:x"
            await handlers["handle_preview"](cb)
            cb.message.answer_video.assert_awaited_once()
            self.assertEqual(cb.message.answer_video.await_args.kwargs["video"].filename, "luxury.mp4")
            cb.from_user.id = 3
            await handlers["handle_preview"](cb)
            cb.message.answer_video.assert_awaited_once()

        asyncio.run(scenario())


class LayoutTests(unittest.TestCase):
    def test_bounds_are_combined_over_people_and_cuts(self):
        zones = [(0, 1.9, 900, 1500), (1.9, 2.2, 600, 1000), (0, 3, 1510, 1660)]
        self.assertLessEqual(_free_top(1300, 120, 1.0, 2.0, zones, 280, 1520) + 120, 600)
        self.assertIsNone(_free_top(1100, 150, 1.0, 2.0, zones, 550, 1520))
        self.assertEqual(_free_top(1100, 150, 4.0, 5.0, zones, 550, 1520), 1100)
        self.assertEqual(
            len(_unique_faces([(0, 0, 50, 60, 0.97), (1, 1, 50, 60, 0.81), (120, 0, 50, 60, 0.9)])), 2
        )

    def test_edited_time_and_multiple_faces_survive_correction(self):
        probe = VideoProbe(12, 1080, 1920, True)
        track = [(9.0, 0.3, 0.25, 0.2, 0.2, 0.25), (9.0, 0.7, 0.64, 0.2, 0.2, 0.25)]
        pieces = frame_pieces([Piece(1, 2), Piece(8, 10, True)], track, [(9.0, 190.0)], probe, 1080, 1920)
        self.assertFalse(pieces[1].zoom)
        self.assertTrue(pieces[1].contain and pieces[1].bright)
        zones = face_zones(pieces, probe, 1080, 1920)
        self.assertEqual(len(zones), 2)
        self.assertEqual(zones[0][:2], (1.75, 2.25))
        self.assertGreater(zones[-1][3], 1920 * 0.64)
        plan = CaptionPlan([], pieces, 3, 1, 0, None, None, None, None, "podcast")
        self.assertEqual(CaptionPlan.from_json(plan.to_json()), plan)
        for key in PRESETS:
            self.assertTrue(VideoEditor._framing_matters(probe, PRESETS[key].options))

    def test_font_size_motion_and_disabled_motion(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "custom.ass"
            for key in PRO_STYLES:
                base = PRESETS[key].options
                for font in PICK_FIELDS["font"]:
                    for motion in PICK_FIELDS["motion"]:
                        opts = replace(base, font=font, size="large", motion=motion)
                        self.assertEqual(opts, EditOptions.from_json(opts.to_json()))
                        style = opts.caption_style
                        cues = build_cues(spread_words("Bugun navbatdagi uchrashuvga boramiz.", 0, 2), style, 2)
                        missing = write_ass_subtitles(
                            cues, style, path, title="Test", height=1080, avoid=[(0, 2, 0, 724)]
                        )
                        # Every caption is placed; only the hook may sit over the forehead.
                        self.assertTrue(all(span == (0., 3.2) for span in missing), (key, font, motion))
                        ass = path.read_text(encoding="utf-8")
                        if motion == "off":
                            self.assertNotRegex(ass, r"\\(?:move|t|fad)\(")
                        if motion == "rise":
                            self.assertIn(r"\move(", ass)
                        self.assertIn("Dialogue: 1", ass)

    def test_font_fallback_and_safe_strip_for_all_shapes(self):
        self.assertEqual(supported_font("Manrope ExtraBold", "Қазақ тілі"), "Onest")
        self.assertEqual(supported_font("Editor Serif", "Ҳаёт"), "Onest")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "clip.ass"
            for key, style in PRO_STYLES.items():
                for _, w, h in FORMATS.values():
                    with self.subTest(key=key, height=h):
                        words = spread_words("O'zbekistonda 10 foiz o‘sish kuzatildi.", 0, 2)
                        cues = build_cues(words, style, 2)
                        zones = face_zones([Piece(0, 2, matte=True)], VideoProbe(2, w, h, True), w, h)
                        missing = write_ass_subtitles(
                            cues, style, path, height=h, avoid=zones, position="top", title="Bugun nima bo‘ldi?"
                        )
                        self.assertFalse(missing)
                        rows = [l for l in path.read_text(encoding="utf-8").splitlines() if l.startswith("Dialogue: 1")]
                        self.assertTrue(rows)
                        for row in rows:
                            y = int(re.search(r"\\(?:pos|move)\(\d+,(\d+)", row)[1])
                            self.assertLess(y, zones[0][2])  # top now has its own reserved space

    def _finish(self, tmp: str, face_h: float, cy: float, verify=None):
        ed = VideoEditor(CFG, AsyncMock())
        plan = CaptionPlan(
            spread_words("Главная ошибка начинающих стартаперов это спешка", 0, 2),
            [Piece(0, 2, center=(0.5, cy), face_h=face_h)],
            2, 0, 0, None, "Sarlavha", None, None,
        )
        verify = verify or AsyncMock(return_value=(1080, 1920))
        with (patch.object(ed, "_render", AsyncMock(return_value=(Path("out"), []))) as render,
              patch.object(ed, "_verify_render", verify)):
            asyncio.run(ed._finish_edit(
                job_id=1, input_path=Path("in"), job_dir=Path(tmp), probe=VideoProbe(2, 1080, 1920, True),
                options=PRESETS["premium"].options, plan=plan, notes=[], progress=None,
            ))
        ass = (Path(tmp) / "captions.ass").read_text(encoding="utf-8")
        ys = [int(m) for m in re.findall(r"Dialogue: 1,[^\n]*?\\(?:pos|move)\(\d+,(\d+)", ass)]
        return render, ass, ys

    def test_close_face_keeps_the_full_frame(self):
        # A face filling the frame used to shrink the whole video into a small box.
        with tempfile.TemporaryDirectory() as tmp:
            render, ass, ys = self._finish(tmp, face_h=0.8, cy=0.5)
            self.assertFalse(any(p.matte for p in render.await_args.kwargs["pieces"]))
            self.assertIn("спешка", ass)
            self.assertTrue(ys)
            # Low, over the chin, but above the app's bottom bar.
            self.assertTrue(all(1920 * .6 < y < 1920 * .80 for y in ys), ys)
            # The hook stays, at the top, and the text is known to sit near the face.
            self.assertIn("Sarlavha", ass)

    def test_near_face_puts_captions_on_the_chest(self):
        with tempfile.TemporaryDirectory() as tmp:
            render, _, ys = self._finish(tmp, face_h=0.36, cy=0.36)
            piece = render.await_args.kwargs["pieces"][0]
            self.assertFalse(piece.matte)
            zones = face_zones([replace(piece, zoom=False)], VideoProbe(2, 1080, 1920, True), 1080, 1920)
            chin = max(z[3] for z in zones)
            self.assertTrue(ys)
            self.assertTrue(all(chin < y < 1920 * .80 for y in ys), (chin, ys))

    def test_close_up_is_not_rendered_twice_for_face_clearance(self):
        verify = AsyncMock(return_value=(1080, 1920))
        with tempfile.TemporaryDirectory() as tmp:
            render, _, _ = self._finish(tmp, face_h=0.8, cy=0.5, verify=verify)
        self.assertEqual(render.await_count, 1)
        self.assertFalse(verify.await_args.kwargs["check_faces"])

    def test_text_on_a_face_is_retried_smaller_not_letterboxed(self):
        from render_check import FaceOverlapError

        verify = AsyncMock(side_effect=[FaceOverlapError("Rendered text overlaps a face"), (1080, 1920)])
        with tempfile.TemporaryDirectory() as tmp:
            render, _, _ = self._finish(tmp, face_h=0.22, cy=0.3, verify=verify)
            self.assertEqual(render.await_count, 2)
            self.assertFalse(any(p.matte for p in render.await_args.kwargs["pieces"]))
            self.assertEqual(render.await_args.kwargs["options"].size, "small")
            self.assertTrue(verify.await_args_list[0].kwargs["check_faces"])
            self.assertFalse(verify.await_args_list[1].kwargs["check_faces"])

    @unittest.skipUnless(shutil.which(CFG.ffmpeg_bin), "FFmpeg required")
    def test_yunet_detects_two_people_on_the_same_frame(self):
        async def run():
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "pair.mp4"
                subprocess.run(
                    [
                        CFG.ffmpeg_bin,
                        "-v",
                        "error",
                        "-i",
                        str(ROOT / "previews" / "premium.mp4"),
                        "-vf",
                        "split[a][b];[a][b]hstack",
                        "-t",
                        "0.8",
                        str(path),
                    ],
                    check=True,
                )
                probe = await probe_video(path, CFG.ffprobe_bin)
                track = await detect_face_track(path, probe, CFG.ffmpeg_bin)
                self.assertTrue(any(s[1] < 0.35 for s in track))
                self.assertTrue(any(s[1] > 0.65 for s in track))

        asyncio.run(run())

    @unittest.skipUnless(shutil.which(CFG.ffmpeg_bin), "FFmpeg required")
    def test_actual_text_pixels_avoid_face_including_title(self):
        if not re.search(
            r"\bass\s+V->V",
            subprocess.check_output([CFG.ffmpeg_bin, "-filters"], text=True, stderr=subprocess.DEVNULL),
        ):
            self.skipTest("libass required")
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "layout.ass"
            fonts = _filter_path(str(ROOT / "fonts"))
            for key, style in PRO_STYLES.items():
                with self.subTest(key=key):
                    cues = build_cues(spread_words("Reja uchun 10 daqiqa.", 0, 2), style, 2)
                    missing = write_ass_subtitles(
                        cues,
                        style,
                        p,
                        position="top",
                        title="Vaqtni tejang",
                        avoid=[(0, 2, 250, 940)],
                        bright=[(0, 2)],
                    )
                    self.assertFalse(missing)
                    raw = subprocess.check_output(
                        [
                            CFG.ffmpeg_bin,
                            "-v",
                            "error",
                            "-f",
                            "lavfi",
                            "-i",
                            "color=0x606060:s=540x960:r=8:d=1",
                            "-vf",
                            f"ass=layout.ass:fontsdir='{fonts}'",
                            "-pix_fmt",
                            "gray",
                            "-f",
                            "rawvideo",
                            "-",
                        ],
                        cwd=tmp,
                    )
                    frames = np.frombuffer(raw, np.uint8).reshape(-1, 960, 540)
                    self.assertGreater(np.ptp(frames[:, 470:]), 100)
                    self.assertLessEqual(np.ptp(frames[:, 125:470]), 2)


class SpeechReviewTests(unittest.TestCase):
    def test_default_review_repairs_malformed_audio_answer(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertTrue(load_settings(None, require_token=False).ai_full_review)
        with patch.dict("os.environ", {"AI_FULL_REVIEW": "0"}):
            self.assertFalse(load_settings(None, require_token=False).ai_full_review)
        chat = AsyncMock(
            side_effect=[{"lines": ["one"]}, {"lines": ["100 so‘m.", "Привет!"], "langs": ["uz", "ru"]}]
        )
        ai = SimpleNamespace(enabled=lambda key: True, cfg=None, chat_json=chat)
        plan = asyncio.run(
            edit_transcript(
                ["yuz som", "privet"],
                language="uz",
                ai=ai,
                cut=False,
                fix=True,
                hook=False,
                times=[(0.0, 0.92), (1.0, 2.0)],
                audio=(b"test", "mp3"),
            )
        )
        self.assertEqual(chat.await_count, 2)
        self.assertEqual(plan.lines, ["100 so‘m.", "Привет!"])
        self.assertIn("0.92s", chat.await_args.args[2])
        self.assertGreater(chat.await_args.kwargs["max_tokens"], 2400)
        self.assertEqual(_clean_lines(["500 so‘m."], ["50 so‘m."], heard=False), ["500 so‘m."])

    def test_mixed_language_within_a_single_uzbek_sentence(self):
        ed = VideoEditor(CFG, AsyncMock())
        sentences = split_sentences(spread_words("Bugun eto ochen vajno.", 0, 2))
        for line in ("Bugun это очень важно.", "Bugun қазақ тілі.", "Bugun привет друзья."):
            with patch("editor.edit_transcript", AsyncMock(return_value=EditPlan(lines=[line], langs=["uz"]))):
                _, fixed, _, _ = asyncio.run(ed._ai_edit(sentences, "uz", cut=False, fix=True, hook=False))
            self.assertEqual(" ".join(w.text for w in fixed[0]), line)

    def test_economy_mode_never_rechecks_clean_speech(self):
        ed = VideoEditor(CFG, AsyncMock())
        sentences = split_sentences(spread_words("Har kuni yangi reja tuzamiz.", 0, 3))
        with patch("editor.edit_transcript", AsyncMock(return_value=EditPlan())) as call:
            for hook in (False, True):
                asyncio.run(ed._ai_edit(sentences, "uz", cut=True, fix=True, hook=hook, smart=True))
                self.assertEqual(call.await_count, int(hook))
            self.assertFalse(call.await_args.kwargs["fix"])
            self.assertFalse(call.await_args.kwargs["cut"])

    def test_gap_only_review_restores_source_timing(self):
        import wave

        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / "in.wav"
            with wave.open(str(wav), "wb") as f:
                f.setparams((1, 2, 16000, 0, "NONE", "NONE"))
                f.writeframes(bytes(320000))
            ed = VideoEditor(CFG, AsyncMock())
            with (
                patch.object(ed, "_listen_audio", AsyncMock(return_value=(b"clip", "mp3"))),
                patch("editor.edit_transcript", AsyncMock(return_value=EditPlan(lines=["Bir", "Ikki"]))) as call,
            ):
                _, fixed, _, _ = asyncio.run(
                    ed._ai_edit(
                        gap_sentences([(2, 3), (7, 9)]),
                        "uz",
                        cut=False,
                        fix=True,
                        hook=False,
                        audio_wav=wav,
                        job_dir=Path(tmp),
                        smart=True,
                    )
                )
                self.assertEqual(call.await_count, 1)
                self.assertLess(call.await_args.kwargs["times"][-1][1], 3.5)
                self.assertEqual([ws[0].start for ws in fixed], [2.0, 7.0])
