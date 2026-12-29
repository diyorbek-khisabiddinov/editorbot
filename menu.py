"""The Telegram command menu ("/" button) in the language each user picked with /language.

Telegram shows the global menus by the language of the user's Telegram app. A menu set for
one chat (BotCommandScopeChat) wins over those, so once a user picks a language in the bot,
their private chat gets the menu in that language. Admins also see the admin commands in
their own chat only; nobody else can see them.

To stay far from Telegram's limits, a chat's menu is set only when it is new or has changed
(another language, admin role, a new command after an update). What was set is stored with
the user's language, so a restart does not set every menu again. Any error is logged and
ignored: the menu must never break the bot.
"""

from __future__ import annotations

import hashlib
import logging
import time
from collections.abc import Awaitable, Callable, Iterable, Sequence

from aiogram.types import BotCommand, BotCommandScopeChat

from i18n import norm_lang, t

logger = logging.getLogger(__name__)

USER_COMMANDS: tuple[str, ...] = ("start", "app", "script", "teleprompter", "settings", "buy", "invite", "language", "cancel")
# With the Mini App on, people's menu holds only the way in: everything else is inside. The other
# commands still work when typed.
APP_COMMANDS: tuple[str, ...] = ("start", "app")
ADMIN_COMMANDS: tuple[str, ...] = (
    "stats", "users", "bonus", "invites", "fails", "payments", "broadcast", "ai", "ytdlp", "cookies", "version", "update", "restart", "setkey", "camera", "server",
)
RETRY_AFTER_ERROR_SEC = 600.0  # after a failed call, wait before trying that chat again
_CACHE_MAX = 20_000


def menu_commands(lang: str | None, *, admin: bool = False, admin_commands: Iterable[str] = ADMIN_COMMANDS,
                  user_commands: Iterable[str] = USER_COMMANDS) -> list[BotCommand]:
    """The menu for one language; admins get their commands after the usual ones."""
    names = list(user_commands) + (list(admin_commands) if admin else [])
    return [BotCommand(command=name, description=t(lang, f"cmd.{name}")) for name in names]


def menu_signature(lang: str, commands: Sequence[BotCommand]) -> str:
    """Short fingerprint of a menu, so an unchanged menu is never sent twice."""
    raw = "\n".join(f"{c.command}={c.description}" for c in commands)
    return f"{lang}:{hashlib.sha1(raw.encode('utf-8')).hexdigest()[:12]}"


class CommandMenu:
    """Sets each private chat's menu in the user's bot language, only when it changed."""

    def __init__(
        self,
        set_commands: Callable[[list[BotCommand], BotCommandScopeChat], Awaitable[object]],
        get_lang: Callable[[int], Awaitable[str | None]],
        get_sig: Callable[[int], Awaitable[str | None]],
        save_sig: Callable[[int, str], Awaitable[None]],
        admin_ids: set[int],
        admin_commands: Iterable[str] = ADMIN_COMMANDS,
        user_commands: Iterable[str] = USER_COMMANDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._set = set_commands
        self._get_lang = get_lang
        self._get_sig = get_sig
        self._save_sig = save_sig
        self.admin_ids = admin_ids  # the shared admin set, so newly found admins count at once
        self.admin_commands = tuple(admin_commands)
        self.user_commands = tuple(user_commands)
        self._clock = clock
        self._done: dict[int, str] = {}  # user id -> signature already in place (this run)
        self._failed: dict[int, float] = {}  # user id -> when the last call failed
        self._busy: set[int] = set()

    def _menu(self, user_id: int, lang: str) -> tuple[list[BotCommand], str]:
        commands = menu_commands(lang, admin=user_id in self.admin_ids, admin_commands=self.admin_commands,
                                 user_commands=self.user_commands)
        return commands, menu_signature(lang, commands)

    async def ensure(self, user_id: int, chat_id: int | None, chat_type: str | None, lang: str | None = None) -> bool:
        """Make sure this user's private chat shows the menu in their bot language.

        Cheap to call on every update: after the first check in a run it is a dict lookup,
        unless the user's language or admin role changed. Users who never picked a language
        keep Telegram's global menus (by app language). Returns True if a menu was sent.
        """
        if chat_id is None or chat_id != user_id or (chat_type and chat_type != "private"):
            return False  # groups would show one user's menu to everybody
        if user_id in self._busy:
            return False
        failed_at = self._failed.get(user_id)
        if failed_at is not None and self._clock() - failed_at < RETRY_AFTER_ERROR_SEC:
            return False
        done = self._done.get(user_id)
        if lang is None and done is not None and self._admin_part_same(user_id, done):
            return False
        self._busy.add(user_id)
        try:
            if lang is None:
                lang = await self._get_lang(user_id)
                if lang is None:
                    return False
            lang = norm_lang(lang)
            commands, sig = self._menu(user_id, lang)
            if self._done.get(user_id) == sig:
                return False
            if await self._get_sig(user_id) == sig:
                self._remember(user_id, sig)
                return False
            await self._set(commands, BotCommandScopeChat(chat_id=chat_id))
            await self._save_sig(user_id, sig)
            self._remember(user_id, sig)
            self._failed.pop(user_id, None)
            return True
        except Exception:  # noqa: BLE001 - the menu must never break the bot
            self._failed[user_id] = self._clock()
            logger.debug("Could not set the command menu for user %s.", user_id, exc_info=True)
            return False
        finally:
            self._busy.discard(user_id)

    def _admin_part_same(self, user_id: int, sig: str) -> bool:
        """The cached menu still matches the user's admin role (role can change at runtime)."""
        lang = sig.split(":", 1)[0]
        return self._menu(user_id, lang)[1] == sig

    def _remember(self, user_id: int, sig: str) -> None:
        if len(self._done) > _CACHE_MAX:
            self._done.clear()
        self._done[user_id] = sig
