"""Unit tests for editing logic, captions, AI helpers' fallbacks, DB and config."""

from __future__ import annotations

import asyncio
import re
import tempfile
import unittest
from pathlib import Path

from config import load_settings
from db import JobDatabase
from editor import (
    Piece,
    SubtitleCue,
    VideoProbe,
    Word,
    apply_text_corrections,
    build_cues,
    build_filtergraph,
    cap_removals,
    cleanup_stale_tmp,
    compute_keep_intervals,
    decode_yunet,
    find_repeated_phrases,
    find_retakes_local,
    find_verbal_fillers,
    is_filler,
    is_hallucination,
    parse_probe_json,
    plan_pieces,
    remap_timestamp,
    remap_words,
    snap_to_frames,
    snap_words_to_speech,
    subject_center,
    split_sentences,
    uz_cyr_to_lat,
    video_bitrate_kbps,
    write_ass_subtitles,
    write_srt,
)
from key_manager import KeyManager, PermanentApiError, RetryableKeyError, _parse_json_loose
from styles import CAPTION_STYLES, CUT_PROFILES, PRESETS, EditOptions, get_preset


def words_of(text: str, start: float = 0.0, step: float = 0.3) -> list[Word]:
    out = []
    t = start
    for tok in text.split():
        out.append(Word(t, t + step * 0.8, tok))
        t += step
    return out


class OptionsTests(unittest.TestCase):
    def test_presets_and_roundtrip(self) -> None:
        for key in ("reels_dynamic", "reels_clean", "stories_natural", "talking_head"):
            self.assertIn(key, PRESETS)
        self.assertEqual(get_preset("nope").key, "reels_dynamic")
        opts = EditOptions(captions="word", cut="tight", aspect="4:5", srt=True)
        self.assertEqual(EditOptions.from_json(opts.to_json()), opts)

    def test_from_json_is_defensive(self) -> None:
        self.assertEqual(EditOptions.from_json("not json"), EditOptions())
        bad = EditOptions.from_json('{"captions": "???", "cut": "tight", "unknown_field": 1}')
        self.assertEqual(bad.captions, EditOptions().captions)
        self.assertEqual(bad.cut, "tight")
        self.assertEqual(bad.frame_size, (1080, 1920))


class CuttingTests(unittest.TestCase):
    def test_short_pause_is_preserved(self) -> None:
        profile = CUT_PROFILES["normal"]  # trims gaps > 0.60s
        keep = compute_keep_intervals([(0.5, 2.0), (2.4, 4.0)], 5.0, profile)
        self.assertEqual(len(keep), 1)
        self.assertLess(keep[0][0], 0.5)
        self.assertGreater(keep[0][1], 4.0)

    def test_long_silence_becomes_natural_pause(self) -> None:
        profile = CUT_PROFILES["normal"]
        keep = compute_keep_intervals([(0.5, 2.0), (5.0, 7.0)], 8.0, profile)
        self.assertEqual(len(keep), 2)
        kept_pause = (keep[0][1] - 2.0) + (5.0 - keep[1][0])
        self.assertAlmostEqual(kept_pause, profile.keep_pause_sec, places=3)
        # Word endings get more room than onsets.
        self.assertGreater(keep[0][1] - 2.0, 5.0 - keep[1][0])

    def test_off_profile_keeps_everything(self) -> None:
        self.assertEqual(compute_keep_intervals([(1, 2)], 9.0, CUT_PROFILES["off"]), [(0.0, 9.0)])

    def test_filler_gap_is_forced_tight(self) -> None:
        profile = CUT_PROFILES["soft"]  # would normally keep gaps up to 1.0s
        speech = [(0.0, 1.0), (1.2, 1.5), (1.7, 3.0)]  # middle blob is "eee"
        keep = compute_keep_intervals(speech, 3.5, profile, filler_spans=[(1.2, 1.5)])
        self.assertEqual(len(keep), 2)
        self.assertLessEqual(keep[1][0] - keep[0][1], 0.7)
        self.assertFalse(any(s < 1.35 < e for s, e in keep))

    def test_removed_span_leaves_no_sliver(self) -> None:
        # A retake removed from (1.10, 2.52) inside VAD speech (1.14, 2.56) must not
        # leave a 40 ms piece that pulls the whole silence back in.
        profile = CUT_PROFILES["tight"]
        speech = [(0.0, 0.96), (1.14, 2.56), (4.32, 7.6)]
        keep = compute_keep_intervals(speech, 8.0, profile, filler_spans=[(1.10, 2.52)])
        total = sum(e - s for s, e in keep)
        self.assertLess(total, 0.96 + 3.3 + 0.8)

    def test_short_isolated_word_is_not_merged_with_silence(self) -> None:
        profile = CUT_PROFILES["normal"]
        keep = compute_keep_intervals([(0.0, 2.0), (5.0, 5.2), (8.0, 10.0)], 10.5, profile)
        self.assertEqual(len(keep), 3)

    def test_snap_to_frames(self) -> None:
        snapped = snap_to_frames([(0.013, 1.019), (2.51, 3.0)], 30.0, 10.0)
        for s, e in snapped:
            self.assertAlmostEqual(s * 30, round(s * 30), places=6)
            self.assertAlmostEqual(e * 30, round(e * 30), places=6)

    def test_remap(self) -> None:
        keep = [(0.0, 2.0), (5.0, 8.0)]
        self.assertAlmostEqual(remap_timestamp(6.0, keep), 3.0)
        words = [Word(0.5, 0.8, "a"), Word(3.0, 3.5, "cut"), Word(5.2, 5.6, "b")]
        remapped = remap_words(words, keep)
        self.assertEqual([w.text for w in remapped], ["a", "b"])
        self.assertAlmostEqual(remapped[1].start, 2.2)

    def test_plan_pieces_zoom_alternates_and_fades_only_at_cuts(self) -> None:
        keep = [(0.0, 3.0), (4.0, 9.0)]
        words = words_of("one two three. four five six seven eight. nine ten", start=4.0, step=0.45)
        pieces = plan_pieces(keep, words, zoom=True, fps=30.0)
        self.assertGreaterEqual(len(pieces), 3)
        self.assertFalse(pieces[0].zoom)
        self.assertTrue(pieces[1].zoom)
        self.assertTrue(pieces[0].fade_out and pieces[1].fade_in)
        self.assertFalse(pieces[1].fade_out)  # internal zoom split is seamless audio
        no_zoom = plan_pieces(keep, words, zoom=False, fps=30.0)
        self.assertEqual(len(no_zoom), 2)


class MeaningTests(unittest.TestCase):
    def test_repeated_phrase(self) -> None:
        w = words_of("hi everyone today I want to show you, today I want to show you three tips")
        ranges = find_repeated_phrases(w)
        self.assertEqual(len(ranges), 1)
        i1, i2 = ranges[0]
        self.assertEqual(" ".join(x.text for x in w[i1:i2]), "today I want to show you,")

    def test_no_false_repeat(self) -> None:
        self.assertEqual(find_repeated_phrases(words_of("very very good and it is good")), [])

    def test_sentence_retake(self) -> None:
        w = words_of("Bugun sizga uchta maslahat. Bugun sizga uchta foydali maslahat beraman. Birinchisi uyqu.")
        sents = split_sentences(w)
        self.assertEqual(len(sents), 3)
        self.assertEqual(find_retakes_local(sents), {0})

    def test_cap_removals(self) -> None:
        sents = split_sentences(words_of("a b. c d. e f."))
        self.assertEqual(cap_removals(sents, {0, 1}), set())
        self.assertEqual(cap_removals(sents, {0}), {0})

    def test_snap_words_to_speech(self) -> None:
        snapped = snap_words_to_speech([Word(1.0, 3.0, "stretched")], [(0.0, 1.4), (2.9, 4.0)])
        self.assertAlmostEqual(snapped[0].start, 1.0)
        self.assertAlmostEqual(snapped[0].end, 3.0)
        snapped = snap_words_to_speech([Word(1.0, 3.0, "x")], [(0.0, 1.4)])
        self.assertAlmostEqual(snapped[0].end, 1.4)

    def test_apply_text_corrections_keeps_timing(self) -> None:
        orig = [Word(0.0, 0.3, "salom"), Word(0.4, 0.7, "dostlar"), Word(0.8, 1.0, "bugun")]
        fixed = apply_text_corrections(orig, "Salom, do'stlar! Bugun")
        self.assertEqual([w.text for w in fixed], ["Salom,", "do'stlar!", "Bugun"])
        self.assertEqual([(w.start, w.end) for w in fixed], [(0.0, 0.3), (0.4, 0.7), (0.8, 1.0)])
        split = apply_text_corrections(orig[:2], "salom do'st lar")
        self.assertEqual(split[0].start, 0.0)
        self.assertAlmostEqual(split[-1].end, 0.7)

    def test_fillers_and_hallucinations(self) -> None:
        for f in ("Eee,", "ммм", "Um.", "hmm", "Э..."):
            self.assertTrue(is_filler(f), f)
        for ok in ("a", "а", "e", "men", "yes"):
            self.assertFalse(is_filler(ok), ok)
        self.assertTrue(is_hallucination("Субтитры сделал DimaTorzok"))
        self.assertFalse(is_hallucination("Bugun ob-havo yaxshi"))

    def test_verbal_fillers_only_when_hesitating(self) -> None:
        def ws(*items: tuple[float, float, str]) -> list[Word]:
            return [Word(s, e, t) for s, e, t in items]

        # "anu odam" inside a fluent phrase is meaningful and stays.
        fluent = ws((0.0, 0.3, "Anu"), (0.32, 0.6, "odam"), (0.62, 1.0, "keldi."))
        self.assertEqual(find_verbal_fillers(fluent), [])
        # "... haligi ..." between pauses is a hesitation.
        hesitant = ws((0.0, 0.4, "Men"), (0.8, 1.1, "haligi,"), (1.5, 1.9, "kitob"), (1.95, 2.3, "oldim."))
        self.assertEqual(find_verbal_fillers(hesitant), [1])
        # Doubled filler: the first copy goes even without pauses.
        doubled = ws((0.0, 0.3, "xullas"), (0.32, 0.6, "xullas"), (0.62, 1.0, "tamom."))
        self.assertEqual(find_verbal_fillers(doubled), [0])
        # Ordinary words are never touched, however long the pauses.
        self.assertEqual(find_verbal_fillers(ws((0.0, 0.3, "mana"), (1.0, 1.3, "bu"))), [])

    def test_uz_translit(self) -> None:
        self.assertEqual(uz_cyr_to_lat("Ўзбекистон"), "O'zbekiston")
        self.assertEqual(uz_cyr_to_lat("ер ва шаҳар"), "yer va shahar")
        self.assertEqual(uz_cyr_to_lat("Ғалаба"), "G'alaba")
        self.assertEqual(uz_cyr_to_lat("already latin"), "already latin")


class CaptionTests(unittest.TestCase):
    def test_build_cues_breaks_on_sentences_and_has_no_flicker(self) -> None:
        w = words_of("This is one. And here comes two more words")
        cues = build_cues(w, CAPTION_STYLES["karaoke"], 10.0)
        self.assertTrue(cues[0].text.endswith("one."))
        for a, b in zip(cues, cues[1:]):
            self.assertLessEqual(a.end, b.start + 1e-9)
        self.assertLessEqual(max(len(c.words) for c in cues), CAPTION_STYLES["karaoke"].max_words)

    def test_karaoke_ass(self) -> None:
        cues = build_cues(words_of("hello {big} world"), CAPTION_STYLES["karaoke"], 5.0)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.ass"
            write_ass_subtitles(cues, CAPTION_STYLES["karaoke"], path, width=1080, height=1350, title="Hook")
            content = path.read_text(encoding="utf-8")
        self.assertIn("PlayResY: 1350", content)
        self.assertIn("\\{BIG\\}", content)  # escaped + uppercase
        self.assertIn("\\1c&H00E5FF&", content)  # highlight colour
        self.assertIn(",Title,", content)
        # Only the line containing the active word gets an accent. Gaps stay neutral.
        self.assertEqual(content.count("\\1c&H00E5FF&"), 3)
        self.assertEqual(content.count(",Default,"), 12)  # 3 words + 3 gaps, 2 lines each

    def test_srt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "s.srt"
            write_srt([SubtitleCue(0.0, 1.5, "Hi"), SubtitleCue(61.25, 62.0, "Bye")], path)
            content = path.read_text(encoding="utf-8")
        self.assertIn("00:00:00,000 --> 00:00:01,500", content)
        self.assertIn("00:01:01,250 --> 00:01:02,000", content)

    def test_cleanup_stale_tmp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "job_123").mkdir()
            (tmp_path / "keep_me").mkdir()
            self.assertEqual(cleanup_stale_tmp(tmp_path), 1)
            self.assertTrue((tmp_path / "keep_me").exists())


class RenderGraphTests(unittest.TestCase):
    def test_landscape_gets_blur_background_and_zoom_sets_sar(self) -> None:
        probe = VideoProbe(10.0, 1920, 1080, True, 30.0)
        pieces = [Piece(0.0, 4.0, False, False, True), Piece(5.0, 9.0, True, True, False)]
        fg, v, a = build_filtergraph(
            probe=probe, pieces=pieces, options=EditOptions(), ass_name="c.ass", fonts_dir="../fonts"
        )
        self.assertIn("boxblur", fg)
        self.assertIn("setsar=1[v1]", fg)
        self.assertIn("concat=n=2:v=1:a=0", fg)
        self.assertIn("concat=n=2:v=0:a=1", fg)
        self.assertIn("afade=t=in", fg)
        self.assertIn("fontsdir='../fonts'", fg)
        self.assertIn("aresample=48000", fg)
        self.assertEqual((v, a), ("[vout]", "[aout]"))

    def test_portrait_no_audio(self) -> None:
        probe = VideoProbe(10.0, 1080, 1920, False, 30.0)
        fg, v, a = build_filtergraph(
            probe=probe, pieces=[Piece(0.0, 10.0)], options=EditOptions(), ass_name=None, fonts_dir=None
        )
        self.assertNotIn("boxblur", fg)
        self.assertNotIn("[0:a]", fg)
        self.assertEqual(a, "")

    def test_crop_follows_face_and_zoom_anchors_on_it(self) -> None:
        # 2:3 source into 9:16: the crop must slide toward a face sitting at the right edge.
        probe = VideoProbe(10.0, 1280, 1920, False, 30.0)
        opts = EditOptions()
        centred, _, _ = build_filtergraph(
            probe=probe, pieces=[Piece(0.0, 5.0)], options=opts, ass_name=None, fonts_dir=None
        )
        self.assertIn("force_original_aspect_ratio=increase", centred)
        fg, _, _ = build_filtergraph(
            probe=probe, pieces=[Piece(0.0, 5.0, True, center=(0.9, 0.3))], options=opts,
            ass_name=None, fonts_dir=None,
        )
        crop = re.search(r"crop=1080:1920:(\d+):(\d+)", fg)
        self.assertIsNotNone(crop)
        scaled_w = 1280
        self.assertEqual(int(crop.group(1)), scaled_w - 1080)  # clamped to the right edge
        zoom = re.search(r"scale=(\d+):(\d+),crop=1080:1920:(\d+):(\d+)", fg)
        self.assertIsNotNone(zoom)
        zw, x0 = int(zoom.group(1)), int(zoom.group(3))
        self.assertGreater(x0, (zw - 1080) / 2)  # punch-in leans toward the face, not the centre

    def test_decode_yunet_box_geometry(self) -> None:
        import numpy as np

        size = 640
        outs = {}
        for stride in (8, 16, 32):
            n = (size // stride) ** 2
            outs[f"cls_{stride}"] = np.zeros((1, n, 1), np.float32)
            outs[f"obj_{stride}"] = np.zeros((1, n, 1), np.float32)
            outs[f"bbox_{stride}"] = np.zeros((1, n, 4), np.float32)
        cols = size // 16
        idx = 10 * cols + 20  # row 10, col 20 on the stride-16 grid
        outs["cls_16"][0, idx, 0] = 0.9
        outs["obj_16"][0, idx, 0] = 0.9
        outs["bbox_16"][0, idx] = [0.5, 0.5, np.log(4), np.log(5)]
        boxes = decode_yunet(outs, size)
        self.assertEqual(len(boxes), 1)
        x, y, w, h, score = boxes[0]
        self.assertAlmostEqual(x + w / 2, 20.5 * 16, places=3)
        self.assertAlmostEqual(y + h / 2, 10.5 * 16, places=3)
        self.assertAlmostEqual(w, 64, places=3)
        self.assertAlmostEqual(h, 80, places=3)
        self.assertAlmostEqual(score, 0.9, places=5)

    def test_subject_center_prefers_local_samples_but_ignores_wobble(self) -> None:
        track = [(t * 0.5, 0.5, 0.4) for t in range(10)] + [(t * 0.5, 0.8, 0.4) for t in range(10, 20)]
        self.assertIsNone(subject_center([]))
        self.assertAlmostEqual(subject_center(track, 5.5, 9.0)[0], 0.8)
        steady = [(t * 0.5, 0.5 + (t % 2) * 0.02, 0.4) for t in range(20)]
        self.assertEqual(subject_center(steady, 0.0, 2.0), subject_center(steady))

    def test_probe_rotation_and_fps(self) -> None:
        data = {
            "format": {"duration": "12.5"},
            "streams": [
                {
                    "codec_type": "video", "width": 1920, "height": 1080, "avg_frame_rate": "30000/1001",
                    "side_data_list": [{"side_data_type": "Display Matrix", "rotation": -90}],
                },
                {"codec_type": "audio"},
            ],
        }
        probe = parse_probe_json(data)
        self.assertEqual((probe.width, probe.height), (1080, 1920))
        self.assertAlmostEqual(probe.fps, 29.97, places=2)

    def test_bitrate_fits_telegram(self) -> None:
        kbps = video_bitrate_kbps(120.0, 48)
        size_mb = (kbps + 160) * 1000 * 120 / 8 / 1024 / 1024
        self.assertLess(size_mb, 48)


class KeyManagerTests(unittest.TestCase):
    def test_rotation_and_fallback(self) -> None:
        km = KeyManager(["key-1", "key-2"], cooldown_sec=60, time_fn=lambda: 100.0)
        seen: list[str] = []

        async def second_ok(key: str) -> str:
            seen.append(key)
            if key == "key-1":
                raise RetryableKeyError("429", status_code=429)
            return f"ok:{key}"

        self.assertEqual(asyncio.run(km.execute_with_fallback(second_ok, lambda: "fb")), "ok:key-2")
        self.assertEqual(seen, ["key-1", "key-2"])
        self.assertEqual(km.available_count(), 1)

    def test_permanent_error_does_not_burn_keys(self) -> None:
        km = KeyManager(["k1", "k2"], cooldown_sec=60, time_fn=lambda: 0.0)

        async def bad(_key: str) -> str:
            raise PermanentApiError("400")

        self.assertEqual(asyncio.run(km.execute_with_fallback(bad, lambda: "fb")), "fb")
        self.assertEqual(km.available_count(), 2)

    def test_parse_json_loose(self) -> None:
        self.assertEqual(_parse_json_loose('```json\n{"cut": [1]}\n```'), {"cut": [1]})
        self.assertEqual(_parse_json_loose('Sure! {"a": 2} done'), {"a": 2})
        self.assertIsNone(_parse_json_loose("nope"))


class DatabaseTests(unittest.TestCase):
    def test_options_prefs_cancel(self) -> None:
        async def scenario() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                db = JobDatabase(Path(tmp) / "t.db")
                await db.connect()
                opts = EditOptions(captions="box").to_json()
                job_id, pos = await db.enqueue_job(
                    user_id=7, chat_id=7, file_id="f", file_unique_id=None, file_size_bytes=1,
                    duration_sec=3.0, style="custom", options_json=opts,
                )
                self.assertEqual(pos, 1)
                job = await db.claim_next_job()
                assert job is not None
                self.assertEqual(job.id, job_id)
                self.assertEqual(EditOptions.from_json(job.options_json).captions, "box")

                await db.enqueue_job(
                    user_id=7, chat_id=7, file_id="g", file_unique_id=None, file_size_bytes=1,
                    duration_sec=3.0, style="custom",
                )
                self.assertEqual(len(await db.cancel_pending_jobs(7)), 1)

                self.assertIsNone(await db.get_user_prefs(7))
                await db.save_user_prefs(7, opts)
                await db.save_user_prefs(7, opts)
                self.assertEqual(await db.get_user_prefs(7), opts)
                await db.close()

        asyncio.run(scenario())


class ConfigTests(unittest.TestCase):
    def test_load_settings_defaults(self) -> None:
        settings = load_settings(env_file=None, require_token=False)
        self.assertEqual(settings.max_duration_sec, 120)
        self.assertEqual(settings.max_file_mb, 20)
        self.assertEqual(settings.whisper_compute_type, "int8")
        self.assertEqual(settings.transcribe_backend, "auto")


if __name__ == "__main__":
    unittest.main()
