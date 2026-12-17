"""Which Telegram Bot API server the bot talks to: the local one (files up to 2 GB) or the cloud.

With BOT_API_URL set, the bot waits up to BOT_API_WAIT_SEC for the local server to answer.
- It answers: the bot works through it. The first time, the bot is logged out of Telegram's
  cloud server (Telegram asks for that when a bot moves to a local server; otherwise updates
  can go missing). This is remembered in data/bot_api_state.json and done once.
- It does not answer, or refuses the bot: the bot keeps working through the cloud server with
  its 20 MB / 50 MB limits, and admins are told why.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path

from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import SimpleFilesPathWrapper, TelegramAPIServer

from config import LOCAL_API_WORKDIR, Settings

logger = logging.getLogger(__name__)

STATE_FILE = "bot_api_state.json"


@dataclass
class TelegramConnection:
    settings: Settings
    session: AiohttpSession | None  # None: aiogram's default (cloud) session
    notes: list[str] = field(default_factory=list)  # for admins, plain text

    @property
    def local(self) -> bool:
        return self.settings.local_bot_api


def local_session(settings: Settings) -> AiohttpSession:
    wrapper = (
        SimpleFilesPathWrapper(server_path=LOCAL_API_WORKDIR, local_path=settings.bot_api_files_dir)
        if settings.bot_api_files_dir
        else None
    )
    api = TelegramAPIServer.from_base(settings.bot_api_url, is_local=True, wrap_local_file=wrapper)
    return AiohttpSession(api=api)


def _bot_id(token: str) -> str:
    return token.split(":", 1)[0]  # the public bot id, never the secret part


def _read_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_state(path: Path, data: dict) -> None:
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


async def _wait_for_local(bot: Bot, wait_sec: float, sleep=asyncio.sleep) -> Exception | None:  # noqa: ANN001
    """getMe through the local server until it works or `wait_sec` runs out. None = it works."""
    deadline = time.monotonic() + max(0.0, wait_sec)
    last: Exception | None = None
    while True:
        try:
            await bot.get_me(request_timeout=10)
            return None
        except Exception as exc:  # noqa: BLE001 - not up yet, wrong api id, ...
            last = exc
            if "unauthorized" in str(exc).lower() or "api_id" in str(exc).lower():
                return exc  # waiting will not fix a refused token / api id
        if time.monotonic() >= deadline:
            return last
        await sleep(3.0)


async def connect(
    settings: Settings,
    *,
    make_local=local_session,  # noqa: ANN001 - injectable for tests
    make_bot=Bot,  # noqa: ANN001
    sleep=asyncio.sleep,  # noqa: ANN001
) -> TelegramConnection:
    notes: list[str] = []
    if settings.file_limit_note:
        notes.append(settings.file_limit_note)
    if not settings.local_bot_api:
        return TelegramConnection(settings, None, notes)

    session = make_local(settings)
    probe = make_bot(token=settings.bot_token, session=session)
    problem = await _wait_for_local(probe, settings.bot_api_wait_sec, sleep)
    if problem is not None:
        with contextlib.suppress(Exception):
            await session.close()
        cloud = settings.as_cloud()
        text = (
            f"Local Bot API server ({settings.bot_api_url}) did not answer: "
            f"{type(problem).__name__}: {problem}. Working through Telegram's cloud server for now, "
            f"so videos over {cloud.max_file_mb} MB can't be taken. Restart the bot once the server runs."
        )
        logger.error(text)
        notes.append(text)
        return TelegramConnection(cloud, None, notes)

    state_path = settings.db_path.parent / STATE_FILE
    state = _read_state(state_path)
    if state.get("cloud_logged_out") != _bot_id(settings.bot_token):
        # Telegram: log the bot out of the cloud server once before it works through a local one.
        cloud_bot = make_bot(token=settings.bot_token)
        try:
            await cloud_bot.log_out()
            done = True
        except Exception as exc:  # noqa: BLE001
            text = str(exc).lower()
            # Already logged out (e.g. by hand with curl): that is what we wanted.
            done = "logged out" in text or "unauthorized" in text
            if not done:
                logger.warning("Could not log the bot out of the cloud Bot API (will try next start): %s", exc)
        finally:
            with contextlib.suppress(Exception):
                await cloud_bot.session.close()
        if done:
            state.update(cloud_logged_out=_bot_id(settings.bot_token), at=int(time.time()))
            _write_state(state_path, state)
            logger.info("Bot moved from Telegram's cloud Bot API to the local server.")
    logger.info("Using the local Bot API server at %s: files up to %d MB.", settings.bot_api_url,
                settings.max_file_mb)
    return TelegramConnection(settings, session, notes)
