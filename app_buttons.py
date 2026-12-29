"""App buttons in old messages keep working when the bot's address changes.

The Mini App finds the bot by the address in its button ("#up=", miniapp.py). Without the owner's own
domain that address belongs to a Cloudflare Quick Tunnel and changes when the PC restarts
(tunnel.py). Telegram keeps the old buttons as they were sent, so the bot remembers which of its
messages have one (note, called for every message it sends or edits) and writes the new address into
them (refresh). The page helps too: it remembers the newest address that worked on that phone.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import re
import time
from collections.abc import Callable
from typing import Any

from aiogram.exceptions import TelegramRetryAfter
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

from db import JobDatabase

logger = logging.getLogger(__name__)

KEEP_DAYS = 30
PER_CHAT = 5  # the newest ones: nobody scrolls further back for a button
MOST = 3000
PAUSE = 0.06  # Telegram takes about 30 messages a second


def encode(data: dict) -> str:
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode(raw: str) -> dict:
    try:
        data = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _parts(url: str) -> tuple[str, list[str]]:
    page, _, tail = url.partition("#")
    return page, tail.split("&") if tail else []


def address_in(url: str) -> str | None:
    """The bot's address in an app button, None when it carries none."""
    for part in _parts(url)[1]:
        if part.startswith("up="):
            return str(decode(part[3:]).get("u") or "")
    return None


def with_address(url: str, address: str, now: float) -> str:
    """The same button with a new address. A pass that was in it is out of date and goes: who opens
    an inline button is signed by Telegram itself."""
    page, parts = _parts(url)
    for i, part in enumerate(parts):
        if part.startswith("up="):
            data = {k: v for k, v in decode(part[3:]).items() if k != "k"}
            parts[i] = "up=" + encode({**data, "u": address, "t": int(now)})
    return page + "#" + "&".join(parts)


def rows_of(markup: Any) -> list[list[dict]] | None:
    """An inline keyboard as plain data, None when no button in it opens the app with an address."""
    rows, ours = [], False
    for row in getattr(markup, "inline_keyboard", None) or []:
        out = []
        for button in row:
            item = {"text": button.text}
            for name in ("callback_data", "url", "style"):
                if value := getattr(button, name, None):
                    item[name] = value
            if web_app := getattr(button, "web_app", None):
                item["web_app"] = web_app.url
                ours = ours or address_in(web_app.url) is not None
            out.append(item)
        rows.append(out)
    return rows if ours else None


def markup_of(rows: list[list[dict]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(**{**item, "web_app": WebAppInfo(url=item["web_app"])} if "web_app" in item else item)
        for item in row] for row in rows])


class AppButtons:
    def __init__(self, db: JobDatabase, *, clock: Callable[[], float] = time.time, pause: float = PAUSE) -> None:
        self.db, self._clock, self._pause = db, clock, pause
        self._known: set[tuple[int, int]] | None = None

    async def middleware(self, make_request: Any, bot: Any, method: Any) -> Any:
        """For bot.session.middleware: sees every request to Telegram and its answer."""
        result = await make_request(bot, method)
        try:
            await self.note(method, result)
        except Exception:  # noqa: BLE001 - the message itself was sent
            logger.debug("Could not remember an app button.", exc_info=True)
        return result

    async def note(self, method: Any, result: Any) -> None:
        if self._known is None:
            self._known = await self.db.app_button_keys()
        edited = getattr(method, "message_id", None)
        chat = getattr(getattr(result, "chat", None), "id", None) or getattr(method, "chat_id", None)
        message = getattr(result, "message_id", None) or edited
        if type(chat) is not int or type(message) is not int:
            return
        rows = rows_of(getattr(method, "reply_markup", None))
        if rows is not None:
            address = next(a for row in rows for b in row if "web_app" in b and (a := address_in(b["web_app"])) is not None)
            await self.db.save_app_button(chat, message, json.dumps(rows, ensure_ascii=False), address, self._clock())
            self._known.add((chat, message))
        elif edited and (chat, message) in self._known:  # edited without the button, or deleted
            await self._drop(chat, message)

    async def _drop(self, chat: int, message: int) -> None:
        await self.db.drop_app_button(chat, message)
        if self._known is not None:
            self._known.discard((chat, message))

    async def refresh(self, bot: Any, address: str) -> int:
        """Writes the address into the buttons that carry another one. Returns how many it changed."""
        now, changed = self._clock(), 0
        await self.db.prune_app_buttons(now - KEEP_DAYS * 86400)
        self._known = None
        for row in await self.db.old_app_buttons(address, per_chat=PER_CHAT, limit=MOST):
            chat, message = int(row["chat_id"]), int(row["message_id"])
            rows = [[{**b, "web_app": with_address(b["web_app"], address, now)} if "web_app" in b else b for b in line]
                    for line in json.loads(row["markup"])]
            for _ in range(3):
                try:
                    await bot.edit_message_reply_markup(chat_id=chat, message_id=message, reply_markup=markup_of(rows))
                    changed += 1
                except TelegramRetryAfter as exc:
                    await asyncio.sleep(float(exc.retry_after) + 1)
                    continue
                except Exception as exc:  # noqa: BLE001 - deleted, blocked...: nothing to keep fresh there
                    logger.debug("An app button was not renewed: %s", exc)
                    if re.search(r"(?i)bad request|forbidden|not found|blocked", str(exc)):
                        with contextlib.suppress(Exception):
                            await self._drop(chat, message)
                break
            await asyncio.sleep(self._pause)
        if changed:
            logger.info("%d app buttons in older messages have the new address.", changed)
        return changed
