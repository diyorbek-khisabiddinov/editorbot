"""Tests for the per-chat command menu in the language picked with /language (menu.py)."""

from __future__ import annotations

import asyncio
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from aiogram.types import BotCommandScopeChat

from admins import AdminRegistry
from bot import ActivityMiddleware, event_chat, set_bot_commands
from db import JobDatabase
from i18n import LANGS, t
from menu import ADMIN_COMMANDS, RETRY_AFTER_ERROR_SEC, USER_COMMANDS, CommandMenu, menu_commands


def run(coro):
    return asyncio.run(coro)


class Store:
    """Stands in for the database and Telegram."""

    def __init__(self) -> None:
        self.langs: dict[int, str] = {}
        self.sigs: dict[int, str] = {}
        self.calls: list[tuple[int, str, list[str]]] = []
        self.fail = False

    async def set_commands(self, commands, scope) -> bool:  # type: ignore[no-untyped-def]
        if self.fail:
            raise RuntimeError("Too Many Requests")
        assert isinstance(scope, BotCommandScopeChat)
        self.calls.append((scope.chat_id, commands[0].description, [c.command for c in commands]))
        return True

    async def get_lang(self, user_id: int) -> str | None:
        return self.langs.get(user_id)

    async def get_sig(self, user_id: int) -> str | None:
        return self.sigs.get(user_id)

    async def save_sig(self, user_id: int, sig: str) -> None:
        self.sigs[user_id] = sig


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def make_menu(store: Store, admins: set[int] | None = None, clock: Clock | None = None) -> CommandMenu:
    return CommandMenu(
        store.set_commands, store.get_lang, store.get_sig, store.save_sig,
        admin_ids=admins if admins is not None else set(), clock=clock or Clock(),
    )


class MenuTextTests(unittest.TestCase):
    def test_names_are_latin_and_descriptions_translated(self) -> None:
        for lang in LANGS:
            for cmd in menu_commands(lang, admin=True):
                self.assertRegex(cmd.command, r"^[a-z0-9_]{1,32}$")  # Telegram's rule
                self.assertTrue(0 < len(cmd.description) <= 256)
        for name in USER_COMMANDS + ADMIN_COMMANDS:
            texts = [t(lang, f"cmd.{name}") for lang in LANGS]
            self.assertTrue(all(texts), name)
        self.assertEqual(t("uz", "cmd.invite"), "Do'st taklif qilish: ikkalangizga bonus video")
        self.assertEqual(t("ru", "cmd.invite"), "Пригласить друга: бонусные видео вам обоим")

    def test_admin_commands_only_for_admins(self) -> None:
        user = [c.command for c in menu_commands("uz")]
        admin = [c.command for c in menu_commands("uz", admin=True)]
        self.assertEqual(user, list(USER_COMMANDS))
        self.assertEqual(admin[: len(USER_COMMANDS)], list(USER_COMMANDS))
        self.assertIn("stats", admin)
        self.assertNotIn("stats", user)
        only = [c.command for c in menu_commands("uz", admin=True, admin_commands=("stats",))]
        self.assertEqual(only, list(USER_COMMANDS) + ["stats"])


class CommandMenuTests(unittest.TestCase):
    def test_set_once_in_picked_language(self) -> None:
        store = Store()
        store.langs[7] = "ru"
        menu = make_menu(store)
        self.assertTrue(run(menu.ensure(7, 7, "private")))
        self.assertEqual(store.calls, [(7, "О боте", list(USER_COMMANDS))])
        for _ in range(5):
            self.assertFalse(run(menu.ensure(7, 7, "private")))
        self.assertEqual(len(store.calls), 1)

    def test_language_change_resets_menu(self) -> None:
        store = Store()
        store.langs[7] = "ru"
        menu = make_menu(store)
        run(menu.ensure(7, 7, "private"))
        store.langs[7] = "en"
        self.assertTrue(run(menu.ensure(7, 7, "private", lang="en")))
        self.assertEqual(store.calls[-1][1], "About the bot")
        self.assertFalse(run(menu.ensure(7, 7, "private", lang="en")))
        self.assertEqual(len(store.calls), 2)

    def test_restart_does_not_send_again(self) -> None:
        store = Store()
        store.langs[7] = "kz"
        run(make_menu(store).ensure(7, 7, "private"))
        fresh = make_menu(store)  # a new run of the bot, same database
        self.assertFalse(run(fresh.ensure(7, 7, "private")))
        self.assertEqual(len(store.calls), 1)

    def test_no_language_keeps_global_menu(self) -> None:
        store = Store()
        self.assertFalse(run(make_menu(store).ensure(7, 7, "private")))
        self.assertEqual(store.calls, [])

    def test_groups_and_other_chats_skipped(self) -> None:
        store = Store()
        store.langs[7] = "uz"
        menu = make_menu(store)
        self.assertFalse(run(menu.ensure(7, -100123, "supergroup")))
        self.assertFalse(run(menu.ensure(7, 8, None)))
        self.assertFalse(run(menu.ensure(7, None, None)))
        self.assertEqual(store.calls, [])

    def test_admin_menu_and_admin_found_later(self) -> None:
        store = Store()
        store.langs[1] = "uz"
        store.langs[2] = "uz"
        admins = {1}
        menu = make_menu(store, admins)
        run(menu.ensure(1, 1, "private"))
        run(menu.ensure(2, 2, "private"))
        self.assertIn("stats", store.calls[0][2])
        self.assertNotIn("stats", store.calls[1][2])
        admins.add(2)  # e.g. ADMIN_USERNAMES matched on this message
        self.assertTrue(run(menu.ensure(2, 2, "private")))
        self.assertIn("broadcast", store.calls[-1][2])
        admins.discard(2)
        self.assertTrue(run(menu.ensure(2, 2, "private")))
        self.assertNotIn("broadcast", store.calls[-1][2])

    def test_error_is_quiet_and_retried_later(self) -> None:
        store = Store()
        store.langs[7] = "uz"
        clock = Clock()
        menu = make_menu(store, clock=clock)
        store.fail = True
        self.assertFalse(run(menu.ensure(7, 7, "private")))
        store.fail = False
        self.assertFalse(run(menu.ensure(7, 7, "private")))  # waits after an error
        self.assertEqual(store.calls, [])
        self.assertNotIn(7, store.sigs)
        clock.now += RETRY_AFTER_ERROR_SEC + 1
        self.assertTrue(run(menu.ensure(7, 7, "private")))
        self.assertEqual(len(store.calls), 1)


class DatabaseTests(unittest.TestCase):
    def test_menu_sig_column_and_old_database(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "jobs.db"
            con = sqlite3.connect(path)  # a database from before this change
            con.execute("CREATE TABLE user_lang (user_id INTEGER PRIMARY KEY, lang TEXT NOT NULL, updated_at REAL NOT NULL);")
            con.execute("INSERT INTO user_lang VALUES (5, 'ru', 1.0);")
            con.commit()
            con.close()

            async def go() -> None:
                db = JobDatabase(path)
                await db.connect()
                try:
                    self.assertEqual(await db.get_ui_lang(5), "ru")
                    self.assertIsNone(await db.get_menu_sig(5))
                    await db.set_menu_sig(5, "ru:abc")
                    self.assertEqual(await db.get_menu_sig(5), "ru:abc")
                    await db.set_ui_lang(5, "en")  # the stored menu stays; its language no longer matches
                    self.assertEqual(await db.get_menu_sig(5), "ru:abc")
                    self.assertIsNone(await db.get_menu_sig(6))
                finally:
                    await db.close()

            run(go())


class WiringTests(unittest.TestCase):
    def test_activity_middleware_sets_menu(self) -> None:
        store = Store()
        store.langs[7] = "en"
        menu = make_menu(store)

        class FakeDb:
            async def touch_user(self, *a, **k):  # type: ignore[no-untyped-def]
                return None

            async def note_return(self, *a, **k):  # type: ignore[no-untyped-def]
                return None

            async def log_event(self, *a, **k):  # type: ignore[no-untyped-def]
                return None

        async def pin(name: str, user_id: int) -> int:
            return user_id

        mw = ActivityMiddleware(FakeDb(), AdminRegistry(set(), [], pin), menu)  # type: ignore[arg-type]
        user = SimpleNamespace(id=7, is_bot=False, username="x", first_name="X", last_name=None)
        event = SimpleNamespace(
            from_user=user, chat=SimpleNamespace(id=7, type="private"), text="hello",
            video=None, video_note=None, document=None,
        )
        seen = []

        async def handler(ev, data):  # type: ignore[no-untyped-def]
            seen.append(ev)
            return "ok"

        self.assertEqual(run(mw(handler, event, {})), "ok")
        self.assertEqual(seen, [event])
        self.assertEqual(store.calls, [(7, "About the bot", list(USER_COMMANDS))])

    def test_event_chat_for_button_press(self) -> None:
        chat = SimpleNamespace(id=3, type="private")
        self.assertIs(event_chat(SimpleNamespace(message=SimpleNamespace(chat=chat))), chat)
        self.assertIsNone(event_chat(SimpleNamespace()))

    def test_global_menus_still_set(self) -> None:
        calls = []

        class FakeBot:
            async def set_my_commands(self, commands, language_code=None, scope=None):  # type: ignore[no-untyped-def]
                calls.append((language_code, [c.command for c in commands]))

        run(set_bot_commands(FakeBot()))  # type: ignore[arg-type]
        self.assertEqual({c[0] for c in calls}, set(LANGS) | {None})
        self.assertTrue(all(c[1] == list(USER_COMMANDS) for c in calls))


if __name__ == "__main__":
    unittest.main()
