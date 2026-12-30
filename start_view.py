"""What /start shows while the Mini App is connected: a short before/after clip, two lines that say
what the bot does, one button that says what the person gets. The same person speaks in the sample on
the app's home page (docs/app), so the chat and the app read as one thing. That person is not real:
media/README.md says where the face comes from.

The text is what matters: the clip goes up to Telegram once per language, is sent by its file id
after that, and when it can't be sent the same text goes out without it. Also here: what a person
reads before pressing Start (describe).
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import time
from pathlib import Path
from typing import Any

from aiogram.types import FSInputFile, InlineKeyboardMarkup

from i18n import LANGS, t
from miniapp import MiniApp, local_day_start

logger = logging.getLogger(__name__)

CLIPS = Path(__file__).resolve().parent / "media"
CLIP_WIDTH, CLIP_HEIGHT, CLIP_SECONDS = 720, 900, 9
CLIP_TIMEOUT = 25  # seconds; a slow line must not hold the text up for long


class StartView:
    def __init__(self, app: MiniApp, *, clips: Path = CLIPS) -> None:
        self.app, self.db, self.cfg = app, app.db, app.cfg
        self._clips = clips
        self._keys: dict[str, str] = {}

    async def words(self, user: Any, lang: str) -> tuple[str, str, str]:
        """(text, the button's words, the screen it opens)."""
        what, button, go = [t(lang, "chat.start")], "chat.start_btn", ""
        if await self.app.unlimited(user):
            return what[0], t(lang, button), go
        daily, gain = self.cfg.user_daily_limit, self.cfg.retention.referral_bonus
        used = await self.db.count_free_videos(user.id, local_day_start(time.time(), self.cfg.free_day_utc_offset))
        bonus, paid = await self.db.get_bonus_videos(user.id), await self.db.get_paid_videos(user.id)
        left = max(0, daily - used) + bonus + paid
        if bonus and await self.db.is_fresh_invitee(user.id):  # came by a friend's link: the gift goes first
            what.insert(0, t(lang, "chat.gift", bonus=bonus))
            button = "chat.first_btn"
        elif left:
            if not paid and not await self.db.has_sent_a_video(user.id):
                button = "chat.first_btn"
            what.append(t(lang, "chat.free", daily=daily) if left == daily and not used and not bonus + paid
                        else t(lang, "chat.left", left=left))
        else:
            what.append(t(lang, "chat.none", daily=daily) + (" " + t(lang, "chat.none_invite", n=gain) if gain else ""))
            if gain:
                button, go = "chat.invite_btn", "inv"
        return "\n\n".join(what), t(lang, button, n=gain), go

    async def send(self, bot: Any, chat_id: int, user: Any, lang: str) -> bool:
        """False: nothing went out and the caller sends its own text (the app is not connected, or
        Telegram refused the button)."""
        if await self.app.open_button(lang) is None:
            return False
        text, label, go = await self.words(user, lang)
        button = await self.app.open_button(lang, go, label)
        if button is None:
            return False
        button = type(button)(text=button.text, web_app=button.web_app, style="success")  # green where Telegram can
        markup = InlineKeyboardMarkup(inline_keyboard=[[button]])
        await self.app.drop_keyboard(bot, user.id, "👋")  # above the clip; looks for an "app_btn" from before
        if not await self._clip(bot, chat_id, lang, text, markup):
            try:
                await bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=markup)
            except Exception:  # noqa: BLE001
                logger.warning("Telegram refused the start message with its button.", exc_info=True)
                return False
        with contextlib.suppress(Exception):
            await self.db.log_event(user.id, "app_btn")
        return True

    async def _clip(self, bot: Any, chat_id: int, lang: str, text: str, markup: Any) -> bool:
        path = self._clips / f"start_{lang}.mp4"
        try:
            if lang not in self._keys:
                self._keys[lang] = f"start_{lang}:{hashlib.sha256(path.read_bytes()).hexdigest()[:16]}"
            key = self._keys[lang]
            known = await self.db.get_sent_file(key)
        except Exception:  # noqa: BLE001 - no clip is no reason for no answer
            logger.warning("The start clip can't be read: %s", path.name, exc_info=True)
            return False
        for media in ([known] if known else []) + [FSInputFile(path, filename="editor.mp4")]:
            try:
                sent = await bot.send_animation(
                    chat_id, media, caption=text, parse_mode="HTML", reply_markup=markup, duration=CLIP_SECONDS,
                    width=CLIP_WIDTH, height=CLIP_HEIGHT, request_timeout=CLIP_TIMEOUT)
            except Exception as exc:  # noqa: BLE001
                logger.info("The start clip did not go out: %s", exc)
                if media is known and "bad request" in str(exc).lower():
                    continue  # another bot token, or Telegram forgot the file: it goes up again
                return False
            file = getattr(sent, "animation", None) or getattr(sent, "document", None)
            if media is not known and getattr(file, "file_id", None):
                with contextlib.suppress(Exception):
                    await self.db.save_sent_file(key, file.file_id)
            return True
        return False


async def describe(bot: Any) -> int:
    """The words in the empty chat above Start, and the ones on the bot's page and in shared links.
    Only where there are none, so what the owner wrote in @BotFather stays. Returns how many it set."""
    done = 0
    for lang in LANGS:
        code = "" if lang == "uz" else lang  # "": for everyone whose language has no words of its own
        for get, put, field, key in (
            (bot.get_my_description, bot.set_my_description, "description", "about.long"),
            (bot.get_my_short_description, bot.set_my_short_description, "short_description", "about.short"),
        ):
            try:
                if not getattr(await get(language_code=code), field, ""):
                    await put(**{field: t(lang, key)}, language_code=code)
                    done += 1
            except Exception:  # noqa: BLE001 - only words on a page
                logger.debug("The bot's description was not set (%s).", lang, exc_info=True)
    return done
