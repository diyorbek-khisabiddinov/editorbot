"""Busy or briefly down AI services (Gemini 503 "high demand") are retried before the local fallback."""

from __future__ import annotations

import asyncio
import json
import unittest
from typing import Any

from ai_router import AiRouter, AiSettings, HttpResponse, classify_response, is_transient_error
from config import parse_ai_settings
from key_manager import RetryableKeyError

BUSY = HttpResponse(503, json.dumps({"error": {
    "code": 503, "status": "UNAVAILABLE",
    "message": "This model is currently experiencing high demand. Spikes in demand are usually temporary.",
}}))
LISTEN = "gemini:gemini-3.6-flash,gemini:gemini-3.8-flash,gemini:gemini-3.5-flash-lite"


def ok(content: dict[str, Any]) -> HttpResponse:
    return HttpResponse(200, json.dumps({"choices": [{"message": {"content": json.dumps(content)}}]}))


class Transport:
    def __init__(self, handler: Any) -> None:
        self.handler = handler
        self.calls: list[dict[str, Any]] = []

    async def request(self, method: str, url: str, *, headers: Any, json_body: Any = None, data: Any = None,
                      files: Any = None, content: bytes | None = None, timeout: float) -> HttpResponse:
        call = {"url": url, "body": json_body, "key": headers.get("Authorization", "")}
        self.calls.append(call)
        return self.handler(call)


def make(handler: Any, *, rounds: int = 2, wait: float = 20.0, max_sec: float = 120.0,
         keys: dict[str, list[str]] | None = None, chains: dict[str, str] | None = None):
    transport = Transport(handler)
    cfg = AiSettings(
        provider_keys=keys or {"gemini": ["m1"]}, chains=chains or {"listen": LISTEN},
        cache_path=None, cache_days=0, retry_rounds=rounds, retry_wait_sec=wait, retry_max_sec=max_sec,
    )
    router = AiRouter(cfg, transport=transport)
    alerts: list[str] = []
    sleeps: list[float] = []

    async def notify(text: str) -> None:
        alerts.append(text)

    async def fake_sleep(sec: float) -> None:
        sleeps.append(sec)

    router.set_notifier(notify)
    router.sleep = fake_sleep  # type: ignore[method-assign]
    return router, transport, alerts, sleeps


def listen(router: AiRouter, user: str = "u") -> Any:
    return asyncio.run(router.chat_json("listen", "s", user, task_name="listen:lines+langs+title+caption+emphasis",
                                        audio=(b"aud", "mp3")))


class TransientRetryTests(unittest.TestCase):
    def test_busy_then_ok_waits_and_uses_gemini(self) -> None:
        state = {"n": 0}

        def handler(call: dict[str, Any]) -> HttpResponse:
            state["n"] += 1
            return BUSY if state["n"] <= 3 else ok({"lines": ["salom"]})

        router, transport, alerts, sleeps = make(handler)
        self.assertEqual(listen(router), {"lines": ["salom"]})
        self.assertEqual(sleeps, [20.0])
        # The best model answered on the retry, not a weaker one.
        self.assertEqual(transport.calls[-1]["body"]["model"], "gemini-3.6-flash")
        self.assertFalse(any("hech bir model bajara olmadi" in a for a in alerts))

    def test_still_busy_after_retries_alerts_once_and_falls_back(self) -> None:
        router, transport, alerts, sleeps = make(lambda c: BUSY)
        self.assertIsNone(listen(router))
        self.assertEqual(sleeps, [20.0, 40.0])  # backoff grows
        self.assertEqual(len(transport.calls), 9)  # 3 models x (1 try + 2 retries)
        failed = [a for a in alerts if "hech bir model bajara olmadi" in a]
        self.assertEqual(len(failed), 1)
        self.assertIn("2 marta qayta urinildi", failed[0])

    def test_next_part_after_giving_up_falls_back_at_once(self) -> None:
        router, transport, _, sleeps = make(lambda c: BUSY)
        listen(router, "part 1")
        sleeps.clear()
        transport.calls.clear()
        self.assertIsNone(listen(router, "part 2"))
        self.assertEqual(sleeps, [])  # no second wait for the same outage

    def test_refused_key_is_not_retried(self) -> None:
        router, transport, alerts, sleeps = make(lambda c: HttpResponse(401, "API key not valid"))
        self.assertIsNone(listen(router))
        self.assertEqual(sleeps, [])
        self.assertEqual(len(transport.calls), 3)

    def test_bad_request_is_not_retried(self) -> None:
        router, transport, _, sleeps = make(lambda c: HttpResponse(400, "Invalid argument: contents"))
        self.assertIsNone(listen(router))
        self.assertEqual(sleeps, [])

    def test_retry_after_header_is_respected(self) -> None:
        state = {"n": 0}

        def handler(call: dict[str, Any]) -> HttpResponse:
            state["n"] += 1
            if state["n"] <= 3:
                return HttpResponse(503, "overloaded", {"Retry-After": "35"})
            return ok({"lines": ["ok"]})

        router, _, _, sleeps = make(handler)
        self.assertEqual(listen(router), {"lines": ["ok"]})
        self.assertEqual(sleeps, [35.0])

    def test_total_wait_is_bounded(self) -> None:
        router, transport, _, sleeps = make(lambda c: BUSY, max_sec=30.0)
        self.assertIsNone(listen(router))
        self.assertEqual(sleeps, [20.0])  # 20 + 40 would pass the 30 s limit
        router2, _, _, sleeps2 = make(lambda c: HttpResponse(503, "busy", {"Retry-After": "600"}))
        self.assertIsNone(listen(router2))
        self.assertEqual(sleeps2, [])  # the service asked for longer than the step may wait

    def test_rounds_zero_falls_back_at_once(self) -> None:
        router, transport, alerts, sleeps = make(lambda c: BUSY, rounds=0)
        self.assertIsNone(listen(router))
        self.assertEqual(sleeps, [])
        self.assertEqual(len(transport.calls), 3)
        self.assertTrue(any("hech bir model bajara olmadi, kompyuterning" in a for a in alerts))

    def test_only_busy_models_are_retried(self) -> None:
        # The lite model is gone (404); the two busy ones are tried again, the gone one is not.
        def handler(call: dict[str, Any]) -> HttpResponse:
            if call["body"]["model"] == "gemini-3.5-flash-lite":
                return HttpResponse(404, "models/gemini-3.5-flash-lite is not found")
            return BUSY

        router, transport, _, sleeps = make(handler)
        self.assertIsNone(listen(router))
        lite = [c for c in transport.calls if c["body"]["model"] == "gemini-3.5-flash-lite"]
        self.assertEqual(len(lite), 1)
        self.assertEqual(len(sleeps), 2)

    def test_keys_come_back_after_the_wait(self) -> None:
        # Two keys, both 503: their cooldown (120 s) must not block the retry.
        state = {"n": 0}

        def handler(call: dict[str, Any]) -> HttpResponse:
            state["n"] += 1
            return BUSY if state["n"] <= 2 else ok({"lines": ["x"]})

        router, transport, _, sleeps = make(handler, keys={"gemini": ["k1", "k2"]},
                                            chains={"listen": "gemini:gemini-3.6-flash"})
        self.assertEqual(listen(router), {"lines": ["x"]})
        self.assertEqual(sleeps, [20.0])

    def test_transcription_is_retried_too(self) -> None:
        state = {"n": 0}

        def handler(call: dict[str, Any]) -> HttpResponse:
            state["n"] += 1
            if state["n"] == 1:
                return HttpResponse(503, "Service Unavailable")
            return HttpResponse(200, json.dumps({"text": "salom", "duration": 1.0,
                                                 "words": [{"word": "salom", "start": 0, "end": 1}]}))

        router, _, alerts, sleeps = make(handler, keys={"groq": ["g1"]},
                                         chains={"transcribe": "groq:whisper-large-v3"})
        out = asyncio.run(router.transcribe(b"wav", "a.wav", language="uz", prompt=None))
        self.assertIsNotNone(out)
        self.assertEqual(sleeps, [20.0])
        self.assertFalse(any("hech bir model bajara olmadi" in a for a in alerts))


class ClassifyTests(unittest.TestCase):
    def test_transient_or_not(self) -> None:
        self.assertTrue(is_transient_error("HTTP 503: This model is currently experiencing high demand"))
        self.assertTrue(is_transient_error("HTTP 429 (retry in 20s): slow down"))
        self.assertTrue(is_transient_error("network: ReadTimeout: "))
        self.assertTrue(is_transient_error("all keys cooling down"))
        self.assertFalse(is_transient_error("HTTP 401: API key not valid"))
        self.assertFalse(is_transient_error("HTTP 400: Invalid argument"))
        self.assertFalse(is_transient_error("no keys configured"))

    def test_retry_after_goes_into_the_error(self) -> None:
        with self.assertRaises(RetryableKeyError) as ctx:
            classify_response(HttpResponse(503, "busy", {"retry-after": "30"}))
        self.assertIn("HTTP 503 (retry in 30s)", str(ctx.exception))

    def test_env_settings(self) -> None:
        cfg = parse_ai_settings({})
        self.assertEqual((cfg.retry_rounds, cfg.retry_wait_sec, cfg.retry_max_sec), (2, 20.0, 120.0))
        cfg = parse_ai_settings({"AI_RETRY_ROUNDS": "0", "AI_RETRY_WAIT_SEC": "30", "AI_RETRY_MAX_SEC": "90"})
        self.assertEqual((cfg.retry_rounds, cfg.retry_wait_sec, cfg.retry_max_sec), (0, 30.0, 90.0))


if __name__ == "__main__":
    unittest.main()
