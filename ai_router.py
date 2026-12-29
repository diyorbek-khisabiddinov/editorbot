"""Provider-agnostic AI layer.

One place decides which provider and model does each AI job:

* **Providers** are OpenAI-compatible HTTP APIs (Groq, Gemini, Mistral, OpenRouter, OpenAI, or
  any other one added with two env vars). Each provider has its own keys, rotated by
  `KeyManager`.
* **Chains** list, per job, the models to try in order (`provider:model`). When a model is
  retired, rate-limited or returns garbage, the next one is tried; when all fail the bot
  falls back to local processing, so a video is always produced.
* A **startup check** asks every provider which models it serves and drops chain entries
  that do not exist, so a retired model is caught at start instead of failing silently.
* **Alerts**: retired models, rejected keys and jobs where every model failed are logged
  as errors and sent to the Telegram admins (rate-limited).
* **Efficiency**: responses are cached on disk (same audio/transcript => no new call),
  requests are deterministic (temperature 0) and bounded (`max_tokens`), reasoning models
  run at low effort, and token usage is counted per model (`/ai` admin command).

Only text is ever sent to chat models (the transcript), never video frames.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import re
import sqlite3
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from key_manager import (
    JsonModeUnsupportedError,
    KeyManager,
    KeysExhaustedError,
    ModelUnavailableError,
    ParamUnsupportedError,
    PermanentApiError,
    RetryableKeyError,
    _parse_json_loose,
)
from net_tls import cert_error_advice, is_cert_error


class NoQuotaError(ModelUnavailableError):
    """The account has no quota at all for this model (e.g. a paid-only model on a free key)."""


logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------

# Base URLs of providers the bot knows by name. Others: AI_PROVIDER_<NAME>_URL=...
KNOWN_PROVIDERS: dict[str, str] = {
    "groq": "https://api.groq.com/openai/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
    "mistral": "https://api.mistral.ai/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "openai": "https://api.openai.com/v1",
    "elevenlabs": "https://api.elevenlabs.io/v1",  # Scribe speech-to-text (own API, not OpenAI-style)
    # More speech-to-text services, each with its own API (all have free credit or a free tier):
    "gladia": "https://api.gladia.io/v2",  # Solaria: 100+ languages incl. Kazakh/Uzbek, code switching
    "deepgram": "https://api.deepgram.com/v1",  # Nova-3: Kazakh and Russian (no Uzbek)
    # Workers AI: key is "ACCOUNT_ID:API_TOKEN"; Whisper large-v3-turbo, ~200 free minutes a day
    "cloudflare": "https://api.cloudflare.com/client/v4/accounts",
}

# Alerts about how things are, not about one video: not said again at every start.
_LASTING = {"keys", "keys-some", "noquota", "gone", "startup-check"}
# Providers whose /models list does not include their speech models: not checked at start.
_NO_MODEL_LIST = {"elevenlabs", "gladia", "deepgram", "cloudflare"}


def auth_headers(provider: str, key: str) -> dict[str, str]:
    if provider == "elevenlabs":
        return {"xi-api-key": key}
    if provider == "gladia":
        return {"x-gladia-key": key}
    if provider == "deepgram":
        return {"Authorization": f"Token {key}"}
    if provider == "cloudflare":
        return {"Authorization": f"Bearer {split_cloudflare_key(key)[1]}"}
    return {"Authorization": f"Bearer {key}"}


def split_cloudflare_key(key: str) -> tuple[str, str]:
    """Cloudflare keys are written "ACCOUNT_ID:API_TOKEN" (the account id is part of the URL)."""
    account, sep, token = key.partition(":")
    if not sep or not account.strip() or not token.strip():
        raise PermanentApiError("cloudflare key must be ACCOUNT_ID:API_TOKEN")
    return account.strip(), token.strip()


# ISO 639-3 codes some speech APIs return, mapped to the 2-letter codes the bot uses.
_LANG3 = {"uzb": "uz", "rus": "ru", "kaz": "kk", "eng": "en", "tur": "tr", "kir": "ky", "tgk": "tg", "tat": "tt",
          "aze": "az", "tuk": "tk", "bak": "ba", "ukr": "uk", "bel": "be", "mon": "mn", "uig": "ug"}

# Languages speech models mistake for the speaker's own: Uzbek is often heard as Turkish or
# Azerbaijani, Kazakh as Kyrgyz or Tatar, Russian as Ukrainian or Bulgarian.
_CONFUSED_WITH = {
    "tr": "uz", "az": "uz", "tk": "uz", "ug": "uz", "tg": "uz", "fa": "uz",
    "ky": "kk", "tt": "kk", "ba": "kk", "mn": "kk",
    "uk": "ru", "be": "ru", "bg": "ru", "sr": "ru", "mk": "ru",
}


def fit_language(code: Any, allowed: tuple[str, ...] | list[str]) -> str | None:
    """Map a detected language onto the speaker's own languages; None when it can't be mapped."""
    lang = normalize_lang(code)
    if not allowed or lang in allowed:
        return lang
    near = _CONFUSED_WITH.get(lang or "")
    return near if near in allowed else None


def normalize_lang(code: Any) -> str | None:
    """'Uzbek' / 'uzb' / 'uz' -> 'uz'."""
    low = str(code or "").strip().lower()
    names = {
        "uzbek": "uz", "russian": "ru", "english": "en", "kazakh": "kk", "turkish": "tr",
        "azerbaijani": "az", "turkmen": "tk", "kyrgyz": "ky", "kirghiz": "ky", "tatar": "tt",
        "bashkir": "ba", "ukrainian": "uk", "belarusian": "be", "bulgarian": "bg", "mongolian": "mn",
        "uyghur": "ug", "uighur": "ug", "tajik": "tg", "persian": "fa",
    }
    if not low:
        return None
    return names.get(low) or _LANG3.get(low) or (low[:2] if len(low) in (2, 3) else low)

# Jobs:
#   transcribe - speech to text with word timestamps (falls back to local faster-whisper).
#                ElevenLabs Scribe first (best with mixed languages, $0.20/h), then Groq Whisper.
#   listen     - audio review and, in full mode, verification on the original signal. Checks every
#                subtitle word against what was actually said, per-sentence language (mixed
#                Russian/Uzbek/Kazakh speech), cuts and hook. Timing still comes from STT.
#   edit       - the same job from the transcript text only (when no audio model is set)
#   light      - small jobs that need no strong model (hook alone)
#   script     - /script: a Reels script and 3 hooks written from a topic (text only, ~1k tokens)
# Cheapest capable model first. Entries whose provider has no keys are skipped, and the
# startup check removes models a provider no longer serves.
DEFAULT_CHAINS: dict[str, str] = {
    # Best first; a service without keys is skipped and one out of free credit/limit passes the
    # job to the next. Scribe and Gladia handle Kazakh/Uzbek best, Deepgram Kazakh/Russian,
    # Whisper (Groq, Cloudflare) is the free daily backup.
    "transcribe": (
        "elevenlabs:scribe_v3,gladia:solaria-1,deepgram:nova-3,groq:whisper-large-v3,"
        "cloudflare:@cf/openai/whisper-large-v3-turbo,groq:whisper-large-v3-turbo"
    ),
    # Full Flash hears Uzbek/Kazakh far better than Flash-Lite; Lite is the fallback.
    "listen": "gemini:gemini-3.6-flash,gemini:gemini-3.8-flash,gemini:gemini-3.5-flash-lite",
    # Text only (no audio model answered): full Gemini Flash knows Uzbek/Kazakh spelling best,
    # then GPT-OSS 120B on Groq, then the lighter ones. All free tiers.
    "edit": (
        "gemini:gemini-3.6-flash,groq:openai/gpt-oss-120b,gemini:gemini-3.5-flash-lite,"
        "mistral:mistral-medium-latest,openrouter:openai/gpt-oss-120b"
    ),
    # Hook / post caption alone: a strong writer still matters for a title people read.
    "light": (
        "gemini:gemini-3.5-flash-lite,groq:openai/gpt-oss-120b,groq:openai/gpt-oss-20b,"
        "mistral:mistral-small-latest,openrouter:openai/gpt-oss-20b"
    ),
    # /script: people read and say these words on camera, so Uzbek/Kazakh must be natural.
    # Full Flash writes them best; Flash-Lite and GPT-OSS when it is busy. All free tiers.
    "script": (
        "gemini:gemini-3.6-flash,gemini:gemini-3.5-flash-lite,groq:openai/gpt-oss-120b,"
        "mistral:mistral-medium-latest,openrouter:openai/gpt-oss-120b"
    ),
}
JOBS = tuple(DEFAULT_CHAINS)


def default_params(provider: str, model: str) -> dict[str, Any]:
    """Extra request fields that keep reasoning models cheap. Override with `?key=value`."""
    m = model.lower()
    if provider == "groq" and "gpt-oss" in m:
        return {"reasoning_effort": "low", "include_reasoning": False}
    if provider == "openrouter" and "gpt-oss" in m:
        return {"reasoning": {"effort": "low", "exclude": True}}
    if provider == "gemini" and "gemini" in m:
        return {"reasoning_effort": "low"}
    if provider == "mistral" and "mistral-small" in m:
        return {"reasoning_effort": "none"}  # Small 4 is hybrid; plain answers are enough here
    return {}


# ---------------------------------------------------------------------------
# Chains
# ---------------------------------------------------------------------------


@dataclass
class ModelRef:
    provider: str
    model: str
    params: dict[str, Any] = field(default_factory=dict)
    dead_reason: str | None = None  # set when the provider does not serve the model
    json_mode: bool = True
    token_field: str = "max_tokens"  # becomes max_completion_tokens if the model asks for it
    send_temperature: bool = True

    def adapt(self, error_text: str) -> bool:
        """Drop or rename the request field an error complains about. True if anything changed."""
        low = error_text.lower()
        if self.token_field == "max_tokens" and "max_completion_tokens" in low:
            self.token_field = "max_completion_tokens"
            return True
        for key in list(self.params):
            if key.lower() in low:
                self.params.pop(key)
                return True
        if self.send_temperature and "temperature" in low:
            self.send_temperature = False
            return True
        return False

    @property
    def label(self) -> str:
        return f"{self.provider}:{self.model}"


def _coerce(value: str) -> Any:
    low = value.lower()
    if low in ("true", "false"):
        return low == "true"
    for cast in (int, float):
        try:
            return cast(value)
        except ValueError:
            pass
    return value


def parse_chain(spec: str, known: set[str] | None = None) -> list[ModelRef]:
    """Parse `provider:model[?k=v&k=v], ...` (model ids may contain ':' and '/')."""
    refs: list[ModelRef] = []
    seen: set[str] = set()
    for raw in spec.split(","):
        item = raw.strip()
        if not item or ":" not in item:
            if item:
                logger.warning("Ignoring AI chain entry %r: expected provider:model.", item)
            continue
        provider, rest = item.split(":", 1)
        provider = provider.strip().lower()
        model, _, query = rest.strip().partition("?")
        model = model.strip()
        if not model:
            continue
        if known is not None and provider not in known:
            logger.warning("AI chain entry %r names an unknown provider %r.", item, provider)
        params = default_params(provider, model)
        for pair in filter(None, query.split("&")):
            k, _, v = pair.partition("=")
            if k.strip():
                params[k.strip()] = _coerce(v.strip())
        ref = ModelRef(provider, model, params)
        if ref.label not in seen:
            seen.add(ref.label)
            refs.append(ref)
    return refs


# ---------------------------------------------------------------------------
# HTTP transport (httpx is imported lazily so the routing logic is testable without it)
# ---------------------------------------------------------------------------


@dataclass
class HttpResponse:
    status: int
    text: str
    headers: Mapping[str, str] = field(default_factory=dict)

    def json(self) -> Any:
        return json.loads(self.text)


class Transport(Protocol):
    async def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        json_body: Any = None,
        data: Any = None,
        files: Any = None,
        content: bytes | None = None,
        timeout: float,
    ) -> HttpResponse: ...


class HttpxTransport:
    """Real network transport. Network failures become `RetryableKeyError`."""

    async def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        json_body: Any = None,
        data: Any = None,
        files: Any = None,
        content: bytes | None = None,
        timeout: float,
    ) -> HttpResponse:
        import httpx

        extra: dict[str, Any] = {"content": content} if content is not None else {}
        for attempt in (1, 2):
            try:
                async with httpx.AsyncClient(timeout=timeout) as client:
                    resp = await client.request(
                        method, url, headers=dict(headers), json=json_body, data=data, files=files, **extra
                    )
            except httpx.HTTPError as exc:
                if is_cert_error(exc):
                    # Some networks re-sign only part of the connections: one more try often
                    # gets through. Verification itself is never turned off.
                    if attempt == 1:
                        logger.warning("Certificate check failed for %s; trying once more.", _host(url))
                        continue
                    raise RetryableKeyError(f"network: certificate: {exc}") from exc
                raise RetryableKeyError(f"network: {type(exc).__name__}: {exc}") from exc
            return HttpResponse(resp.status_code, resp.text, dict(resp.headers))
        raise AssertionError("unreachable")  # pragma: no cover


def _host(url: str) -> str:
    from urllib.parse import urlsplit

    return urlsplit(url).hostname or url


_MODEL_GONE = re.compile(
    r"decommission|model_not_found|model_decommissioned|no such model|unknown model|invalid model"
    r"|model\W.{0,60}(not found|does not exist|no longer|not available|deprecated|retired|not supported)",
    re.IGNORECASE | re.DOTALL,
)
_JSON_MODE = re.compile(r"response_format|json_object|json mode", re.IGNORECASE)
_PARAM_REJECTED = re.compile(
    r"(unsupported|not supported|unknown|unrecognized|not permitted|not allowed|does not support"
    r"|only the default|extra inputs|invalid)\W.{0,80}?"
    r"(parameter|argument|field|property|max_tokens|temperature|reasoning|include_reasoning)"
    r"|(parameter|argument|field|property|max_tokens|temperature|reasoning)\W.{0,80}?"
    r"(unsupported|not supported|unknown|unrecognized|not permitted|not allowed|does not support|only the default)",
    re.IGNORECASE | re.DOTALL,
)
_NO_QUOTA = re.compile(r"limit:\s*0\b|quota[^.]{0,40}\b0\b[^.]{0,20}(requests|tokens)", re.IGNORECASE)
_BAD_KEY = re.compile(r"api[ _-]?key\W.{0,40}(not valid|invalid|expired)|invalid[ _]api[ _]key|API_KEY_INVALID",
                      re.IGNORECASE | re.DOTALL)


_DAILY_LIMIT = re.compile(r"per\s*day|perday|\bRPD\b|\bTPD\b|daily|per\s*month|credit", re.IGNORECASE)
_RETRY_IN = re.compile(
    r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"|try again in\s+(?:(\d+)m)?(\d+(?:\.\d+)?)s', re.IGNORECASE
)


def retry_wait_sec(text: str) -> float | None:
    """Seconds a short (per-minute) rate limit asks to wait; None for daily limits or no hint."""
    if _DAILY_LIMIT.search(text):
        return None
    m = _RETRY_IN.search(text)
    if not m:
        return None
    if m.group(1):
        return float(m.group(1))
    return int(m.group(2) or 0) * 60 + float(m.group(3))


_WAIT_HINT = re.compile(r"HTTP 429 \(retry in (\d+(?:\.\d+)?)s\)")
_ANY_WAIT_HINT = re.compile(r"\(retry in (\d+(?:\.\d+)?)s\)")


def retry_after_sec(headers: Mapping[str, str] | None) -> float | None:
    """Seconds from a `Retry-After: 30` header (the date form is ignored)."""
    for name, value in (headers or {}).items():
        if name.lower() == "retry-after":
            try:
                sec = float(str(value).strip())
            except ValueError:
                return None
            return sec if 0 <= sec <= 3600 else None
    return None


# Errors that pass by themselves: the service is overloaded (503 "high demand"), down for a
# moment (5xx), rate-limited (429), slow (timeout) or the network dropped. A refused key, a
# bad request or a retired model never gets better by waiting.
_TRANSIENT = re.compile(
    r"HTTP (?:408|425|429|5\d\d)\b|network:|timeout|timed out|cooling down|overloaded|high demand|"
    r"unavailable|ConnectError|ReadError|WriteError|RemoteProtocolError|PoolTimeout",
    re.I,
)
_NOT_TRANSIENT = re.compile(r"HTTP 40[0-4]\b|no keys configured|no quota", re.I)


def is_transient_error(text: str) -> bool:
    return bool(_TRANSIENT.search(text)) and not _NOT_TRANSIENT.search(text)


def classify_response(resp: HttpResponse) -> None:
    """Raise the error type that tells the router what to try next."""
    status, text = resp.status, resp.text[:600]
    if 200 <= status < 300:
        return
    if status == 429 and _NO_QUOTA.search(resp.text[:3000]):
        # e.g. Gemini "free_tier_requests, limit: 0": this model has no free quota on this
        # account at all. Waiting will not help: use the next model.
        raise NoQuotaError(f"HTTP 429 (no quota for this model): {text[:200]}")
    if status == 429:
        wait = retry_wait_sec(resp.text[:4000])
        if wait is None:
            wait = retry_after_sec(resp.headers)
        hint = f" (retry in {wait:g}s)" if wait is not None else ""
        raise RetryableKeyError(f"HTTP 429{hint}: {text[:160]}", status_code=status)
    if status >= 500 or status == 408:
        wait = retry_after_sec(resp.headers)
        hint = f" (retry in {wait:g}s)" if wait is not None else ""
        raise RetryableKeyError(f"HTTP {status}{hint}: {text[:160]}", status_code=status)
    if status in (401, 402, 403, 409):
        raise RetryableKeyError(f"HTTP {status}: {text[:160]}", status_code=status)
    if status == 400 and _BAD_KEY.search(text):  # Gemini answers a bad key with 400, not 401
        raise RetryableKeyError(f"HTTP 401 (bad key, sent as 400): {text[:160]}", status_code=401)
    if status in (400, 404, 422) and _JSON_MODE.search(text):
        raise JsonModeUnsupportedError(f"HTTP {status}: {text[:200]}")
    if status in (400, 422) and _PARAM_REJECTED.search(text):
        raise ParamUnsupportedError(f"HTTP {status}: {text[:300]}")
    if status == 404 or _MODEL_GONE.search(text):
        raise ModelUnavailableError(f"HTTP {status}: {text[:200]}")
    raise PermanentApiError(f"HTTP {status}: {text[:200]}")


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------


class ResponseCache:
    """Small SQLite key/value cache for AI answers and transcripts (`AI_CACHE_DAYS=0` disables)."""

    def __init__(self, path: Path | None, ttl_days: float) -> None:
        self.path = path
        self.ttl = ttl_days * 86400
        self.enabled = bool(path) and ttl_days > 0
        self._ready = False

    def _connect(self) -> sqlite3.Connection:
        assert self.path is not None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=5)
        if not self._ready:
            conn.execute("CREATE TABLE IF NOT EXISTS cache (k TEXT PRIMARY KEY, v TEXT, ts REAL)")
            conn.execute("DELETE FROM cache WHERE ts < ?", (time.time() - self.ttl,))
            conn.commit()
            self._ready = True
        return conn

    def _get(self, key: str) -> Any:
        # `with conn` only commits; closing() also releases the file (Windows keeps it locked).
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT v, ts FROM cache WHERE k = ?", (key,)).fetchone()
        if not row or row[1] < time.time() - self.ttl:
            return None
        return json.loads(row[0])

    def _set(self, key: str, value: Any) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT OR REPLACE INTO cache (k, v, ts) VALUES (?, ?, ?)",
                (key, json.dumps(value, ensure_ascii=False), time.time()),
            )

    async def get(self, key: str) -> Any:
        if not self.enabled:
            return None
        try:
            return await asyncio.to_thread(self._get, key)
        except Exception:
            logger.warning("AI cache read failed", exc_info=True)
            return None

    async def set(self, key: str, value: Any) -> None:
        if not self.enabled or value is None:
            return
        try:
            await asyncio.to_thread(self._set, key, value)
        except Exception:
            logger.warning("AI cache write failed", exc_info=True)


def cache_key(*parts: Any) -> str:
    h = hashlib.sha256()
    for part in parts:
        h.update(part if isinstance(part, bytes) else str(part).encode("utf-8"))
        h.update(b"\x1f")
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------------


@dataclass
class Provider:
    name: str
    base_url: str
    keys: KeyManager
    # Rate limits of Groq and Gemini are per model: a key that hit the limit of one model
    # still works for the others, so each model gets its own cooldown of the same keys.
    per_model: dict[str, KeyManager] = field(default_factory=dict)

    def keys_for(self, model: str) -> KeyManager:
        km = self.per_model.get(model)
        if km is None:
            km = self.per_model[model] = KeyManager(
                [st.key for st in self.keys._states], cooldown_sec=self.keys._cooldown_sec,
                time_fn=self.keys._time_fn,
            )
            # A key already known to be refused stays parked for the new model too.
            for new, old in zip(km._states, self.keys._states):
                new.cooldown_until = old.cooldown_until
        return km


@dataclass
class ModelStats:
    calls: int = 0
    ok: int = 0
    failed: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    audio_sec: float = 0.0


Notifier = Callable[[str], Awaitable[None]]


@dataclass
class AiSettings:
    """Everything the router needs, already parsed (see `config.load_settings`)."""

    provider_urls: dict[str, str] = field(default_factory=dict)
    provider_keys: dict[str, list[str]] = field(default_factory=dict)
    chains: dict[str, str] = field(default_factory=dict)
    timeout_sec: float = 25.0
    # When the best model of a quality job (listen, transcribe, edit) only hit a per-minute
    # limit, wait up to this long and use it instead of a weaker model (0 = never wait).
    wait_for_best_sec: float = 65.0
    # When every model of a step failed only with passing errors (503 "high demand", 5xx,
    # 429, timeouts), wait and try the chain again before the local fallback: the wait is
    # `retry_wait_sec` x round number (or the service's Retry-After), at most `retry_rounds`
    # times, and the step never spends more than `retry_max_sec` on these waits and rounds.
    # 0 rounds = fall back at once (the default here; .env turns it on, see config.py).
    retry_rounds: int = 0
    retry_wait_sec: float = 20.0
    retry_max_sec: float = 120.0
    # Language set to "auto": the only languages the speaker uses (AUTO_LANGUAGES). Speech
    # services may not answer with another one, e.g. Uzbek heard as Turkish.
    auto_languages: tuple[str, ...] = ("uz", "ru", "kk", "en")
    key_cooldown_sec: int = 120
    cache_path: Path | None = Path("data/ai_cache.db")
    cache_days: float = 30.0
    check_models: bool = True
    alert_cooldown_sec: int = 3600
    # Where each provider's keys were read from ("GROQ_API_KEYS (.env)"), for admin messages.
    key_sources: dict[str, str] = field(default_factory=dict)
    # Notes about the key settings for the admins (e.g. .env replaced an old Windows variable).
    key_notes: list[str] = field(default_factory=list)


class AiRouter:
    def __init__(self, cfg: AiSettings, *, transport: Transport | None = None) -> None:
        self.cfg = cfg
        self.transport: Transport = transport or HttpxTransport()
        self.cache = ResponseCache(cfg.cache_path, cfg.cache_days)
        urls = {**KNOWN_PROVIDERS, **cfg.provider_urls}
        self.providers: dict[str, Provider] = {}
        for name, keys in cfg.provider_keys.items():
            url = urls.get(name)
            if not keys:
                continue
            if not url:
                logger.warning("AI provider %r has keys but no URL (set AI_PROVIDER_%s_URL).", name, name.upper())
                continue
            self.providers[name] = Provider(name, url.rstrip("/"), KeyManager(keys, cooldown_sec=cfg.key_cooldown_sec))
        known = set(urls)
        self.chains: dict[str, list[ModelRef]] = {
            job: parse_chain(cfg.chains.get(job) or DEFAULT_CHAINS[job], known) for job in JOBS
        }
        self.stats: dict[str, ModelStats] = {}
        self.cache_hits = 0
        self._notifier: Notifier | None = None
        self._alerted: dict[str, float] = {}
        # told.Told.is_new: does this still have to be said, also after a restart?
        self.is_new: Callable[[str, str], bool] | None = None
        # A step whose retries all failed is not retried again for a while: the next parts of
        # the same video then fall back at once instead of each waiting again.
        self._gave_up_until: dict[str, float] = {}
        self.last_check: str = ""

    # -- status ---------------------------------------------------------------

    def usable(self, job: str) -> list[ModelRef]:
        return [r for r in self.chains.get(job, []) if r.dead_reason is None and r.provider in self.providers]

    def enabled(self, job: str) -> bool:
        return bool(self.usable(job))

    @property
    def has_any(self) -> bool:
        return any(self.enabled(job) for job in JOBS)

    def set_notifier(self, notifier: Notifier | None) -> None:
        self._notifier = notifier

    async def alert(self, key: str, text: str) -> None:
        """Log an error and tell the admins, at most once per `alert_cooldown_sec` per key. A lasting
        state (a refused key, a retired model) is not repeated at every start."""
        logger.error("AI alert: %s", text)
        now = time.monotonic()
        if now - self._alerted.get(key, -1e18) < self.cfg.alert_cooldown_sec:
            return
        self._alerted[key] = now
        if key.split(":")[0] in _LASTING and self.is_new is not None and not self.is_new("ai:" + key, text):
            return
        if self._notifier is not None:
            try:
                await self._notifier(text)
            except Exception:
                logger.warning("Could not deliver AI alert", exc_info=True)

    def _stat(self, ref: ModelRef) -> ModelStats:
        return self.stats.setdefault(ref.label, ModelStats())

    def status_text(self) -> str:
        lines = ["AI status"]
        lines.append("providers: " + (", ".join(
            f"{p.name}({p.keys.available_count()}/{len(p.keys._states)} keys)" for p in self.providers.values()
        ) or "none (local mode)"))
        for job in JOBS:
            parts = []
            for ref in self.chains[job]:
                if ref.provider not in self.providers:
                    mark = "no key"
                elif ref.dead_reason:
                    mark = "OFF: " + ref.dead_reason
                else:
                    mark = "ok"
                parts.append(f"{ref.label} [{mark}]")
            lines.append(f"{job}: " + ("; ".join(parts) or "-"))
        lines.append(f"cache hits: {self.cache_hits}")
        for label, s in sorted(self.stats.items()):
            lines.append(
                f"{label}: {s.ok}/{s.calls} ok, {s.prompt_tokens} in + {s.completion_tokens} out tokens"
                + (f", {s.audio_sec / 60:.1f} audio min" if s.audio_sec else "")
            )
        if self.last_check:
            lines.append("startup check: " + self.last_check)
        return "\n".join(lines)

    # -- model check --------------------------------------------------------------

    async def _list_models(self, provider: Provider) -> set[str]:
        async def call(key: str) -> set[str]:
            resp = await self.transport.request(
                "GET", f"{provider.base_url}/models",
                headers=auth_headers(provider.name, key), timeout=min(10.0, self.cfg.timeout_sec),
            )
            classify_response(resp)
            payload = resp.json()
            items = payload.get("data", payload.get("models", [])) if isinstance(payload, dict) else payload
            ids: set[str] = set()
            for item in items or []:
                if not isinstance(item, dict):
                    continue
                for name in [item.get("id"), item.get("name"), *(item.get("aliases") or [])]:
                    if isinstance(name, str) and name:
                        ids.add(name)
                        ids.add(name.removeprefix("models/"))
            return ids

        # Every key is asked once, so a dead key next to a working one is found at start
        # (otherwise rotation hides it and every request pays a failed try first).
        states = list(provider.keys._states)
        rejected: list[str] = []
        found: set[str] | None = None
        for state in states:
            try:
                ids = await call(state.key)
            except RetryableKeyError as exc:
                if exc.status_code in (401, 403):
                    rejected.append(f"{state.masked[:-1]}, {len(state.key)} belgi)")
                    provider.keys.mark_cooldown(state, str(exc), rejected=True)
                    for km in provider.per_model.values():
                        for st in km._states:
                            if st.index == state.index:
                                km.mark_cooldown(st, str(exc), rejected=True)
                continue
            except PermanentApiError:
                raise
            except Exception:  # noqa: BLE001 - network trouble: the router says so below
                continue
            if found is None:
                found = ids
        if rejected and found is not None:
            await self.alert(f"keys-some:{provider.name}", self._rejected_text(provider.name, rejected))
        if found is None:
            if rejected and len(rejected) == len(states):
                await self.alert(f"keys:{provider.name}", self._rejected_text(provider.name))
            return await provider.keys.run(call, task_name=f"list_models:{provider.name}")
        return found

    async def verify_models(self) -> str:
        """Ask each provider which models exist; switch off chain entries it does not serve."""
        problems: list[str] = []
        listed: dict[str, set[str] | None] = {}
        providers = [p for p in self.providers.values() if p.name not in _NO_MODEL_LIST]
        results = await asyncio.gather(*(self._list_models(p) for p in providers), return_exceptions=True)
        for provider, result in zip(providers, results):
            if isinstance(result, BaseException):  # cannot verify: keep its models, but say so
                listed[provider.name] = None
                problems.append(f"{provider.name}: modellar ro'yxatini bermadi ({result})")
            else:
                listed[provider.name] = result
        for job in JOBS:
            for ref in self.chains[job]:
                ids = listed.get(ref.provider)
                if ids and ref.model not in ids:
                    ref.dead_reason = "not served by provider"
                    problems.append(f"{ref.label} modeli yo'q (o'chirilgan yoki nomi xato), «{job}» uchun o'tkazib yuborildi")
            if not self.enabled(job) and any(r.provider in self.providers for r in self.chains[job]):
                problems.append(f"«{job}» uchun ishlaydigan model yo'q: uni kompyuterning o'zi bajaradi")
        summary = "; ".join(problems) if problems else "all configured models are available"
        self.last_check = summary
        if problems:
            await self.alert("startup-check", "⚠️ AI tekshiruvi:\n• " + "\n• ".join(problems))
        else:
            logger.info("AI startup check: %s", summary)
        return summary

    async def _fit_auto_language(
        self, ref: ModelRef, provider: Provider, call: Callable[..., Awaitable[dict[str, Any] | None]],
        payload: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Auto language: a service that heard a language the speaker never uses (Uzbek as
        Turkish, Kazakh as Kyrgyz) is asked again in the nearest of the speaker's languages.
        If that fails, the transcript is dropped and the next service is tried."""
        allowed = self.cfg.auto_languages
        heard = normalize_lang(payload.get("language"))
        if not allowed or not heard or heard in allowed or provider.name in ("gladia", "deepgram"):
            return payload
        target = fit_language(heard, allowed) or allowed[0]
        logger.info("%s heard %r, which is not one of %s; asking again in %r.", ref.label, heard, allowed, target)
        try:
            again = await provider.keys_for(ref.model).run(
                lambda k: call(k, forced=target), task_name="transcribe:language"
            )
        except (KeysExhaustedError, PermanentApiError) as exc:
            logger.info("%s retry in %r failed (%s); trying the next service.", ref.label, target, exc)
            return None
        if again is not None:
            again["language"] = target
        return again

    # Patched in tests.
    sleep = staticmethod(asyncio.sleep)

    async def _wait_for_best(self, ref: ModelRef, job: str, exc: Exception) -> bool:
        """The best model only hit a per-minute limit: wait it out instead of using a weaker one."""
        limit = self.cfg.wait_for_best_sec
        m = _WAIT_HINT.search(str(exc))
        if job not in ("listen", "transcribe", "edit") or limit <= 0 or not m:
            return False
        wait = float(m.group(1))
        if wait > limit:
            return False
        logger.info("AI %s: %s is rate-limited for %.0fs; waiting to keep the best model.", job, ref.label, wait)
        await self.sleep(wait + 1.0)
        self.providers[ref.provider].keys_for(ref.model).reset_cooldowns()
        return True

    async def _keys_failed(self, ref: ModelRef, exc: Exception) -> None:
        if is_cert_error(str(exc)):
            await self.alert("tls", cert_error_advice())
        if re.search(r"HTTP (401|403)", str(exc)):
            await self.alert(f"keys:{ref.provider}", self._rejected_text(ref.provider))

    def _rejected_text(self, provider_name: str, rejected: list[str] | None = None) -> str:
        """Which keys were refused and where they were read from (last 4 characters only)."""
        provider = self.providers.get(provider_name)
        source = self.cfg.key_sources.get(provider_name) or f"{provider_name.upper()}_API_KEYS"
        if rejected is None:
            head = f"⚠️ {provider_name}: hamma API kalitlar rad etildi (HTTP 401/403), bu xizmat ishlamayapti."
            keys = provider.keys.describe_keys() if provider else ""
        else:
            head = f"⚠️ {provider_name}: ba'zi API kalitlar rad etildi (HTTP 401/403), qolganlari ishlayapti."
            keys = ", ".join(rejected)
        return (
            f"{head}\n🔑 Rad etilgan: {keys}\n📄 Qayerdan o'qildi: {source}\n"
            "Oxirgi 4 belgi yangi kalitingiznikiga mos kelmasa, bot eski kalitni o'qiyapti. "
            "Mos kelsa, kalit xizmat saytida o'chirilgan yoki noto'g'ri nusxalangan: yangisini "
            f"olib, botga yuboring: /setkey {provider_name.upper()}_API_KEYS kalit (bir nechta bo'lsa, hammasini "
            "vergul bilan)."
        )

    async def _model_gone(self, ref: ModelRef, job: str, exc: Exception) -> None:
        if isinstance(exc, NoQuotaError):
            ref.dead_reason = "no free quota on this account"
            await self.alert(
                f"noquota:{ref.label}",
                f"ℹ️ {ref.label}: kalitingizda bu model uchun limit yo'q (bepul tarifda 0 ta so'rov). "
                f"«{job}» ishini keyingi model bajaradi.",
            )
            return
        ref.dead_reason = "retired or unknown"
        await self.alert(
            f"gone:{ref.label}",
            f"⚠️ {ref.label} modeli endi yo'q ({exc}). «{job}» ishini keyingi model bajaradi. "
            ".env dagi AI_... ro'yxatini yangilash kerak.",
        )

    # -- chat -----------------------------------------------------------------

    async def chat_json(
        self, job: str, system: str, user: str, *, max_tokens: int = 1024, task_name: str | None = None,
        audio: tuple[bytes, str] | None = None,
    ) -> dict[str, Any] | None:
        """One JSON answer from the first model in the job's chain that works; None if none does.

        `audio` = (bytes, format such as "mp3") is sent with the prompt to models that hear audio.
        """
        name = task_name or job
        refs = self.usable(job)
        if not refs:
            return None
        key = cache_key("chat-v2", job, refs[0].label, json.dumps(refs[0].params, sort_keys=True),
                        system, user, audio[1] if audio else "", hashlib.sha256(audio[0]).hexdigest() if audio else "")
        cached = await self.cache.get(key)
        if isinstance(cached, dict):
            self.cache_hits += 1
            logger.info("AI %s served from cache.", name)
            return cached
        best = refs[0]
        waited: set[str] = set()
        started = time.monotonic()
        todo = refs
        rounds = 0
        while True:
            data, errors, again = await self._chat_pass(
                job, name, todo, best, waited, system, user, max_tokens, audio, key)
            if data is not None:
                self._gave_up_until.pop(job, None)
                if rounds:
                    logger.info("AI %s worked on retry %d.", name, rounds)
                return data
            wait = self._retry_wait(job, rounds, started, errors)
            todo = self._ready_again(again) if wait is not None else []
            if not todo:
                break
            rounds += 1
            logger.warning("AI %s: every model is busy or down for now (%s); waiting %.0fs, then retry %d/%d.",
                           name, " | ".join(errors)[:300], wait, rounds, self.cfg.retry_rounds)
            await self.sleep(wait)
            todo = self._ready_again(todo)  # keys that failed meanwhile in another job
            if not todo:
                break
        if rounds or again:
            self._give_up(job, again)
        note = f" ({rounds} marta qayta urinildi)" if rounds else ""
        await self.alert(f"failed:{job}", f"⚠️ AI «{name}» ishini hech bir model bajara olmadi{note}, kompyuterning o'zi bajardi: "
                         + " | ".join(errors)[:900])
        return None

    async def _chat_pass(
        self, job: str, name: str, refs: list[ModelRef], best: ModelRef, waited: set[str], system: str,
        user: str, max_tokens: int, audio: tuple[bytes, str] | None, key: str,
    ) -> tuple[dict[str, Any] | None, list[str], list[ModelRef]]:
        """One pass down the chain: (answer, errors, models that failed only with a passing error)."""
        errors: list[str] = []
        again: list[ModelRef] = []
        for ref in refs:
            provider = self.providers[ref.provider]
            stat = self._stat(ref)
            for _attempt in range(5):  # retries only after dropping JSON mode or a rejected field
                stat.calls += 1
                try:
                    data = await provider.keys_for(ref.model).run(
                        lambda k, r=ref: self._chat_once(provider, r, k, system, user, max_tokens, audio),
                        task_name=name,
                    )
                except JsonModeUnsupportedError as exc:
                    stat.failed += 1
                    if ref.json_mode:
                        ref.json_mode = False
                        continue
                    errors.append(f"{ref.label}: {exc}")
                except ParamUnsupportedError as exc:
                    stat.failed += 1
                    if ref.adapt(str(exc)):
                        logger.info("AI %s: adjusted request fields after: %s", ref.label, exc)
                        continue
                    errors.append(f"{ref.label}: {exc}")
                except ModelUnavailableError as exc:
                    stat.failed += 1
                    errors.append(f"{ref.label}: gone")
                    await self._model_gone(ref, job, exc)
                except KeysExhaustedError as exc:
                    stat.failed += 1
                    if ref is best and ref.label not in waited and await self._wait_for_best(ref, job, exc):
                        waited.add(ref.label)
                        continue
                    errors.append(f"{ref.label}: {exc}")
                    if is_transient_error(str(exc)):
                        again.append(ref)
                    await self._keys_failed(ref, exc)
                except PermanentApiError as exc:
                    stat.failed += 1
                    errors.append(f"{ref.label}: {exc}")
                else:
                    if data is not None:
                        stat.ok += 1
                        logger.info("AI %s answered by %s.", name, ref.label)
                        if ref is best:
                            # Only the best model's answers are kept: a fallback's answer must
                            # not stand in for the best one when the same video comes again.
                            await self.cache.set(key, data)
                        return data, errors, again
                    stat.failed += 1
                    errors.append(f"{ref.label}: unusable answer")
                break
        return None, errors, again

    # -- retry after passing errors -------------------------------------------------

    def _retry_wait(self, job: str, rounds: int, started: float, errors: list[str]) -> float | None:
        """Seconds to wait before trying the chain again, or None to fall back now."""
        base = self.cfg.retry_wait_sec
        if rounds >= self.cfg.retry_rounds or base <= 0:
            return None
        if self._gave_up_until.get(job, 0.0) > time.monotonic():
            return None
        wait = base * (rounds + 1)
        hints = [float(m.group(1)) for e in errors for m in [_ANY_WAIT_HINT.search(e)] if m]
        if hints:  # the service said how long to wait (Retry-After / retryDelay)
            wait = max(wait, min(hints))
        if time.monotonic() - started + wait > self.cfg.retry_max_sec:
            return None
        return wait

    def _ready_again(self, refs: list[ModelRef]) -> list[ModelRef]:
        """Models worth one more try: keys that only cooled down after a passing error come
        back; a model whose keys were all refused (401/403) stays out."""
        ready: list[ModelRef] = []
        for ref in refs:
            if ref.dead_reason is not None or ref.provider not in self.providers:
                continue
            km = self.providers[ref.provider].keys_for(ref.model)
            km.reset_cooldowns()
            if km.available_count() > 0:
                ready.append(ref)
        return ready

    def _give_up(self, job: str, again: list[ModelRef]) -> None:
        if again and self.cfg.retry_rounds > 0:
            self._gave_up_until[job] = time.monotonic() + max(180.0, self.cfg.retry_max_sec)

    async def _chat_once(
        self, provider: Provider, ref: ModelRef, api_key: str, system: str, user: str, max_tokens: int,
        audio: tuple[bytes, str] | None = None,
    ) -> dict[str, Any] | None:
        user_content: Any = user
        if audio is not None:
            user_content = [
                {"type": "text", "text": user},
                {"type": "input_audio",
                 "input_audio": {"data": base64.b64encode(audio[0]).decode("ascii"), "format": audio[1]}},
            ]
        body: dict[str, Any] = {
            "model": ref.model,
            ref.token_field: max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user_content}],
        }
        if ref.send_temperature:
            body["temperature"] = 0
        if ref.json_mode:
            body["response_format"] = {"type": "json_object"}
        body.update(ref.params)
        resp = await self.transport.request(
            "POST", f"{provider.base_url}/chat/completions",
            headers=auth_headers(provider.name, api_key), json_body=body,
            timeout=self.cfg.timeout_sec * (4 if audio is not None else 1),
        )
        classify_response(resp)
        try:
            payload = resp.json()
        except ValueError:
            return None
        if not isinstance(payload, dict):
            return None
        usage = payload.get("usage") or {}
        stat = self._stat(ref)
        stat.prompt_tokens += int(usage.get("prompt_tokens") or 0)
        stat.completion_tokens += int(usage.get("completion_tokens") or 0)
        try:
            choice = payload["choices"][0]
            content = choice["message"].get("content") or ""
        except (KeyError, IndexError, TypeError, AttributeError):
            return None
        if choice.get("finish_reason") == "length":  # cut off: a partial answer is not trusted
            logger.warning("AI %s answer was cut at max_tokens; not used.", ref.label)
            return None
        return _parse_json_loose(content) if isinstance(content, str) and content.strip() else None

    # -- transcription ------------------------------------------------------------

    async def transcribe(
        self, audio: bytes, filename: str, *, language: str | None, prompt: str | None
    ) -> dict[str, Any] | None:
        """`verbose_json` transcript with word timestamps from the first working model, or None."""
        refs = self.usable("transcribe")
        if not refs:
            return None
        best = refs[0]

        async def one_pass(todo: list[ModelRef]) -> tuple[dict[str, Any] | None, list[str], list[ModelRef]]:
            errors: list[str] = []
            again: list[ModelRef] = []
            for ref in todo:
                provider = self.providers[ref.provider]
                stat = self._stat(ref)
                stat.calls += 1

                async def call(
                    api_key: str, r: ModelRef = ref, p: Provider = provider, forced: str | None = None
                ) -> dict[str, Any] | None:
                    lang = forced or language
                    if p.name == "elevenlabs":
                        return await self._scribe(p, r, api_key, audio, filename, lang)
                    if p.name == "gladia":
                        return await self._gladia(p, r, api_key, audio, filename, language)
                    if p.name == "deepgram":
                        return await self._deepgram(p, r, api_key, audio, language, prompt)
                    if p.name == "cloudflare":
                        return await self._cloudflare(p, r, api_key, audio, lang, prompt)
                    fields: dict[str, Any] = {
                        "model": r.model,
                        "response_format": "verbose_json",
                        "temperature": "0",
                        "timestamp_granularities[]": ["word", "segment"],
                        **{k: str(v) for k, v in r.params.items()},
                    }
                    if lang:
                        fields["language"] = lang
                    if prompt:
                        fields["prompt"] = prompt
                    resp = await self.transport.request(
                        "POST", f"{p.base_url}/audio/transcriptions",
                        headers=auth_headers(p.name, api_key), data=fields,
                        files={"file": (filename, audio, "audio/wav")}, timeout=max(60.0, self.cfg.timeout_sec * 4),
                    )
                    classify_response(resp)
                    payload = resp.json()
                    return payload if isinstance(payload, dict) and payload.get("words") else None

                try:
                    try:
                        payload = await provider.keys_for(ref.model).run(call, task_name="transcribe")
                    except KeysExhaustedError as exc:
                        if ref is not best or not await self._wait_for_best(ref, "transcribe", exc):
                            raise
                        stat.calls += 1
                        payload = await provider.keys_for(ref.model).run(call, task_name="transcribe")
                except ModelUnavailableError as exc:
                    stat.failed += 1
                    errors.append(f"{ref.label}: gone")
                    await self._model_gone(ref, "transcribe", exc)
                    continue
                except KeysExhaustedError as exc:
                    stat.failed += 1
                    errors.append(f"{ref.label}: {exc}")
                    if is_transient_error(str(exc)):
                        again.append(ref)
                    await self._keys_failed(ref, exc)
                    continue
                except PermanentApiError as exc:
                    stat.failed += 1
                    errors.append(f"{ref.label}: {exc}")
                    continue
                if payload is not None and language is None:
                    payload = await self._fit_auto_language(ref, provider, call, payload)
                if payload is None:
                    stat.failed += 1
                    errors.append(f"{ref.label}: no word timestamps")
                    continue
                stat.ok += 1
                stat.audio_sec += float(payload.get("duration") or 0.0)
                logger.info("Transcribed by %s.", ref.label)
                payload["stt_best"] = ref is best  # a fallback's transcript is not cached
                payload["stt_model"] = ref.label
                return payload, errors, again
            return None, errors, again

        started = time.monotonic()
        todo = refs
        rounds = 0
        while True:
            payload, errors, again = await one_pass(todo)
            if payload is not None:
                self._gave_up_until.pop("transcribe", None)
                return payload
            wait = self._retry_wait("transcribe", rounds, started, errors)
            todo = self._ready_again(again) if wait is not None else []
            if not todo:
                break
            rounds += 1
            logger.warning("Transcription: every service is busy or down for now (%s); waiting %.0fs, then retry %d/%d.",
                           " | ".join(errors)[:300], wait, rounds, self.cfg.retry_rounds)
            await self.sleep(wait)
            todo = self._ready_again(todo)
            if not todo:
                break
        if rounds or again:
            self._give_up("transcribe", again)
        note = f" ({rounds} marta qayta urinildi)" if rounds else ""
        await self.alert("failed:transcribe", f"⚠️ Nutqni hech bir AI xizmati taniy olmadi{note}, kompyuterning o'zi "
                         "(whisper) tanidi: " + " | ".join(errors)[:900])
        return None

    async def _scribe(
        self, provider: Provider, ref: ModelRef, api_key: str, audio: bytes, filename: str,
        forced: str | None = None,
    ) -> dict[str, Any] | None:
        """Use Scribe v3 language hints for manual selection and leave Auto unconstrained."""
        fields: dict[str, Any] = {
            "model_id": ref.model,
            "timestamps_granularity": "word",
            "tag_audio_events": "false",
            **{k: str(v) for k, v in ref.params.items()},
        }
        if forced:
            fields["language_code"] = forced
            if ref.model == "scribe_v3":
                alternatives = [code for code in self.cfg.auto_languages if code != forced]
                if alternatives:
                    fields.setdefault("secondary_language_codes", alternatives)
        resp = await self.transport.request(
            "POST", f"{provider.base_url}/speech-to-text",
            headers=auth_headers(provider.name, api_key), data=fields,
            files={"file": (filename, audio, "audio/wav")}, timeout=max(90.0, self.cfg.timeout_sec * 6),
        )
        # Some gateways still speak the previous multipart schema.
        if resp.status in (400, 422) and "secondary_language_codes" in fields and "secondary_language_codes" in resp.text:
            del fields["secondary_language_codes"]
            resp = await self.transport.request(
                "POST", f"{provider.base_url}/speech-to-text", headers=auth_headers(provider.name, api_key),
                data=fields, files={"file": (filename, audio, "audio/wav")}, timeout=max(90., self.cfg.timeout_sec * 6),
            )
        classify_response(resp)
        return scribe_to_verbose(resp.json())

    # Seconds between checks of an unfinished Gladia job (tests set 0).
    poll_sec = 2.0

    async def _gladia(
        self, provider: Provider, ref: ModelRef, api_key: str, audio: bytes, filename: str, language: str | None
    ) -> dict[str, Any] | None:
        """Gladia: upload, start the job, wait for it. Languages are detected per sentence
        (code switching) among AUTO_LANGUAGES (or `?languages=...`)."""
        headers = auth_headers(provider.name, api_key)
        resp = await self.transport.request(
            "POST", f"{provider.base_url}/upload", headers=headers,
            files={"audio": (filename, audio, "audio/wav")}, timeout=max(90.0, self.cfg.timeout_sec * 6),
        )
        classify_response(resp)
        audio_url = (resp.json() or {}).get("audio_url")
        if not audio_url:
            return None
        params = dict(ref.params)
        default = ",".join(self.cfg.auto_languages) or "uz,ru,kk,en"
        langs = [language] if language else [
            x.strip() for x in str(params.pop("languages", default)).split(",") if x.strip()
        ]
        params.pop("languages", None)
        body: dict[str, Any] = {
            "audio_url": audio_url, "model": ref.model,
            "language_config": {"languages": langs, "code_switching": len(langs) > 1},
            **params,
        }
        resp = await self.transport.request(
            "POST", f"{provider.base_url}/pre-recorded", headers=headers, json_body=body,
            timeout=self.cfg.timeout_sec * 2,
        )
        classify_response(resp)
        started = resp.json() or {}
        result_url = started.get("result_url") or (
            f"{provider.base_url}/pre-recorded/{started['id']}" if started.get("id") else None
        )
        if not result_url or not str(result_url).startswith(provider.base_url):
            return None
        deadline = time.monotonic() + max(180.0, self.cfg.timeout_sec * 12)
        while True:
            resp = await self.transport.request("GET", result_url, headers=headers, timeout=self.cfg.timeout_sec)
            classify_response(resp)
            job = resp.json() or {}
            status = job.get("status")
            if status == "done":
                return gladia_to_verbose(job)
            if status == "error":
                raise PermanentApiError(f"gladia job failed: {str(job.get('error_code') or '')[:80]}")
            if time.monotonic() > deadline:
                raise PermanentApiError("gladia job took too long")
            await asyncio.sleep(self.poll_sec)

    async def _deepgram(
        self, provider: Provider, ref: ModelRef, api_key: str, audio: bytes, language: str | None,
        prompt: str | None,
    ) -> dict[str, Any] | None:
        """Deepgram (Nova-3). Uzbek is not supported: skipped for Uzbek videos."""
        params: dict[str, Any] = {"model": ref.model, "smart_format": "true", "punctuate": "true"}
        if language == "uz":
            return None
        if language:
            params["language"] = language
        else:
            params["detect_language"] = "true"
        params.update({k: str(v) for k, v in ref.params.items()})
        query = "&".join(f"{k}={_quote(str(v))}" for k, v in params.items())
        resp = await self.transport.request(
            "POST", f"{provider.base_url}/listen?{query}",
            headers={**auth_headers(provider.name, api_key), "Content-Type": "audio/wav"},
            content=audio, timeout=max(90.0, self.cfg.timeout_sec * 6),
        )
        classify_response(resp)
        out = deepgram_to_verbose(resp.json())
        if out is not None and not language:
            # Auto language: only trust it for languages Nova-3 knows well, and only when it is
            # sure. Uzbek (or unsure) speech goes to the next service rather than come out garbled.
            ok = _DEEPGRAM_AUTO_OK & set(self.cfg.auto_languages or _DEEPGRAM_AUTO_OK)
            if out.get("language") not in ok or float(out.get("language_confidence") or 0) < 0.7:
                logger.info("Deepgram heard %s (confidence %.2f); passing to the next service.",
                            out.get("language"), float(out.get("language_confidence") or 0))
                return None
        return out

    async def _cloudflare(
        self, provider: Provider, ref: ModelRef, api_key: str, audio: bytes, language: str | None,
        prompt: str | None,
    ) -> dict[str, Any] | None:
        """Cloudflare Workers AI Whisper (free daily allowance)."""
        account, _token = split_cloudflare_key(api_key)
        body: dict[str, Any] = {"audio": base64.b64encode(audio).decode("ascii"), "vad_filter": True}
        if language:
            body["language"] = language
        if prompt:
            body["initial_prompt"] = prompt
        body.update(ref.params)
        resp = await self.transport.request(
            "POST", f"{provider.base_url}/{account}/ai/run/{ref.model}",
            headers=auth_headers(provider.name, api_key), json_body=body,
            timeout=max(90.0, self.cfg.timeout_sec * 6),
        )
        classify_response(resp)
        payload = resp.json() or {}
        return cloudflare_to_verbose(payload.get("result") if isinstance(payload, dict) else None)


def _quote(value: str) -> str:
    from urllib.parse import quote

    return quote(value, safe="")


def _segments_from_words(words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    segments: list[dict[str, Any]] = []
    cur: list[dict[str, Any]] = []
    for w in words:
        if cur and (w["start"] - cur[-1]["end"] > 0.8 or cur[-1]["word"].endswith((".", "!", "?", "…"))):
            segments.append({"start": cur[0]["start"], "end": cur[-1]["end"], "text": " ".join(x["word"] for x in cur)})
            cur = []
        cur.append(w)
    if cur:
        segments.append({"start": cur[0]["start"], "end": cur[-1]["end"], "text": " ".join(x["word"] for x in cur)})
    return segments


def _timed_word(text: Any, start: Any, end: Any) -> dict[str, Any] | None:
    word = str(text or "").strip()
    try:
        s, e = float(start), float(end)
    except (TypeError, ValueError):
        return None
    return {"word": word, "start": s, "end": e} if word and e > s else None


def gladia_to_verbose(job: Any) -> dict[str, Any] | None:
    """Gladia's finished job -> Whisper's verbose_json (words + segments with language)."""
    try:
        tr = job["result"]["transcription"]
    except (KeyError, TypeError):
        return None
    words: list[dict[str, Any]] = []
    segments: list[dict[str, Any]] = []
    for utt in tr.get("utterances") or []:
        if not isinstance(utt, dict):
            continue
        utt_words = [w for w in (_timed_word(x.get("word"), x.get("start"), x.get("end"))
                                 for x in utt.get("words") or [] if isinstance(x, dict)) if w]
        if not utt_words:
            continue
        words.extend(utt_words)
        segments.append({"start": utt_words[0]["start"], "end": utt_words[-1]["end"],
                         "text": str(utt.get("text") or " ".join(w["word"] for w in utt_words)).strip(),
                         "language": normalize_lang(utt.get("language"))})
    if not words:
        return None
    langs = tr.get("languages") or []
    duration = (job.get("result", {}).get("metadata") or {}).get("audio_duration") or words[-1]["end"]
    return {"text": str(tr.get("full_transcript") or ""), "language": normalize_lang(langs[0] if langs else None),
            "duration": float(duration), "words": words, "segments": segments}


_DEEPGRAM_AUTO_OK = {"kk", "ru", "en"}


def deepgram_to_verbose(payload: Any) -> dict[str, Any] | None:
    try:
        channel = payload["results"]["channels"][0]
        alt = channel["alternatives"][0]
    except (KeyError, IndexError, TypeError):
        return None
    words = [w for w in (_timed_word(x.get("punctuated_word") or x.get("word"), x.get("start"), x.get("end"))
                         for x in alt.get("words") or [] if isinstance(x, dict)) if w]
    if not words:
        return None
    duration = (payload.get("metadata") or {}).get("duration") or words[-1]["end"]
    return {"text": str(alt.get("transcript") or ""), "language": normalize_lang(channel.get("detected_language")),
            "language_confidence": channel.get("language_confidence"),
            "duration": float(duration), "words": words, "segments": _segments_from_words(words)}


def cloudflare_to_verbose(result: Any) -> dict[str, Any] | None:
    if not isinstance(result, dict):
        return None
    words: list[dict[str, Any]] = []
    for seg in result.get("segments") or []:
        if isinstance(seg, dict):
            words.extend(w for w in (_timed_word(x.get("word"), x.get("start"), x.get("end"))
                                     for x in seg.get("words") or [] if isinstance(x, dict)) if w)
    if not words:
        return None
    info = result.get("transcription_info") or {}
    return {"text": str(result.get("text") or ""), "language": normalize_lang(info.get("language")),
            "duration": float(info.get("duration") or words[-1]["end"]), "words": words,
            "segments": _segments_from_words(words)}


def scribe_to_verbose(payload: Any) -> dict[str, Any] | None:
    """Convert an ElevenLabs Scribe answer into Whisper's verbose_json (words + segments)."""
    if not isinstance(payload, dict):
        return None
    words: list[dict[str, Any]] = []
    for item in payload.get("words") or []:
        if not isinstance(item, dict) or item.get("type", "word") != "word":
            continue
        text = str(item.get("text") or "").strip()
        try:
            start, end = float(item.get("start")), float(item.get("end"))
        except (TypeError, ValueError):
            continue
        if text and end > start:
            words.append({"word": text, "start": start, "end": end})
    if not words:
        return None
    segments: list[dict[str, Any]] = []
    cur: list[dict[str, Any]] = []
    for w in words:
        if cur and (w["start"] - cur[-1]["end"] > 0.8 or cur[-1]["word"].endswith((".", "!", "?", "…"))):
            segments.append({"start": cur[0]["start"], "end": cur[-1]["end"], "text": " ".join(x["word"] for x in cur)})
            cur = []
        cur.append(w)
    if cur:
        segments.append({"start": cur[0]["start"], "end": cur[-1]["end"], "text": " ".join(x["word"] for x in cur)})
    return {
        "text": str(payload.get("text") or ""),
        "language": normalize_lang(payload.get("language_code")),
        "duration": words[-1]["end"],
        "words": words,
        "segments": segments,
    }
