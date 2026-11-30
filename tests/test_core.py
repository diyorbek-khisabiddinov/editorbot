"""Unit tests for core editing, config, styles, and key rotation logic."""

from __future__ import annotations

import asyncio
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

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
    SpeechChunk,
    SubtitleCue,
    VideoProbe,
    _build_cues_for_chunk,
    _build_ffmpeg_filtergraph,
    _detect_silero_speech_intervals_sync,
    _filter_kept_chunk_words,
    _group_words_into_chunks,
    _parse_api_transcription,
    _tighten_words_with_acoustic,
    _transcribe_sync,
    cleanup_stale_tmp,
    compute_keep_intervals,
    remap_cues,
    remap_timestamp,
    write_ass_subtitles,
)
from key_manager import (
    KeyManager,
    RetryableKeyError,
    enhance_subtitles_and_caption,
    resolve_key_route,
    smart_edit_transcript,
)
from styles import STYLES, get_style


class StylesTests(unittest.TestCase):
    def test_presets_exist(self) -> None:
        self.assertIn("reels_dynamic", STYLES)
        self.assertIn("reels_clean", STYLES)
        self.assertIn("stories_natural", STYLES)
        self.assertEqual(get_style("unknown_style").key, "reels_clean")


class EditorLogicTests(unittest.TestCase):
    def test_compute_keep_intervals_preserves_short_pauses(self) -> None:
        style = get_style("reels_clean")  # min_silence_to_trim_sec=0.45
        # Gap between 2.0 and 2.3 is 0.30s (< 0.45s), so it should be merged/preserved
        speech = [(0.5, 2.0), (2.3, 4.0)]
        intervals = compute_keep_intervals(speech, total_duration=5.0, style=style)
        self.assertEqual(len(intervals), 1)
        self.assertLess(intervals[0][0], 0.5)
        self.assertGreater(intervals[0][1], 4.0)

    def test_compute_keep_intervals_trims_long_silence_with_natural_pause(self) -> None:
        style = get_style("reels_dynamic")  # min_silence_to_trim_sec=0.60, keep_pause_sec=0.22
        # Gap between 2.0 and 5.0 is 3.0s (> 0.60s), so it should be split with a natural pause
        speech = [(0.5, 2.0), (5.0, 7.0)]
        intervals = compute_keep_intervals(speech, total_duration=8.0, style=style)
        self.assertEqual(len(intervals), 2)
        half = style.keep_pause_sec / 2.0
        self.assertAlmostEqual(intervals[0][1], 2.0 + half, places=2)
        self.assertAlmostEqual(intervals[1][0], 5.0 - half, places=2)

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

    def test_transcribe_sync_uses_word_intervals_for_intra_segment_silence(self) -> None:
        style = get_style("reels_dynamic")
        settings = load_settings(env_file=None, require_token=False)
        fake_seg = types.SimpleNamespace(
            start=0.0,
            end=6.5,
            text="Hello world",
            words=[
                types.SimpleNamespace(start=0.2, end=1.0, word=" Hello"),
                types.SimpleNamespace(start=4.5, end=5.5, word=" world"),
            ],
        )

        class FakeModel:
            def transcribe(self, *_args: object, **_kwargs: object) -> tuple[list[object], None]:
                return [fake_seg], None

        with patch("editor._get_whisper_model", return_value=FakeModel()):
            speech, cues = _transcribe_sync(Path("dummy.wav"), settings, style)

        self.assertEqual(speech, [(0.2, 1.0), (4.5, 5.5)])
        intervals = compute_keep_intervals(speech, total_duration=6.5, style=style)
        self.assertEqual(len(intervals), 2)
        self.assertEqual(len(cues), 2)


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

    def test_three_key_rotation_and_cooldown_recovery(self) -> None:
        now = 100.0
        km = KeyManager(["k1", "k2", "k3"], cooldown_sec=60, time_fn=lambda: now)

        async def op_third_succeeds(key: str) -> str:
            if key in ("k1", "k2"):
                raise RetryableKeyError("429 rate limit", status_code=429, cooldown_sec=90)
            return f"ok:{key}"

        res = asyncio.run(km.execute_with_fallback(op_third_succeeds, lambda: "fallback"))
        self.assertEqual(res, "ok:k3")
        self.assertEqual(km.available_count(), 1)
        now += 95.0
        self.assertEqual(km.available_count(), 3)

    def test_enhance_subtitles_and_caption_single_call_and_trivial_skip(self) -> None:
        km = KeyManager(["k1", "k2"])
        subs_trivial, cap_trivial = asyncio.run(
            enhance_subtitles_and_caption(
                ["  salom ,  "],
                key_manager=km,
                api_base_url="https://example.invalid/v1",
                model="test-model",
            )
        )
        self.assertEqual(subs_trivial, ["salom,"])
        self.assertIsNone(cap_trivial)

        calls: list[str] = []

        class FakeResp:
            def __init__(self, status_code: int, body: dict) -> None:
                self.status_code = status_code
                self._body = body
                self.headers: dict[str, str] = {}

            def json(self) -> dict:
                return self._body

            def raise_for_status(self) -> None:
                return None

        class FakeClient:
            def __init__(self, **_kwargs: object) -> None:
                pass

            async def __aenter__(self) -> "FakeClient":
                return self

            async def __aexit__(self, *_args: object) -> None:
                return None

            async def post(self, _url: str, headers: dict, json: dict) -> FakeResp:
                calls.append(headers["Authorization"])
                if headers["Authorization"] == "Bearer k1":
                    return FakeResp(429, {})
                return FakeResp(
                    200,
                    {
                        "choices": [
                            {
                                "message": {
                                    "content": (
                                        "1|Salom do'stlar!\n"
                                        "2|Bugun video qilamiz.\n"
                                        "===\n"
                                        "Tez va oson Reels montaj!\n"
                                        "#reels #video #bot"
                                    )
                                }
                            }
                        ]
                    },
                )

        with patch("key_manager.httpx.AsyncClient", FakeClient):
            subs, cap = asyncio.run(
                enhance_subtitles_and_caption(
                    ["salom   dostlar", "bugun video qilamiz"],
                    key_manager=km,
                    api_base_url="https://example.invalid/v1",
                    model="test-model",
                )
            )
        self.assertEqual(calls, ["Bearer k1", "Bearer k2"])
        self.assertEqual(subs, ["Salom do'stlar!", "Bugun video qilamiz."])
        self.assertEqual(cap, "Tez va oson Reels montaj!\n#reels #video #bot")

    def test_resolve_key_route_providers(self) -> None:
        r_groq = resolve_key_route("gsk_abc", default_base_url="https://x", default_chat_model="m")
        self.assertEqual(r_groq.provider, "groq")
        self.assertIsNotNone(r_groq.whisper_model)

        r_gem = resolve_key_route("AQ.abc", default_base_url="https://x", default_chat_model="m")
        self.assertEqual(r_gem.provider, "gemini")
        self.assertIsNone(r_gem.whisper_model)

        r_or = resolve_key_route("sk-or-abc", default_base_url="https://x", default_chat_model="m")
        self.assertEqual(r_or.provider, "openrouter")
        self.assertIsNone(r_or.whisper_model)

    def test_smart_edit_transcript_drops_retakes_and_local_fillers(self) -> None:
        # Local fallback without API keys drops obvious standalone filler chunks
        km_empty = KeyManager([])
        res_local = asyncio.run(
            smart_edit_transcript(
                ["eee", "Salom hammaga!", "umm"],
                key_manager=km_empty,
                api_base_url="https://example.invalid/v1",
                model="test-model",
            )
        )
        self.assertEqual(res_local.drop_indices, {0, 2})
        self.assertEqual(res_local.polished_by_index, {1: "Salom hammaga!"})

        # Mocked AI cut drops false start + retake and keeps main take + caption
        km = KeyManager(["gsk_test"])

        class FakeResp:
            status_code = 200
            headers: dict[str, str] = {}

            def json(self) -> dict:
                return {
                    "choices": [
                        {
                            "message": {
                                "content": (
                                    "DROP: 0, 1\n"
                                    "2|Bugun Reels montaj qilamiz!\n"
                                    "===\n"
                                    "Tez Reels montaj!\n"
                                    "#reels #montaj #ai"
                                )
                            }
                        }
                    ]
                }

            def raise_for_status(self) -> None:
                return None

        class FakeClient:
            def __init__(self, **_kwargs: object) -> None:
                pass

            async def __aenter__(self) -> "FakeClient":
                return self

            async def __aexit__(self, *_args: object) -> None:
                return None

            async def post(self, *_args: object, **_kwargs: object) -> FakeResp:
                return FakeResp()

        with patch("key_manager.httpx.AsyncClient", FakeClient):
            res_ai = asyncio.run(
                smart_edit_transcript(
                    ["salom eee", "yoq toxtang", "bugun reels montaj qilamiz"],
                    key_manager=km,
                    api_base_url="https://example.invalid/v1",
                    model="test-model",
                )
            )
        self.assertEqual(res_ai.drop_indices, {0, 1})
        self.assertEqual(res_ai.polished_by_index, {2: "Bugun Reels montaj qilamiz!"})
        self.assertEqual(res_ai.caption, "Tez Reels montaj!\n#reels #montaj #ai")

    def test_group_words_into_chunks_and_build_cues(self) -> None:
        words = [
            (0.1, 0.4, "Eee"),
            (0.9, 1.3, "Salom"),
            (1.35, 1.8, "hammaga"),
        ]
        chunks = _group_words_into_chunks(words, [])
        self.assertEqual(len(chunks), 2)
        self.assertEqual(chunks[0].text, "Eee")
        self.assertEqual(chunks[1].text, "Salom hammaga")

        cues = _build_cues_for_chunk(chunks[1], "Salom hammaga!", max_words_per_caption=4)
        self.assertEqual(len(cues), 1)
        self.assertEqual(cues[0].text, "Salom hammaga!")
        self.assertAlmostEqual(cues[0].start, 0.9, places=2)
        self.assertAlmostEqual(cues[0].end, 1.8, places=2)

    def test_write_ass_word_highlight_for_reels_dynamic(self) -> None:
        style = get_style("reels_dynamic")
        cue = SubtitleCue(
            start=0.0,
            end=1.2,
            text="Salom hammaga",
            word_timings=((0.0, 0.5, "Salom"), (0.6, 1.2, "hammaga")),
        )
        with tempfile.TemporaryDirectory() as tmp:
            ass_path = Path(tmp) / "hi.ass"
            write_ass_subtitles([cue], style, ass_path)
            content = ass_path.read_text(encoding="utf-8")
        self.assertIn(f"{{\\c{style.highlight_color}&}}SALOM{{\\c{style.primary_color}&}} HAMMAGA", content)
        self.assertIn(f"SALOM {{\\c{style.highlight_color}&}}HAMMAGA{{\\c{style.primary_color}&}}", content)

    def test_tighten_words_with_acoustic_clips_stretched_tails(self) -> None:
        words = [(0.0, 2.8, "Salom"), (2.8, 3.4, "dunyo")]
        acoustic = [(0.0, 0.65), (2.75, 3.35)]
        tight = _tighten_words_with_acoustic(words, acoustic)
        self.assertAlmostEqual(tight[0][0], 0.0, places=2)
        self.assertAlmostEqual(tight[0][1], 0.65, places=2)
        self.assertAlmostEqual(tight[1][0], 2.8, places=2)
        self.assertAlmostEqual(tight[1][1], 3.35, places=2)

    def test_smart_edit_overcut_safety_guard(self) -> None:
        km = KeyManager(["gsk_test"])

        class OvercutResp:
            status_code = 200
            headers: dict[str, str] = {}

            def json(self) -> dict:
                return {
                    "choices": [
                        {
                            "message": {
                                "content": (
                                    "DROP: 0, 1, 2, 3\n"
                                    "4|Oxirgi gap saqlandi.\n"
                                    "===\n"
                                    "Hook\n"
                                    "#a #b #c"
                                )
                            }
                        }
                    ]
                }

            def raise_for_status(self) -> None:
                return None

        class FakeClient:
            def __init__(self, **_kwargs: object) -> None:
                pass

            async def __aenter__(self) -> "FakeClient":
                return self

            async def __aexit__(self, *_args: object) -> None:
                return None

            async def post(self, *_args: object, **_kwargs: object) -> OvercutResp:
                return OvercutResp()

        chunks = [
            "eee",
            "Bugun biz yangi loyiha haqida gaplashamiz",
            "Ikkinchi muhim fikrni ham aytaman",
            "Uchinchi qism ham juda foydali bo'ladi",
            "Oxirgi gap saqlandi",
        ]
        with patch("key_manager.httpx.AsyncClient", FakeClient):
            res = asyncio.run(
                smart_edit_transcript(
                    chunks,
                    key_manager=km,
                    api_base_url="https://example.invalid/v1",
                    model="test-model",
                )
            )
        # Only the 1-word filler "eee" (idx 0) should be dropped; real sentences 1,2,3 are protected!
        self.assertEqual(res.drop_indices, {0})
        self.assertIn(1, res.polished_by_index)
        self.assertIn(2, res.polished_by_index)
        self.assertIn(3, res.polished_by_index)
        self.assertIn(4, res.polished_by_index)


class ConfigTests(unittest.TestCase):
    def test_load_settings_defaults(self) -> None:
        settings = load_settings(env_file=None, require_token=False)
        self.assertEqual(settings.max_duration_sec, 120)
        self.assertEqual(settings.whisper_compute_type, "int8")

    def test_load_settings_collects_multiple_api_keys(self) -> None:
        env = {
            "API_KEYS": "k1, k2\nk3",
            "API_KEY_1": "k2",
            "API_KEY_2": "k4",
            "API_KEY_10": "k5",
        }
        with patch.dict("os.environ", env, clear=False):
            settings = load_settings(env_file=None, require_token=False)
        self.assertEqual(settings.api_keys, ["k1", "k2", "k3", "k4", "k5"])

    def test_parse_api_transcription_word_and_segment_payload(self) -> None:
        style = get_style("reels_dynamic")
        payload = {
            "words": [
                {"start": 0.1, "end": 0.5, "word": "Salom"},
                {"start": 0.6, "end": 1.0, "word": "dunyo"},
            ]
        }
        speech, cues = _parse_api_transcription(payload, style)
        self.assertEqual(speech, [(0.1, 0.5), (0.6, 1.0)])
        self.assertEqual(len(cues), 1)
        self.assertEqual(cues[0].text, "Salom dunyo")

    def test_write_ass_word_highlight_has_zero_overlap_and_gaps(self) -> None:
        style = get_style("reels_dynamic")
        cues = [
            SubtitleCue(
                start=0.0,
                end=0.80,
                text="Bir ikki uch",
                word_timings=(
                    (0.0, 0.05, "Bir"),
                    (0.06, 0.12, "ikki"),
                    (0.75, 0.95, "uch"),
                ),
            ),
            SubtitleCue(
                start=0.80,
                end=1.40,
                text="To'rt",
                word_timings=((0.80, 1.40, "To'rt"),),
            ),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            ass_path = Path(tmp) / "sync.ass"
            write_ass_subtitles(cues, style, ass_path)
            dialogue_lines = [
                line for line in ass_path.read_text(encoding="utf-8").splitlines()
                if line.startswith("Dialogue:")
            ]
        self.assertEqual(len(dialogue_lines), 4)
        times = [
            (line.split(",")[1], line.split(",")[2])
            for line in dialogue_lines
        ]
        for i in range(len(times) - 1):
            # Previous dialogue end must never exceed next dialogue start (no double-stacking)
            self.assertLessEqual(times[i][1], times[i + 1][0])

    def test_remap_cues_drops_cut_cue_and_clamps_words(self) -> None:
        keep = [(0.0, 1.0), (3.0, 4.5)]
        cues = [
            SubtitleCue(start=1.5, end=2.5, text="Dropped cut"),
            SubtitleCue(
                start=3.1,
                end=4.2,
                text="Salom dunyo",
                word_timings=((2.9, 3.5, "Salom"), (3.6, 4.4, "dunyo")),
            ),
        ]
        remapped = remap_cues(cues, keep)
        self.assertEqual(len(remapped), 1)
        self.assertEqual(remapped[0].text, "Salom dunyo")
        for ws, we, _ in remapped[0].word_timings:
            self.assertGreaterEqual(ws, remapped[0].start)
            self.assertLessEqual(we, remapped[0].end)

    def test_build_cues_for_chunk_preserves_matched_word_timestamps(self) -> None:
        chunk = SpeechChunk(
            start=1.0,
            end=3.0,
            words=[
                (1.0, 1.3, "salom"),
                (1.4, 1.9, "dostlar"),
                (2.2, 2.8, "bugun"),
            ],
            text="salom dostlar bugun",
        )
        cues = _build_cues_for_chunk(chunk, "Salom, aziz do'stlar bugun!", max_words_per_caption=5)
        self.assertEqual(len(cues), 1)
        # First word "Salom," and last word "bugun!" keep their exact anchor timestamps
        self.assertAlmostEqual(cues[0].word_timings[0][0], 1.0, places=2)
        self.assertAlmostEqual(cues[0].word_timings[-1][0], 2.2, places=2)

    def test_compute_keep_intervals_never_merges_across_forbidden_cut(self) -> None:
        style = get_style("reels_clean")  # min_silence_to_trim_sec=0.42
        # Gap between 1.20 and 1.50 is 0.30s (< 0.42s), but a dropped filler is at (1.25, 1.45)
        speech = [(0.5, 1.20), (1.50, 3.0)]
        forbidden = [(1.25, 1.45)]
        intervals = compute_keep_intervals(
            speech, total_duration=4.0, style=style, forbidden_intervals=forbidden
        )
        self.assertEqual(len(intervals), 2)
        # First segment must stop strictly before the dropped filler, second must start after it
        self.assertLessEqual(intervals[0][1], 1.25)
        self.assertGreaterEqual(intervals[1][0], 1.45)

    def test_group_words_isolates_fillers_and_stutters(self) -> None:
        words = [
            (0.2, 0.5, "Salom"),
            (0.58, 0.78, "haligi"),
            (0.85, 1.05, "men"),
            (1.10, 1.35, "men"),
            (1.40, 1.80, "tayyorman"),
        ]
        chunks = _group_words_into_chunks(words, [])
        texts = [c.text for c in chunks]
        self.assertIn("haligi", texts)
        self.assertIn("men", texts)
        self.assertEqual(texts[-1], "men tayyorman")

    def test_filter_kept_chunk_words_removes_deleted_inline_filler(self) -> None:
        chunk = SpeechChunk(
            start=1.0,
            end=2.5,
            words=[
                (1.0, 1.3, "Salom"),
                (1.35, 1.65, "haligi"),
                (1.70, 2.2, "do'stlar"),
            ],
            text="Salom haligi do'stlar",
        )
        kept, dropped = _filter_kept_chunk_words(chunk, "Salom do'stlar!")
        self.assertEqual([w[2] for w in kept], ["Salom", "do'stlar"])
        self.assertEqual(dropped, [(1.35, 1.65)])

        # Normal spelling/punctuation fix keeps all words intact
        kept2, dropped2 = _filter_kept_chunk_words(chunk, "Salom haligi do'stlarim!")
        self.assertEqual(len(kept2), 3)
        self.assertEqual(dropped2, [])

    def test_smart_edit_local_false_start_and_fenced_ai_response(self) -> None:
        km_empty = KeyManager([])
        res_local = asyncio.run(
            smart_edit_transcript(
                ["Bugun biz", "Bugun biz yangi loyiha haqida gaplashamiz"],
                key_manager=km_empty,
                api_base_url="https://example.invalid/v1",
                model="test-model",
            )
        )
        self.assertEqual(res_local.drop_indices, {0})
        self.assertEqual(
            res_local.polished_by_index,
            {1: "Bugun biz yangi loyiha haqida gaplashamiz"},
        )

        # Fenced markdown response from LLM should still parse cleanly
        km = KeyManager(["gsk_test"])

        class FencedResp:
            status_code = 200
            headers: dict[str, str] = {}

            def json(self) -> dict:
                return {
                    "choices": [
                        {
                            "message": {
                                "content": (
                                    "```text\n"
                                    "DROP: 0\n"
                                    "1|Yangi loyiha boshlandi!\n"
                                    "===\n"
                                    "Yangi loyiha!\n"
                                    "#reels #loyiha #uz\n"
                                    "```"
                                )
                            }
                        }
                    ]
                }

            def raise_for_status(self) -> None:
                return None

        class FakeClient:
            def __init__(self, **_kwargs: object) -> None:
                pass

            async def __aenter__(self) -> "FakeClient":
                return self

            async def __aexit__(self, *_args: object) -> None:
                return None

            async def post(self, *_args: object, **_kwargs: object) -> FencedResp:
                return FencedResp()

        with patch("key_manager.httpx.AsyncClient", FakeClient):
            res_ai = asyncio.run(
                smart_edit_transcript(
                    ["yoq boshidan", "yangi loyiha boshlandi"],
                    key_manager=km,
                    api_base_url="https://example.invalid/v1",
                    model="test-model",
                )
            )
        self.assertEqual(res_ai.drop_indices, {0})
        self.assertEqual(res_ai.polished_by_index, {1: "Yangi loyiha boshlandi!"})
        self.assertEqual(res_ai.caption, "Yangi loyiha!\n#reels #loyiha #uz")

    def test_build_ffmpeg_filtergraph_punch_zoom_and_cfr_split(self) -> None:
        style = get_style("reels_dynamic")  # cut_punch_zoom=1.08
        portrait = VideoProbe(duration_sec=10.0, width=1080, height=1920, has_audio=True, fps=60.0)
        fg, v_out, a_out = _build_ffmpeg_filtergraph(
            probe=portrait,
            keep_intervals=[(0.5, 3.0), (4.5, 8.0)],
            ass_path=None,
            style=style,
        )
        self.assertIn("fps=30,settb=AVTB,split=2[vin0][vin1]", fg)
        self.assertIn("aresample=async=1:first_pts=0,asplit=2[ain0][ain1]", fg)
        self.assertIn("afade=t=in:st=0:d=0.010", fg)
        self.assertIn("scale=1166:2074", fg)
        self.assertEqual(v_out, "[v916]")
        self.assertEqual(a_out, "[aout]")

    def test_silero_vad_handles_silent_wav_cleanly(self) -> None:
        import wave

        with tempfile.TemporaryDirectory() as tmp:
            wav_path = Path(tmp) / "silence.wav"
            with wave.open(str(wav_path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(b"\x00\x00" * 16000)
            res = _detect_silero_speech_intervals_sync(wav_path, 1.0)
        self.assertTrue(res is None or res == [])


if __name__ == "__main__":
    unittest.main()
