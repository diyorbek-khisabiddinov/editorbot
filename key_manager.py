"""API key rotation with per-key cooldown and safe local fallback."""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TypeVar

import httpx

logger = logging.getLogger(__name__)

T = TypeVar("T")


class RetryableKeyError(Exception):
    """Raised when an API call fails due to rate limit, quota, or transient network error."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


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

    def mark_cooldown(self, state: _KeyState, reason: str) -> None:
        state.cooldown_until = self._time_fn() + self._cooldown_sec
        state.total_failures += 1
        logger.warning(
            "API %s placed in cooldown for %ds (%s). Available keys: %d/%d",
            state.masked,
            self._cooldown_sec,
            reason,
            self.available_count(),
            len(self._states),
        )

    async def execute_with_fallback(
        self,
        operation: Callable[[str], Awaitable[T]],
        fallback: Callable[[], T],
        *,
        task_name: str = "llm_task",
    ) -> T:
        """Try available API keys in rotation; fall back locally if all keys are exhausted."""
        if not self._states:
            logger.debug("No API_KEYS configured for %s; using local fallback.", task_name)
            return fallback()

        tried_indices: set[int] = set()
        while len(tried_indices) < len(self._states):
            state = self._next_available_state()
            if state is None or state.index in tried_indices:
                break
            tried_indices.add(state.index)
            state.total_uses += 1

            try:
                result = await operation(state.key)
                logger.info("API %s succeeded for %s.", state.masked, task_name)
                return result
            except RetryableKeyError as exc:
                self.mark_cooldown(state, str(exc))
            except (httpx.TimeoutException, httpx.NetworkError, httpx.HTTPStatusError) as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                self.mark_cooldown(state, f"http/network error status={status}: {exc}")
            except Exception as exc:  # pragma: no cover - defensive guard
                self.mark_cooldown(state, f"unexpected error: {exc}")

        logger.warning(
            "All %d API key(s) exhausted or in cooldown for %s; using local fallback.",
            len(self._states),
            task_name,
        )
        return fallback()


async def polish_subtitle_lines(
    lines: list[str],
    *,
    key_manager: KeyManager,
    api_base_url: str,
    model: str,
    timeout_sec: float = 12.0,
) -> list[str]:
    """Lightly polish subtitle punctuation/casing via LLM, with safe local fallback.

    Preserves exact line count so timestamps remain 100% aligned.
    """
    if not lines:
        return lines

    def local_fallback() -> list[str]:
        return [line.strip() for line in lines]

    if not key_manager.has_keys:
        return local_fallback()

    numbered = "\n".join(f"{i + 1}. {line.strip()}" for i, line in enumerate(lines))
    prompt = (
        "Fix only obvious punctuation and capitalization in these numbered subtitle lines. "
        "Keep the exact same language, wording, and exact number of lines. "
        "Return ONLY the numbered lines in the exact format `1. ...`.\n\n"
        f"{numbered}"
    )

    async def _call_api(api_key: str) -> list[str]:
        async with httpx.AsyncClient(timeout=timeout_sec) as client:
            resp = await client.post(
                f"{api_base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model,
                    "temperature": 0.1,
                    "messages": [
                        {"role": "system", "content": "You are a concise subtitle proofreader."},
                        {"role": "user", "content": prompt},
                    ],
                },
            )

        if resp.status_code in (402, 403, 429) or resp.status_code >= 500:
            raise RetryableKeyError(f"HTTP {resp.status_code}", status_code=resp.status_code)
        resp.raise_for_status()

        data = resp.json()
        content: str = data["choices"][0]["message"]["content"]
        parsed: list[str] = []
        for raw_line in content.strip().splitlines():
            stripped = raw_line.strip()
            if not stripped:
                continue
            if ". " in stripped and stripped.split(". ", 1)[0].isdigit():
                stripped = stripped.split(". ", 1)[1].strip()
            parsed.append(stripped)

        if len(parsed) != len(lines):
            logger.info(
                "LLM returned %d lines instead of %d; keeping local subtitle text.",
                len(parsed),
                len(lines),
            )
            return local_fallback()
        return parsed

    return await key_manager.execute_with_fallback(
        _call_api,
        local_fallback,
        task_name="subtitle_polish",
    )
