"""Accurate captions for mixed-language speech: Scribe STT, the audio check, script handling."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from ai_router import HttpResponse, scribe_to_verbose
from tests.test_ai_router import chat_ok, make_router


class ScriptTests(unittest.TestCase):
    def test_looks_russian(self) -> None:
        from editor import looks_russian

        self.assertTrue(looks_russian("Привет, друзья, это очень важно"))
        self.assertTrue(looks_russian("Мы сегодня поговорим"))
        self.assertFalse(looks_russian("Салом дўстлар, бугун гаплашамиз"))
        self.assertFalse(looks_russian("Salom do'stlar"))

    def test_uz_transcript_keeps_russian_phrase_in_cyrillic(self) -> None:
        from editor import Word, _finalize_transcript

        words = [Word(0.0, 0.5, "Салом"), Word(0.6, 1.0, "дўстлар."),
                 Word(2.0, 2.4, "Это"), Word(2.5, 2.9, "очень"), Word(3.0, 3.5, "важно.")]
        segs = [(0.0, 1.0, "Салом дўстлар."), (2.0, 3.5, "Это очень важно.")]
        t = _finalize_transcript(words, segs, "uz", "api")
        self.assertEqual([w.text for w in t.words], ["Salom", "do'stlar.", "Это", "очень", "важно."])
        self.assertEqual(t.segments[1][2], "Это очень важно.")


class ScribeTests(unittest.TestCase):
    def test_scribe_payload_becomes_verbose_json(self) -> None:
        payload = {"language_code": "uzb", "text": "Salom. Привет", "words": [
            {"text": "Salom.", "type": "word", "start": 0.0, "end": 0.5},
            {"text": " ", "type": "spacing", "start": 0.5, "end": 0.6},
            {"text": "(laughs)", "type": "audio_event", "start": 0.6, "end": 0.9},
            {"text": "Привет", "type": "word", "start": 1.0, "end": 1.4},
        ]}
        out = scribe_to_verbose(payload)
        assert out is not None
        self.assertEqual(out["language"], "uz")
        self.assertEqual([w["word"] for w in out["words"]], ["Salom.", "Привет"])
        self.assertEqual(len(out["segments"]), 2)

    def test_router_uses_scribe_first_with_its_own_auth(self) -> None:
        def handler(call):
            self.assertTrue(call["url"].endswith("/speech-to-text"))
            self.assertEqual(call["data"]["model_id"], "scribe_v3")
            self.assertEqual(call["data"]["language_code"], "uz")
            self.assertEqual(call["data"]["secondary_language_codes"], ["ru", "kk", "en"])
            return HttpResponse(200, json.dumps({"language_code": "rus", "words": [
                {"text": "Привет", "type": "word", "start": 0.0, "end": 0.4}]}))

        router, transport, _ = make_router(handler, keys={"elevenlabs": ["e1"], "groq": ["g1"]}, chains={})
        out = asyncio.run(router.transcribe(b"wav", "a.wav", language="uz", prompt=None))
        assert out is not None
        self.assertEqual(out["language"], "ru")
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(transport.calls[0]["key"], "")  # no Bearer header for ElevenLabs

    def test_startup_check_does_not_drop_scribe(self) -> None:
        def handler(call):
            return HttpResponse(200, json.dumps({"data": [{"id": "whisper-large-v3"}]}))

        router, transport, _ = make_router(handler, keys={"elevenlabs": ["e1"], "groq": ["g1"]}, chains={})
        asyncio.run(router.verify_models())
        self.assertEqual([r.label for r in router.usable("transcribe")],
                         ["elevenlabs:scribe_v3", "groq:whisper-large-v3"])
        self.assertTrue(all("elevenlabs" not in c["url"] for c in transport.calls))


def make_wav(seconds: float = 4.0) -> tuple[Path, Path]:
    """A short real WAV (sine tone) in a temp job folder, for the audio-check tests."""
    job_dir = Path(tempfile.mkdtemp(prefix="listen-test-"))
    wav = job_dir / "audio.wav"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    f"sine=frequency=220:duration={seconds}", "-ac", "1", "-ar", "16000", str(wav)], check=True)
    return wav, job_dir


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is not installed")
class ListenTests(unittest.TestCase):
    def _sentences(self):
        from editor import Word, split_sentences

        words = [Word(0.0, 0.4, "Salom"), Word(0.5, 0.9, "dostlar."),
                 Word(2.0, 2.3, "Eta"), Word(2.4, 2.7, "ochen"), Word(2.8, 3.2, "vajna.")]
        return split_sentences(words)

    def test_audio_check_fixes_words_and_keeps_russian_cyrillic(self) -> None:
        from config import load_settings
        from editor import VideoEditor

        seen: list[dict] = []

        def handler(call):
            seen.append(call["body"])
            return chat_ok({"lines": ["Salom, do'stlar.", "Это очень важно."], "langs": ["uz", "ru"]})

        router, transport, _ = make_router(handler, keys={"gemini": ["m1"]}, chains={})
        editor = VideoEditor(settings=load_settings(env_file=None, require_token=False), ai=router)
        wav, job_dir = make_wav()
        _remove, fixed, _t, _c = asyncio.run(editor._ai_edit(
            self._sentences(), "uz", cut=False, fix=True, hook=False, audio_wav=wav, job_dir=job_dir))
        self.assertEqual([[w.text for w in ws] for ws in fixed],
                         [["Salom,", "do'stlar."], ["Это", "очень", "важно."]])
        self.assertEqual(fixed[1][0].start, 2.0)  # timing from speech-to-text kept
        parts = seen[0]["messages"][1]["content"]
        self.assertEqual(parts[1]["type"], "input_audio")
        self.assertEqual(parts[1]["input_audio"]["format"], "mp3")
        self.assertIn("(2.0-3.2s)", parts[0]["text"])
        self.assertEqual(seen[0]["model"], "gemini-3.6-flash")  # full Flash first, Lite is the fallback

    def test_audio_check_failure_falls_back_to_text_fix(self) -> None:
        from config import load_settings
        from editor import VideoEditor

        def handler(call):
            content = call["body"]["messages"][1]["content"]
            if isinstance(content, list):  # audio request
                return HttpResponse(500, "overloaded")
            return chat_ok({"lines": ["Salom, do'stlar.", "Eta ochen vajna."], "langs": ["uz", "ru"]})

        router, transport, _ = make_router(
            handler, keys={"gemini": ["m1"], "groq": ["g1"]},
            chains={"edit": "groq:openai/gpt-oss-120b"})
        editor = VideoEditor(settings=load_settings(env_file=None, require_token=False), ai=router)
        wav, job_dir = make_wav()
        _r, fixed, _t, _c = asyncio.run(editor._ai_edit(
            self._sentences(), "uz", cut=False, fix=True, hook=False, audio_wav=wav, job_dir=job_dir))
        self.assertEqual(fixed[0][0].text, "Salom,")
        self.assertEqual(transport.calls[-1]["body"]["model"], "openai/gpt-oss-120b")

    def test_cut_off_answer_is_not_used(self) -> None:
        def handler(call):
            return HttpResponse(200, json.dumps({"choices": [{"finish_reason": "length",
                                                              "message": {"content": '{"lines": ["a"'}}]}))

        router, _t, _a = make_router(handler, keys={"groq": ["g"]}, chains={"edit": "groq:openai/gpt-oss-120b"})
        self.assertIsNone(asyncio.run(router.chat_json("edit", "s", "u")))


if __name__ == "__main__":
    unittest.main()
