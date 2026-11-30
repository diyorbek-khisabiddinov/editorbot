"""API key rotation with per-key cooldown and safe local fallback."""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

import httpx

logger = logging.getLogger(__name__)

T = TypeVar("T")


@dataclass(frozen=True)
class KeyRoute:
    """Resolved API endpoint and default models for a given API key."""

    provider: str
    base_url: str
    chat_model: str
    whisper_model: str | None = None
    extra_payload: dict[str, Any] = field(default_factory=dict)


_PROVIDER_PREFIX_ROUTES: tuple[tuple[str, KeyRoute], ...] = (
    (
        "gsk_",
        KeyRoute(
            provider="groq",
            base_url="https://api.groq.com/openai/v1",
            chat_model="llama-3.3-70b-versatile",
            whisper_model="whisper-large-v3-turbo",
        ),
    ),
    (
        "AIza",
        KeyRoute(
            provider="gemini",
            base_url="https://generativelanguage.googleapis.com/v1beta/openai",
            chat_model="gemini-3.5-flash-lite",
            whisper_model=None,
        ),
    ),
    (
        "AQ.",
        KeyRoute(
            provider="gemini",
            base_url="https://generativelanguage.googleapis.com/v1beta/openai",
            chat_model="gemini-3.5-flash-lite",
            whisper_model=None,
        ),
    ),
    (
        "sk-or-",
        KeyRoute(
            provider="openrouter",
            base_url="https://openrouter.ai/api/v1",
            chat_model="openrouter/free",
            whisper_model=None,
        ),
    ),
    (
        "sk-",
        KeyRoute(
            provider="openai",
            base_url="https://api.openai.com/v1",
            chat_model="gpt-4o-mini",
            whisper_model="whisper-1",
        ),
    ),
)


_PROBE_CANDIDATES: tuple[KeyRoute, ...] = (
    KeyRoute(
        provider="mistral",
        base_url="https://api.mistral.ai/v1",
        chat_model="mistral-small-latest",
        whisper_model=None,
    ),
    KeyRoute(
        provider="groq",
        base_url="https://api.groq.com/openai/v1",
        chat_model="llama-3.3-70b-versatile",
        whisper_model="whisper-large-v3-turbo",
    ),
    KeyRoute(
        provider="cerebras",
        base_url="https://api.cerebras.ai/v1",
        chat_model="llama3.1-8b",
        whisper_model=None,
    ),
    KeyRoute(
        provider="deepseek",
        base_url="https://api.deepseek.com/v1",
        chat_model="deepseek-chat",
        whisper_model=None,
    ),
    KeyRoute(
        provider="openai",
        base_url="https://api.openai.com/v1",
        chat_model="gpt-4o-mini",
        whisper_model="whisper-1",
    ),
)


def resolve_key_route(
    api_key: str,
    *,
    default_base_url: str,
    default_chat_model: str,
    default_whisper_model: str | None = None,
    overrides: dict[str, KeyRoute] | None = None,
) -> KeyRoute:
    """Detect provider endpoint & model from key prefix or probed cache."""
    if overrides and api_key in overrides:
        return overrides[api_key]
    for prefix, route in _PROVIDER_PREFIX_ROUTES:
        if api_key.startswith(prefix):
            return route
    return KeyRoute(
        provider="custom",
        base_url=default_base_url.rstrip("/"),
        chat_model=default_chat_model,
        whisper_model=default_whisper_model,
    )


class RetryableKeyError(Exception):
    """Raised when an API call fails due to rate limit, quota, or transient network error."""

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        cooldown_sec: int | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.cooldown_sec = cooldown_sec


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
        self.resolved_routes: dict[str, KeyRoute] = {}

    async def probe_unknown_keys(
        self,
        *,
        default_base_url: str,
        default_chat_model: str,
        default_whisper_model: str | None = None,
    ) -> None:
        """Zero-token startup probe to detect provider routes for prefix-less keys (e.g. Mistral)."""
        unknown_states = [
            st
            for st in self._states
            if resolve_key_route(
                st.key,
                default_base_url=default_base_url,
                default_chat_model=default_chat_model,
                default_whisper_model=default_whisper_model,
                overrides=self.resolved_routes,
            ).provider
            == "custom"
        ]
        if not unknown_states:
            return

        async with httpx.AsyncClient(timeout=6.0) as client:
            for st in unknown_states:
                for candidate in _PROBE_CANDIDATES:
                    try:
                        resp = await client.get(
                            f"{candidate.base_url}/models",
                            headers={"Authorization": f"Bearer {st.key}"},
                        )
                        if resp.status_code == 200:
                            self.resolved_routes[st.key] = candidate
                            logger.info(
                                "Auto-detected provider=%s (%s) for %s.",
                                candidate.provider,
                                candidate.chat_model,
                                st.masked,
                            )
                            break
                    except Exception:
                        continue

    @property
    def has_keys(self) -> bool:
        return len(self._states) > 0

    @property
    def total_count(self) -> int:
        return len(self._states)

    def available_count(self) -> int:
        now = self._time_fn()
        return sum(1 for state in self._states if state.cooldown_until <= now)

    def _next_available_state(
        self,
        *,
        predicate: Callable[[str], bool] | None = None,
        tried_indices: set[int] | None = None,
    ) -> _KeyState | None:
        if not self._states:
            return None
        now = self._time_fn()
        n = len(self._states)
        for offset in range(n):
            idx = (self._cursor + offset) % n
            state = self._states[idx]
            if tried_indices is not None and state.index in tried_indices:
                continue
            if state.cooldown_until <= now and (predicate is None or predicate(state.key)):
                self._cursor = (idx + 1) % n
                return state
        return None

    def mark_cooldown(
        self,
        state: _KeyState,
        reason: str,
        *,
        cooldown_sec: int | None = None,
    ) -> None:
        effective_cooldown = max(self._cooldown_sec, cooldown_sec or self._cooldown_sec)
        state.cooldown_until = self._time_fn() + effective_cooldown
        state.total_failures += 1
        logger.warning(
            "API %s placed in cooldown for %ds (%s). Available keys: %d/%d",
            state.masked,
            effective_cooldown,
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
        key_filter: Callable[[str], bool] | None = None,
    ) -> T:
        """Try available API keys in rotation; fall back locally if all keys are exhausted."""
        if not self._states:
            logger.debug("No API_KEYS configured for %s; using local fallback.", task_name)
            return fallback()

        tried_indices: set[int] = set()
        while len(tried_indices) < len(self._states):
            state = self._next_available_state(predicate=key_filter, tried_indices=tried_indices)
            if state is None:
                break
            tried_indices.add(state.index)
            state.total_uses += 1

            try:
                result = await operation(state.key)
                logger.info("API %s succeeded for %s.", state.masked, task_name)
                return result
            except RetryableKeyError as exc:
                self.mark_cooldown(state, str(exc), cooldown_sec=exc.cooldown_sec)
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


def _parse_retry_after(resp: httpx.Response) -> int | None:
    raw = resp.headers.get("retry-after")
    if not raw:
        return None
    try:
        return max(1, int(float(raw.strip())))
    except ValueError:
        return None


def _raise_for_retryable_status(resp: httpx.Response) -> None:
    """Raise `RetryableKeyError` for rate limits, quota exhaustion, auth failure, or 5xx."""
    if resp.status_code in (401, 402):
        raise RetryableKeyError(
            f"HTTP {resp.status_code}",
            status_code=resp.status_code,
            cooldown_sec=3600,
        )
    if resp.status_code in (403, 429) or resp.status_code >= 500:
        retry_after = _parse_retry_after(resp) if resp.status_code == 429 else None
        raise RetryableKeyError(
            f"HTTP {resp.status_code}",
            status_code=resp.status_code,
            cooldown_sec=retry_after,
        )
    resp.raise_for_status()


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
        route = resolve_key_route(
            api_key,
            default_base_url=api_base_url,
            default_chat_model=model,
            overrides=key_manager.resolved_routes,
        )
        async with httpx.AsyncClient(timeout=timeout_sec) as client:
            resp = await client.post(
                f"{route.base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": route.chat_model,
                    "temperature": 0.1,
                    "messages": [
                        {"role": "system", "content": "You are a concise subtitle proofreader."},
                        {"role": "user", "content": prompt},
                    ],
                },
            )

        _raise_for_retryable_status(resp)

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


async def transcribe_audio_via_api(
    audio_path: Path,
    *,
    key_manager: KeyManager,
    api_base_url: str,
    model: str,
    language: str | None = None,
    timeout_sec: float = 30.0,
) -> dict[str, Any] | None:
    """Transcribe `audio_path` using an OpenAI/Groq-compatible `/audio/transcriptions` endpoint.

    Returns the parsed `verbose_json` payload, or `None` when keys are unavailable/exhausted
    or the configured provider does not host `/audio/transcriptions`.
    """
    if not key_manager.has_keys:
        return None

    audio_bytes = audio_path.read_bytes()

    def _supports_whisper(api_key: str) -> bool:
        route = resolve_key_route(
            api_key,
            default_base_url=api_base_url,
            default_chat_model=model,
            default_whisper_model=model,
            overrides=key_manager.resolved_routes,
        )
        return route.whisper_model is not None

    async def _call_api(api_key: str) -> dict[str, Any] | None:
        route = resolve_key_route(
            api_key,
            default_base_url=api_base_url,
            default_chat_model=model,
            default_whisper_model=model,
            overrides=key_manager.resolved_routes,
        )
        form_data: dict[str, str] = {
            "model": route.whisper_model or model,
            "response_format": "verbose_json",
            "timestamp_granularities[]": "word",
        }
        if language:
            form_data["language"] = language

        async with httpx.AsyncClient(timeout=timeout_sec) as client:
            resp = await client.post(
                f"{route.base_url}/audio/transcriptions",
                headers={"Authorization": f"Bearer {api_key}"},
                data=form_data,
                files={"file": (audio_path.name, audio_bytes, "audio/wav")},
            )

        if resp.status_code == 404:
            logger.info("Provider %s does not expose /audio/transcriptions; using local Whisper.", route.base_url)
            return None
        _raise_for_retryable_status(resp)
        payload = resp.json()
        return payload if isinstance(payload, dict) else None

    return await key_manager.execute_with_fallback(
        _call_api,
        lambda: None,
        task_name="audio_transcription",
        key_filter=_supports_whisper,
    )


async def generate_video_caption(
    transcript_text: str,
    *,
    style_title: str,
    key_manager: KeyManager,
    api_base_url: str,
    model: str,
    timeout_sec: float = 12.0,
) -> str | None:
    """Generate a concise hook + hashtags for the edited video, or `None` on fallback."""
    cleaned = transcript_text.strip()
    if not cleaned or not key_manager.has_keys:
        return None

    prompt = (
        f"Style: {style_title}\n"
        "Based on this short video transcript, write a concise social media caption in the SAME language "
        "as the transcript:\n"
        "- Line 1: 1 catchy hook/title (max 10 words)\n"
        "- Line 2: 3-5 relevant hashtags\n"
        "Return ONLY those 2 lines with no extra explanation.\n\n"
        f"Transcript:\n{cleaned[:1500]}"
    )

    async def _call_api(api_key: str) -> str | None:
        route = resolve_key_route(
            api_key,
            default_base_url=api_base_url,
            default_chat_model=model,
            overrides=key_manager.resolved_routes,
        )
        async with httpx.AsyncClient(timeout=timeout_sec) as client:
            resp = await client.post(
                f"{route.base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": route.chat_model,
                    "temperature": 0.4,
                    "max_tokens": 220,
                    "messages": [
                        {"role": "system", "content": "You write crisp Reels/Stories hooks and hashtags."},
                        {"role": "user", "content": prompt},
                    ],
                },
            )

        _raise_for_retryable_status(resp)
        data = resp.json()
        content = str(data["choices"][0]["message"]["content"]).strip()
        return content[:500] if content else None

    return await key_manager.execute_with_fallback(
        _call_api,
        lambda: None,
        task_name="video_caption",
    )


def _clean_subtitle_line(text: str) -> str:
    """Zero-token local whitespace and punctuation cleanup for a subtitle line."""
    collapsed = " ".join(text.split())
    return re.sub(r"\s+([,.!?;:])", r"\1", collapsed).strip()


def _parse_numbered_line(raw_line: str) -> str:
    stripped = raw_line.strip()
    match = re.match(r"^\d+\s*[|.:)]\s*(.+)$", stripped)
    return match.group(1).strip() if match else stripped


_FILLER_ONLY_RE = re.compile(
    r"^(?:[euoaаэуо]+h*m*|um+|uh+|er+|ah+|eh+|hm+|mm+|mhm|"
    r"ээ+|аа+|мм+|хм+|ну+|эм+|эээ+|типа|короче|блин|ой|"
    r"haligi|anaqa|xo['’`]?sh|nimaydi|voy|eee+|aaa+|ooo+|"
    r"yo['’`]?q\s+yo['’`]?q|yo['’`]?q\s+to['’`]?xtang?|bir\s+sekund|bir\s+oz\s+kuting|"
    r"boshidan(?:\s+boshlaymiz)?|qaytadan(?:\s+boshlaymiz)?|yana\s+bir\s+marta|"
    r"start\s+over|hold\s+on|wait\s+a\s+second|one\s+more\s+time|let\s+me\s+redo|"
    r"давай\s+заново|стоп\s+стоп|подожди(?:те)?|ещ[её]\s+раз|сначала)[.,!?…]*$",
    re.IGNORECASE,
)


def is_filler_text(text: str) -> bool:
    """Return True when `text` is purely a hesitation filler or camera-setup command."""
    cleaned = _clean_subtitle_line(text)
    return bool(cleaned and _FILLER_ONLY_RE.match(cleaned))


def _normalize_words_for_match(text: str) -> list[str]:
    return [tok for tok in re.findall(r"[\w']+", text.lower()) if tok]


@dataclass(frozen=True)
class SmartTranscriptResult:
    """Combined AI decision: which chunk indices to cut, polished lines, and video caption."""

    drop_indices: set[int]
    polished_by_index: dict[int, str]
    caption: str | None = None


def _find_obvious_filler_indices(chunks: list[str]) -> set[int]:
    """Zero-token local fallback: detect standalone fillers and immediate false-start prefixes."""
    drops: set[int] = set()
    norm_chunks = [_normalize_words_for_match(c) for c in chunks]

    for idx, text in enumerate(chunks):
        if is_filler_text(text):
            drops.add(idx)
            continue

        # False-start prefix check: short chunk whose words immediately repeat at start of next chunk
        cur_words = norm_chunks[idx]
        if 1 <= len(cur_words) <= 4 and idx + 1 < len(chunks):
            next_words = norm_chunks[idx + 1]
            if len(next_words) > len(cur_words) and next_words[: len(cur_words)] == cur_words:
                drops.add(idx)

    if len(drops) >= len(chunks):
        return set()
    return drops


def _strip_code_fences(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return stripped


async def smart_edit_transcript(
    chunks: list[str],
    *,
    key_manager: KeyManager,
    api_base_url: str,
    model: str,
    timeout_sec: float = 12.0,
    durations_sec: list[float] | None = None,
) -> SmartTranscriptResult:
    """In ONE compact LLM call: detect unnecessary chunks to cut, polish kept text, and write caption.

    Unnecessary chunks include filler sounds, false starts, stutters, repeated retakes,
    and off-camera start/end chatter. Falls back safely to zero-token local cleanup.
    """
    cleaned_chunks = [_clean_subtitle_line(c) for c in chunks]
    if not cleaned_chunks:
        return SmartTranscriptResult(drop_indices=set(), polished_by_index={}, caption=None)

    local_drops = _find_obvious_filler_indices(cleaned_chunks)
    local_polished = {i: text for i, text in enumerate(cleaned_chunks) if i not in local_drops}
    total_words = sum(len(c.split()) for c in cleaned_chunks)

    if total_words < 2 or not key_manager.has_keys:
        return SmartTranscriptResult(
            drop_indices=local_drops,
            polished_by_index=local_polished,
            caption=None,
        )

    if durations_sec and len(durations_sec) == len(cleaned_chunks):
        numbered = "\n".join(
            f"{i}|{durations_sec[i]:.1f}s|{text}" for i, text in enumerate(cleaned_chunks)
        )
    else:
        numbered = "\n".join(f"{i}|{text}" for i, text in enumerate(cleaned_chunks))

    prompt = (
        "You are an expert short-form video editor (TikTok/Reels/Shorts).\n"
        "Analyze these sequential transcript chunks (`id|duration|text`) and:\n"
        "1) DROP chunks that hurt pacing or quality:\n"
        "   • Pure fillers/hesitations: 'um', 'uh', 'eee', 'aaa', 'mmm', 'hmm', 'haligi', 'anaqa', 'xo\\'sh', 'типа', 'короче', 'ну'\n"
        "   • Off-camera/setup chatter: 'cut', 'stop', 'wait', 'start over', 'one more time', 'hold on',\n"
        "     'toxtang', 'boshidan', 'qaytadan', 'ochir', 'yoq yoq', 'bir sekund', 'bir oz kuting', 'tayyor', 'заново', 'подожди', 'стоп'\n"
        "   • False starts & stutters: incomplete/aborted phrases immediately restarted in the next chunk\n"
        "   • Repeated retakes: if the speaker says a sentence/idea multiple times, DROP all earlier/flawed takes and KEEP only the cleanest final take\n"
        "   KEEP every unique, meaningful sentence so the story stays complete.\n"
        "2) Polish KEPT chunks: fix ASR typos, punctuation & casing in the SAME language (Uzbek/Russian/English).\n"
        "   Also remove stray inline hesitation sounds (like 'ee', 'um', 'haligi') inside a kept chunk, while keeping the rest of the wording and word order intact so timestamps stay aligned.\n"
        "   Do NOT translate. Do NOT summarize. Do NOT merge or reorder chunk IDs.\n"
        "3) After === write exactly 2 lines:\n"
        "   Line 1: 1 catchy hook/title (<=8 words, same language as transcript)\n"
        "   Line 2: 3 relevant hashtags (same language)\n\n"
        "RESPONSE FORMAT (no markdown fences, follow exactly):\n"
        "DROP: <comma-separated chunk ids to cut, or 'none'>\n"
        "<id>|<polished text of kept chunk>\n"
        "===\n"
        "<hook title>\n"
        "<#tag1 #tag2 #tag3>\n\n"
        f"{numbered}"
    )
    est_tokens = min(2400, max(600, sum(len(c) for c in cleaned_chunks) + 500))

    async def _call_api(api_key: str) -> SmartTranscriptResult:
        route = resolve_key_route(
            api_key,
            default_base_url=api_base_url,
            default_chat_model=model,
            overrides=key_manager.resolved_routes,
        )
        payload: dict[str, Any] = {
            "model": route.chat_model,
            "temperature": 0.12,
            "max_tokens": est_tokens,
            "messages": [
                {"role": "system", "content": "Expert short-form video transcript editor & copywriter."},
                {"role": "user", "content": prompt},
            ],
            **route.extra_payload,
        }
        async with httpx.AsyncClient(timeout=timeout_sec) as client:
            resp = await client.post(
                f"{route.base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )

        _raise_for_retryable_status(resp)
        data = resp.json()
        raw_content = data["choices"][0]["message"].get("content")
        content = _strip_code_fences(str(raw_content or ""))

        if "===" in content:
            main_block, cap_block = content.split("===", 1)
        else:
            main_block, cap_block = content, ""

        drops: set[int] = set()
        polished: dict[int, str] = {}
        valid_ids = set(range(len(cleaned_chunks)))

        for row in main_block.splitlines():
            stripped = row.strip()
            if not stripped:
                continue
            if stripped.upper().startswith("DROP:"):
                raw_ids = stripped.split(":", 1)[1].strip()
                if raw_ids.lower() not in {"none", "yo'q", "yoq", "-", ""}:
                    for token in re.findall(r"\d+", raw_ids):
                        idx = int(token)
                        if idx in valid_ids:
                            drops.add(idx)
                continue
            m = re.match(r"^(\d+)\s*[|.:)]\s*(?:\d+(?:\.\d+)?s\s*\|\s*)?(.+)$", stripped)
            if m:
                idx = int(m.group(1))
                if idx in valid_ids:
                    polished[idx] = _clean_subtitle_line(m.group(2))

        # Safety guard: prevent accidental wipeout while still allowing multi-retake cleanup
        kept_ids = [idx for idx in range(len(cleaned_chunks)) if idx not in drops]
        kept_words = sum(len(cleaned_chunks[idx].split()) for idx in kept_ids)
        if len(drops) >= len(cleaned_chunks):
            drops = local_drops
        elif len(cleaned_chunks) >= 4 and (
            len(drops) > max(1, int(len(cleaned_chunks) * 0.70))
            or len(kept_ids) < 2
            or kept_words < max(2, int(total_words * 0.30))
        ):
            # Keep only short/filler/local-retake drops (<= 4 words) if AI got overly aggressive
            conservative = {
                idx
                for idx in drops
                if idx in local_drops or len(cleaned_chunks[idx].split()) <= 4
            }
            if len(conservative) >= len(cleaned_chunks):
                conservative = local_drops
            drops = conservative

        for idx, orig in enumerate(cleaned_chunks):
            if idx not in drops and idx not in polished:
                polished[idx] = orig

        cap_lines = [row.strip().strip("<>") for row in cap_block.splitlines() if row.strip()]
        caption = "\n".join(cap_lines[:2])[:400] if cap_lines else None
        return SmartTranscriptResult(
            drop_indices=drops,
            polished_by_index=polished,
            caption=caption,
        )

    return await key_manager.execute_with_fallback(
        _call_api,
        lambda: SmartTranscriptResult(
            drop_indices=local_drops,
            polished_by_index=local_polished,
            caption=None,
        ),
        task_name="smart_transcript_edit",
    )


async def enhance_subtitles_and_caption(
    lines: list[str],
    *,
    key_manager: KeyManager,
    api_base_url: str,
    model: str,
    timeout_sec: float = 12.0,
) -> tuple[list[str], str | None]:
    """Polish subtitles and generate a short hook + hashtags in ONE compact LLM call.

    Minimizes token usage by pre-cleaning locally, skipping trivial transcripts,
    avoiding repeated transcript text, and capping `max_tokens`.
    """
    cleaned_lines = [_clean_subtitle_line(line) for line in lines]
    if not cleaned_lines:
        return cleaned_lines, None

    total_words = sum(len(line.split()) for line in cleaned_lines)
    if total_words < 2 or not key_manager.has_keys:
        return cleaned_lines, None

    numbered = "\n".join(f"{i + 1}|{line}" for i, line in enumerate(cleaned_lines))
    prompt = (
        f"Fix typos/punctuation/casing (keep same language & {len(cleaned_lines)} lines).\n"
        "After === write 1 short hook (<=8 words) and 3 hashtags in same language.\n"
        f"{numbered}"
    )
    est_tokens = min(1200, max(500, sum(len(line) for line in cleaned_lines) + 250))

    async def _call_api(api_key: str) -> tuple[list[str], str | None]:
        route = resolve_key_route(
            api_key,
            default_base_url=api_base_url,
            default_chat_model=model,
            overrides=key_manager.resolved_routes,
        )
        payload: dict[str, Any] = {
            "model": route.chat_model,
            "temperature": 0.2,
            "max_tokens": est_tokens,
            "messages": [
                {"role": "system", "content": "Concise subtitle proofreader & copywriter."},
                {"role": "user", "content": prompt},
            ],
            **route.extra_payload,
        }
        async with httpx.AsyncClient(timeout=timeout_sec) as client:
            resp = await client.post(
                f"{route.base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )

        _raise_for_retryable_status(resp)
        data = resp.json()
        raw_content = data["choices"][0]["message"].get("content")
        content = str(raw_content or "").strip()

        if "===" in content:
            sub_block, cap_block = content.split("===", 1)
        else:
            sub_block, cap_block = content, ""

        parsed_subs = [
            _clean_subtitle_line(_parse_numbered_line(row))
            for row in sub_block.splitlines()
            if row.strip()
        ]
        if len(parsed_subs) != len(cleaned_lines):
            logger.info(
                "Combined LLM returned %d lines instead of %d; keeping local subtitle text.",
                len(parsed_subs),
                len(cleaned_lines),
            )
            final_subs = cleaned_lines
        else:
            final_subs = parsed_subs

        cap_lines = [row.strip().strip("<>") for row in cap_block.splitlines() if row.strip()]
        caption = "\n".join(cap_lines[:2])[:400] if cap_lines else None
        return final_subs, caption

    return await key_manager.execute_with_fallback(
        _call_api,
        lambda: (cleaned_lines, None),
        task_name="subtitle_and_caption",
    )
