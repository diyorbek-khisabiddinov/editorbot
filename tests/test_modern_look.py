"""The slow camera, big-and-small captions and the light sound effects."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import unittest
import wave
from dataclasses import replace
from pathlib import Path

import numpy as np

import editor
import sfx
from config import load_settings
from editor import (
    CaptionPlan, Piece, VideoProbe, Word, build_cues, build_filtergraph, face_zones, key_rows, peak_zoom,
    plan_camera, plan_effects, plan_pieces, write_ass_subtitles,
)
from styles import CAMERAS, CAPTION_STYLES, HIGHLIGHT_COLORS, PRESETS, SOUNDS, Camera, EditOptions, get_preset
from textfit import FONTS, text_width_px

ROOT = Path(__file__).resolve().parents[1]
FFMPEG = load_settings(None, require_token=False).ffmpeg_bin
HAS_FFMPEG = shutil.which(FFMPEG) is not None


def said(text: str, step: float = 0.4) -> list[Word]:
    return [Word(0.2 + i * step, 0.5 + i * step, tok) for i, tok in enumerate(text.split())]


def ass_of(key: str, text: str, **kw) -> list[str]:
    style = PRESETS[key].options.caption_style
    words = said(text)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "c.ass"
        write_ass_subtitles(build_cues(words, style, words[-1].end + .5), style, path, **kw)
        return [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.startswith("Dialogue: 1")]


def plain(line: str) -> str:
    return re.sub(r"\{[^}]*\}", "", line.split(",", 9)[-1])


class CameraTests(unittest.TestCase):
    def test_lively_looks_creep_and_switch_shots(self) -> None:
        cam = Camera(0.05, 0.15, 0.2)
        shots = plan_camera([Piece(0, 4, False, False, True), Piece(5, 9, True, True), Piece(9, 11, False)], cam)
        self.assertEqual(shots[0].move, (1.0, 1.0, 1.05, 0.2))
        self.assertEqual(shots[1].move, (1.15, 1.15, 1.2, 0.2))  # a real cut: the closer shot is just there
        self.assertEqual(shots[2].move, (1.2, 1.0, 1.025, 0.2))  # the take goes on: the camera travels back
        self.assertEqual(peak_zoom(shots[1]), 1.2)

    def test_calm_looks_have_one_move_that_cuts_do_not_restart(self) -> None:
        shots = plan_camera([Piece(0, 3), Piece(4, 9), Piece(12, 13)], Camera(0.06, 0.0))
        self.assertEqual([p.move for p in shots], [(0.06, 0), (0.06, 3), (0.06, 8)])
        self.assertFalse(any(p.zoom for p in shots))

    def test_full_pictures_stay_still_and_close_faces_move_less(self) -> None:
        cam = Camera(0.05, 0.15, 0.2)
        wide, box, close = plan_camera(
            [Piece(0, 4, True, contain=True), Piece(4, 8, True, matte=True), Piece(8, 12, near=True)], cam)
        self.assertEqual((wide.move, wide.zoom, box.move), (None, False, None))
        self.assertLess(peak_zoom(close), 1.04)
        self.assertEqual(plan_camera([Piece(0, 4)], None)[0].move, None)

    def test_captions_keep_clear_of_the_face_at_its_biggest(self) -> None:
        probe = VideoProbe(4, 1080, 1920, True)
        calm = Piece(0, 4, center=(.5, .4), face_h=.2)
        near = face_zones([replace(calm, move=(1., 1.15, 1.2, .2))], probe, 1080, 1920)[0]
        still = face_zones([calm], probe, 1080, 1920)[0]
        self.assertGreater(near[3], still[3])
        self.assertLess(near[2], still[2])

    def test_plan_survives_the_queue_and_old_plans_load(self) -> None:
        pieces = plan_camera([Piece(0, 3), Piece(4, 9, True)], CAMERAS["viral"])
        plan = CaptionPlan([], pieces, 8, 1, 0, None, None, None, None, None, -23.5)
        self.assertEqual(CaptionPlan.from_json(plan.to_json()), plan)
        old = json.loads(plan.to_json())
        del old["voice_db"]
        for piece in old["pieces"]:
            del piece["move"], piece["near"]
        loaded = CaptionPlan.from_json(json.dumps(old))
        self.assertIsNone(loaded.voice_db)
        self.assertEqual([peak_zoom(p) for p in loaded.pieces], [1.0, editor.ZOOM_FACTOR])

    def test_every_look_has_a_camera_only_when_its_switch_is_on(self) -> None:
        for key, preset in PRESETS.items():
            self.assertEqual(preset.options.zoom, preset.options.captions in CAMERAS, key)
        words = said("bir ikki uch. " * 12)
        calm = plan_pieces([(0, 15)], words, zoom=False, fps=30)
        self.assertEqual(len(calm), 1)

    @unittest.skipUnless(HAS_FFMPEG, "ffmpeg not installed")
    def test_slow_zoom_is_smooth_between_pixels(self) -> None:
        """A soft spot far from the anchor must travel evenly: whole-pixel steps look like trembling."""
        piece = Piece(0, 2, move=(1., 1., 1.04, 0.))
        chain = editor._camera_filter(piece, 540, 960, .5, .4, 30.)
        self.assertIn("perspective", chain)
        src = ("nullsrc=s=540x960:r=30:d=2,format=gray,geq=lum='16+200*exp(-((X-90)^2+(Y-780)^2)/120)',"
               "trim=end_frame=1,loop=60:1:0,setpts=N/30/TB")
        raw = subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", src, "-vf",
                              f"{chain},crop=160:200:10:700,format=gray", "-f", "rawvideo", "-"],
                             capture_output=True, check=True).stdout
        frames = np.maximum(np.frombuffer(raw, np.uint8).reshape(-1, 200, 160).astype(float) - 24, 0)
        yy = np.arange(200)[None, :, None]
        y = (frames * yy).sum((1, 2)) / frames.sum((1, 2))
        steps = np.diff(y[2:58])
        self.assertGreater(y[57] - y[2], 10)
        self.assertLess(steps.std(), 0.05)
        self.assertGreater(steps.min(), 0)

    def test_an_ffmpeg_without_the_filter_still_moves(self) -> None:
        try:
            editor.set_unusable_filters({"perspective"})
            chain = editor._camera_filter(Piece(0, 2, move=(.05, 3.)), 1080, 1920, .5, .4, 30.)
        finally:
            editor.set_unusable_filters(set())
        self.assertNotIn("perspective", chain)
        self.assertIn("eval=frame,crop=1080:1920", chain)


class KeyWordTests(unittest.TestCase):
    def rows(self, text: str, emphasis: set[str] | None = None, key: str = "premium"):
        style = CAPTION_STYLES[key]
        cues = build_cues(said(text), style, 60)
        return [(c.text, r and " ".join(c.text.split()[r.first:r.last]), r and r.strong)
                for c, r in zip(cues, key_rows(cues, style, emphasis))]

    def test_numbers_bring_their_unit_and_ai_words_win(self) -> None:
        self.assertEqual(self.rows("Savdo 40 foiz oshdi.")[0][1:], ("40 foiz", True))
        self.assertEqual(self.rows("Bu juda muhim qaror edi.", {"qaror"})[0][1:], ("qaror", True))

    def test_big_captions_never_crowd(self) -> None:
        picks = [r[1] for r in self.rows("Mamlakatimizda odamlar ko'p ishlaydi. Ular charchashadi doim. Natijada "
                                         "kasallik boshlanadi. Keyin shifokorga borishadi.")]
        self.assertTrue(any(picks))
        for a, b in zip(picks, picks[1:]):
            self.assertFalse(a and b)
        self.assertIsNone(self.rows("Va u bu.")[0][1])

    def test_key_word_is_big_alone_on_its_row_and_clean(self) -> None:
        rows = ass_of("premium", "Bu bitta odat, hammasini", emphasis={"odat"})
        self.assertEqual([plain(r) for r in rows], ["Bu bitta", "odat", "hammasini"])
        size = [int(re.search(r"\\fs(\d+)", r)[1]) for r in rows]
        self.assertGreater(size[1], size[0] * 1.5)
        self.assertIn(r"\fnEditor Italic", rows[1])
        y = [int(re.search(r"\\(?:pos|move)\(\d+,(\d+)", r)[1]) for r in rows]
        self.assertEqual(y, sorted(y))

    def test_words_appear_when_said_and_hold_their_place(self) -> None:
        row = ass_of("cinematic", "Hammasi shu yerdan")[0]
        times = [int(t) for t in re.findall(r"\\t\((\d+),\d+,\\1a&H00&", row)]
        self.assertEqual(times, [390, 790])
        self.assertEqual(len({r.split(",")[1] for r in ass_of("cinematic", "Hammasi shu yerdan")}), 1)

    def test_every_language_fits_in_every_look(self) -> None:
        lines = ("O‘zbekistondagi tadbirkorlarimizning muvaffaqiyatlari 40 foizga oshdi!",
                 "Қазақстандағы кәсіпкерлеріміздің жетістіктері 40 пайызға өсті!",
                 "Предпринимательство и достопримечательности выросли на 40 процентов!",
                 "Ўзбекистондаги тадбиркорларимизнинг муваффақиятлари ошди!",
                 "Internationalization misunderstandings cost 40 percent more!")
        for key in ("premium", "viral", "business", "luxury", "cinematic", "talking_head"):
            for text in lines:
                for size in ("normal", "large"):
                    style = replace(PRESETS[key].options, size=size).caption_style
                    with tempfile.TemporaryDirectory() as tmp:
                        path = Path(tmp) / "c.ass"
                        write_ass_subtitles(build_cues(said(text), style, 9), style, path, emphasis={"40"})
                        out = path.read_text(encoding="utf-8")
                    for row in (ln for ln in out.splitlines() if ln.startswith("Dialogue: 1")):
                        font = re.search(r"\\fn([^\\}]+)", row)[1]
                        px = int(re.search(r"\\fs(\d+)", row)[1])
                        self.assertIn(font, FONTS)
                        self.assertLess(text_width_px(plain(row), px, font=font), 1080 * .8, (key, text))
                        y = int(re.search(r"\\(?:pos|move)\(\d+,(\d+)", row)[1])
                        self.assertTrue(1920 * .15 < y < 1920 * .8, (key, text, y))

    def test_still_text_when_motion_is_off(self) -> None:
        for key in ("premium", "viral", "business", "luxury", "talking_head"):
            style = replace(PRESETS[key].options, motion="off").caption_style
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "c.ass"
                write_ass_subtitles(build_cues(said("Bu juda muhim 10 qaror"), style, 4), style, path, title="Sir")
                self.assertNotRegex(path.read_text(encoding="utf-8"), r"\\(?:move|t|fad)\(", key)


class SoundTests(unittest.TestCase):
    def test_only_some_looks_and_only_when_allowed(self) -> None:
        pieces = plan_camera([Piece(0, 4, False, False, True), Piece(5, 9, True, True)], CAMERAS["viral"])
        opts = PRESETS["viral"].options
        style = opts.caption_style
        cues = build_cues(said("Bu bitta xato. Savdo 40 foiz tushadi. Boshqa gap yo'q. Yana 50 ming", .65), style, 9)
        found = plan_effects(pieces, cues, opts, style, None, "Sarlavha")
        self.assertEqual({e.kind for e in found}, {"title", "air", "tap"})
        self.assertEqual([e.at for e in found if e.kind == "air"], [4])
        for a, b in zip(found, found[1:]):
            self.assertGreaterEqual(b.at - a.at, 2.0 if a.kind == "title" else SOUNDS["viral"].gap)
        self.assertEqual(plan_effects(pieces, cues, replace(opts, sfx=False), style, None, "S"), [])
        calm = PRESETS["podcast"].options
        self.assertEqual(plan_effects(pieces, cues, calm, calm.caption_style, None, "S"), [])

    def test_sounds_are_short_dark_and_far_below_the_voice(self) -> None:
        for kind, limit in (("air", .5), ("tap", .2), ("title", .6)):
            x = sfx.sound(kind)
            self.assertLessEqual(len(x) / sfx.RATE, limit)
            power = np.abs(np.fft.rfft(x)) ** 2
            f = np.fft.rfftfreq(len(x), 1 / sfx.RATE)
            self.assertLess(power[f > 4000].sum() / power.sum(), .04, kind)  # nothing that reads as hiss
            self.assertLess(abs(x[0]) + abs(x[-1]), .02 * abs(x).max())  # no click at either end
        for look in SOUNDS.values():
            for level in (look.air, look.tap, look.title):
                self.assertTrue(level is None or -24 <= level <= -12)

    def test_track_is_as_long_as_the_video_and_follows_the_voice(self) -> None:
        effects = [sfx.Effect(.05, "title", -13), sfx.Effect(4, "air", -16), sfx.Effect(7.99, "tap", -16)]
        with tempfile.TemporaryDirectory() as tmp:
            peaks = []
            for voice in (-20., -30.):
                path = Path(tmp) / "e.wav"
                self.assertTrue(sfx.write_track(path, effects, 8, voice))
                with wave.open(str(path)) as f:
                    self.assertEqual((f.getnframes(), f.getframerate(), f.getnchannels()), (8 * 48000, 48000, 1))
                    x = np.frombuffer(f.readframes(f.getnframes()), np.int16) / 32768
                peaks.append(np.abs(x).max())
                self.assertEqual(np.abs(x[48000:3 * 48000]).max(), 0)  # silence is silence, no noise bed
            self.assertAlmostEqual(20 * np.log10(peaks[0] / peaks[1]), 10, delta=.5)
            self.assertFalse(sfx.write_track(path, [], 8, -20))

    def test_untouched_audio_stays_untouched(self) -> None:
        probe = VideoProbe(4, 1080, 1920, True, 30.)
        graph, _, label = build_filtergraph(probe=probe, pieces=[Piece(0, 4)], options=EditOptions(audio_mode="original"),
                                            ass_name=None, fonts_dir=None, effects=True)
        self.assertNotIn("amix", graph)
        self.assertEqual(label, "0:a:0")

    @unittest.skipUnless(HAS_FFMPEG, "ffmpeg not installed")
    def test_voice_keeps_its_level_under_the_effects(self) -> None:
        probe = VideoProbe(4, 64, 64, True, 30.)
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "sine=440:d=4:r=48000", "-af", "volume=-8dB",
                            "-ac", "2", f"{tmp}/v.wav"], check=True)
            sfx.write_track(Path(tmp) / "e.wav", [sfx.Effect(3, "air", -16)], 4, -29, 2)
            out = []
            for effects in (False, True):
                graph, _, label = build_filtergraph(probe=probe, pieces=[Piece(0, 4)], options=EditOptions(), ass_name=None,
                                                    fonts_dir=None, effects=effects)
                graph = ";".join(p for p in graph.split(";") if re.match(r"\[(?:0:a|a0|ac|voice)\]", p))
                raw = subprocess.run([FFMPEG, "-v", "error", "-i", f"{tmp}/v.wav", "-i", f"{tmp}/e.wav",
                                      "-filter_complex", graph, "-map", label, "-f", "f32le", "-"],
                                     capture_output=True, check=True).stdout
                out.append(np.frombuffer(raw, np.float32).reshape(-1, 2))
            self.assertAlmostEqual(len(out[0]), len(out[1]), delta=100)
            quiet = [20 * np.log10(np.std(x[48000:96000])) for x in out]
            self.assertAlmostEqual(quiet[0], quiet[1], delta=.05)
            self.assertGreater(np.abs(out[1]).max(), np.abs(out[0]).max())


class SavedStyleTests(unittest.TestCase):
    def old(self, **changes) -> EditOptions:
        data = json.loads(get_preset("premium").options.to_json())
        del data["sfx"]
        return EditOptions.from_json(json.dumps({**data, **changes}))

    def test_old_choices_get_the_new_look_and_keep_their_name(self) -> None:
        from bot import matching_preset

        for key, accent in (("viral", "yellow"), ("vlog", "green"), ("podcast", "yellow"), ("luxury", "gold")):
            p = PRESETS[key].options
            saved = self.old(captions=key, highlight=accent, cut=p.cut, fillers=p.fillers, smart_cut=p.smart_cut,
                             color=p.color, zoom=key in ("viral", "vlog"))
            self.assertEqual(matching_preset(saved), key)
            self.assertTrue(saved.sfx)

    def test_own_choices_are_kept(self) -> None:
        self.assertEqual(self.old(captions="viral", highlight="pink").highlight, "pink")
        self.assertFalse(self.old(captions="viral", zoom=False).zoom)
        new = replace(PRESETS["podcast"].options, zoom=False)
        self.assertFalse(EditOptions.from_json(new.to_json()).zoom)  # switched off after the change
        self.assertIn("lime", HIGHLIGHT_COLORS)


if __name__ == "__main__":
    unittest.main()
