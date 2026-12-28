"""The chat while the Mini App is connected to the bot: it leads to the app's screens.

Everything here steps aside (its filters say no) in groups and whenever the app can't talk to the
bot, so the older commands and panels of the other routers answer then, exactly as before.
"""

from __future__ import annotations

import contextlib
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message, User

from downloader import find_link
from i18n import guess_lang, norm_lang, t
from miniapp import MiniApp
from payments import BUY_MENU_CALLBACK, BUY_PREFIX

# The command, the screen that took its place, the line under which its button comes.
SCREEN_OF = {
    ("settings",): ("set", "chat.settings"),
    ("buy", "premium", "stars", "shop"): ("bal", "chat.buy"),
    ("invite", "referral", "ref"): ("inv", "chat.invite"),
    ("language", "lang"): ("bal", "chat.language"),
    ("teleprompter", "prompter", "suflyor", "suflor"): ("cam", "chat.camera"),
}


def is_private(message: Any) -> bool:
    return getattr(getattr(message, "chat", None), "type", None) == "private"


def one(button: InlineKeyboardButton) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[button]])


async def limit_markup(app: MiniApp | None, markup: Any, lang: str) -> Any:
    """Under a refusal: the packs are bought in the app. Subscribing to the channel and "Check
    again" stay in the chat, where the channel's button is."""
    button = await app.open_button(lang, "bal", t(lang, "chat.packs_btn")) if app is not None else None
    if button is None:
        return markup
    rows = [[b for b in row if not str(b.callback_data or "").startswith(BUY_PREFIX) and b.callback_data != BUY_MENU_CALLBACK]
            for row in getattr(markup, "inline_keyboard", None) or []]
    return InlineKeyboardMarkup(inline_keyboard=[*(row for row in rows if row), [button]])


async def after_video(app: MiniApp | None, lang: str, job_id: int, *, private: bool) -> InlineKeyboardMarkup | None:
    """Under a finished video: that video in the app (its subtitles, another style), and an invitation."""
    button = await app.open_button(lang, f"v{job_id}", t(lang, "chat.video_btn")) if app is not None and private else None
    if button is None:
        return None
    invite = await app.open_button(lang, "inv", t(lang, "btn.invite"))  # type: ignore[union-attr]
    return InlineKeyboardMarkup(inline_keyboard=[[button], *([[invite]] if invite else [])])


def create_chat_routers(app: MiniApp) -> tuple[Router, Router]:
    """(before the routers of the features, after all of them)."""
    first, last = Router(), Router()
    db = app.db

    async def _lang(user: User) -> str:
        return norm_lang(await db.get_ui_lang(user.id) or guess_lang(getattr(user, "language_code", None)))

    async def connected(message: Message) -> bool:
        return is_private(message) and message.from_user is not None and await app.open_button("uz") is not None

    async def _lead(message: Message, go: str, key: str, **values: object) -> None:
        user = message.from_user
        assert user is not None
        lang = await _lang(user)
        button = await app.open_button(lang, go)
        await message.answer(t(lang, key, **values), parse_mode="HTML", reply_markup=one(button) if button else None)
        with contextlib.suppress(Exception):
            await db.log_event(user.id, "app_btn")

    async def bare(message: Message, command: CommandObject) -> bool:
        """"/teleprompter some text" and the like still do what they say."""
        return not (command.args or "").strip() and getattr(message, "reply_to_message", None) is None

    for names, (go, key) in SCREEN_OF.items():
        async def lead(message: Message, go: str = go, key: str = key) -> None:
            await _lead(message, go, key)

        first.message.register(lead, Command(*names), bare, connected)

    @first.message(Command("script", "ssenariy", "scenario", "hook", "hooks"), bare, connected)
    async def script(message: Message) -> None:
        # The app can't record a voice, so a topic said or written after this is still taken here.
        if app.expect_topic is None:
            await _lead(message, "script", "chat.script")
            return
        app.expect_topic(message.from_user.id)  # type: ignore[union-attr]
        await _lead(message, "script", "chat.script_voice")

    async def has_video_link(message: Message) -> bool:
        return app.links is not None and app.links.available and find_link(message.text).url is not None

    @first.message(F.text, ~F.text.startswith("/"), has_video_link, connected)
    async def link(message: Message) -> None:
        user = message.from_user
        assert user is not None
        lang = await _lang(user)
        why = await app.links.start(user.id, message.text or "", lang, unlimited=await app.unlimited(user))
        if why:
            await message.answer(why)
            return
        await _lead(message, "vids", "chat.link")

    @last.message(F.text, ~F.text.startswith("/"), connected)
    async def anything_else(message: Message) -> None:
        await _lead(message, "", "chat.text")

    return first, last
