"""The live diagnostic uses real FFmpeg in tests, with a deterministic provider transport."""

import json
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from ai_router import AiSettings, HttpResponse
from ai_tasks import edit_transcript
from bot import create_router
from config import load_settings
from speech_check import LANGUAGES, SAMPLES, run_check, word_errors
from tests.test_ai_router import FakeTransport, chat_ok, make_router


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_second_answer_never_counts_as_heard(self):
        ai, tr, _ = make_router(lambda _: chat_ok({"lines": [None]}), keys={"gemini": ["test"]}, chains={})
        result = await edit_transcript(
            ["a"],
            language="en",
            ai=ai,
            cut=False,
            fix=True,
            hook=False,
            times=[(0, 1)],
            audio=(b"clip", "mp3"),
            audit_source=["a"],
        )
        self.assertFalse(result.audited)
        self.assertIsNone(result.lines)
        self.assertEqual(len(tr.calls), 2)

    async def test_cache_separates_models_and_dropped_options(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "cache.db"
            for model in ["first", "second", "second?temperature=1"]:
                ai, tr, _ = make_router(
                    lambda _: chat_ok({"lines": [model]}),
                    keys={"gemini": ["fake"]},
                    chains={"listen": f"gemini:{model}"},
                    cache_path=db,
                )
                output = await ai.chat_json("listen", "sys", "user", audio=(b"x", "mp3"))
                self.assertEqual(output["lines"], [model])
                self.assertEqual(len(tr.calls), 1)

    async def test_invalid_http_success_uses_next_model(self):
        for malformed in ["<html>Error</html>", "[]", '{"choices":[{"message":{"content":[]}}]}']:
            ai, _, _ = make_router(
                lambda c: (
                    HttpResponse(200, malformed) if c["body"]["model"] == "first" else chat_ok({"ok": 1})
                ),
                keys={"gemini": ["fake"]},
                chains={"listen": "gemini:first,gemini:next"},
            )
            self.assertEqual(await ai.chat_json("listen", "s", "u"), {"ok": 1})

    async def test_scribe_auto_and_old_gateway(self):
        fields = []

        def handler(call):
            data = call["data"]
            fields.append(dict(data))
            if "secondary_language_codes" in data:
                return HttpResponse(422, "unknown field secondary_language_codes")
            return HttpResponse(
                200,
                json.dumps({"language_code": "uzb", "words": [{"text": "Salom", "start": 0, "end": 0.4}]}),
            )

        ai, _, _ = make_router(handler, keys={"elevenlabs": ["fake"]}, chains={})
        for lang in (None, "uz"):
            result = await ai.transcribe(b"sound", "input.wav", language=lang, prompt=None)
            self.assertEqual(result["language"], "uz")
        self.assertNotIn("language_code", fields[0])
        self.assertIn("secondary_language_codes", fields[1])
        self.assertNotIn("secondary_language_codes", fields[2])
        self.assertEqual(fields[2]["language_code"], "uz")


class LiveCheckTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cfg = replace(
            load_settings(None, require_token=False),
            admin_ids={42},
            ai=AiSettings(provider_keys={"gemini": ["fake"]}, check_models=False),
        )

    async def test_missing_credentials_never_succeed(self):
        ok, msg = await run_check(replace(self.cfg, ai=AiSettings()))
        self.assertFalse(ok)
        self.assertIn("AI_LISTEN", msg)

    async def test_admin_private_only(self):
        router = create_router(db=AsyncMock(), settings=self.cfg, pending={})
        f = next(h.callback for h in router.message.handlers if h.callback.__name__ == "cmd_ai")
        msg = SimpleNamespace(
            text="/ai test",
            from_user=SimpleNamespace(id=41),
            chat=SimpleNamespace(type="private"),
            answer=AsyncMock(),
        )
        with patch("speech_check.run_check", AsyncMock(return_value=(True, "OK"))) as check:
            await f(msg)
            msg.from_user.id = 42
            msg.chat.type = "group"
            await f(msg)
            check.assert_not_awaited()
            msg.chat.type = "private"
            await f(msg)
            check.assert_awaited_once()
            msg.answer.return_value.edit_text.assert_awaited_once()

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg required")
    async def test_four_real_inputs_two_reviews_each_uncached(self):
        with tempfile.TemporaryDirectory() as folder:
            cache = Path(folder) / "should-not-exist.db"
            self.cfg.ai.cache_path = cache

            def respond(c):
                i = len(transport.calls) - 1
                code = LANGUAGES[i // 2]
                line = (SAMPLES / f"{code}.txt").read_text(encoding="utf-8").strip()
                prompt, audio = c["body"]["messages"][1]["content"]
                if i % 2 == 0:
                    self.assertNotIn(line, prompt["text"])
                self.assertGreater(len(audio["input_audio"]["data"]), 1000)
                return chat_ok({"lines": [line], "langs": [code]})

            transport = FakeTransport(respond)
            passed, result = await run_check(self.cfg, transport=transport)
            self.assertTrue(passed, result)
            self.assertEqual(len(transport.calls), 8)
            self.assertFalse(cache.exists())
            self.assertNotIn("fake", result)

    def test_word_errors(self):
        self.assertEqual(word_errors("O‘zbek tili", "O'zbek tili."), (0, 2))
        self.assertEqual(word_errors("Today is Monday", "Today is Sunday."), (1, 3))

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg required")
    async def test_http_multipart_and_audio_reviews_over_loopback(self):
        """Exercise the real HTTP client and codecs against a local provider stub."""
        import asyncio
        import base64
        import http.server
        import os
        import threading

        sent = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, data):
                body = json.dumps(data).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self.reply({"data": [{"id": "models/gemini-3.6-flash"}]})

            def do_POST(self):
                data = self.rfile.read(int(self.headers["content-length"]))
                stage = len(sent) % 3
                code = LANGUAGES[len(sent) // 3]
                if stage == 0:
                    sent.append(
                        self.path == "/speech-to-text"
                        and self.headers.get("xi-api-key") == "example"
                        and b"RIFF" in data
                        and b"scribe_v3" in data
                    )
                    self.reply(
                        {
                            "language_code": code,
                            "words": [{"text": "draft", "type": "word", "start": 0.0, "end": 18.0}],
                        }
                    )
                else:
                    message = json.loads(data)
                    text, audio = message["messages"][1]["content"]
                    mp3 = base64.b64decode(audio["input_audio"]["data"], validate=True)
                    sent.append(
                        self.path == "/chat/completions"
                        and self.headers.get("Authorization") == "Bearer sample"
                        and ("Final listening pass" in text["text"]) == (stage == 2)
                        and len(mp3) > 20000
                        and message["model"] == "gemini-3.6-flash"
                        and audio["input_audio"]["format"] == "mp3"
                    )
                    ref = (SAMPLES / f"{code}.txt").read_text(encoding="utf-8").strip()
                    self.reply(
                        {"choices": [{"message": {"content": json.dumps({"langs": [code], "lines": [ref]})}}]}
                    )

        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            url = f"http://127.0.0.1:{server.server_port}"
            settings = replace(
                self.cfg,
                ai=AiSettings(
                    provider_keys={"elevenlabs": ["example"], "gemini": ["sample"]},
                    provider_urls={"elevenlabs": url, "gemini": url},
                    check_models=True,
                ),
            )
            try:
                with patch.dict(os.environ, {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}):
                    ok, report = await run_check(settings)
            finally:
                await asyncio.to_thread(server.shutdown)
                thread.join(2.0)
        self.assertTrue(ok, report)
        self.assertEqual(sent, [True] * 12)
