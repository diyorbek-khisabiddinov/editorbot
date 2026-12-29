"""Warnings that hold for long are not repeated at every start (told.py)."""

from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from pathlib import Path

from ai_router import AiRouter
from config import parse_ai_settings
from told import Told


class ToldTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.env = self.dir / ".env"
        self.env.write_text("A=1", encoding="utf-8")
        self.now = 1_000_000.0

    def start(self) -> Told:
        """What the next start of the bot sees."""
        return Told(self.dir / "data" / "told.json", env_file=self.env, clock=lambda: self.now)

    def test_said_once_until_it_changes_or_gets_old(self) -> None:
        self.assertTrue(self.start().is_new("limit", "20 MB", 30))
        self.assertFalse(self.start().is_new("limit", "20 MB", 30))
        self.assertTrue(self.start().is_new("limit", "50 MB", 30))
        self.assertTrue(self.start().is_new("other", "50 MB", 30))
        self.now += 31 * 86400
        self.assertTrue(self.start().is_new("limit", "50 MB", 30))

    def test_a_new_env_is_told_about_again(self) -> None:
        self.start().is_new("ai:keys:groq", "rejected")
        os.utime(self.env, (1, 1))  # /setkey wrote a new key, and it is refused too
        self.assertTrue(self.start().is_new("ai:keys:groq", "rejected"))

    def test_what_reached_nobody_is_said_again(self) -> None:
        told = self.start()
        told.is_new("limit", "20 MB")
        told.forget("limit")
        self.assertTrue(self.start().is_new("limit", "20 MB"))

    def test_broken_file(self) -> None:
        (self.dir / "data").mkdir()
        for text in ("{", "[]", '{"limit": 5}', '{"limit": ["a", "b"]}'):
            (self.dir / "data" / "told.json").write_text(text, encoding="utf-8")
            self.assertTrue(self.start().is_new("limit", "20 MB"))

    def test_ai_alerts_after_a_restart(self) -> None:
        said: list[str] = []

        async def notify(text: str) -> None:
            said.append(text)

        async def one_run() -> None:
            ai = AiRouter(parse_ai_settings({}))
            ai.set_notifier(notify)
            ai.is_new = self.start().is_new
            await ai.alert("keys:groq", "refused")  # lasting
            await ai.alert("failed:chat", "video failed")  # about this one video

        asyncio.run(one_run())
        asyncio.run(one_run())
        self.assertEqual(said, ["refused", "video failed", "video failed"])


if __name__ == "__main__":
    unittest.main()
