"""Tests for the provider-agnostic AI layer (no network, no third-party packages needed)."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from ai_router import AiRouter, AiSettings, HttpResponse, classify_response, parse_chain
from ai_tasks import edit_transcript
from config import parse_ai_settings
from key_manager import (
    JsonModeUnsupportedError,
    KeyManager,
    KeysExhaustedError,
    ModelUnavailableError,
    RetryableKeyError,
)


def chat_ok(content: dict[str, Any], prompt_tokens: int = 100, completion_tokens: int = 20) -> HttpResponse:
    return HttpResponse(200, json.dumps({
        "choices": [{"message": {"content": json.dumps(content)}}],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens},
    }))


class FakeTransport:
    """Answers by (provider host fragment, model) with a queue or a fixed response."""

    def __init__(self, handler: Any) -> None:
        self.handler = handler
        self.calls: list[dict[str, Any]] = []

    async def request(self, method: str, url: str, *, headers: Any, json_body: Any = None,
                      data: Any = None, files: Any = None, content: bytes | None = None,
                      timeout: float) -> HttpResponse:
        call = {"method": method, "url": url, "key": headers.get("Authorization", "") or headers.get("x-gladia-key", ""),
                "body": json_body, "data": data, "content": content, "files": files}
        self.calls.append(call)
        return self.handler(call)


def make_router(handler: Any, *, keys: dict[str, list[str]] | None = None, chains: dict[str, str] | None = None,
                cache_path: Path | None = None) -> tuple[AiRouter, FakeTransport, list[str]]:
    transport = FakeTransport(handler)
    cfg = AiSettings(
        provider_keys=keys if keys is not None else {"groq": ["g1", "g2"], "gemini": ["m1"]},
        chains=chains or {"edit": "groq:openai/gpt-oss-120b,gemini:gemini-3.5-flash-lite"},
        cache_path=cache_path, cache_days=30 if cache_path else 0,
    )
    router = AiRouter(cfg, transport=transport)
    alerts: list[str] = []

    async def notify(text: str) -> None:
        alerts.append(text)

    router.set_notifier(notify)
    return router, transport, alerts


class ChainParsingTests(unittest.TestCase):
    def test_parse_chain(self) -> None:
        refs = parse_chain("groq:openai/gpt-oss-120b?reasoning_effort=medium, openrouter:meta/x-1:free ,bad, groq:openai/gpt-oss-120b")
        self.assertEqual([r.label for r in refs], ["groq:openai/gpt-oss-120b", "openrouter:meta/x-1:free"])
        self.assertEqual(refs[0].params["reasoning_effort"], "medium")
        self.assertIs(refs[0].params["include_reasoning"], False)
        self.assertEqual(refs[1].params, {})

    def test_classify(self) -> None:
        with self.assertRaises(ModelUnavailableError):
            classify_response(HttpResponse(400, '{"error":{"code":"model_decommissioned"}}'))
        with self.assertRaises(ModelUnavailableError):
            classify_response(HttpResponse(404, "not found"))
        with self.assertRaises(JsonModeUnsupportedError):
            classify_response(HttpResponse(400, "response_format json_object is not supported for this model"))
        with self.assertRaises(RetryableKeyError):
            classify_response(HttpResponse(429, "slow down"))
        classify_response(HttpResponse(200, "{}"))


class LegacyConfigTests(unittest.TestCase):
    def test_legacy_env_maps_to_groq(self) -> None:
        cfg = parse_ai_settings({"API_KEYS": "a,b", "LLM_MODEL": "llama-3.3-70b-versatile"})
        self.assertEqual(cfg.provider_keys, {"groq": ["a", "b"]})
        self.assertTrue(cfg.chains["edit"].startswith("groq:llama-3.3-70b-versatile,"))
        self.assertNotIn("transcribe", cfg.chains)

    def test_multi_provider_and_custom(self) -> None:
        cfg = parse_ai_settings({
            "GROQ_API_KEYS": "g1, g2", "GEMINI_API_KEY": "m1",
            "AI_PROVIDER_DEEPSEEK_URL": "https://api.deepseek.com/v1/", "DEEPSEEK_API_KEYS": "d1",
            "AI_EDIT": "deepseek:deepseek-chat,groq:openai/gpt-oss-120b", "AI_CACHE_DAYS": "0",
        })
        self.assertEqual(cfg.provider_keys["groq"], ["g1", "g2"])
        self.assertEqual(cfg.provider_keys["gemini"], ["m1"])
        self.assertEqual(cfg.provider_urls["deepseek"], "https://api.deepseek.com/v1")
        router = AiRouter(cfg, transport=FakeTransport(lambda c: chat_ok({})))
        self.assertEqual(set(router.providers), {"groq", "gemini", "deepseek"})
        self.assertEqual(router.usable("edit")[0].label, "deepseek:deepseek-chat")


class RouterTests(unittest.TestCase):
    def test_retired_model_falls_back_and_alerts(self) -> None:
        def handler(call: dict[str, Any]) -> HttpResponse:
            if "groq" in call["url"]:
                return HttpResponse(400, '{"error":{"message":"The model has been decommissioned"}}')
            return chat_ok({"cut": [2]})

        router, transport, alerts = make_router(handler)
        data = asyncio.run(router.chat_json("edit", "sys", "user"))
        self.assertEqual(data, {"cut": [2]})
        self.assertEqual(router.chains["edit"][0].dead_reason, "retired or unknown")
        self.assertTrue(any("no longer available" in a for a in alerts))
        # The dead model is not tried again.
        transport.calls.clear()
        asyncio.run(router.chat_json("edit", "sys", "other"))
        self.assertTrue(all("gemini" in c["url"] or "generativelanguage" in c["url"] for c in transport.calls))

    def test_rate_limited_keys_then_next_provider(self) -> None:
        def handler(call: dict[str, Any]) -> HttpResponse:
            if "groq" in call["url"]:
                return HttpResponse(429, "rate limit")
            return chat_ok({"title": "Salom"})

        router, transport, _ = make_router(handler)
        self.assertEqual(asyncio.run(router.chat_json("edit", "s", "u")), {"title": "Salom"})
        groq_keys = [c["key"] for c in transport.calls if "groq" in c["url"]]
        self.assertEqual(groq_keys, ["Bearer g1", "Bearer g2"])

    def test_json_mode_retry_without_response_format(self) -> None:
        def handler(call: dict[str, Any]) -> HttpResponse:
            if "response_format" in call["body"]:
                return HttpResponse(400, "response_format is not supported")
            return chat_ok({"ok": True})

        router, transport, _ = make_router(handler, keys={"groq": ["g1"]}, chains={"edit": "groq:x"})
        self.assertEqual(asyncio.run(router.chat_json("edit", "s", "u")), {"ok": True})
        self.assertEqual(len(transport.calls), 2)
        self.assertFalse(router.chains["edit"][0].json_mode)

    def test_all_fail_returns_none_and_alerts(self) -> None:
        router, _, alerts = make_router(lambda c: HttpResponse(500, "boom"))
        self.assertIsNone(asyncio.run(router.chat_json("edit", "s", "u")))
        self.assertTrue(any("hech bir model bajara olmadi" in a for a in alerts))

    def test_no_keys_means_disabled(self) -> None:
        router, transport, _ = make_router(lambda c: chat_ok({}), keys={})
        self.assertFalse(router.has_any)
        self.assertIsNone(asyncio.run(router.chat_json("edit", "s", "u")))
        self.assertEqual(transport.calls, [])

    def test_cache_avoids_second_call(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            router, transport, _ = make_router(lambda c: chat_ok({"cut": []}), cache_path=Path(tmp) / "c.db")
            asyncio.run(router.chat_json("edit", "s", "u"))
            asyncio.run(router.chat_json("edit", "s", "u"))
            self.assertEqual(len(transport.calls), 1)
            self.assertEqual(router.cache_hits, 1)
            stats = router.stats["groq:openai/gpt-oss-120b"]
            self.assertEqual((stats.prompt_tokens, stats.completion_tokens), (100, 20))

    def test_verify_models_drops_missing(self) -> None:
        def handler(call: dict[str, Any]) -> HttpResponse:
            if call["url"].endswith("/models") and "groq" in call["url"]:
                return HttpResponse(200, json.dumps({"data": [{"id": "openai/gpt-oss-20b"}]}))
            if call["url"].endswith("/models"):
                return HttpResponse(200, json.dumps({"data": [{"id": "models/gemini-3.5-flash-lite"}]}))
            return chat_ok({})

        router, _, alerts = make_router(handler)
        summary = asyncio.run(router.verify_models())
        self.assertIn("groq:openai/gpt-oss-120b is not available", summary)
        self.assertEqual([r.label for r in router.usable("edit")], ["gemini:gemini-3.5-flash-lite"])
        self.assertEqual(len(alerts), 1)

    def test_transcribe_requires_words(self) -> None:
        def handler(call: dict[str, Any]) -> HttpResponse:
            if call["data"]["model"] == "whisper-large-v3":
                return HttpResponse(200, json.dumps({"text": "x"}))  # no word timestamps
            return HttpResponse(200, json.dumps({"words": [{"word": "a", "start": 0, "end": 1}], "duration": 60}))

        router, _, _ = make_router(handler, keys={"groq": ["g1"]})
        payload = asyncio.run(router.transcribe(b"RIFF", "a.wav", language="uz", prompt=None))
        assert payload is not None
        self.assertEqual(router.stats["groq:whisper-large-v3-turbo"].audio_sec, 60)


class EditTaskTests(unittest.TestCase):
    def test_one_call_for_all_jobs(self) -> None:
        answer = {"cut": [1], "lines": ["Salom, do'stlar.", "Bugun gaplashamiz."], "title": "Muhim gap", "caption": "Ko'ring #reels"}
        router, transport, _ = make_router(lambda c: chat_ok(answer))
        plan = asyncio.run(edit_transcript(
            ["salom dostlar", "bugun gaplashamiz"], language="uz", ai=router, cut=True, fix=True, hook=True
        ))
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(plan.cut, {0})
        self.assertEqual(plan.lines, ["Salom, do'stlar.", "Bugun gaplashamiz."])
        self.assertEqual(plan.title, "Muhim gap")
        body = transport.calls[0]["body"]
        self.assertEqual(body["temperature"], 0)
        self.assertEqual(body["reasoning_effort"], "low")
        self.assertIn("max_tokens", body)

    def test_bad_line_count_keeps_text(self) -> None:
        router, _, _ = make_router(lambda c: chat_ok({"lines": ["only one"]}))
        plan = asyncio.run(edit_transcript(["a b", "c d"], language="en", ai=router, cut=False, fix=True, hook=False))
        self.assertIsNone(plan.lines)

    def test_hook_only_uses_light_chain(self) -> None:
        router, transport, _ = make_router(
            lambda c: chat_ok({"title": "T", "caption": "C"}), keys={"groq": ["g1"]},
            chains={"edit": "groq:big", "light": "groq:small"},
        )
        plan = asyncio.run(edit_transcript(["a b"], language="en", ai=router, cut=False, fix=False, hook=True))
        self.assertEqual(plan.title, "T")
        self.assertEqual(transport.calls[0]["body"]["model"], "small")


class EditorIntegrationTests(unittest.TestCase):
    def test_ai_edit_applies_cut_and_fix(self) -> None:
        from config import load_settings
        from editor import VideoEditor, Word, split_sentences

        words = [Word(0.0, 0.3, "salom"), Word(0.4, 0.7, "dostlar."), Word(2.0, 2.3, "bugun"), Word(2.4, 2.8, "gaplashamiz.")]
        sentences = split_sentences(words)
        router, transport, _ = make_router(lambda c: chat_ok({"cut": [], "lines": ["Salom, do'stlar.", "Bugun gaplashamiz."]}))
        editor = VideoEditor(settings=load_settings(env_file=None, require_token=False), ai=router)
        remove, fixed, title, _caption = asyncio.run(editor._ai_edit(sentences, "uz", cut=True, fix=True, hook=False))
        self.assertEqual(remove, set())
        self.assertEqual(" ".join(w.text for ws in fixed for w in ws), "Salom, do'stlar. Bugun gaplashamiz.")
        self.assertEqual(fixed[0][0].start, 0.0)  # timing preserved
        self.assertIsNone(title)
        self.assertEqual(len(transport.calls), 1)

    def test_transcript_cache_roundtrip(self) -> None:
        from editor import Transcript, Word, _transcript_from_cache, _transcript_to_cache

        t = Transcript(words=[Word(0.0, 0.5, "salom")], segments=[(0.0, 0.5, "salom")], language="uz", backend="api")
        back = _transcript_from_cache(json.loads(json.dumps(_transcript_to_cache(t))))
        self.assertEqual(back.words, t.words)
        self.assertEqual(back.segments, t.segments)
        self.assertEqual(back.language, "uz")


class KeyManagerRunTests(unittest.TestCase):
    def test_run_raises_when_exhausted(self) -> None:
        km = KeyManager(["k1"], cooldown_sec=60, time_fn=lambda: 0.0)

        async def fail(_key: str) -> str:
            raise RetryableKeyError("HTTP 401", status_code=401)

        with self.assertRaises(KeysExhaustedError):
            asyncio.run(km.run(fail))


if __name__ == "__main__":
    unittest.main()



class AdaptiveRequestTests(unittest.IsolatedAsyncioTestCase):
    async def test_rejected_fields_are_dropped_or_renamed_and_model_kept(self) -> None:
        def handler(call):
            body = call["body"]
            if "max_tokens" in body:
                return HttpResponse(400, "Unsupported parameter: 'max_tokens' is not supported with this model. "
                                         "Use 'max_completion_tokens' instead.")
            if "temperature" in body:
                return HttpResponse(400, "Unsupported value: 'temperature' does not support 0 with this model. "
                                         "Only the default (1) value is supported.")
            return chat_ok({"ok": 1})

        router, transport, alerts = make_router(handler, keys={"openai": ["k"]}, chains={"edit": "openai:gpt-x"})
        self.assertEqual(await router.chat_json("edit", "s", "u"), {"ok": 1})
        self.assertEqual(len(transport.calls), 3)
        last = transport.calls[-1]["body"]
        self.assertIn("max_completion_tokens", last)
        self.assertNotIn("temperature", last)
        self.assertIsNone(router.chains["edit"][0].dead_reason)
        self.assertEqual(alerts, [])

    async def test_rejected_reasoning_flag_is_dropped(self) -> None:
        def handler(call):
            if "reasoning_effort" in call["body"]:
                return HttpResponse(400, '{"message": "Extra inputs are not permitted: reasoning_effort"}')
            return chat_ok({"ok": 2})

        router, transport, _alerts = make_router(handler, keys={"mistral": ["k"]},
                                                 chains={"edit": "mistral:mistral-small-latest"})
        self.assertEqual(await router.chat_json("edit", "s", "u"), {"ok": 2})
        self.assertNotIn("reasoning_effort", transport.calls[-1]["body"])

    async def test_gemini_bad_key_400_raises_key_alert(self) -> None:
        def handler(call):
            return HttpResponse(400, '[{"error": {"code": 400, "message": "API key not valid. Please pass a valid '
                                     'API key.", "status": "INVALID_ARGUMENT"}}]')

        router, _t, alerts = make_router(handler, keys={"gemini": ["bad"]},
                                         chains={"edit": "gemini:gemini-3.5-flash-lite"})
        self.assertIsNone(await router.chat_json("edit", "s", "u"))
        self.assertTrue(any("hamma API kalitlar rad etildi" in a for a in alerts))


class StartupTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_keys_means_local_mode_without_errors(self) -> None:
        cfg = parse_ai_settings({})
        router = AiRouter(cfg, transport=FakeTransport(lambda c: self.fail("no call expected")))
        self.assertFalse(router.has_any)
        self.assertIsNone(await router.chat_json("edit", "s", "u"))
        self.assertIn("none (local mode)", router.status_text())

    async def test_one_groq_key_checks_models_and_drops_missing_ones(self) -> None:
        def handler(call):
            if call["url"].endswith("/models"):
                return HttpResponse(200, json.dumps({"data": [
                    {"id": "openai/gpt-oss-120b"}, {"id": "openai/gpt-oss-20b"}, {"id": "whisper-large-v3-turbo"},
                ]}))
            return chat_ok({"ok": 1})

        cfg = parse_ai_settings({"GROQ_API_KEY": "one"})
        cfg.cache_path = None
        alerts: list[str] = []
        router = AiRouter(cfg, transport=FakeTransport(handler))

        async def notify(text: str) -> None:
            alerts.append(text)

        router.set_notifier(notify)
        await router.verify_models()
        self.assertTrue(router.enabled("edit") and router.enabled("light") and router.enabled("transcribe"))
        self.assertEqual([r.model for r in router.usable("transcribe")], ["whisper-large-v3-turbo"])
        self.assertTrue(alerts and "whisper-large-v3" in alerts[0])
