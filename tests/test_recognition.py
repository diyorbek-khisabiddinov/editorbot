"""Accurate speech recognition on every language: missed speech, long videos, free-model fallback."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import editor
from ai_router import HttpResponse, NoQuotaError, classify_response
from ai_tasks import GAP_TEXT, _clean_lines, listen_windows
from tests.test_ai_router import chat_ok, make_router
from tests.test_captions import make_wav


def _editor(router, **overrides):
    from config import load_settings
    from editor import VideoEditor

    settings = load_settings(env_file=None, require_token=False)
    if overrides:
        settings = dataclasses.replace(settings, **overrides)
    return VideoEditor(settings=settings, ai=router)


def _content(call) -> tuple[str, bool]:
    content = call["body"]["messages"][1]["content"]
    if isinstance(content, list):
        return content[0]["text"], True
    return content, False


class MissedSpeechTests(unittest.TestCase):
    def test_speech_without_words_is_found(self) -> None:
        from editor import Word, find_missed_speech

        speech = [(0.0, 3.0), (4.0, 8.0), (9.0, 9.5)]
        words = [Word(0.1, 1.0, "Salom"), Word(1.1, 2.9, "do'stlar")]
        gaps = find_missed_speech(speech, words)
        self.assertEqual(gaps, [(4.0, 8.0)])  # 9.0-9.5 is a short blob (filler), not a phrase

    def test_partly_recognised_stretch_keeps_only_the_missing_part(self) -> None:
        from editor import Word, find_missed_speech

        gaps = find_missed_speech([(0.0, 6.0)], [Word(0.0, 2.0, "Привет")])
        self.assertEqual(len(gaps), 1)
        self.assertAlmostEqual(gaps[0][0], 2.15)
        self.assertEqual(gaps[0][1], 6.0)

    def test_nothing_recognised_means_all_speech_is_missed(self) -> None:
        from editor import find_missed_speech

        self.assertEqual(find_missed_speech([(0.5, 4.0), (4.1, 7.0)], []), [(0.5, 7.0)])

    def test_spread_words(self) -> None:
        from editor import spread_words

        ws = spread_words("Сәлем достар бүгін", 2.0, 5.0)
        self.assertEqual([w.text for w in ws], ["Сәлем", "достар", "бүгін"])
        self.assertAlmostEqual(ws[0].start, 2.0)
        self.assertAlmostEqual(ws[-1].end, 5.0)
        self.assertEqual(spread_words(" … ", 0, 1), [])


class LineGuardTests(unittest.TestCase):
    def test_heard_line_may_replace_a_short_garbled_one(self) -> None:
        orig = ["Ок", GAP_TEXT]
        new = ["Бүгін сіздерге бір маңызды нәрсе туралы айтамын", "Kanalga obuna bo'ling, do'stlar"]
        out = _clean_lines(orig, new, heard=True, times=[(0.0, 4.0), (5.0, 8.0)])
        self.assertEqual(out, new)

    def test_heard_line_longer_than_speakable_is_rejected(self) -> None:
        out = _clean_lines(["Ок"], ["слово " * 40], heard=True, times=[(0.0, 1.0)])
        self.assertEqual(out, ["Ок"])

    def test_text_only_fix_stays_strict(self) -> None:
        out = _clean_lines(["Ок"], ["Бүгін сіздерге бір маңызды нәрсе туралы айтамын"], heard=False)
        self.assertEqual(out, ["Ок"])

    def test_listen_windows(self) -> None:
        times = [(0, 50), (55, 100), (105, 160), (170, 200), (400, 420)]
        self.assertEqual(listen_windows(times, 150), [[0, 1], [2, 3], [4]])
        self.assertEqual(listen_windows([], 150), [])


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is not installed")
class GapFillTests(unittest.TestCase):
    def _sentences(self):
        from editor import Word, gap_sentences, split_sentences

        words = [Word(0.0, 0.4, "Salom"), Word(0.5, 0.9, "dostlar.")]
        return sorted(split_sentences(words) + gap_sentences([(2.0, 4.0), (5.0, 6.5)]), key=lambda s: s.start)

    def test_audio_check_writes_missed_speech(self) -> None:
        prompts: list[str] = []

        def handler(call):
            text, _audio = _content(call)
            prompts.append(text)
            return chat_ok({"lines": ["Salom, do'stlar.", "Бүгін маңызды нәрсе айтамын.", "…"],
                            "langs": ["uz", "kk", "kk"]})

        router, _t, _a = make_router(handler, keys={"gemini": ["m1"]}, chains={})
        wav, job_dir = make_wav(7.0)
        _r, fixed, _t2, _c = asyncio.run(_editor(router)._ai_edit(
            self._sentences(), None, cut=False, fix=True, hook=False, audio_wav=wav, job_dir=job_dir))
        self.assertEqual([w.text for w in fixed[1]], ["Бүгін", "маңызды", "нәрсе", "айтамын."])  # Kazakh letters kept
        self.assertAlmostEqual(fixed[1][0].start, 2.0)
        self.assertAlmostEqual(fixed[1][-1].end, 4.0)
        self.assertEqual(fixed[2], [])  # only noise there: no caption
        self.assertIn('[2] (2.0-4.0s) …', prompts[0])
        self.assertIn("ә ғ қ ң ө ұ ү һ і", prompts[0])

    def test_text_only_fallback_never_sends_gaps(self) -> None:
        prompts: list[str] = []

        def handler(call):
            text, audio = _content(call)
            if audio:
                return HttpResponse(500, "overloaded")
            prompts.append(text)
            return chat_ok({"lines": ["Salom, do'stlar."], "langs": ["uz"]})

        router, _t, _a = make_router(handler, keys={"gemini": ["m1"], "groq": ["g1"]},
                                     chains={"edit": "groq:openai/gpt-oss-120b"})
        wav, job_dir = make_wav(7.0)
        _r, fixed, _t2, _c = asyncio.run(_editor(router)._ai_edit(
            self._sentences(), "uz", cut=False, fix=True, hook=False, audio_wav=wav, job_dir=job_dir))
        self.assertEqual([w.text for w in fixed[0]], ["Salom,", "do'stlar."])
        self.assertEqual(fixed[1], [])
        self.assertEqual(fixed[2], [])
        self.assertNotIn(GAP_TEXT, prompts[0].split("Sentences:")[1])


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is not installed")
class WindowedListenTests(unittest.TestCase):
    def test_long_video_is_checked_in_parts_then_cut_from_text(self) -> None:
        from editor import Word, split_sentences

        words = [Word(0.0, 1.0, "Bir."), Word(3.0, 4.0, "Ikki."), Word(6.0, 7.0, "Uch."), Word(9.0, 10.0, "Uch.")]
        sentences = split_sentences(words)
        audio_calls: list[str] = []
        text_calls: list[str] = []

        def handler(call):
            text, audio = _content(call)
            if audio:
                audio_calls.append(text)
                n = sum(1 for ln in text.split("Sentences:\n")[1].splitlines() if ln.startswith("["))
                # The final take repeats "Uch." verbatim. Distinct quantities must survive cuts.
                lines = ["Gap 2.0"] * n if len(audio_calls) == 2 else [f"Gap 1.{i}" for i in range(n)]
                return chat_ok({"lines": lines, "langs": ["uz"] * n})
            text_calls.append(text)
            return chat_ok({"cut": [3], "title": "Uch narsa", "caption": "Zo'r #test"})

        router, _t, _a = make_router(handler, keys={"gemini": ["m1"], "groq": ["g1"]},
                                     chains={"edit": "groq:openai/gpt-oss-120b"})
        wav, job_dir = make_wav(11.0)
        remove, fixed, title, _c = asyncio.run(_editor(router, ai_listen_window_sec=5.0)._ai_edit(
            sentences, "uz", cut=True, fix=True, hook=True, audio_wav=wav, job_dir=job_dir))
        self.assertEqual(len(audio_calls), 2)
        self.assertIn("(0.4-1.4s)", audio_calls[1])  # times relative to the part (starts at 5.6 s)
        self.assertEqual(len(text_calls), 1)
        self.assertIn("Gap 1.0", text_calls[0])  # cut decided on the corrected lines
        self.assertEqual(remove, {2})
        self.assertEqual(title, "Uch narsa")
        self.assertEqual(fixed[0][0].text, "Gap")


class FreeModelFallbackTests(unittest.TestCase):
    def test_no_quota_is_its_own_error(self) -> None:
        body = '{"error":{"code":429,"message":"Quota exceeded for metric: generate_content_free_tier_requests, limit: 0"}}'
        with self.assertRaises(NoQuotaError):
            classify_response(HttpResponse(429, body))

    def test_model_without_free_quota_is_skipped_for_the_next(self) -> None:
        def handler(call):
            if call["body"]["model"] == "gemini-3.6-flash":
                return HttpResponse(429, '{"error":{"message":"free_tier_requests, limit: 0, model: gemini-3.6-flash"}}')
            return chat_ok({"lines": ["Salom."], "langs": ["uz"]})

        router, transport, alerts = make_router(handler, keys={"gemini": ["m1"]}, chains={})
        out = asyncio.run(router.chat_json("listen", "s", "u", audio=(b"x", "mp3")))
        self.assertEqual(out, {"lines": ["Salom."], "langs": ["uz"]})
        self.assertEqual([r.model for r in router.usable("listen")], ["gemini-3.8-flash", "gemini-3.5-flash-lite"])
        self.assertTrue(any("limit yo'q" in a for a in alerts))

    def test_rate_limit_on_one_model_does_not_block_the_key_for_others(self) -> None:
        def handler(call):
            if call["body"]["model"] == "gemini-3.6-flash":
                return HttpResponse(429, '{"error":{"message":"Resource exhausted, retry in 30s"}}')
            return chat_ok({"ok": 1})

        router, transport, _a = make_router(handler, keys={"gemini": ["m1"]}, chains={})
        self.assertEqual(asyncio.run(router.chat_json("listen", "s", "u", audio=(b"x", "mp3"))), {"ok": 1})
        self.assertEqual(transport.calls[-1]["body"]["model"], "gemini-3.8-flash")
        self.assertEqual([r.model for r in router.usable("listen")][0], "gemini-3.6-flash")  # still in the chain


if __name__ == "__main__":
    unittest.main()


class MoreSpeechServicesTests(unittest.TestCase):
    """Gladia, Deepgram and Cloudflare answers become the same transcript shape, and the
    chain moves on when one runs out of free credit."""

    def _run(self, handler, keys, chain):
        router, transport, alerts = make_router(handler, keys=keys, chains={"transcribe": chain})
        router.poll_sec = 0
        out = asyncio.run(router.transcribe(b"RIFF", "a.wav", language=None, prompt=None))
        return out, transport, alerts

    def test_gladia_upload_start_and_wait(self) -> None:
        polls = []

        def handler(call):
            url = call["url"]
            if url.endswith("/upload"):
                return HttpResponse(200, json.dumps({"audio_url": "https://api.gladia.io/file/1"}))
            if url.endswith("/pre-recorded"):
                self.assertEqual(call["body"]["language_config"], {"languages": ["uz", "ru", "kk", "en"], "code_switching": True})
                return HttpResponse(201, json.dumps({"id": "j1", "result_url": "https://api.gladia.io/v2/pre-recorded/j1"}))
            polls.append(url)
            if len(polls) == 1:
                return HttpResponse(200, json.dumps({"status": "processing"}))
            return HttpResponse(200, json.dumps({"status": "done", "result": {
                "metadata": {"audio_duration": 3.0},
                "transcription": {"full_transcript": "Сәлем. Salom.", "languages": ["kk", "uz"], "utterances": [
                    {"start": 0.1, "end": 0.9, "text": "Сәлем.", "language": "kk",
                     "words": [{"word": "Сәлем.", "start": 0.1, "end": 0.9}]},
                    {"start": 1.2, "end": 2.0, "text": "Salom.", "language": "uz",
                     "words": [{"word": "Salom.", "start": 1.2, "end": 2.0}]},
                ]}}}))

        out, transport, _ = self._run(handler, {"gladia": ["k1"]}, "gladia:solaria-1")
        self.assertEqual([w["word"] for w in out["words"]], ["Сәлем.", "Salom."])
        self.assertEqual([s["language"] for s in out["segments"]], ["kk", "uz"])
        self.assertEqual(out["language"], "kk")
        self.assertEqual(len(polls), 2)
        self.assertEqual(transport.calls[0]["key"], "k1")

    def test_deepgram_words_and_uzbek_skipped(self) -> None:
        def handler(call):
            self.assertIn("model=nova-3", call["url"])
            self.assertIn("detect_language=true", call["url"])
            self.assertEqual(call["content"], b"RIFF")
            return HttpResponse(200, json.dumps({"metadata": {"duration": 2.0}, "results": {"channels": [{
                "detected_language": "kk", "language_confidence": 0.93, "alternatives": [{"transcript": "бүгін", "words": [
                    {"word": "бүгін", "punctuated_word": "Бүгін.", "start": 0.2, "end": 0.8}]}]}]}}))

        out, transport, _ = self._run(handler, {"deepgram": ["d1"]}, "deepgram:nova-3")
        self.assertEqual(out["words"][0]["word"], "Бүгін.")
        self.assertEqual(out["language"], "kk")
        self.assertEqual(transport.calls[0]["key"], "Token d1")
        router, transport, _ = make_router(handler, keys={"deepgram": ["d1"]}, chains={"transcribe": "deepgram:nova-3"})
        self.assertIsNone(asyncio.run(router.transcribe(b"RIFF", "a.wav", language="uz", prompt=None)))
        self.assertEqual(transport.calls, [])

    def test_cloudflare_account_in_url(self) -> None:
        def handler(call):
            self.assertEqual(call["url"], "https://api.cloudflare.com/client/v4/accounts/acc1/ai/run/@cf/openai/whisper-large-v3-turbo")
            self.assertEqual(call["key"], "Bearer tok1")
            return HttpResponse(200, json.dumps({"success": True, "result": {
                "text": "salom", "transcription_info": {"language": "uz", "duration": 1.0},
                "segments": [{"start": 0, "end": 1, "text": "salom", "words": [{"word": "salom", "start": 0.1, "end": 0.6}]}]}}))

        out, _, _ = self._run(handler, {"cloudflare": ["acc1:tok1"]}, "cloudflare:@cf/openai/whisper-large-v3-turbo")
        self.assertEqual(out["words"], [{"word": "salom", "start": 0.1, "end": 0.6}])

    def test_credit_out_moves_to_next_service(self) -> None:
        def handler(call):
            if "gladia" in call["url"]:
                return HttpResponse(402, '{"message":"no credit left"}')
            return HttpResponse(200, json.dumps({"metadata": {"duration": 1.0}, "results": {"channels": [{
                "detected_language": "ru", "language_confidence": 0.9, "alternatives": [{"transcript": "ok", "words": [{"word": "ok", "start": 0.0, "end": 0.5}]}]}]}}))

        out, transport, _ = self._run(handler, {"gladia": ["k1"], "deepgram": ["d1"]}, "gladia:solaria-1,deepgram:nova-3")
        self.assertEqual(out["words"][0]["word"], "ok")
        self.assertTrue(any("deepgram" in c["url"] for c in transport.calls))


class QualityNeverDropsTests(unittest.TestCase):
    """A short rate limit on the best model is waited out; daily limits move on; a fallback's
    answer is never cached in place of the best one."""

    LIMIT_MIN = HttpResponse(429, json.dumps({"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "details": [
        {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [
            {"quotaId": "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"}]},
        {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "20s"}]}}))
    LIMIT_DAY = HttpResponse(429, json.dumps({"error": {"code": 429, "details": [
        {"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]},
        {"retryDelay": "40s"}]}}))

    def test_retry_wait_parse(self) -> None:
        from ai_router import retry_wait_sec
        self.assertEqual(retry_wait_sec(self.LIMIT_MIN.text), 20.0)
        self.assertIsNone(retry_wait_sec(self.LIMIT_DAY.text))
        self.assertEqual(retry_wait_sec("Rate limit reached for model on requests per minute (RPM). Please try again in 1m2.5s."), 62.5)
        self.assertIsNone(retry_wait_sec("tokens per day (TPD): Please try again in 3m0s"))

    def _router(self, handler, tmp):
        from pathlib import Path
        router, transport, alerts = make_router(
            handler, keys={"gemini": ["m1"]},
            chains={"listen": "gemini:gemini-3.6-flash,gemini:gemini-3.5-flash-lite"},
            cache_path=Path(tmp) / "c.db",
        )
        slept: list[float] = []

        async def fake_sleep(sec: float) -> None:
            slept.append(sec)

        router.sleep = fake_sleep
        return router, transport, slept

    def test_minute_limit_waits_for_best(self) -> None:
        import tempfile
        seen = []

        def handler(call):
            seen.append(call["body"]["model"])
            if call["body"]["model"] == "gemini-3.6-flash" and seen.count("gemini-3.6-flash") == 1:
                return self.LIMIT_MIN
            return chat_ok({"lines": ["ok"], "by": call["body"]["model"]})

        with tempfile.TemporaryDirectory() as tmp:
            router, _, slept = self._router(handler, tmp)
            out = asyncio.run(router.chat_json("listen", "s", "u"))
        self.assertEqual(out["by"], "gemini-3.6-flash")
        self.assertEqual(slept, [21.0])
        self.assertNotIn("gemini-3.5-flash-lite", seen)

    def test_daily_limit_moves_on_and_is_not_cached(self) -> None:
        import tempfile

        state = {"day_over": True}

        def handler(call):
            if call["body"]["model"] == "gemini-3.6-flash" and state["day_over"]:
                return self.LIMIT_DAY
            return chat_ok({"by": call["body"]["model"]})

        with tempfile.TemporaryDirectory() as tmp:
            router, _, slept = self._router(handler, tmp)
            first = asyncio.run(router.chat_json("listen", "s", "u"))
            self.assertEqual(first["by"], "gemini-3.5-flash-lite")
            self.assertEqual(slept, [])
            # Next day the best model is back: the Lite answer was not cached, so Flash answers.
            state["day_over"] = False
            router.providers["gemini"].keys_for("gemini-3.6-flash").reset_cooldowns()
            second = asyncio.run(router.chat_json("listen", "s", "u"))
            self.assertEqual(second["by"], "gemini-3.6-flash")
            self.assertEqual(asyncio.run(router.chat_json("listen", "s", "u"))["by"], "gemini-3.6-flash")
            self.assertEqual(router.cache_hits, 1)

    def test_unsure_deepgram_passes_to_next_service(self) -> None:
        def handler(call):
            if "deepgram" in call["url"]:
                return HttpResponse(200, json.dumps({"results": {"channels": [{
                    "detected_language": "tr", "language_confidence": 0.41, "alternatives": [{
                        "transcript": "x", "words": [{"word": "x", "start": 0.0, "end": 0.4}]}]}]}}))
            return HttpResponse(200, json.dumps({"text": "salom", "language": "uzbek", "duration": 1.0,
                                                 "words": [{"word": "salom", "start": 0.0, "end": 0.5}]}))

        router, _, _ = make_router(handler, keys={"deepgram": ["d1"], "groq": ["g1"]},
                                   chains={"transcribe": "deepgram:nova-3,groq:whisper-large-v3"})
        out = asyncio.run(router.transcribe(b"RIFF", "a.wav", language=None, prompt=None))
        self.assertEqual(out["words"][0]["word"], "salom")
        self.assertFalse(out["stt_best"])


class AutoLanguageTests(unittest.TestCase):
    """Auto language: answers stay within the speaker's languages (AUTO_LANGUAGES)."""

    def test_fit_language(self) -> None:
        from ai_router import fit_language
        allowed = ("uz", "ru", "kk", "en")
        self.assertEqual(fit_language("turkish", allowed), "uz")
        self.assertEqual(fit_language("ky", allowed), "kk")
        self.assertEqual(fit_language("ukrainian", allowed), "ru")
        self.assertEqual(fit_language("kazakh", allowed), "kk")
        self.assertIsNone(fit_language("ja", allowed))

    def test_whisper_heard_turkish_is_asked_again_in_uzbek(self) -> None:
        def handler(call):
            if call["data"].get("language") == "uz":
                return HttpResponse(200, json.dumps({"text": "bugun", "language": "uzbek", "duration": 1.0,
                                                     "words": [{"word": "bugun", "start": 0.0, "end": 0.5}]}))
            return HttpResponse(200, json.dumps({"text": "bugün", "language": "turkish", "duration": 1.0,
                                                 "words": [{"word": "bugün", "start": 0.0, "end": 0.5}]}))

        router, transport, _ = make_router(handler, keys={"groq": ["g1"]}, chains={"transcribe": "groq:whisper-large-v3"})
        out = asyncio.run(router.transcribe(b"RIFF", "a.wav", language=None, prompt=None))
        self.assertEqual(out["words"][0]["word"], "bugun")
        self.assertEqual(out["language"], "uz")
        self.assertEqual(len(transport.calls), 2)

    def test_language_set_forces_nothing(self) -> None:
        def handler(call):
            return HttpResponse(200, json.dumps({"text": "x", "language": "russian", "duration": 1.0,
                                                 "words": [{"word": "x", "start": 0.0, "end": 0.5}]}))

        router, transport, _ = make_router(handler, keys={"groq": ["g1"]}, chains={"transcribe": "groq:whisper-large-v3"})
        out = asyncio.run(router.transcribe(b"RIFF", "a.wav", language=None, prompt=None))
        self.assertEqual(out["words"][0]["word"], "x")
        self.assertEqual(len(transport.calls), 1)

    def test_listen_prompt_names_languages_and_maps_lookalikes(self) -> None:
        from ai_tasks import edit_transcript
        seen = []

        def handler(call):
            seen.append(call["body"]["messages"][1]["content"][0]["text"])
            return chat_ok({"lines": ["Bugun.", "Сәлем."], "langs": ["tr", "ky"], "cut": []})

        router, _, _ = make_router(handler, keys={"gemini": ["m1"]}, chains={"listen": "gemini:gemini-3.6-flash"})
        plan = asyncio.run(edit_transcript(
            ["bugün", "салем"], language=None, ai=router, cut=True, fix=True, hook=False,
            times=[(0.0, 1.0), (1.2, 2.0)], audio=(b"mp3", "mp3"),
        ))
        self.assertIn("The speaker only speaks: Uzbek, Russian, Kazakh, English", seen[0])
        self.assertEqual(plan.langs, ["uz", "kk"])


class RecognitionAudioTests(unittest.TestCase):
    """Recognition hears an evened-out copy; any problem falls back to the raw track."""

    def _run(self, coro: Any) -> Any:
        return asyncio.run(coro)

    def test_falls_back_to_raw_track(self) -> None:
        import types

        from editor import VideoEditor
        fake = types.SimpleNamespace(settings=types.SimpleNamespace(ffmpeg_bin="ffmpeg"))
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp) / "audio.wav"
            raw.write_bytes(b"")
            try:
                editor.set_unusable_filters({"dynaudnorm"})  # old FFmpeg without the leveller
                self.assertEqual(self._run(VideoEditor._recognition_audio(fake, raw, Path(tmp))), raw)
            finally:
                editor.set_unusable_filters(set())
            failing = mock.AsyncMock(return_value=(1, "", "Invalid data found"))
            with mock.patch.object(editor, "_run_subprocess", failing):  # broken input: no crash
                self.assertEqual(self._run(VideoEditor._recognition_audio(fake, raw, Path(tmp))), raw)

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
    def test_clean_copy_keeps_the_timeline(self) -> None:
        import subprocess
        import types
        import wave

        from editor import VideoEditor
        fake = types.SimpleNamespace(settings=types.SimpleNamespace(ffmpeg_bin="ffmpeg"))
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp) / "audio.wav"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                            "aevalsrc='0.01*sin(2*PI*200*t)+0.5*sin(2*PI*1000*t)*between(t\\,5\\,5.05)':s=16000:d=10",
                            "-c:a", "pcm_s16le", str(raw)], check=True)
            out = self._run(VideoEditor._recognition_audio(fake, raw, Path(tmp)))
            self.assertNotEqual(out, raw)

            def loudest(p: Path) -> float:
                import array
                with wave.open(str(p)) as w:
                    a = array.array("h", w.readframes(w.getnframes()))
                return max(range(len(a)), key=lambda k: abs(a[k])) / 16000

            self.assertAlmostEqual(loudest(out), loudest(raw), delta=0.01)  # word times still hold
