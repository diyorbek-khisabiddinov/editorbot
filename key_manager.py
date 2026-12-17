"""API key rotation and the error types shared by the AI layer.

`KeyManager` rotates the keys of ONE provider: a key that hits a rate limit, quota or a
transient error cools down and the next key is tried. Choosing between providers and
models (fallback chains, retired models) is done one level up, in `ai_router.py`.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar


logger = logging.getLogger(__name__)

T = TypeVar("T")


class RetryableKeyError(Exception):
    """Rate limit, quota, or transient server error: try the next key."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class PermanentApiError(Exception):
    """The request itself is bad (4xx other than auth/quota): other keys will not help."""


class ModelUnavailableError(PermanentApiError):
    """The model does not exist (anymore) on this provider: retired, renamed or never there."""


class JsonModeUnsupportedError(PermanentApiError):
    """The model rejected `response_format`; the same request can be retried without it."""


class ParamUnsupportedError(PermanentApiError):
    """The model rejected one request field (e.g. `temperature`, `max_tokens`, a reasoning flag).

    The router drops or renames that field and retries the same model.
    """


class KeysExhaustedError(Exception):
    """Every key of a provider failed with a retryable error or is cooling down."""


@dataclass
class _KeyState:
    key: str
    index: int
    cooldown_until: float = 0.0
    total_uses: int = 0
    total_failures: int = 0

    @property
    def masked(self) -> str:
        tail = self.key[-4:] if len(self.key) >= 4 else "****"
        return f"key#{self.index + 1}(...{tail})"


class KeyManager:
    """Rotates across multiple API keys on 429/quota/network errors with per-key cooldown."""

    def __init__(
        self,
        api_keys: list[str],
        *,
        cooldown_sec: int = 120,
        time_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        cleaned = [k.strip() for k in api_keys if k and k.strip()]
        self._states = [_KeyState(key=k, index=i) for i, k in enumerate(cleaned)]
        self._cooldown_sec = max(1, cooldown_sec)
        self._time_fn = time_fn
        self._cursor = 0

    @property
    def has_keys(self) -> bool:
        return len(self._states) > 0

    def describe_keys(self) -> str:
        """Each key as `key#1(...abcd, 56 belgi)`: only the last 4 characters, never the key."""
        return ", ".join(f"{st.masked[:-1]}, {len(st.key)} belgi)" for st in self._states)

    def available_count(self) -> int:
        now = self._time_fn()
        return sum(1 for state in self._states if state.cooldown_until <= now)

    def _next_available_state(self) -> _KeyState | None:
        if not self._states:
            return None
        now = self._time_fn()
        n = len(self._states)
        for offset in range(n):
            idx = (self._cursor + offset) % n
            state = self._states[idx]
            if state.cooldown_until <= now:
                self._cursor = (idx + 1) % n
                return state
        return None

    def reset_cooldowns(self) -> None:
        """Make every key usable again (after waiting out a short rate limit).

        Keys the service refused stay parked: waiting does not make a dead key work."""
        short_until = self._time_fn() + self._cooldown_sec
        for state in self._states:
            if state.cooldown_until <= short_until:
                state.cooldown_until = 0.0

    # A key the service refused (401/403) is not tried again for this long: a dead key would
    # otherwise cost every request a failed try first. It comes back after that, in case the
    # refusal was a passing hiccup on the service's side.
    REJECTED_COOLDOWN_SEC = 1800

    def mark_cooldown(self, state: _KeyState, reason: str, *, rejected: bool = False) -> None:
        seconds = max(self._cooldown_sec, self.REJECTED_COOLDOWN_SEC) if rejected else self._cooldown_sec
        state.cooldown_until = self._time_fn() + seconds
        state.total_failures += 1
        logger.warning(
            "API %s placed in cooldown for %ds (%s). Available keys: %d/%d",
            state.masked, seconds, reason, self.available_count(), len(self._states),
        )

    async def run(self, operation: Callable[[str], Awaitable[T]], *, task_name: str = "llm_task") -> T:
        """Try available keys in rotation.

        Raises `PermanentApiError` (and subclasses) at once, since other keys will not help,
        and `KeysExhaustedError` when every key failed or is cooling down.
        """
        if not self._states:
            raise KeysExhaustedError("no keys configured")
        tried_indices: set[int] = set()
        last_error = "all keys cooling down"
        while len(tried_indices) < len(self._states):
            state = self._next_available_state()
            if state is None or state.index in tried_indices:
                break
            tried_indices.add(state.index)
            state.total_uses += 1
            try:
                result = await operation(state.key)
                logger.debug("API %s succeeded for %s.", state.masked, task_name)
                return result
            except PermanentApiError:
                raise
            except RetryableKeyError as exc:
                last_error = str(exc)
                self.mark_cooldown(state, last_error, rejected=exc.status_code in (401, 403))
            except Exception as exc:  # network errors, timeouts, unexpected payloads
                last_error = f"{type(exc).__name__}: {exc}"
                self.mark_cooldown(state, last_error)
        raise KeysExhaustedError(last_error)

    async def execute_with_fallback(
        self,
        operation: Callable[[str], Awaitable[T]],
        fallback: Callable[[], T],
        *,
        task_name: str = "llm_task",
    ) -> T:
        """Like `run`, but returns `fallback()` instead of raising."""
        try:
            return await self.run(operation, task_name=task_name)
        except PermanentApiError as exc:
            logger.warning("API request for %s rejected (%s); using local fallback.", task_name, exc)
        except KeysExhaustedError as exc:
            logger.warning("All API key(s) failed for %s (%s); using local fallback.", task_name, exc)
        return fallback()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _parse_json_loose(content: str) -> dict[str, Any] | None:
    content = content.strip()
    if content.startswith("```"):
        content = re.sub(r"^```(?:json)?|```$", "", content, flags=re.MULTILINE).strip()
    try:
        data = json.loads(content)
    except ValueError:
        match = re.search(r"\{.*\}", content, flags=re.DOTALL)
        if not match:
            return None
        try:
            data = json.loads(match.group(0))
        except ValueError:
            return None
    return data if isinstance(data, dict) else None
