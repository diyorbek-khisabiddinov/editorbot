"""AI helpers with multi-key rotation and safe local fallback.

Everything here talks to an OpenAI-compatible API (Groq by default, which offers free
`whisper-large-v3` transcription and Llama chat models). Every function degrades
gracefully: if no keys are configured, all keys are rate-limited, or the answer is
malformed, the caller gets a local fallback and the video is still produced.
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

import httpx

logger = logging.getLogger(__name__)

T = TypeVar("T")


class RetryableKeyError(Exception):
    """Rate limit, quota, or transient server error: try the next key."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class PermanentApiError(Exception):
    """The request itself is bad (4xx other than auth/quota): other keys will not help."""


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
            state.masked, self._cooldown_sec, reason, self.available_count(), len(self._states),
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
            except PermanentApiError as exc:
                logger.warning("API request for %s rejected (%s); using local fallback.", task_name, exc)
                return fallback()
            except RetryableKeyError as exc:
                self.mark_cooldown(state, str(exc))
            except (httpx.TimeoutException, httpx.NetworkError, httpx.HTTPStatusError) as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                self.mark_cooldown(state, f"http/network error status={status}: {exc}")
            except Exception as exc:  # pragma: no cover - defensive guard
                self.mark_cooldown(state, f"unexpected error: {exc}")

        logger.warning(
            "All %d API key(s) exhausted or in cooldown for %s; using local fallback.",
            len(self._states), task_name,
        )
        return fallback()


# ---------------------------------------------------------------------------
# Low level HTTP
# ---------------------------------------------------------------------------


def _raise_for_api_status(resp: httpx.Response) -> None:
    if resp.status_code in (401, 402, 403, 429) or resp.status_code >= 500:
        raise RetryableKeyError(f"HTTP {resp.status_code}", status_code=resp.status_code)
    if resp.status_code >= 400:
        raise PermanentApiError(f"HTTP {resp.status_code}: {resp.text[:200]}")


@dataclass(frozen=True)
class AiConfig:
    key_manager: KeyManager
    api_base_url: str
    model: str
    timeout_sec: float = 20.0
    transcribe_model: str = "whisper-large-v3"


async def _chat_json(cfg: AiConfig, system: str, user: str, *, task_name: str) -> dict[str, Any] | None:
    """One JSON-mode chat completion with key rotation; None on any failure."""

    async def call(api_key: str) -> dict[str, Any] | None:
        async with httpx.AsyncClient(timeout=cfg.timeout_sec) as client:
            resp = await client.post(
                f"{cfg.api_base_url}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json={
                    "model": cfg.model,
                    "temperature": 0.1,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ],
                },
            )
        _raise_for_api_status(resp)
        content: str = resp.json()["choices"][0]["message"]["content"]
        return _parse_json_loose(content)

    return await cfg.key_manager.execute_with_fallback(call, lambda: None, task_name=task_name)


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


_LANG_NAMES = {
    "uz": "Uzbek (Latin script, o' g' with apostrophe)",
    "ru": "Russian",
    "en": "English",
}
_LANG_CODES = {"uzbek": "uz", "russian": "ru", "english": "en"}


def _lang_name(code: str | None) -> str:
    return _LANG_NAMES.get(code or "", "the same language as the transcript")


# ---------------------------------------------------------------------------
# 1. Cloud transcription (whisper-large-v3) with word timestamps
# ---------------------------------------------------------------------------


async def transcribe_via_api(
    audio_path: Path,
    *,
    language: str | None,
    prompt: str | None,
    cfg: AiConfig,
) -> dict[str, Any] | None:
    """Return a verbose_json transcript (segments + words) or None to use local Whisper."""
    if not cfg.key_manager.has_keys:
        return None
    audio_bytes = audio_path.read_bytes()

    async def call(api_key: str) -> dict[str, Any] | None:
        data: dict[str, Any] = {
            "model": cfg.transcribe_model,
            "response_format": "verbose_json",
            "temperature": "0",
            "timestamp_granularities[]": ["word", "segment"],
        }
        if language:
            data["language"] = language
        if prompt:
            data["prompt"] = prompt
        async with httpx.AsyncClient(timeout=max(60.0, cfg.timeout_sec * 4)) as client:
            resp = await client.post(
                f"{cfg.api_base_url}/audio/transcriptions",
                headers={"Authorization": f"Bearer {api_key}"},
                data=data,
                files={"file": (audio_path.name, audio_bytes, "audio/wav")},
            )
        _raise_for_api_status(resp)
        payload = resp.json()
        if not isinstance(payload, dict) or not payload.get("words"):
            return None
        lang = str(payload.get("language") or "").strip().lower()
        payload["language"] = _LANG_CODES.get(lang, lang[:2] if len(lang) == 2 else lang or None)
        return payload

    return await cfg.key_manager.execute_with_fallback(call, lambda: None, task_name="transcribe")


# ---------------------------------------------------------------------------
# 2. Semantic cut: drop retakes, false starts and off-script talk
# ---------------------------------------------------------------------------

_SEMANTIC_SYSTEM = (
    "You are a senior short-form video editor (Reels/TikTok/Shorts). You receive the "
    "numbered sentences of a talking-head recording and decide which ones must be CUT so "
    "the final video is tight and makes sense. Return strict JSON."
)

_SEMANTIC_RULES = """Cut a sentence ONLY if it is one of these:
1. RETAKE: the speaker says the same idea again. Keep the LAST complete, fluent version; cut the earlier attempt(s).
2. FALSE START: an abandoned or broken sentence that the speaker restarts or never finishes.
3. OFF-SCRIPT: talk not meant for the audience ("is it recording?", "let me start again", "wait", "kechirasiz, qaytadan", "давай заново", "ещё раз").
4. EMPTY: a sentence that is only filler sounds ("eee", "mmm", "uh", "nu").

Never cut a sentence that carries unique meaning. Never rewrite anything. When unsure, KEEP.
Answer as JSON: {"cut": [ids], "why": {"id": "short reason"}}"""


async def plan_semantic_cuts(
    sentences: list[str],
    *,
    language: str | None,
    cfg: AiConfig,
) -> set[int] | None:
    """Return indices (0-based) of sentences to remove, or None if the AI is unavailable."""
    if not cfg.key_manager.has_keys or len(sentences) < 2:
        return None
    numbered = "\n".join(f"[{i + 1}] {s}" for i, s in enumerate(sentences))
    user = f"Language: {_lang_name(language)}\n\n{_SEMANTIC_RULES}\n\nTranscript:\n{numbered}"
    data = await _chat_json(cfg, _SEMANTIC_SYSTEM, user, task_name="semantic_cut")
    if data is None:
        return None
    raw = data.get("cut", [])
    if not isinstance(raw, list):
        return None
    cut: set[int] = set()
    for item in raw:
        try:
            idx = int(item) - 1
        except (TypeError, ValueError):
            continue
        if 0 <= idx < len(sentences):
            cut.add(idx)
    why = data.get("why")
    if cut:
        logger.info("Semantic cut removes %d/%d sentences: %s", len(cut), len(sentences), why)
    return cut


# ---------------------------------------------------------------------------
# 3. Subtitle correction (words, spelling, punctuation) without breaking timing
# ---------------------------------------------------------------------------

_CORRECT_SYSTEM = (
    "You are a meticulous subtitle editor. You fix speech-recognition mistakes in "
    "subtitle lines while keeping them faithful to what was said. Return strict JSON."
)


async def correct_subtitle_lines(
    lines: list[str],
    *,
    language: str | None,
    cfg: AiConfig,
) -> list[str]:
    """Fix misheard words, spelling and punctuation. Same number of lines guaranteed."""
    if not lines or not cfg.key_manager.has_keys:
        return list(lines)
    numbered = "\n".join(f"{i + 1}. {line}" for i, line in enumerate(lines))
    user = (
        f"Language: {_lang_name(language)}.\n"
        "These subtitle lines come from automatic speech recognition, in order. Using the "
        "whole context, fix: misrecognised words, spelling, wrong script (Uzbek must be "
        "Latin), capitalisation and punctuation. Do NOT paraphrase, translate, shorten or "
        "merge lines; keep each line's words in the same order and roughly the same count. "
        "Keep numbers as digits.\n"
        f'Return JSON: {{"lines": ["line 1", "line 2", ...]}} with exactly {len(lines)} items.\n\n'
        f"{numbered}"
    )
    data = await _chat_json(cfg, _CORRECT_SYSTEM, user, task_name="subtitle_correct")
    if not data:
        return list(lines)
    out = data.get("lines")
    if not isinstance(out, list) or len(out) != len(lines):
        logger.info("Subtitle correction returned wrong line count; keeping original text.")
        return list(lines)
    result: list[str] = []
    for orig, new in zip(lines, out):
        new_s = str(new).strip()
        # Guard against hallucinated rewrites: a corrected line must stay close in length.
        if not new_s or len(new_s) > len(orig) * 1.6 + 8 or len(new_s) < len(orig) * 0.5 - 4:
            result.append(orig)
        else:
            result.append(new_s)
    return result


async def polish_subtitle_lines(
    lines: list[str],
    *,
    key_manager: KeyManager,
    api_base_url: str,
    model: str,
    timeout_sec: float = 12.0,
    language: str | None = None,
) -> list[str]:
    """Backward compatible wrapper around :func:`correct_subtitle_lines`."""
    cfg = AiConfig(key_manager=key_manager, api_base_url=api_base_url, model=model, timeout_sec=timeout_sec)
    return await correct_subtitle_lines(lines, language=language, cfg=cfg)


# ---------------------------------------------------------------------------
# 4. Hook title + ready-to-post caption
# ---------------------------------------------------------------------------

_HOOK_SYSTEM = (
    "You are a social media copywriter for Instagram Reels and Telegram. You write "
    "short, honest hooks (no clickbait lies) in the speaker's language. Return strict JSON."
)


async def generate_hook(
    transcript: str,
    *,
    language: str | None,
    key_manager: KeyManager | None = None,
    api_base_url: str = "",
    model: str = "",
    timeout_sec: float = 15.0,
    cfg: AiConfig | None = None,
) -> tuple[str, str] | None:
    """Return (on-screen title, post caption with hashtags) or None."""
    if cfg is None:
        if key_manager is None:
            return None
        cfg = AiConfig(key_manager=key_manager, api_base_url=api_base_url, model=model, timeout_sec=timeout_sec)
    if not cfg.key_manager.has_keys or not transcript.strip():
        return None
    user = (
        f"Language: {_lang_name(language)}.\n"
        "From this video transcript write:\n"
        '- "title": an on-screen hook, max 6 words, no emoji, no quotes, no hashtags;\n'
        '- "caption": a post caption of 1-3 short sentences + 4-6 relevant hashtags.\n'
        'Return JSON: {"title": "...", "caption": "..."}\n\n'
        f"Transcript:\n{transcript[:4000]}"
    )
    data = await _chat_json(cfg, _HOOK_SYSTEM, user, task_name="hook")
    if not data:
        return None
    title = str(data.get("title") or "").strip().strip('"«»').strip()
    caption = str(data.get("caption") or "").strip()
    if not title or len(title) > 60:
        return None
    return title, caption
