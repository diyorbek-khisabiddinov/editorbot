"""Tests for /setkey: safe .env edits (env_edit.py) and the admin command (setkey_bot.py)."""

from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import env_edit
import updater
from env_edit import EnvEditError
from setkey_bot import create_setkey_router

HASH = "9f8e7d6c5b4a39281706f5e4d3c2b1a0"
GEMINI = "AIzaSyA-very_long-test-key-1234"


class EnvFileTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.env = self.tmp / ".env"

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_replaces_line_in_place_and_keeps_everything_else(self) -> None:
        original = (
            "# Telegram\nBOT_TOKEN=123:abc\n\n# my.telegram.org\nTELEGRAM_API_ID=\n"
            "TELEGRAM_API_HASH=\n# end comment\nGROQ_API_KEYS=old1,old2\n"
        )
        self.env.write_text(original, encoding="utf-8")
        env_edit.write_values(self.env, {"TELEGRAM_API_ID": "1234567", "TELEGRAM_API_HASH": HASH})
        expected = original.replace("TELEGRAM_API_ID=\n", "TELEGRAM_API_ID=1234567\n").replace(
            "TELEGRAM_API_HASH=\n", f"TELEGRAM_API_HASH={HASH}\n")
        self.assertEqual(self.env.read_text(encoding="utf-8"), expected)
        self.assertEqual(env_edit.read_values(self.env)["BOT_TOKEN"], "123:abc")

    def test_appends_missing_name_and_keeps_crlf_and_bom(self) -> None:
        self.env.write_bytes(b"\xef\xbb\xbfBOT_TOKEN=1:a\r\nX=1")  # Notepad: BOM, CRLF, no last newline
        env_edit.write_values(self.env, {"TELEGRAM_API_ID": "42424242"})
        raw = self.env.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(raw[3:], b"BOT_TOKEN=1:a\r\nX=1\r\nTELEGRAM_API_ID=42424242\r\n")
        self.assertEqual(env_edit.read_values(self.env)["TELEGRAM_API_ID"], "42424242")

    def test_repeated_name_is_written_once(self) -> None:
        self.env.write_text("GROQ_API_KEYS=a\n# GROQ_API_KEYS=commented stays\nGROQ_API_KEYS=b\nY=2\n", encoding="utf-8")
        env_edit.write_values(self.env, {"GROQ_API_KEYS": "new-key-123456"})
        self.assertEqual(self.env.read_text(encoding="utf-8"),
                         "GROQ_API_KEYS=new-key-123456\n# GROQ_API_KEYS=commented stays\nY=2\n")

    def test_creates_missing_file_and_backup(self) -> None:
        env_edit.write_values(self.env, {"TELEGRAM_API_ID": "1234567"}, backup=self.tmp / "data" / ".env.bak")
        self.assertEqual(self.env.read_text(encoding="utf-8"), "TELEGRAM_API_ID=1234567\n")
        self.assertFalse((self.tmp / "data" / ".env.bak").exists())  # nothing to back up
        env_edit.write_values(self.env, {"TELEGRAM_API_ID": "7654321"}, backup=self.tmp / "data" / ".env.bak")
        self.assertEqual((self.tmp / "data" / ".env.bak").read_text(encoding="utf-8"), "TELEGRAM_API_ID=1234567\n")
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), [".env", "data"])  # no temp files left

    def test_newline_in_value_is_refused(self) -> None:
        with self.assertRaises(EnvEditError):
            env_edit.write_values(self.env, {"GROQ_API_KEYS": "a\nBOT_TOKEN=x"})

    def test_same_as_bot_api_server_reads_it(self) -> None:
        import bot_api_server

        self.env.write_text("export TELEGRAM_API_ID=1\nTELEGRAM_API_HASH='x'\n", encoding="utf-8")
        env_edit.write_values(self.env, {"TELEGRAM_API_ID": "5555555", "TELEGRAM_API_HASH": HASH})
        self.assertEqual(self.env.read_text(encoding="utf-8"),
                         f"export TELEGRAM_API_ID=5555555\nTELEGRAM_API_HASH={HASH}\n")
        values = bot_api_server.read_env_file(self.env)
        self.assertEqual((values["TELEGRAM_API_ID"], values["TELEGRAM_API_HASH"]), ("5555555", HASH))


class ParseTests(unittest.TestCase):
    def plan(self, text: str, current: dict | None = None):  # noqa: ANN201
        return {c.name: c.value for c in env_edit.plan_changes(text, current or {})}

    def test_forms(self) -> None:
        self.assertEqual(self.plan(f"TELEGRAM_API_ID 1234567\nTELEGRAM_API_HASH {HASH.upper()}"),
                         {"TELEGRAM_API_ID": "1234567", "TELEGRAM_API_HASH": HASH})
        self.assertEqual(self.plan(f"telegram_api_id=1234567 TELEGRAM_API_HASH={HASH}"),
                         {"TELEGRAM_API_ID": "1234567", "TELEGRAM_API_HASH": HASH})
        # Copy-paste junk: quotes, backticks, zero-width spaces.
        self.assertEqual(self.plan(f'TELEGRAM_API_ID "1234567\u200b"'), {"TELEGRAM_API_ID": "1234567"})

    def test_several_keys_and_base64_equals(self) -> None:
        self.assertEqual(self.plan("OPENAI_API_KEYS sk-aaaaaaaa1, sk-bbbbbbbb2 abc/def+ghi=="),
                         {"OPENAI_API_KEYS": "sk-aaaaaaaa1,sk-bbbbbbbb2,abc/def+ghi=="})

    def test_append_and_clear(self) -> None:
        current = {"GEMINI_API_KEYS": "first-key-1111"}
        self.assertEqual(self.plan(f"GEMINI_API_KEYS +{GEMINI}", current),
                         {"GEMINI_API_KEYS": f"first-key-1111,{GEMINI}"})
        self.assertEqual(self.plan("GEMINI_API_KEYS -", current), {"GEMINI_API_KEYS": ""})

    def test_refused(self) -> None:
        for text in (
            "BOT_TOKEN 123:abc",
            "DB_PATH /etc/passwd",
            "TELEGRAM_API_ID abc123",
            "TELEGRAM_API_HASH 1234",
            "GROQ_API_KEYS has$dollar1234",
            "GROQ_API_KEYS short",
            "1234567",  # no name
            "TELEGRAM_API_ID",  # no value
            "TELEGRAM_API_ID +1234",  # + only for key lists
        ):
            with self.subTest(text=text), self.assertRaises(EnvEditError):
                env_edit.plan_changes(text, {})

    def test_mask_shows_only_last_four(self) -> None:
        self.assertEqual(env_edit.mask(HASH), "…b1a0 (32 belgi)")
        self.assertNotIn("1234", env_edit.mask("1234567"))
        self.assertEqual(env_edit.mask_list("aaaaaaaa1111,bbbbbbbb2222"), "2 ta: …1111 (12 belgi), …2222 (12 belgi)")


class FakeWorker:
    def __init__(self, busy: bool = False) -> None:
        self.busy = busy
        self.events: list[str] = []

    def pause(self) -> None:
        self.events.append("pause")

    async def wait_idle(self) -> None:
        self.events.append("wait")
        self.busy = False


class FakeMessage:
    def __init__(self, text: str, user_id: int = 1, chat_type: str = "private", can_delete: bool = True) -> None:
        self.text = text
        self.from_user = SimpleNamespace(id=user_id)
        self.chat = SimpleNamespace(id=user_id, type=chat_type)
        self.answers: list[str] = []
        self.deleted = False
        self.can_delete = can_delete

    async def delete(self) -> bool:
        if not self.can_delete:
            raise RuntimeError("message can't be deleted")
        self.deleted = True
        return True

    async def answer(self, text: str, parse_mode=None, reply_markup=None):  # noqa: ANN001, ANN201
        self.answers.append(text)
        return self


class CommandTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.env = self.tmp / ".env"
        self.env.write_text("BOT_TOKEN=1:a\nTELEGRAM_API_ID=\nTELEGRAM_API_HASH=\n", encoding="utf-8")
        self.state = self.tmp / "state.json"
        self.exits: list[int] = []
        self.worker = FakeWorker()

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_cmd(self, *messages: FakeMessage, supervised: bool = True, loaded=None, pc=None):  # noqa: ANN001, ANN201
        async def go():  # noqa: ANN202
            router = create_setkey_router(
                admin_ids={1}, worker=self.worker, request_exit=self.exits.append, lock=asyncio.Lock(),
                env_path=self.env, backup_path=self.tmp / "data" / ".env.bak", supervised=lambda: supervised,
                state_file=self.state, restart_delay=0.01, loaded_env=loaded or {}, pc_env=pc or {},
            )
            cmd = router.message.handlers[0].callback
            for msg in messages:
                await cmd(msg)
            task = router.setkey_pending["task"]
            if task is not None:
                await task
        asyncio.run(go())

    def test_sets_both_keys_deletes_message_and_restarts_once(self) -> None:
        first = FakeMessage("/setkey TELEGRAM_API_ID 1234567")
        second = FakeMessage(f"/setkey TELEGRAM_API_HASH {HASH}")
        self.run_cmd(first, second)
        self.assertTrue(first.deleted and second.deleted)
        values = env_edit.read_values(self.env)
        self.assertEqual((values["TELEGRAM_API_ID"], values["TELEGRAM_API_HASH"]), ("1234567", HASH))
        self.assertIn("TELEGRAM_API_HASH", first.answers[-1])  # asks for the other one, no restart yet
        self.assertIn("soniyadan keyin qayta yonaman", second.answers[-1])
        self.assertEqual(self.exits, [updater.EXIT_RESTART])
        self.assertEqual(json.loads(self.state.read_text(encoding="utf-8"))["phase"], "restart")
        for text in first.answers + second.answers:
            self.assertNotIn("1234567", text)
            self.assertNotIn(HASH, text)
        self.assertIn("…b1a0", second.answers[-1])
        self.assertIn("o'chirildi", second.answers[-1])

    def test_both_in_one_message(self) -> None:
        msg = FakeMessage(f"/setkey@editor_bot TELEGRAM_API_ID=1234567\nTELEGRAM_API_HASH={HASH}")
        self.run_cmd(msg)
        self.assertEqual(self.exits, [updater.EXIT_RESTART])

    def test_waits_for_current_video(self) -> None:
        self.worker = FakeWorker(busy=True)
        msg = FakeMessage(f"/setkey TELEGRAM_API_ID 1234567 TELEGRAM_API_HASH {HASH}")
        self.run_cmd(msg)
        self.assertEqual(self.worker.events, ["pause", "wait"])
        self.assertEqual(self.exits, [updater.EXIT_RESTART])

    def test_same_values_do_not_restart_again(self) -> None:
        self.env.write_text(f"TELEGRAM_API_ID=1234567\nTELEGRAM_API_HASH={HASH}\n", encoding="utf-8")
        msg = FakeMessage(f"/setkey TELEGRAM_API_ID 1234567 TELEGRAM_API_HASH {HASH}")
        self.run_cmd(msg, loaded={"TELEGRAM_API_ID": "1234567", "TELEGRAM_API_HASH": HASH})
        self.assertEqual(self.exits, [])
        self.assertIn("qayta yoqish shart emas", msg.answers[-1])

    def test_ai_key_restarts(self) -> None:
        msg = FakeMessage(f"/setkey GEMINI_API_KEYS {GEMINI}")
        self.run_cmd(msg)
        self.assertEqual(env_edit.read_values(self.env)["GEMINI_API_KEYS"], GEMINI)
        self.assertEqual(self.exits, [updater.EXIT_RESTART])

    def test_bad_value_writes_nothing_but_still_deletes(self) -> None:
        before = self.env.read_bytes()
        msg = FakeMessage("/setkey TELEGRAM_API_HASH not-a-hash-secret")
        self.run_cmd(msg)
        self.assertTrue(msg.deleted)
        self.assertEqual(self.env.read_bytes(), before)
        self.assertEqual(self.exits, [])
        self.assertNotIn("not-a-hash-secret", msg.answers[-1])

    def test_bot_token_refused(self) -> None:
        msg = FakeMessage("/setkey BOT_TOKEN 999:zzz")
        self.run_cmd(msg)
        self.assertIn("1:a", self.env.read_text(encoding="utf-8"))
        self.assertIn("BOT_TOKEN", msg.answers[-1])
        self.assertEqual(self.exits, [])

    def test_non_admin_is_silent_and_nothing_changes(self) -> None:
        before = self.env.read_bytes()
        msg = FakeMessage("/setkey TELEGRAM_API_ID 1234567", user_id=99)
        self.run_cmd(msg)
        self.assertEqual((msg.answers, msg.deleted, self.exits), ([], False, []))
        self.assertEqual(self.env.read_bytes(), before)

    def test_group_chat_refused(self) -> None:
        before = self.env.read_bytes()
        msg = FakeMessage("/setkey TELEGRAM_API_ID 1234567", chat_type="supergroup")
        self.run_cmd(msg)
        self.assertTrue(msg.deleted)
        self.assertEqual(self.env.read_bytes(), before)
        self.assertIn("shaxsiy chatda", msg.answers[-1])

    def test_undeletable_message_is_reported(self) -> None:
        msg = FakeMessage("/setkey TELEGRAM_API_ID 1234567", can_delete=False)
        self.run_cmd(msg)
        self.assertIn("o'zingiz o'chiring", msg.answers[-1])

    def test_unsupervised_does_not_exit(self) -> None:
        msg = FakeMessage(f"/setkey TELEGRAM_API_ID 1234567 TELEGRAM_API_HASH {HASH}")
        self.run_cmd(msg, supervised=False)
        self.assertEqual(self.exits, [])
        self.assertIn("start.bat", msg.answers[-1])

    def test_windows_variable_warning(self) -> None:
        msg = FakeMessage(f"/setkey TELEGRAM_API_ID 1234567 TELEGRAM_API_HASH {HASH}")
        self.run_cmd(msg, pc={"TELEGRAM_API_ID": "999"})
        self.assertIn("muhit o'zgaruvchisi", msg.answers[-1])

    def test_usage_lists_keys_masked(self) -> None:
        self.env.write_text(f"TELEGRAM_API_HASH={HASH}\nGROQ_API_KEYS=gsk_aaaaaaaa1111\n", encoding="utf-8")
        msg = FakeMessage("/setkey")
        self.run_cmd(msg)
        text = msg.answers[-1]
        self.assertFalse(msg.deleted)
        self.assertIn("TELEGRAM_API_ID: yo'q", text)
        self.assertIn("TELEGRAM_API_HASH: …b1a0 (32 belgi)", text)
        self.assertIn("GROQ_API_KEYS: …1111", text)
        self.assertNotIn(HASH, text)
        self.assertNotIn("BOT_TOKEN", text.split("Hozir .env da")[1])


if __name__ == "__main__":
    unittest.main()
