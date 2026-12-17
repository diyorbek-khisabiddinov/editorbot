"""Pro look: bundled fonts, safe-zone layout, word pill, hook title, cover, copyable post text."""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
POS = re.compile(r"\\(?:pos|move)\((-?\d+),(-?\d+)")


def _events(text: str, style: str) -> list[str]:
    return [ln for ln in text.splitlines() if ln.startswith("Dialogue:") and f",{style}," in ln]


def _drawing_size(line: str) -> tuple[float, float]:
    nums = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", line.split("\\p1}")[1].split("{")[0])]
    return max(nums[0::2]), max(nums[1::2])


def _write(style_key: str, text: str, *, title: str | None = None, position: str = "bottom",
           width: int = 1080, height: int = 1920) -> str:
    from editor import Word, build_cues, write_ass_subtitles
    from styles import CAPTION_STYLES

    style = CAPTION_STYLES[style_key]
    words = [Word(0.2 + i * 0.4, 0.5 + i * 0.4, t) for i, t in enumerate(text.split())]
    cues = build_cues(words, style, words[-1].end + 1)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "c.ass"
        write_ass_subtitles(cues, style, path, width=width, height=height, position=position, title=title)
        return path.read_text(encoding="utf-8")


class FontTests(unittest.TestCase):
    def test_every_style_font_is_bundled_with_its_licence(self) -> None:
        from styles import CAPTION_STYLES
        from textfit import FONTS

        files = {
            "Montserrat Black": "Montserrat-Black.ttf",
            "Montserrat ExtraBold": "Montserrat-ExtraBold.ttf",
            "Montserrat Bold": "Montserrat-Bold.ttf",
            "Inter Display": "InterDisplay-Bold.otf",
        }
        for key, style in CAPTION_STYLES.items():
            if style.mode == "none":
                continue
            with self.subTest(style=key):
                self.assertIn(style.font_name, FONTS)
                self.assertTrue((ROOT / "fonts" / files[style.font_name]).is_file())
        self.assertTrue((ROOT / "fonts" / "licenses" / "OFL.txt").is_file())
        self.assertTrue((ROOT / "fonts" / "licenses" / "Inter-OFL.txt").is_file())

    def test_widths_differ_per_font(self) -> None:
        from textfit import text_width_px

        wide = text_width_px("BUGUN SIZGA", 80, font="Montserrat Black")
        narrow = text_width_px("BUGUN SIZGA", 80, font="Inter Display")
        self.assertNotAlmostEqual(wide, narrow, delta=5)
        self.assertGreater(text_width_px("Ўзбекистон қўшиқлари", 60), 0)


class LayoutTests(unittest.TestCase):
    def test_tall_frame_keeps_captions_out_of_the_app_buttons(self) -> None:
        from editor import caption_layout

        for pos in ("top", "middle", "bottom"):
            lay = caption_layout(pos, 1080, 1920)
            with self.subTest(position=pos):
                self.assertGreaterEqual(lay.side, 1080 * 0.1)  # like / share buttons on the right
                self.assertGreater(lay.anchor_y, 1920 * 0.15)
                self.assertLess(lay.anchor_y, 1920 * 0.75)  # bottom 25% is the caption + music bar
        self.assertLess(caption_layout("bottom", 1080, 1920).title_top, 1920 * 0.2)

    def test_every_line_fits_the_frame(self) -> None:
        from editor import caption_layout
        from styles import CAPTION_STYLES
        from textfit import text_width_px

        text = "Ассалому алайкум азизлар бугун O'zbekistondagi eng qiziqarli muvaffaqiyatlar haqida"
        lay = caption_layout("bottom", 1080, 1920)
        for key in ("karaoke", "pill", "word", "minimal", "clean", "box"):
            st = CAPTION_STYLES[key]
            ass = _write(key, text)
            for ev in _events(ass, "Default"):
                body = re.sub(r"\{[^}]*\}", "", ev.split(",,", 1)[1].split(",", 4)[-1])
                fs = re.search(r"\\fs(\d+)", ev)
                size = int(fs.group(1)) if fs else st.font_size
                with self.subTest(style=key, line=body):
                    self.assertLessEqual(text_width_px(body, size, outline=st.outline_width, font=st.font_name),
                                         1080 - 2 * lay.side + 2)
                    x, y = map(int, POS.search(ev).groups())
                    self.assertEqual(x, 540)
                    self.assertLess(y, 1920 * 0.78)

    def test_pill_sits_on_the_spoken_word_inside_the_frame(self) -> None:
        ass = _write("pill", "Bugun sizga juda muhim narsa haqida gapirib beraman")
        boxes = _events(ass, "Box")
        self.assertTrue(boxes)
        for ev in boxes:
            x, _y = map(int, POS.search(ev).groups())
            w, h = _drawing_size(ev)
            self.assertGreater(x - w / 2, 0)
            self.assertLess(x + w / 2, 1080)
            self.assertGreater(h, 40)
        # The box layer is under the text layer.
        self.assertTrue(all(ev.startswith("Dialogue: 0,") for ev in boxes))
        self.assertIn("&H111111&", ass)  # dark letters on the bright pill

    def test_hook_title_is_boxed_in_the_top_area(self) -> None:
        ass = _write("karaoke", "Bugun sizga juda muhim narsa", title="Bu xatoni hamma qiladi")
        titles = _events(ass, "Title")
        self.assertTrue(titles)
        for ev in titles:
            _x, y = map(int, POS.search(ev).groups())
            self.assertLess(y, 1920 * 0.3)
        self.assertEqual(len([b for b in _events(ass, "Box") if b.startswith("Dialogue: 2,")]), len(titles))

    def test_rounded_rect_is_closed_and_sized(self) -> None:
        from editor import rounded_rect

        d = rounded_rect(200, 60, 12)
        self.assertTrue(d.startswith("m 12 0"))
        self.assertIn("l 200 48", d)
        self.assertIn(" b ", d)


class CoverTests(unittest.TestCase):
    def test_cover_frame_comes_from_the_longest_early_piece(self) -> None:
        from editor import Piece, pick_cover_time

        pieces = [Piece(0.0, 2.0), Piece(3.0, 12.0, center=(0.4, 0.3)), Piece(45.0, 58.0)]
        t, center = pick_cover_time(pieces, 60.0)
        self.assertTrue(3.0 < t < 12.0)
        self.assertEqual(center, (0.4, 0.3))
        self.assertLessEqual(pick_cover_time([], 0.5)[0], 0.5)

    def test_cover_text_is_big_uppercase_and_accented(self) -> None:
        from editor import cover_title_lines, write_cover_ass

        lines = cover_title_lines("Pulni tejashning 3 ta siri")
        self.assertLessEqual(len(lines), 3)
        self.assertTrue(all(ln == ln.upper() for ln in lines))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cover.ass"
            self.assertFalse(write_cover_ass(None, path, width=1080, height=1920, accent="&H0000E5FF"))
            self.assertTrue(write_cover_ass("Pulni tejashning 3 ta siri", path, width=1080, height=1920,
                                            accent="&H0000E5FF"))
            ass = path.read_text(encoding="utf-8")
        self.assertIn("\\1c&H00E5FF&", ass)
        for ev in _events(ass, "Cover"):
            _x, y = map(int, POS.search(ev).groups())
            # Instagram's grid shows the middle 3:4 of the frame: y 240..1680.
            self.assertTrue(240 < y < 1680)

    def test_cover_command_decodes_two_seconds_and_writes_both_pictures(self) -> None:
        from editor import VideoProbe, build_cover_command

        probe = VideoProbe(duration_sec=30.0, width=1920, height=1080, has_audio=True)
        cmd = build_cover_command("ffmpeg", Path("in.mp4"), probe, at=10.0, center=None, width=1080,
                                  height=1920, color=True, ass_name="cover.ass", fonts_dir="fonts",
                                  cover_name="cover.jpg", thumb_name="thumb.jpg")
        self.assertEqual(cmd[cmd.index("-ss") + 1], "9.000")
        self.assertEqual(cmd[cmd.index("-t") + 1], "2.000")
        graph = cmd[cmd.index("-filter_complex") + 1]
        self.assertIn("thumbnail=8", graph)
        self.assertIn("boxblur", graph)  # wide source: blurred backdrop like the video
        self.assertIn("scale=180:320", graph)
        self.assertIn("cover.ass", graph)
        self.assertEqual(cmd[-1], "thumb.jpg")


class PostTextTests(unittest.TestCase):
    def test_post_text_is_one_pre_block(self) -> None:
        from worker import POST_CAPTION_LIMIT, post_caption_html

        html_text = post_caption_html("uz", "Bu <b>xato</b> & siz\n\n#reels #uzbek")
        self.assertIn("<pre>Bu &lt;b&gt;xato&lt;/b&gt; &amp; siz\n\n#reels #uzbek</pre>", html_text)
        self.assertEqual(html_text.count("<pre>"), 1)
        long = post_caption_html("en", "x" * 9000)
        self.assertLessEqual(long.count("x"), POST_CAPTION_LIMIT + 5)

    def test_clean_caption(self) -> None:
        from ai_tasks import clean_caption

        self.assertEqual(clean_caption("**Hook**\\n\\n\\nText\n\n\n#a #b"), "Hook\n\nText\n\n#a #b")
        self.assertIsNone(clean_caption("  "))
        self.assertIsNone(clean_caption(None))

    def test_preview_passes_only_what_this_aiogram_supports(self) -> None:
        from worker import _preview_kwargs

        with tempfile.TemporaryDirectory() as tmp:
            thumb, cover = Path(tmp) / "t.jpg", Path(tmp) / "c.jpg"
            thumb.write_bytes(b"x")
            cover.write_bytes(b"x")

            async def old(chat_id, video, thumbnail=None):  # noqa: ANN001, ANN202
                return None

            async def new(chat_id, video, thumbnail=None, cover=None):  # noqa: ANN001, ANN202
                return None

            self.assertEqual(set(_preview_kwargs(old, thumb, cover)), {"thumbnail"})
            self.assertEqual(set(_preview_kwargs(new, thumb, cover)), {"thumbnail", "cover"})
            self.assertEqual(_preview_kwargs(new, None, None), {})
            self.assertEqual(_preview_kwargs(len, thumb, cover), {})


class OptionTests(unittest.TestCase):
    def test_new_presets_and_cover_option_roundtrip(self) -> None:
        from styles import CAPTION_STYLES, EditOptions, get_preset

        for key, cap in (("pro", "pill"), ("minimal", "minimal")):
            with self.subTest(preset=key):
                self.assertEqual(get_preset(key).options.captions, cap)
                self.assertIn(cap, CAPTION_STYLES)
        opts = EditOptions(cover=False)
        self.assertFalse(EditOptions.from_json(opts.to_json()).cover)
        self.assertTrue(EditOptions().cover)
        self.assertTrue(EditOptions().hook)


if __name__ == "__main__":
    unittest.main()


class FaceAvoidTests(unittest.TestCase):
    """Captions step off the speaker's face, using the face the framing step already found."""

    def _zones(self, cy: float, fh: float = 0.18):
        from editor import Piece, VideoProbe, face_zones

        probe = VideoProbe(duration_sec=10, width=1080, height=1920, has_audio=True)
        pieces = [Piece(0.0, 4.0, center=(0.5, cy), face_h=fh), Piece(4.0, 8.0)]
        return face_zones(pieces, probe, 1080, 1920)

    def test_zone_follows_the_face_and_output_time(self) -> None:
        zones = self._zones(0.7)
        self.assertEqual(len(zones), 1)  # the piece with no face gives no zone
        t0, t1, top, bottom = zones[0]
        self.assertEqual((t0, t1), (0.0, 4.0))
        self.assertLess(top, 0.7 * 1920)
        self.assertGreater(bottom, 0.7 * 1920)
        self.assertGreater(bottom - top, 0.18 * 1920)

    def test_dodge_moves_below_then_above_and_stays_in_bounds(self) -> None:
        from editor import _dodge_face

        zone = (0.0, 4.0, 1100.0, 1450.0)
        # A caption over the mouth goes under the chin.
        shift = _dodge_face(1300, 1400, 1.0, 2.0, [zone], 290, 1600)
        self.assertGreaterEqual(1300 + shift, 1450)
        self.assertLessEqual(1400 + shift, 1600)
        # No room below: it goes above the forehead.
        shift = _dodge_face(1300, 1400, 1.0, 2.0, [(0.0, 4.0, 1100.0, 1500.0)], 290, 1540)
        self.assertLessEqual(1400 + shift, 1100)
        self.assertGreaterEqual(1300 + shift, 290)
        # Clear of the face, or at another time: nothing moves.
        self.assertEqual(_dodge_face(1500, 1580, 1.0, 2.0, [zone], 290, 1600), 0.0)
        self.assertEqual(_dodge_face(1300, 1400, 5.0, 6.0, [zone], 290, 1540), 0.0)

    def test_dodge_never_leaves_the_safe_area(self) -> None:
        from editor import _dodge_face

        shift = _dodge_face(900, 1000, 0.0, 1.0, [(0.0, 1.0, 250.0, 1700.0)], 290, 1540)
        self.assertGreaterEqual(900 + shift, 290)
        self.assertLessEqual(1000 + shift, 1540)

    def test_captions_skip_the_face_in_the_ass_file(self) -> None:
        from editor import Word, build_cues, write_ass_subtitles
        from styles import CAPTION_STYLES

        for key in ("karaoke", "pill", "minimal", "clean", "box", "word"):
            style = CAPTION_STYLES[key]
            words = [Word(0.2 + i * 0.4, 0.5 + i * 0.4, t) for i, t in enumerate("bu juda oddiy usul".split())]
            cues = build_cues(words, style, 3.0)
            face = (0.0, 3.0, 1050.0, 1500.0)
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "c.ass"
                write_ass_subtitles(cues, style, path, width=1080, height=1920, position="bottom", avoid=[face])
                text = path.read_text(encoding="utf-8")
            ys = [int(m.group(2)) for ln in _events(text, "Default") for m in [POS.search(ln)] if m]
            self.assertTrue(ys, key)
            for y in ys:
                with self.subTest(style=key, y=y):
                    self.assertFalse(face[2] < y < face[3])
                    self.assertLess(y, 1920 * 0.82)

    def test_subject_size_reads_new_and_old_samples(self) -> None:
        from editor import subject_size

        self.assertIsNone(subject_size([(0.0, 0.5, 0.5), (1.0, 0.5, 0.5)]))
        track = [(0.0, 0.5, 0.4, 0.2), (1.0, 0.5, 0.4, 0.22), (5.0, 0.5, 0.4, 0.4)]
        self.assertAlmostEqual(subject_size(track, 0.0, 1.0), 0.21)
        self.assertAlmostEqual(subject_size(track), 0.22)


class SizeTests(unittest.TestCase):
    def test_short_lines_grow_a_little_long_ones_do_not(self) -> None:
        from editor import _length_scale
        from styles import CAPTION_STYLES

        style = CAPTION_STYLES["clean"]
        self.assertGreater(_length_scale(["Salom"], style), 1.0)
        self.assertEqual(_length_scale(["x" * style.max_chars_per_line], style), 1.0)
        self.assertEqual(_length_scale(["bir", "ikki"], style), 1.0)

    def test_every_style_is_readable_on_a_phone(self) -> None:
        from styles import CAPTION_STYLES
        from textfit import cap_height_px

        for key, style in CAPTION_STYLES.items():
            if style.mode == "none":
                continue
            with self.subTest(style=key):
                self.assertGreaterEqual(cap_height_px(style.font_size, style.font_name), 26)

    def test_long_word_still_fits_the_frame(self) -> None:
        for key in ("karaoke", "clean", "minimal", "box"):
            text = _write(key, "Assalomu alaykum qadrdonlarimizga muvaffaqiyatlaringizni tilaymiz")
            for ln in _events(text, "Default"):
                m = POS.search(ln)
                self.assertIsNotNone(m)
                self.assertTrue(0 < int(m.group(1)) < 1080)


class EmphasisTests(unittest.TestCase):
    def test_ai_word_is_coloured_and_number_rule_is_the_fallback(self) -> None:
        from editor import emphasis_index, emphasis_words

        tokens = ["Men", "3", "oyda", "boyidim"]
        self.assertEqual(emphasis_index(tokens, {"boyidim"}), 3)
        self.assertEqual(emphasis_index(tokens, None), 1)
        self.assertIsNone(emphasis_index(tokens, {"pul"}))
        self.assertIn("natija", emphasis_words(["Натижа!"]) or set())  # Uzbek Cyrillic matches Latin text

    def test_clean_emphasis_keeps_only_words_from_the_text(self) -> None:
        from ai_tasks import clean_emphasis

        got = clean_emphasis(["natija", "bomba", "two words", "NATIJA", 5, "pul!"],
                             ["Bu natija ajoyib", "pul kerak"])
        self.assertEqual(got, ["natija", "pul"])
        self.assertIsNone(clean_emphasis("natija", ["natija"]))

    def test_edit_transcript_asks_for_emphasis_with_the_hook(self) -> None:
        import asyncio

        from ai_tasks import edit_transcript

        seen: dict = {}

        class _Ai:
            cfg = None

            def enabled(self, job: str) -> bool:
                return True

            async def chat_json(self, job, system, user, **kw):
                seen["user"] = user
                return {"title": "Pul topish siri", "caption": "x", "emphasis": ["siri", "million"]}

        plan = asyncio.run(edit_transcript(["Bu pul topish siri", "million yo'l bor"], language="uz",
                                           ai=_Ai(), cut=False, fix=False, hook=True))
        self.assertIn("emphasis", seen["user"])
        self.assertEqual(plan.emphasis, ["siri", "million"])
