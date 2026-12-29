"""A start that fails must end the process, or run.py can't start the bot again (bot.py)."""

from __future__ import annotations

import asyncio
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from aiogram.exceptions import TelegramNetworkError, TelegramUnauthorizedError
from aiogram.methods import GetMe

import bot

ROOT = Path(__file__).resolve().parent.parent


class StartTests(unittest.TestCase):
    def test_failed_start_ends_the_process(self) -> None:
        """The database's thread is still running, as it was when getMe failed after /update."""
        code = (
            "import bot, threading\n"
            "async def broken():\n"
            "    threading.Thread(target=threading.Event().wait).start()\n"
            "    raise RuntimeError('no internet')\n"
            "bot.main = broken\n"
            "bot.leave(bot.run_main())\n"
        )
        done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=120)
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertIn("no internet", done.stderr)  # the reason reaches run.py and the admins

    def test_exit_code_for_update_and_restart_stays(self) -> None:
        async def fine() -> int:
            return 42

        with patch.object(bot, "main", fine):
            self.assertEqual(bot.run_main(), 42)

    def test_database_is_closed_when_the_start_fails(self) -> None:
        closed: list[int] = []

        class Db:
            async def close(self) -> None:
                closed.append(1)

        async def half(_logs: list, opened: list) -> int:
            opened.append(Db())
            raise RuntimeError("later step failed")

        async def no_server(_logs: list) -> None:
            return None

        # HOME: /update runs these tests beside the real bot, which holds the folder's lock.
        with patch.object(bot, "_run", half), patch.object(bot, "start_local_server", no_server), \
                patch.object(bot, "HOME", SimpleNamespace(why_not=lambda: "")):
            with self.assertRaises(RuntimeError):
                asyncio.run(bot.main())
        self.assertEqual(closed, [1])

    def test_a_copy_that_must_stay_off_ends_without_an_error(self) -> None:
        with patch.object(bot, "HOME", SimpleNamespace(why_not=lambda: "moved")), \
                patch.object(bot, "_run", side_effect=AssertionError("started")):
            self.assertEqual(asyncio.run(bot.main()), 0)  # run.py stops at 0

    def test_waits_for_the_internet(self) -> None:
        waits: list[float] = []
        answers = [TelegramNetworkError(GetMe(), "down"), TelegramNetworkError(GetMe(), "down"), "me"]

        class FakeBot:
            async def get_me(self):  # type: ignore[no-untyped-def]
                got = answers.pop(0)
                if isinstance(got, Exception):
                    raise got
                return got

        async def sleep(sec: float) -> None:
            waits.append(sec)

        self.assertEqual(asyncio.run(bot.reach_telegram(FakeBot(), sleep=sleep)), "me")  # type: ignore[arg-type]
        self.assertEqual(waits, [3.0, 6.0])
        answers.append(TelegramUnauthorizedError(GetMe(), "wrong token"))  # waiting would not help
        with self.assertRaises(TelegramUnauthorizedError):
            asyncio.run(bot.reach_telegram(FakeBot(), sleep=sleep))  # type: ignore[arg-type]

    def test_ffmpeg_that_does_not_open_is_a_note_not_the_end(self) -> None:
        text = bot.ffmpeg_problems(SimpleNamespace(ffmpeg_bin="no-such-ffmpeg"))  # type: ignore[arg-type]
        self.assertIn("FFmpeg ochilmadi", text)
        with patch.object(bot, "check_ffmpeg", side_effect=ValueError("odd output")):
            self.assertEqual(bot.ffmpeg_problems(SimpleNamespace()), "")  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
