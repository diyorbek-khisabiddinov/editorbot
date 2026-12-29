"""How API keys are read from .env and shown to admins (never the whole key)."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ai_router import AiRouter, AiSettings, HttpResponse
from config import _api_keys, _keys_from_env_file, load_settings, parse_ai_settings

GOOD = "gsk_GoodKey1234567890abcdefWXYZ"
OLD = "gsk_OldKey0987654321zyxwvuOLD1"


class KeyParsingTests(unittest.TestCase):
    def test_separators_quotes_and_invisible_characters(self) -> None:
        self.assertEqual(_api_keys(f"{OLD}, {GOOD}"), [OLD, GOOD])
        self.assertEqual(_api_keys(f"{OLD};{GOOD}"), [OLD, GOOD])
        self.assertEqual(_api_keys(f"{OLD} {GOOD}\r"), [OLD, GOOD])
        self.assertEqual(_api_keys(f'"{OLD}","{GOOD}"'), [OLD, GOOD])
        self.assertEqual(_api_keys(f"\ufeff'{GOOD}'\u200b"), [GOOD])
        self.assertEqual(_api_keys(f"{GOOD},{GOOD},"), [GOOD])
        self.assertEqual(_api_keys(""), [])
        self.assertEqual(_api_keys(None), [])

    def test_key_and_keys_are_both_used_keys_first(self) -> None:
        cfg = parse_ai_settings({"GROQ_API_KEYS": OLD, "GROQ_API_KEY": GOOD},
                                {"GROQ_API_KEYS": ".env", "GROQ_API_KEY": ".env"})
        self.assertEqual(cfg.provider_keys["groq"], [OLD, GOOD])
        self.assertEqual(cfg.key_sources["groq"], "GROQ_API_KEYS (.env), GROQ_API_KEY (.env)")

    def test_single_key_variable(self) -> None:
        cfg = parse_ai_settings({"GROQ_API_KEY": f" {GOOD}\r\n"})
        self.assertEqual(cfg.provider_keys["groq"], [GOOD])
        self.assertEqual(cfg.key_sources["groq"], "GROQ_API_KEY")


class EnvFileTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env_file = Path(self.tmp.name) / ".env"

    def write(self, text: str) -> None:
        # Windows Notepad style: BOM and CRLF line endings.
        self.env_file.write_bytes(("\ufeff" + text.replace("\n", "\r\n")).encode("utf-8"))

    def test_env_file_wins_over_old_pc_variable(self) -> None:
        self.write(f"BOT_TOKEN=1:x\nGROQ_API_KEYS={GOOD}\n")
        with mock.patch.dict(os.environ, {"GROQ_API_KEYS": OLD}, clear=True):
            settings = load_settings(self.env_file)
            self.assertEqual(settings.ai.provider_keys["groq"], [GOOD])
            self.assertEqual(settings.ai.key_sources["groq"], "GROQ_API_KEYS (.env)")
            self.assertEqual(len(settings.ai.key_notes), 1)
            self.assertIn("GROQ_API_KEYS", settings.ai.key_notes[0])
            self.assertNotIn(GOOD, settings.ai.key_notes[0])
            self.assertNotIn(OLD, settings.ai.key_notes[0])

    def test_same_value_gives_no_note(self) -> None:
        self.write(f'GROQ_API_KEYS="{GOOD}"\n')
        with mock.patch.dict(os.environ, {"GROQ_API_KEYS": GOOD}, clear=True):
            sources, notes = _keys_from_env_file(self.env_file)
        self.assertEqual(sources["GROQ_API_KEYS"], ".env")
        self.assertEqual(notes, [])

    def test_key_only_on_pc_is_still_used_and_labelled(self) -> None:
        self.write("BOT_TOKEN=1:x\n")
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": GOOD}, clear=True):
            settings = load_settings(self.env_file)
        self.assertEqual(settings.ai.provider_keys["groq"], [GOOD])
        self.assertIn("kompyuter muhit o'zgaruvchisi", settings.ai.key_sources["groq"])

    def test_other_variables_keep_pc_value(self) -> None:
        self.write("BOT_TOKEN=1:from-file\n")
        with mock.patch.dict(os.environ, {"BOT_TOKEN": "1:from-pc"}, clear=True):
            settings = load_settings(self.env_file)
        self.assertEqual(settings.bot_token, "1:from-pc")


class RejectedKeyAlertTests(unittest.IsolatedAsyncioTestCase):
    def make_router(self, good: set[str]) -> tuple[AiRouter, list[str], list[str]]:
        sent: list[str] = []

        class Transport:
            async def request(self, method, url, *, headers, json_body=None, data=None, files=None,
                              content=None, timeout):
                key = headers.get("Authorization", "").removeprefix("Bearer ")
                sent.append(key)
                if key not in good:
                    return HttpResponse(401, '{"error":{"message":"Invalid API Key"}}')
                if url.endswith("/models"):
                    return HttpResponse(200, json.dumps({"data": [{"id": "openai/gpt-oss-120b"}]}))
                return HttpResponse(200, json.dumps({"choices": [{"message": {"content": '{"ok": 1}'}}]}))

        cfg = AiSettings(provider_keys={"groq": [OLD, GOOD]},
                         key_sources={"groq": "GROQ_API_KEYS (.env)"},
                         chains={"edit": "groq:openai/gpt-oss-120b"}, cache_path=None, cache_days=0)
        router = AiRouter(cfg, transport=Transport())
        alerts: list[str] = []

        async def notify(text: str) -> None:
            alerts.append(text)

        router.set_notifier(notify)
        return router, alerts, sent

    async def test_all_rejected_shows_last4_and_source_only(self) -> None:
        router, alerts, _sent = self.make_router(good=set())
        self.assertIsNone(await router.chat_json("edit", "s", "u"))
        text = next(a for a in alerts if "hamma API kalitlar rad etildi" in a)
        self.assertIn("...OLD1", text)
        self.assertIn("...WXYZ", text)
        self.assertIn("GROQ_API_KEYS (.env)", text)
        for a in alerts:
            self.assertNotIn(GOOD, a)
            self.assertNotIn(OLD, a)

    async def test_startup_finds_dead_key_next_to_good_one(self) -> None:
        router, alerts, sent = self.make_router(good={GOOD})
        await router.verify_models()
        text = next(a for a in alerts if "ba'zi API kalitlar rad etildi" in a)
        self.assertIn("...OLD1", text)
        self.assertNotIn("...WXYZ", text)
        self.assertNotIn(OLD, text)
        # The dead key is parked, so the next request goes straight to the good one.
        sent.clear()
        self.assertEqual(await router.chat_json("edit", "s", "u"), {"ok": 1})
        self.assertEqual(sent, [GOOD])

    def test_waiting_out_a_rate_limit_keeps_refused_keys_parked(self) -> None:
        from key_manager import KeyManager

        now = [0.0]
        km = KeyManager(["a", "b"], cooldown_sec=120, time_fn=lambda: now[0])
        km.mark_cooldown(km._states[0], "HTTP 401", rejected=True)
        km.mark_cooldown(km._states[1], "HTTP 429")
        km.reset_cooldowns()
        self.assertEqual(km.available_count(), 1)
        self.assertEqual(km._next_available_state().key, "b")
        now[0] = KeyManager.REJECTED_COOLDOWN_SEC + 1
        self.assertEqual(km.available_count(), 2)


if __name__ == "__main__":
    unittest.main()
