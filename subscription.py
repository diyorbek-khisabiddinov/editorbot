"""Required channel subscription: free videos are only for members of one Telegram channel.

Set `REQUIRED_CHANNEL=@yourchannel` in `.env` (empty = off). The bot must be an admin of that
channel, otherwise Telegram does not let it see who is subscribed.

The bot itself, /buy and videos bought with Stars work for everyone. Only an edit that would use
a free video (the daily ones, invite bonus videos, free preview clips) asks for the channel, and
`bot.py` checks it fresh each time (`is_allowed(fresh=True)`), so someone who left gets no more
free videos. A non-member is shown both ways: subscribe, or buy a pack.

This module has no aiogram imports, so the logic is testable on its own. If the check itself
fails (bot not admin, channel renamed, Telegram down) the user is let through and admins get one
alert per cooldown, so a setup mistake never locks every user out without anyone knowing.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass

logger = logging.getLogger(__name__)

# Callback data of the "Check again" button.
CHECK_CALLBACK = "sub:check"

# Statuses that count as subscribed (`restricted` counts only while still a member).
_MEMBER_STATUSES = frozenset({"creator", "administrator", "member"})

# fetch_status(channel, user_id) -> (status, is_member); raises when Telegram refuses the check.
FetchStatus = Callable[[str | int, int], Awaitable[tuple[str, bool | None]]]
Notify = Callable[[str], Awaitable[None]]


def normalize_channel(raw: str | None) -> str | int | None:
    """`@name`, `name`, `t.me/name` or `https://t.me/name` -> `@name`; `-100…` -> int; empty -> None."""
    value = (raw or "").strip()
    if not value:
        return None
    if re.fullmatch(r"-?\d+", value):
        return int(value)
    m = re.fullmatch(r"(?:https?://)?(?:t\.me|telegram\.me)/([A-Za-z0-9_]+)/?", value)
    name = m.group(1) if m else value.lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9_]{4,32}", name):
        raise ValueError(f"REQUIRED_CHANNEL is not a channel username or id: {raw!r}")
    return f"@{name}"


def channel_link(channel: str | int, explicit_url: str = "") -> str:
    """Link shown on the Subscribe button. A numeric (private) channel needs REQUIRED_CHANNEL_URL."""
    if explicit_url.strip():
        return explicit_url.strip()
    if isinstance(channel, str):
        return f"https://t.me/{channel.lstrip('@')}"
    return ""


def status_is_member(status: str, is_member: bool | None) -> bool:
    status = str(getattr(status, "value", status)).lower()
    if status in _MEMBER_STATUSES:
        return True
    return status == "restricted" and bool(is_member)


@dataclass(frozen=True)
class SubscriptionSettings:
    channel: str | int | None = None
    url: str = ""
    cache_sec: float = 600.0  # a confirmed member is not re-checked for this long
    alert_cooldown_sec: float = 3600.0

    @property
    def enabled(self) -> bool:
        return self.channel is not None


class SubscriptionChecker:
    """Decides whether a user may use the bot; caches positive answers, fails open on errors."""

    def __init__(
        self,
        settings: SubscriptionSettings,
        fetch_status: FetchStatus,
        *,
        exempt_ids: Iterable[int] = (),
        notify: Notify | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.settings = settings
        self._fetch = fetch_status
        # Keep a set as is (not a copy): admins found later by username are added to it.
        self._exempt = exempt_ids if isinstance(exempt_ids, set) else set(exempt_ids)
        self._notify = notify
        self._clock = clock
        self._members: dict[int, float] = {}  # user_id -> time confirmed
        self._last_alert = float("-inf")

    @property
    def enabled(self) -> bool:
        return self.settings.enabled

    @property
    def link(self) -> str:
        assert self.settings.channel is not None
        return channel_link(self.settings.channel, self.settings.url)

    async def is_allowed(self, user_id: int, *, fresh: bool = False) -> bool:
        """True if the user is subscribed, exempt, or the check could not be made."""
        if not self.enabled or user_id in self._exempt:
            return True
        now = self._clock()
        seen = self._members.get(user_id)
        if not fresh and seen is not None and now - seen < self.settings.cache_sec:
            return True
        assert self.settings.channel is not None
        try:
            status, is_member = await self._fetch(self.settings.channel, user_id)
        except Exception as exc:  # noqa: BLE001 - any Telegram error means "can't tell"
            await self._alert(
                f"Obuna tekshiruvi ishlamadi ({self.settings.channel}): {exc}. "
                "Bot kanalda admin ekanini tekshiring. Hozircha hamma foydalanuvchilar o'tkazilyapti."
            )
            return True
        if status_is_member(status, is_member):
            self._members[user_id] = now
            if len(self._members) > 50_000:  # keep memory bounded on a busy bot
                cutoff = now - self.settings.cache_sec
                self._members = {k: v for k, v in self._members.items() if v >= cutoff}
            return True
        self._members.pop(user_id, None)
        return False

    async def verify_bot_access(self, bot_id: int) -> bool:
        """Startup check: is the bot an admin of the channel? Alerts admins if not."""
        if not self.enabled:
            return True
        assert self.settings.channel is not None
        try:
            status, _ = await self._fetch(self.settings.channel, bot_id)
        except Exception as exc:  # noqa: BLE001
            await self._alert(
                f"Bot {self.settings.channel} kanalini ko'ra olmadi: {exc}. "
                "Botni kanalga admin qilib qo'shing. Shu paytgacha obuna tekshirilmaydi."
            )
            return False
        if str(getattr(status, "value", status)).lower() not in ("administrator", "creator"):
            await self._alert(
                f"Bot {self.settings.channel} kanalida admin emas (holati: {status}). "
                "Botni kanalga admin qilib qo'shing, aks holda obunani tekshira olmaydi."
            )
            return False
        logger.info("Required channel %s: bot is admin, subscription check is on.", self.settings.channel)
        return True

    async def _alert(self, text: str) -> None:
        logger.error(text)
        now = self._clock()
        if self._notify is None or now - self._last_alert < self.settings.alert_cooldown_sec:
            return
        self._last_alert = now
        try:
            await self._notify(f"⚠️ {text}")
        except Exception:  # noqa: BLE001 - an alert must never break a user's request
            logger.warning("Could not send the subscription alert to admins.", exc_info=True)
