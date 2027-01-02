"""Word timing, pauses, and the actual highlighted frames after FFmpeg cuts."""

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from config import load_settings
from editor import (
    SAMPLE_RATE, Piece, VideoProbe, Word, align_edited_words, apply_text_corrections,
    build_cues, build_filtergraph, remap_words, spread_words, write_ass_subtitles,
)
from styles import CAPTION_STYLES, EditOptions


class TimingTests(unittest.TestCase):
    def test_shared_timestamps_never_lose_or_combine_words(self):
        words = [Word(0, 0.6, "bir ikki"), Word(0.6, 1.2, "uch"), Word(0.6, 1.2, "to'rt")]
        cues = build_cues(words, CAPTION_STYLES["karaoke"], 1.2)
        timed = [w for cue in cues for w in cue.words]
        self.assertEqual([w.text for w in timed], ["bir", "ikki", "uch", "to'rt"])
        self.assertTrue(all(a.start < b.start for a, b in zip(timed, timed[1:])))

    def test_rewritten_sentence_keeps_uneven_word_times(self):
        words = [Word(0, 0.17, "Man"), Word(0.21, 1.0, "kechaa"), Word(1.28, 1.5, "borim")]
        fixed = apply_text_corrections(words, "Men kecha bordim")
        self.assertEqual(fixed, [Word(0, 0.17, "Men"), Word(0.21, 1.0, "kecha"), Word(1.28, 1.5, "bordim")])

    def test_inserted_word_uses_unrecognised_speech_and_keeps_anchors(self):
        words = [Word(0, 0.35, "Men"), Word(0.72, 1, "keldim")]
        fixed = apply_text_corrections(words, "Men bugun keldim", [(0, 0.35), (0.4, 0.66), (0.72, 1)])
        self.assertEqual(fixed, [words[0], Word(0.4, 0.66, "bugun", estimated=True), words[1]])

    def test_prefix_suffix_and_no_gap_each_get_their_own_interval(self):
        orig = [Word(0, 0.4, "Men"), Word(0.4, 1, "keldim")]
        for line in ("Bugun Men keldim", "Men bugun keldim", "Men keldim bugun"):
            fixed = apply_text_corrections(orig, line)
            self.assertEqual([w.text for w in fixed], line.split())
            self.assertTrue(all(w.end > w.start for w in fixed))
            self.assertTrue(all(a.end <= b.start + 1e-9 for a, b in zip(fixed, fixed[1:])))
            self.assertAlmostEqual(fixed[0].start, 0)
            self.assertAlmostEqual(fixed[-1].end, 1)

    def test_waveform_fallback_after_cut(self):
        audio = np.zeros(3 * SAMPLE_RATE, dtype=np.float32)
        audio[32000:35200] = 0.25
        audio[40000:48000] = 0.25
        keep = [(0, 1), (2, 3)]
        words = remap_words(spread_words("bir ikki", 2, 3), keep)
        with patch("editor._get_whisper_model", side_effect=OSError):
            result = align_edited_words(words, audio, keep, load_settings(None, require_token=False), "uz")
        self.assertAlmostEqual(result[0].end, 1.2)
        self.assertAlmostEqual(result[1].start, 1.5)

    def test_force_alignment_only_updates_estimated_words(self):
        words = [Word(0, 0.2, "I"), *spread_words("went home", 0.2, 0.9), Word(0.9, 1.1, "today")]
        aligned = [Word(0, 0.14, "I"), Word(0.14, 0.36, "went"), Word(0.36, 0.94, "home"),
                   Word(0.94, 1.1, "today")]
        with patch("editor._get_whisper_model"), patch("editor._forced_times", return_value=aligned):
            result = align_edited_words(words, np.ones(2 * SAMPLE_RATE), [(0, 1.1)],
                                        load_settings(None, require_token=False), "en")
        self.assertEqual(result, [words[0], Word(0.2, 0.36, "went"), Word(0.36, 0.9, "home"), words[-1]])

    def test_all_styles_follow_their_highlight_policy(self):
        words = [Word(0.2, 0.4, "Bir"), Word(0.6, 0.8, "Ikki")]
        for key in CAPTION_STYLES:
            if key == "none":
                continue
            with self.subTest(style=key), tempfile.TemporaryDirectory() as tmp:
                style = EditOptions(captions=key, highlight="pink").caption_style
                path = Path(tmp) / "test.ass"
                write_ass_subtitles(build_cues(words, style, 1.2), style, path, emphasis={"ikki"})
                events = [ln.split(",", 9) for ln in path.read_text(encoding="utf-8").splitlines()
                          if ln.startswith("Dialogue:")]
                tag = r"\1c&H" + style.highlight_color[-6:] + "&"
                active = [ev for ev in events if (ev[3] == "Box" if style.active == "pill" else tag in ev[-1])]
                if style.active == "none":
                    self.assertFalse(active)
                    self.assertEqual(sum(e[3] == "Default" for e in events), 1)
                    continue
                if style.active == "keyword":
                    self.assertEqual(len(active), 1)
                    self.assertEqual(re.sub(r"\{[^}]*\}", "", active[0][-1]).lower(), "ikki")
                    if style.mode != "word":  # the phrase is there as a whole, its words fade in on time
                        self.assertEqual(active[0][1:3], ["0:00:00.15", "0:00:01.05"])
                        self.assertIn(r"\t(390,500,", active[0][-1])
                    continue
                self.assertEqual([(ev[1], ev[2]) for ev in active],
                                 [("0:00:00.20", "0:00:00.40"), ("0:00:00.60", "0:00:00.80")])
                if style.active != "pill":
                    for event, word in zip(active, words):
                        self.assertIn(tag + "}" + (word.text.upper() if style.uppercase else word.text), event[-1])

    def test_overlap_and_cut_edges_do_not_extend_the_highlight(self):
        words = remap_words([Word(0, 0.45, "one"), Word(0.3, 0.51, "two"), Word(1, 1.8, "three")],
                            [(0, 0.5), (1, 1.5)])
        cues = build_cues(words, CAPTION_STYLES["karaoke"], 1.0)
        self.assertEqual([(w.start, w.end) for c in cues for w in c.words], [(0, 0.3), (0.3, 0.5), (0.5, 1)])


class RenderTests(unittest.TestCase):
    def test_highlight_tracks_tones_after_cuts(self):
        ffmpeg = load_settings(None, require_token=False).ffmpeg_bin
        if not shutil.which(ffmpeg):
            self.skipTest("requires FFmpeg")
        filters = subprocess.check_output([ffmpeg, "-hide_banner", "-filters"], text=True)
        if not re.search(r"\bass\s+V->V", filters):
            self.skipTest("requires FFmpeg with libass")
        keep = [(0.0, 0.6), (1.0, 1.6), (2.0, 2.6)]
        words = [Word(i + 0.12, i + 0.4, token) for i, token in enumerate(("Bir", "Ikki", "Uch"))]
        for key in ("karaoke", "pill"):
            with self.subTest(style=key), tempfile.TemporaryDirectory() as tmp:
                opts = EditOptions(captions=key, aspect="1:1")
                style = opts.caption_style
                cues = build_cues(remap_words(words, keep), style, 1.8)
                write_ass_subtitles(cues, style, Path(tmp) / "test.ass", width=1080, height=1080)
                graph, video, audio = build_filtergraph(
                    probe=VideoProbe(3, 160, 160, True, 25), pieces=[Piece(s, e) for s, e in keep],
                    options=opts, ass_name="test.ass", fonts_dir=None, noise_floor_db=-80,
                )
                # Each tone has exactly the same start and end as its source word.
                tone = r"aevalsrc=0.4*sin(3000*t)*between(mod(t\,1)\,0.12\,0.40):s=48000:d=3"
                subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=s=160x160:r=25:d=3",
                                "-f", "lavfi", "-i", tone, "-filter_complex",
                                graph.replace("[0:a]", "[1:a]") + f";{video}scale=270:270[small]",
                                "-map", "[small]", "-pix_fmt", "rgb24", "-f", "rawvideo", "frames.rgb",
                                "-map", audio, "-f", "f32le", "audio.f32"], cwd=tmp, check=True)
                frames = np.fromfile(Path(tmp) / "frames.rgb", np.uint8).reshape(-1, 270, 270, 3)
                samples = np.fromfile(Path(tmp) / "audio.f32", "<f4").reshape(-1, 48000 // 25)
                colored = ((frames[..., 0] > 150) & (frames[..., 1] > 130) & (frames[..., 2] < 90))
                highlighted = colored.sum(axis=(1, 2)) > 10
                sounding = np.sqrt(np.mean(samples ** 2, axis=1)) > 0.1
                self.assertEqual(int(sounding.sum()), 21)
                np.testing.assert_array_equal(highlighted, sounding)
