"""Speech audit, timing, moving faces and previews of the uploaded video."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import numpy as np

from ai_tasks import EditPlan, _clean_lines
from bot import PendingSelection, create_router, render_panel
from config import load_settings
from db import JobDatabase
from editor import (
    EditResult,
    Transcript,
    _local_transcript,
    Piece,
    VideoEditor,
    VideoProbe,
    Word,
    _bridge_faces,
    _split_lines,
    build_cues,
    compute_keep_intervals,
    detect_face_track,
    face_zones,
    find_repeated_phrases,
    find_retakes_local,
    frame_pieces,
    probe_video,
    protect_cuts,
    speech_accents,
    split_sentences,
    spread_words,
    write_ass_subtitles,
)
from i18n import LANGS, t
from styles import CUT_PROFILES, EditOptions
from worker import JobWorker

CFG = load_settings(None, require_token=False)
ROOT = Path(__file__).resolve().parents[1]


def fake_ai(*answers):
    return SimpleNamespace(
        cfg=SimpleNamespace(auto_languages=("uz", "ru", "kk", "en")),
        enabled=lambda job: job == "listen",
        chat_json=AsyncMock(side_effect=answers),
    )


class SpeechTests(unittest.IsolatedAsyncioTestCase):
    async def test_two_signals_four_languages_and_auto(self):
        examples = {
            "uz": "Bu 15 ming so‘m emas.",
            "ru": "Не 15 тысяч рублей.",
            "kk": "Бұл 15 мың теңге емес.",
            "en": "It isn't 15 thousand dollars.",
        }
        for lang, line in examples.items():
            ai = fake_ai({"lines": ["15."], "langs": ["en"]}, {"lines": [line], "langs": [lang]})
            ed = VideoEditor(CFG, ai)
            extra = {}
            with patch.object(ed, "_listen_audio", AsyncMock(side_effect=[(b"level", "mp3"), (b"raw", "mp3")])):
                _, fixed, _, _ = await ed._ai_edit(
                    split_sentences([Word(0, 3, "15.")]),
                    None,
                    cut=False,
                    hook=False,
                    fix=True,
                    audio_wav=Path("voice.wav"),
                    raw_wav=Path("original.wav"),
                    job_dir=Path("."),
                    extras=extra,
                )
            self.assertEqual(" ".join(w.text for w in fixed[0]), line)
            self.assertEqual(extra["language"], lang)
            self.assertTrue(extra["audited"])
            first, second = ai.chat_json.await_args_list
            self.assertIn("Detect it for EACH", first.args[2])
            self.assertEqual(first.kwargs["audio"][0], b"level")
            self.assertEqual(second.kwargs["audio"][0], b"raw")
            self.assertIn("Final listening pass", second.args[2])
            self.assertAlmostEqual(fixed[0][-1].end, 3.0)

    async def test_audit_failure_preserves_good_windows(self):
        ai = fake_ai({"lines": ["One."]}, {"lines": ["First."]}, {"lines": ["Two."]}, None)
        ed = VideoEditor(replace(CFG, ai_listen_window_sec=4), ai)
        with patch.object(ed, "_listen_audio", AsyncMock(return_value=(b"sound", "mp3"))):
            plan = await ed._listen_plan(
                split_sentences([Word(0, 1, "A."), Word(6, 7, "B.")]),
                "en",
                cut=False,
                hook=False,
                audio_wav=Path("voice.wav"),
                raw_wav=Path("original.wav"),
                job_dir=Path("."),
            )
        self.assertEqual(plan.lines, ["First.", "Two."])
        self.assertFalse(plan.audited)

    def test_ambiguous_auto_language_compares_readings(self):
        weak = Transcript([Word(0, 0.1, "you.")], [], "kk")
        kk = Transcript([Word(0, 1, "саламат")], [], "kk", mean_logprob=-0.9)
        uz = Transcript([Word(0, 1, "salom")], [], "uz", mean_logprob=-0.1)
        with patch("editor._transcribe_sync", side_effect=[weak, kk, uz]) as call:
            result = _local_transcript(Path("voice"), CFG, None, 5, lambda _: None)
            self.assertIs(result, uz)
            self.assertEqual(call.call_count, 3)
        with patch("editor._transcribe_sync", side_effect=[OSError("no model"), kk]):
            result = _local_transcript(Path("voice"), CFG, "kk", 5, lambda _: None)
            self.assertIs(result, kk)

    def test_mixed_clip_keeps_original_scripts(self):
        mixed = Transcript(spread_words("Bugun өте жақсы", 0, 2), [], "kk")
        with patch("editor._transcribe_sync", return_value=mixed) as call:
            result = _local_transcript(Path("voice"), CFG, None, 2, lambda _: None)
            self.assertIs(result, mixed)
            call.assert_called_once()

    def test_text_only_preserves_negative_decimal_and_units(self):
        for old, new in [("-50", "50"), ("1.5", "15"), ("10%", "10"), ("3 400", "34 00")]:
            self.assertEqual(_clean_lines([old], [new], heard=False), [old])


class TimingTests(unittest.TestCase):
    def test_quantities_stay_together(self):
        for text in [
            "Bugun sizga 15 ming so‘m kerak.",
            "Сейчас нужно 15 тысяч рублей.",
            "Біз бүгін 15 мың теңге алдық.",
            "It takes 15 minutes daily.",
        ]:
            words = spread_words(text, 0, 3)
            style = EditOptions(captions="viral").caption_style
            cues = build_cues(words, style, 3)
            self.assertEqual(" ".join(c.text for c in cues), text)
            self.assertFalse(any(c.text.endswith("15") for c in cues))
            tokens = text.split()
            split = _split_lines(tokens, 12, 2)
            self.assertNotEqual(tokens[split[0][-1]], "15")

    def test_emphasis_changes_automatic_motion_only(self):
        env = np.full(160, -25.0)
        env[50:98] = -12.0
        words = speech_accents([Word(0, 0.5, "Bugun"), Word(0.5, 1, "muhim"), Word(1, 1.5, "kun")], env)
        self.assertEqual([w.stressed for w in words], [False, True, False])
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "text.ass"
            for mode in ("auto", "off", "pop"):
                style = EditOptions(captions="viral", motion=mode).caption_style
                write_ass_subtitles(build_cues(words, style, 1.5), style, path)
                output = path.read_text(encoding="utf-8")
                # The stressed word grows into its place by itself; other rows only when "pop" is chosen.
                self.assertEqual(r"\fscx84" in output, mode != "off")
                self.assertEqual(r"\fscx90" in output, mode != "off")

    def test_restarts_and_unique_meanings(self):
        for phrase in (
            "Bugun narx atigi 100. Bugun narx atigi 200.",
            "This is a good idea. This is a bad idea.",
            "Это очень важно? Это очень важно.",
            "Біз бүгін үйге барамыз. Біз бүгін үйге бармаймыз.",
        ):
            words = spread_words(phrase, 0, 5)
            self.assertFalse(find_retakes_local(split_sentences(words)))
            self.assertFalse(find_repeated_phrases(words))
        words = spread_words("I want this not I want this tomorrow.", 0, 3)
        self.assertFalse(find_repeated_phrases(words))
        self.assertEqual(
            find_repeated_phrases(spread_words("I want this sorry I want this tomorrow.", 0, 3)), [(0, 4)]
        )
        for first in ("Narx 50.", "Yo‘q.", "Жоқ.", "Не сейчас.", "I can't.", "Is it true?"):
            sentences = split_sentences(spread_words(first + " Something else.", 0, 4))
            self.assertFalse(protect_cuts(sentences, EditPlan(cut={0})))

    def test_questions_allow_breathing_room(self):
        def length(text):
            keep = compute_keep_intervals(
                [(0, 1), (2, 3)], 3.0, CUT_PROFILES["normal"], phrasing=[Word(0, 1, text)]
            )
            return sum(e - s for s, e in keep)

        self.assertGreater(length("Nega?"), length("Bugun"))

    def test_motion_and_detection_dropout(self):
        track = _bridge_faces([(0.1, 0.5, 0.3, 0.15, 0.1, 0.1), (0.53, 0.5, 0.65, 0.16, 0.12, 0.1)])
        self.assertEqual(len(track), 3)
        probe = VideoProbe(0.7, 1080, 1920, True)
        pieces = frame_pieces([Piece(0, 0.7, True)], track, [], probe, 1080, 1920)
        self.assertFalse(pieces[0].zoom)
        zones = face_zones(pieces, probe, 1080, 1920)
        self.assertTrue(any(a < 0.31 < b and y1 < 960 < y2 for a, b, y1, y2 in zones))


class ClipTests(unittest.IsolatedAsyncioTestCase):
    async def test_owner_queue_and_quota(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = JobDatabase(Path(tmp) / "test.db")
            await db.connect()
            try:
                item = PendingSelection(
                    42,
                    42,
                    "video",
                    None,
                    3000,
                    12,
                    time.monotonic(),
                    EditOptions(captions="premium", size="large"),
                    media_kind="video_note",
                )
                for lang in LANGS:
                    item.lang = lang
                    _, markup = render_panel("x", item, has_ai=True)
                    self.assertIn("clip:x", [b.callback_data for row in markup.inline_keyboard for b in row])
                    self.assertIn("10", t(lang, "btn.try_clip"))
                pending = {"x": item}
                cfg = replace(CFG, tmp_dir=Path(tmp))
                router = create_router(db=db, settings=cfg, pending=pending)
                handler = next(
                    h.callback for h in router.callback_query.handlers if h.callback.__name__ == "handle_clip"
                )
                message = AsyncMock()
                message.chat.id = 42
                message.answer.return_value.message_id = 20
                cb = SimpleNamespace(
                    from_user=SimpleNamespace(id=1, language_code="en"),
                    message=message,
                    answer=AsyncMock(),
                    data="clip:x",
                )
                await handler(cb)
                message.answer.assert_not_awaited()
                cb.from_user.id = 42
                await handler(cb)
                job = await db.claim_next_job()
                self.assertEqual(job.style, "preview")
                self.assertEqual(EditOptions.from_json(job.options_json), item.options)
                self.assertIn("x", pending)
                ed = AsyncMock()
                ed.preview_source.return_value = Path("sample")
                ed.process_video.return_value = EditResult(
                    Path("render"), 10, 8, 3, post_caption="not for preview"
                )
                worker = JobWorker(bot=AsyncMock(), db=db, editor=ed, settings=cfg)
                worker._download = AsyncMock()
                worker._send_video = AsyncMock()
                with patch("worker.reward_inviter", AsyncMock()) as reward:
                    await worker._execute_job(job)
                    reward.assert_not_awaited()
                worker._send_video.assert_awaited_once()
                self.assertEqual(ed.process_video.await_args.kwargs["input_path"], Path("sample"))
                self.assertTrue(ed.process_video.await_args.kwargs["video_note"])
                self.assertIsNone(await db.get_job_for_user(job.id, 42))
                self.assertEqual((await db.get_stats())["done"], 1)
                limits = dict(max_queue_size=10, user_max_active_jobs=1, user_hourly_limit=1)
                self.assertTrue((await db.check_enqueue_allowed(42, **limits)).allowed)
                self.assertFalse((await db.check_enqueue_allowed(42, preview=True, **limits)).allowed)
                self.assertFalse((Path(tmp) / f"job_{job.id}").exists())
            finally:
                await db.close()

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg unavailable")
    async def test_real_preview_with_motion_and_silent_intro(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "movement.mp4"
            await asyncio.to_thread(
                subprocess.run,
                [
                    CFG.ffmpeg_bin,
                    "-loglevel",
                    "error",
                    "-stream_loop",
                    "-1",
                    "-i",
                    str(ROOT / "tests/face.mp4"),
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=500:duration=15",
                    "-vf",
                    "scale=180:320,pad=360:960:90:320,crop=360:640:0:'160+150*sin(t*4)'",
                    "-t",
                    "15",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "ultrafast",
                    "-pix_fmt",
                    "yuv420p",
                    str(src),
                ],
                check=True,
            )
            with patch("editor.detect_speech_vad", return_value=[(3, 6)]):
                clip = await VideoEditor(CFG, AsyncMock()).preview_source(src, Path(tmp))
            probe = await probe_video(clip, CFG.ffprobe_bin)
            self.assertTrue(probe.has_audio)
            self.assertAlmostEqual(probe.duration_sec, 10, delta=0.1)
            track = await detect_face_track(clip, probe, CFG.ffmpeg_bin)
            self.assertGreater(len(track), 60)
            self.assertGreater(max(f[2] for f in track) - min(f[2] for f in track), 0.35)
