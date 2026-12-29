"""One bot token, one running copy: which computer is the bot's home now.

Two copies on one token take each other's messages, and each writes people's balances into its own
database. So a copy looks at three things before it starts:

- data/bot.lock: is the bot already running in this folder (start.bat opened twice)?
- data/moved.json: this copy handed everything over to a server (server_move.py). It stays off.
- the home mark kept at Telegram: the id of the copy that is the bot's home. A copy that finds
  another id there stays off, also when it finds it while running. The mark is a command menu for
  administrators of groups with Telegram in Icelandic, so nobody ever sees it; Telegram offers a bot
  no better place to keep a line of its own.

`start.bat --here` / `./start.sh --here` makes this copy the home whatever the others say.
If the mark can't be read or written, the bot starts as before: it must not stay off over this.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import secrets
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

HERE_FLAG = "--here"  # keep in step with run.py
CLAIM_FILE = "claim.json"
MOVED_FILE = "moved.json"
MARK_COMMAND = "home"
MARK_LANG = "is"
WATCH_EVERY = 120.0

RUNNING = "Bot shu papkadan allaqachon ishlayapti, ikkinchisi yoqilmadi."
MOVED = ("Bot serverga ko'chirilgan, shuning uchun bu yerda yoqilmadi. "
         f"Baribir shu yerda yoqish uchun: start.bat {HERE_FLAG}  (Linux: ./start.sh {HERE_FLAG})")
ELSEWHERE = ("Bot endi boshqa kompyuterda yoki serverda ishlaydi, shuning uchun bu yerda yoqilmadi. "
             f"Baribir shu yerda yoqish uchun: start.bat {HERE_FLAG}  (Linux: ./start.sh {HERE_FLAG})")


def claim(data_dir: Path) -> None:
    """The next start makes this copy the bot's home."""
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / CLAIM_FILE).write_text(json.dumps({"at": int(time.time())}), encoding="utf-8")


def mark_moved(data_dir: Path) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / MOVED_FILE).write_text(json.dumps({"at": int(time.time())}), encoding="utf-8")


async def read_mark(bot: Any) -> str:
    from aiogram.types import BotCommandScopeAllChatAdministrators

    commands = await bot.get_my_commands(scope=BotCommandScopeAllChatAdministrators(), language_code=MARK_LANG)
    return next((c.description for c in commands if c.command == MARK_COMMAND), "")


async def write_mark(bot: Any, mark: str) -> None:
    from aiogram.types import BotCommand, BotCommandScopeAllChatAdministrators

    await bot.set_my_commands([BotCommand(command=MARK_COMMAND, description=mark)],
                              scope=BotCommandScopeAllChatAdministrators(), language_code=MARK_LANG)


class Home:
    def __init__(self, data_dir: Path) -> None:
        self.folder = data_dir
        self._lock: Any = None

    # --- Before anything is started ------------------------------------------------------------
    def why_not(self) -> str:
        """Why this copy must not start ("" = it may). Takes the folder's lock."""
        if not self._take_lock():
            return RUNNING
        if (self.folder / MOVED_FILE).exists() and not self._claimed:
            return MOVED
        return ""

    @property
    def _claimed(self) -> bool:
        return (self.folder / CLAIM_FILE).exists()

    def _take_lock(self) -> bool:
        """Held until this process ends, however it ends."""
        if self._lock is not None:
            return True
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            file = open(self.folder / "bot.lock", "a+b")  # noqa: SIM115 - kept open on purpose
        except OSError:
            return True
        try:
            if os.name == "nt":
                import msvcrt

                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError):
            file.close()
            return False
        except OSError as exc:  # a folder that can't lock (some network drives)
            logger.debug("No lock here: %s", exc)
        self._lock = file
        return True

    def release(self) -> None:
        file, self._lock = self._lock, None
        if file is not None:
            file.close()

    # --- The mark at Telegram --------------------------------------------------------------------
    def _id(self, *, new: bool = False) -> str:
        path = self.folder / "home_id"
        if not new:
            with contextlib.suppress(OSError):
                found = path.read_text(encoding="ascii", errors="replace").strip()
                if re.fullmatch(r"[0-9a-f]{16}", found):
                    return found
        fresh = secrets.token_hex(8)
        path.write_text(fresh, encoding="ascii")
        return fresh

    async def may_run(self, bot: Any) -> bool:
        """Asks Telegram, once it can be reached. False: another copy is the bot's home."""
        try:
            if self._claimed:
                # A new id: the folder may be a copy of the old one, with its id in it.
                await write_mark(bot, self._id(new=True))
                for name in (MOVED_FILE, CLAIM_FILE):
                    (self.folder / name).unlink(missing_ok=True)
                return True
            mark = await read_mark(bot)
            if not mark:
                await write_mark(bot, self._id())
                return True
            return mark == self._id()
        except Exception as exc:  # noqa: BLE001
            logger.warning("The bot's home mark could not be checked: %s: %s", type(exc).__name__, exc)
            return True

    async def watch(self, bot: Any, leave: Callable[[], Awaitable[None]], *, every: float = WATCH_EVERY,
                    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        """While the bot runs: `leave()` once another copy has become the home."""
        while True:
            await sleep(every)
            try:
                mark = await read_mark(bot)
                mine = not mark or mark == self._id()
            except Exception:  # noqa: BLE001 - asked again next time
                continue
            if not mine:
                logger.warning(ELSEWHERE)
                await leave()
                return
