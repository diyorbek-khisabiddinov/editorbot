"""Who counts as an admin: numeric ADMIN_IDS plus ADMIN_USERNAMES tied to one account.

A Telegram username can be dropped and taken by someone else, so a username only works
for the first account that writes to the bot with it. That account's numeric id is stored
(`admin_usernames` table) and stays an admin even if it later changes its username.
To give the role to another account, remove the username from ADMIN_USERNAMES.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterable

logger = logging.getLogger(__name__)


def normalize_username(name: str | None) -> str:
    return (name or "").strip().lstrip("@").lower()


async def has_unlimited_edits(db, admin_ids: set[int], user) -> bool:  # type: ignore[no-untyped-def]
    """The bot's owner edits without limits. Uses the existing account binding if the Telegram
    username has changed hands."""
    matches_name = normalize_username(getattr(user, "username", None)) == "khissab"
    if not matches_name and user.id not in admin_ids:
        return False
    owner = (await db.get_pinned_admins()).get("khissab")
    return user.id == owner if owner is not None else matches_name


class AdminRegistry:
    """Keeps `ids` (a set shared with the rest of the bot) up to date as admins show up."""

    def __init__(
        self,
        ids: set[int],
        usernames: Iterable[str],
        pin: Callable[[str, int], Awaitable[int]],
        pinned: dict[str, int] | None = None,
    ) -> None:
        self.ids = ids  # the same set object as settings.admin_ids, so every check sees new admins
        self.usernames = frozenset(u for u in (normalize_username(n) for n in usernames) if u)
        self._pin = pin
        self._pinned = {k: v for k, v in (pinned or {}).items() if k in self.usernames}
        self.ids.update(self._pinned.values())

    async def check(self, user_id: int, username: str | None) -> bool:
        """True if this user is an admin; ties a configured username to its first account."""
        if user_id in self.ids:
            return True
        name = normalize_username(username)
        if not name or name not in self.usernames:
            return False
        owner = self._pinned.get(name)
        if owner is None:
            owner = await self._pin(name, user_id)
            self._pinned[name] = owner
            if owner == user_id:
                logger.info("Admin @%s is user id %d (now pinned).", name, user_id)
        if owner == user_id:
            self.ids.add(user_id)
            return True
        logger.warning("User %d uses admin username @%s, but it belongs to user %d; not an admin.",
                       user_id, name, owner)
        return False
