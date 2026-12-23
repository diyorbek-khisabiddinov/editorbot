"""Subtitle corrections from a Telegram button through the queue to a new video."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage
from aiogram.types import CallbackQuery, Chat, Message, User

from ai_router import AiRouter
from bot import create_router
from config import load_settings
from db import JobDatabase
from editor import CaptionPlan, Piece, Transcript, VideoEditor, Word
from i18n import LANGS, t
from retention import after_video_keyboard
from styles import EditOptions
from subtitle_edit import SubtitleDraft
from worker import JobWorker


def sample_plan() -> CaptionPlan:
    return CaptionPlan(
        words=[Word(0.1, 0.4, "Narxi"), Word(0.4, 0.8, "yuz."), Word(1.0, 1.4, "Salom!")],
        pieces=[Piece(0, 0.8, center=(0.4, 0.5)), Piece(1, 1.8, zoom=True)],
        duration=1.6, cut_count=1, removed_sentences=0, language="uz",
        title="Test", emphasis=["test"], noise_floor_db=-51,
    )


class DraftTests(unittest.TestCase):
    def test_multi_edit_undo_timing_and_pagination(self) -> None:
        plan = sample_plan()
        self.assertEqual(CaptionPlan.from_json(plan.to_json()), plan)
        plan.words.extend(Word(i, i + 0.5, "Gap.") for i in range(2, 12))
        for lang in LANGS:
            draft = SubtitleDraft(1, plan, lang)
            self.assertFalse(draft.navigate("line:200"))
            self.assertTrue(draft.navigate("line:0"))
            self.assertFalse(draft.correct("   "))
            self.assertFalse(draft.correct("a " * 21))
            self.assertTrue(draft.correct("Narxi 100 000."))
            self.assertTrue(draft.navigate("page:1"))
            draft.navigate("line:7")
            draft.correct("A&B <3")
            text, keyboard = draft.panel()
            self.assertIn("A&amp;B &lt;3", text)
            self.assertIn(t(lang, "subedit.render", n=2), str(keyboard))
            draft.navigate("line:7")
            draft.navigate("undo")
            revised = draft.corrected_plan()
            self.assertEqual(revised.words[0], plan.words[0])
            self.assertEqual(revised.words[3:], plan.words[2:])
            self.assertAlmostEqual(revised.words[2].end, 0.8)
            self.assertEqual(revised.pieces, plan.pieces)


class SubtitleFlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = JobDatabase(self.root / "jobs.sqlite")
        await self.db.connect()
        self.addAsyncCleanup(self.db.close)
        # One free video a day here, so the re-render below has to wait for the next day.
        self.settings = replace(load_settings(env_file=None, require_token=False), tmp_dir=self.root,
                                user_daily_limit=1)
        self.options = EditOptions(captions="minimal", cut="off", srt=True, audio_mode="original",
                                   hook=False, zoom=False)
        self.job_id, _ = await self.db.enqueue_job(
            user_id=42, chat_id=42, file_id="original", file_unique_id="unique", file_size_bytes=123,
            duration_sec=2, style="custom", options_json=self.options.to_json(),
        )
        self.job = await self.db.claim_next_job()
        self.router = create_router(db=self.db, settings=self.settings, pending={})
        self.user = User(id=42, first_name="Test", is_bot=False, language_code="uz")
        self.bot = AsyncMock()
        self.bot.side_effect = self.telegram
        self.sent = []
        self.panel = self.message(10)

    def message(self, number, text=None):
        return Message(message_id=number, date=1, chat=Chat(id=42, type="private"),
                       from_user=self.user, text=text).as_(self.bot)

    async def telegram(self, method, **kwargs):
        self.sent.append(method)
        if isinstance(method, SendMessage):
            self.panel = self.message(10 + len(self.sent), method.text)
            return self.panel
        return True

    async def click(self, data, user=None):
        event = CallbackQuery(id="query", from_user=user or self.user, chat_instance="test",
                              message=self.panel, data=data).as_(self.bot)
        await self.router.propagate_event("callback_query", event)

    async def submit_correction(self, open_button):
        await self.click(open_button, self.user.model_copy(update={"id": 43}))
        self.assertIsInstance(self.sent[-1], AnswerCallbackQuery)
        self.assertTrue(self.sent[-1].show_alert)
        await self.click(open_button)
        markup = self.sent[-1].reply_markup
        await self.click(markup.inline_keyboard[0][0].callback_data)
        self.assertIsInstance(self.sent[-1], EditMessageText)
        await self.router.propagate_event("message", self.message(40, "Narxi 500."), bot=self.bot)
        markup = self.sent[-1].reply_markup
        render = markup.inline_keyboard[-2][0].callback_data
        self.assertTrue(render.endswith(":render"))
        await self.click(render)
        self.assertTrue(self.sent[-1].show_alert)
        self.assertEqual((await self.db.get_stats())["pending"], 0)
        # The next calendar day: the free video of the day was used by the first edit.
        with patch("db.time.time", return_value=self.job.created_at + 86400):
            await asyncio.gather(self.click(render), self.click(render))
        self.assertEqual((await self.db.get_stats())["pending"], 1)
        await self.db.close()
        await self.db.connect()
        job = await self.db.claim_next_job()
        self.assertEqual(job.file_id, "original")
        self.assertEqual(EditOptions.from_json(job.options_json), self.options)
        self.assertIsNone(await self.db.get_user_prefs(42))
        return job

    async def test_edit_from_keyboard_survives_restart(self) -> None:
        plan = sample_plan()
        await self.db.mark_done(self.job_id, plan.to_json())
        markup = after_video_keyboard("uz", self.job_id, editable=True)
        job = await self.submit_correction(markup.inline_keyboard[0][0].callback_data)
        edited = CaptionPlan.from_json(job.caption_plan_json)
        self.assertEqual(edited.words[1], Word(0.4, 0.8, "500."))
        self.assertEqual(edited.pieces, plan.pieces)
        source = await self.db.get_job_for_user(self.job_id, 42)
        self.assertEqual(source["caption_plan"], plan.to_json())

    async def test_expiry_and_old_jobs(self) -> None:
        with patch("db.time.time", return_value=1):
            await self.db.mark_done(self.job_id, sample_plan().to_json())
        await self.click(f"subedit:{self.job_id}")
        self.assertEqual(self.sent[-1].text, t("uz", "subedit.unavailable"))
        await self.db.close()
        await self.db.connect()
        row = await self.db.get_job_for_user(self.job_id, 42)
        self.assertIsNone(row["caption_plan"])

    async def test_stale_buttons_cancel_and_unrelated_input(self) -> None:
        await self.db.mark_done(self.job_id, sample_plan().to_json())
        await self.click(f"subedit:{self.job_id}")
        select = self.sent[-1].reply_markup.inline_keyboard[0][0].callback_data
        await self.click(select)
        cancel = self.sent[-1].reply_markup.inline_keyboard[-1][0].callback_data
        await self.click(select)
        self.assertTrue(self.sent[-1].show_alert)
        count = len(self.sent)
        for text in ("https://youtu.be/example", "/invite"):
            await self.router.propagate_event("message", self.message(50, text), bot=self.bot)
        self.assertEqual(len(self.sent), count)
        await self.click(cancel)
        self.assertEqual(self.sent[-1].text, t("uz", "cancelled"))
        count = len(self.sent)
        await self.router.propagate_event("message", self.message(51, "Narxi 900"), bot=self.bot)
        self.assertEqual(len(self.sent), count)
        self.assertEqual((await self.db.get_stats())["pending"], 0)

    async def test_render_correction_skips_recognition(self) -> None:
        ffmpeg = shutil.which(self.settings.ffmpeg_bin)
        if not ffmpeg or " ass " not in subprocess.check_output(
            [ffmpeg, "-hide_banner", "-filters"], text=True
        ):
            self.skipTest("FFmpeg with libass required")
        src = self.root / "source.mp4"
        await asyncio.to_thread(subprocess.run, [
            ffmpeg, "-loglevel", "error", "-f", "lavfi", "-i", "color=black:s=180x320:r=15:d=2",
            "-f", "lavfi", "-i", "sine=frequency=500:duration=2", "-c:v", "libx264", "-c:a", "aac", str(src)
        ], check=True)
        editor = VideoEditor(self.settings, AiRouter(self.settings.ai))
        editor._transcribe = AsyncMock(return_value=Transcript(sample_plan().words, [], "uz"))
        editor._ai_edit = AsyncMock(return_value=(set(), [sample_plan().words], None, None))
        worker = JobWorker(bot=self.bot, db=self.db, settings=self.settings, editor=editor)
        worker._download = AsyncMock(side_effect=lambda job, dest: shutil.copyfile(src, dest))
        exports = []
        videos = []

        async def capture_video(**kwargs):
            target = self.root / f"result_{len(videos)}.mp4"
            shutil.copyfile(kwargs["video"].path, target)
            videos.append(target)

        def stream_hash(path, stream):
            return subprocess.check_output([
                ffmpeg, "-loglevel", "error", "-i", str(path), "-map", stream, "-c", "copy", "-f", "md5", "-"
            ])

        async def capture_document(**kwargs):
            exports.append(kwargs["document"].path.read_text(encoding="utf-8"))

        self.bot.send_video.side_effect = capture_video
        self.bot.send_document.side_effect = capture_document
        with patch("editor.detect_speech_vad", return_value=None):
            await worker._execute_job(self.job)
        markup = self.bot.send_video.call_args.kwargs["reply_markup"]
        job = await self.submit_correction(markup.inline_keyboard[0][0].callback_data)
        await worker._execute_job(job)
        self.assertEqual(self.bot.send_video.await_count, 2)
        self.bot.send_photo.assert_not_awaited()
        for call in self.bot.send_video.await_args_list:
            self.assertNotIn("cover", call.kwargs)
            self.assertNotIn("thumbnail", call.kwargs)
        self.assertEqual(stream_hash(videos[0], "0:a"), stream_hash(videos[1], "0:a"))
        self.assertNotEqual(stream_hash(videos[0], "0:v"), stream_hash(videos[1], "0:v"))
        self.assertEqual(editor._transcribe.await_count, 1)
        self.assertEqual(editor._ai_edit.await_count, 1)
        self.assertEqual(exports[0].replace("yuz.", "500."), exports[1])
        self.assertIn("Narxi 500.", exports[1])
        row = await self.db.get_job_for_user(job.id, 42)
        self.assertEqual(CaptionPlan.from_json(row["caption_plan"]).words[1].text, "500.")
