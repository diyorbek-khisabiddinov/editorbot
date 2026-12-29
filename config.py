"""Application configuration and structured logging setup."""

from __future__ import annotations

import dataclasses
import logging
import os
import re
import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field
from logging.handlers import RotatingFileHandler
from pathlib import Path

from ai_router import DEFAULT_CHAINS, JOBS, KNOWN_PROVIDERS, AiSettings, normalize_lang
from subscription import SubscriptionSettings, normalize_channel
from downloader import LinkSettings, parse_link_settings  # noqa: I001  (kept apart for merges)
from payments import PaymentSettings, parse_payment_settings
from retention import RetentionSettings, parse_retention_settings
from script_bot import ScriptSettings, parse_script_settings
from teleprompter import TeleprompterSettings, parse_teleprompter_settings
from miniapp import MiniAppSettings, parse_miniapp_settings
from app_upload import AppUploadSettings, parse_app_upload_settings

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - optional during minimal test runs
    def load_dotenv(*_args: object, **_kwargs: object) -> bool:
        return False


def _parse_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return int(raw.strip())


def _free_videos_per_day(raw: str | None, default: int = 2) -> int:
    """Free videos per calendar day: a whole number from 0 (none) to 100; a bad value keeps 2."""
    if raw is None or not raw.strip():
        return default
    try:
        value = int(float(raw.strip()))
    except ValueError:
        return default
    return min(100, max(0, value))


def _parse_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return float(raw.strip())


def _parse_csv(name: str) -> list[str]:
    raw = os.getenv(name, "")
    return [item.strip() for item in raw.split(",") if item.strip()]


def _detect_binary(env_name: str, name: str) -> str:
    """Prefer an explicit env path, then Homebrew's ffmpeg-full (has libass), then PATH."""
    explicit = os.getenv(env_name, "").strip()
    if explicit:
        return explicit
    for prefix in ("/opt/homebrew/opt/ffmpeg-full/bin", "/usr/local/opt/ffmpeg-full/bin"):
        candidate = Path(prefix) / name
        if candidate.exists():
            return str(candidate)
    return shutil.which(name) or name


def _parse_int_set(name: str) -> set[int]:
    result: set[int] = set()
    for item in _parse_csv(name):
        try:
            result.add(int(item))
        except ValueError:
            continue
    return result


# Telegram file limits for bots: cloud Bot API vs a local Bot API server in --local mode.
CLOUD_API_DOWNLOAD_MB = 20
CLOUD_API_OUTPUT_MB = 48
LOCAL_API_MAX_MB = 2000
LOCAL_API_OUTPUT_MB = 1900
# MAX_FILE_MB / MAX_OUTPUT_MB at or below this were set for the cloud server (old .env had 150).
OLD_CLOUD_FILE_MB = 150
# Working directory of the official telegram-bot-api server (paths returned by getFile start here).
LOCAL_API_WORKDIR = Path("/var/lib/telegram-bot-api")

# Processing budget per second of input (transcribe + face track + full render on a weak CPU).
JOB_SEC_PER_VIDEO_SEC = 10


@dataclass(frozen=True)
class Settings:
    """Runtime settings loaded from environment variables."""

    bot_token: str
    db_path: Path = Path("data/bot.db")
    tmp_dir: Path = Path("tmp")
    log_dir: Path = Path("logs")
    log_level: str = "INFO"

    # Resource & queue limits (tuned for 8 GB RAM, 7th-gen CPU)
    max_duration_sec: int = 120
    # Telegram's cloud Bot API lets bots download <= 20 MB and upload <= 50 MB. With a local
    # Bot API server (BOT_API_URL, --local mode) both go up to Telegram's 2000 MB maximum,
    # so the only practical limit left is MAX_DURATION_SEC.
    max_file_mb: int = 20
    max_output_mb: int = 48
    max_queue_size: int = 25
    user_max_active_jobs: int = 1
    # Free edits: FREE_VIDEOS_PER_DAY videos per calendar day (default 2), at any hour; unused
    # ones do not pile up. The day starts at 00:00 on the FREE_DAY_UTC_OFFSET clock (default
    # UTC+5: Almaty / all of Kazakhstan). 0 = no hourly limit. More than that comes from invite
    # bonus videos and video packs bought with Stars (payments.py).
    user_hourly_limit: int = 0
    user_daily_limit: int = 2
    free_day_utc_offset: float = 5.0
    job_timeout_sec: int = 600
    worker_poll_interval_sec: float = 1.5

    # Local transcription & FFmpeg tuning
    whisper_model: str = "large-v3-turbo"
    whisper_model_uz: str = "yuldashev222/whisper-small-uz-v1-ct2"
    whisper_model_kk: str = "d1nagul00/kazakh-whisper-turbo-ct2"
    whisper_compute_type: str = "int8"
    whisper_threads: int = 4
    whisper_language: str | None = None
    whisper_beam_size: int = 5
    ffmpeg_threads: int = 2
    ffmpeg_preset: str = "veryfast"
    video_crf: int = 20
    ffmpeg_bin: str = "ffmpeg"
    ffprobe_bin: str = "ffprobe"
    fonts_dir: Path = Path("fonts")
    # auto = cloud transcription (AI_TRANSCRIBE chain) when a provider key is set, else local;
    # local = always local faster-whisper
    transcribe_backend: str = "auto"
    bot_api_url: str = ""
    # Host folder where the local Bot API server's working dir (/var/lib/telegram-bot-api) is mounted.
    bot_api_files_dir: Path | None = None
    # Seconds the bot waits at start for the local Bot API server before it uses the cloud API.
    bot_api_wait_sec: float = 45.0
    # Set when .env asked for more than the cloud Bot API can do and the limit was lowered.
    file_limit_note: str = ""

    # Providers, keys and per-job model chains (see ai_router.py and .env.example)
    ai: AiSettings = field(default_factory=AiSettings)
    ai_full_review: bool = True
    ai_listen_max_min: float = 20.0  # longest audio sent to the audio-checking model (minutes)
    ai_listen_window_sec: float = 60.0  # audio per listen request; longer videos are checked in parts
    # Names, brands and terms the speaker uses, spelled as they must appear in subtitles.
    stt_vocabulary: tuple[str, ...] = ()

    # Admins: numeric ids, plus usernames tied to the first account that uses them (admins.py).
    # The set is filled at runtime with the ids of admins found by username.
    admin_ids: set[int] = field(default_factory=set)
    admin_usernames: frozenset[str] = frozenset({"khissabcom", "khissab"})
    # Hour (0-23, this PC's clock) for a short daily /stats summary to admins; -1 = off.
    stats_daily_hour: int = -1
    # Users without link download limits: Telegram usernames (without @, any case) or numeric user IDs.
    unlimited_users: frozenset[str] = frozenset({"khissab"})
    # Channel users must join before the bot works for them (REQUIRED_CHANNEL; off when empty).
    subscription: SubscriptionSettings = field(default_factory=SubscriptionSettings)
    # Videos downloaded from links (Instagram, TikTok...): own small queue, see downloader.py.
    links: LinkSettings = field(default_factory=LinkSettings)
    # Bringing people back: reminders, invites, buttons under a finished video.
    retention: RetentionSettings = field(default_factory=RetentionSettings)
    # Video packs paid with Telegram Stars (payments.py): PAYMENTS, STARS_PACKS, PAY_SUPPORT.
    payments: PaymentSettings = field(default_factory=PaymentSettings)
    # /script: Reels script + 3 hooks from a topic, free (SCRIPTS_PER_DAY, see script_bot.py).
    scripts: ScriptSettings = field(default_factory=ScriptSettings)
    # Teleprompter (Mini App page on GitHub Pages, or an .html file): TELEPROMPTER, TELEPROMPTER_URL.
    teleprompter: TeleprompterSettings = field(default_factory=TeleprompterSettings)
    # The bot's Mini App (docs/app on GitHub Pages): MINI_APP, MINI_APP_URL, MINI_APP_CHECK.
    miniapp: MiniAppSettings = field(default_factory=MiniAppSettings)
    # Videos filmed in the Mini App (app_upload.py): APP_UPLOAD, APP_UPLOAD_URL, APP_UPLOAD_PORT, APP_UPLOAD_MAX_MB.
    app_upload: AppUploadSettings = field(default_factory=AppUploadSettings)

    def is_unlimited(self, user_id: int, username: str | None) -> bool:
        """True for users exempt from link download limits (matched by username or numeric ID)."""
        return str(user_id) in self.unlimited_users or (
            bool(username) and username.lower() in self.unlimited_users  # type: ignore[union-attr]
        )

    @property
    def duration_limit_with_grace(self) -> float:
        """Duration actually enforced: Telegram rounds durations, so a 120.6s clip reports 121s."""
        return self.max_duration_sec + 2.0

    def timeout_for(self, duration_sec: float) -> int:
        """Job timeout scaled to the clip: JOB_TIMEOUT_SEC is the floor, ~10 s of work per second of video."""
        return max(self.job_timeout_sec, int(duration_sec * JOB_SEC_PER_VIDEO_SEC))

    @property
    def max_file_bytes(self) -> int:
        return self.max_file_mb * 1024 * 1024

    @property
    def local_bot_api(self) -> bool:
        return bool(self.bot_api_url)

    def transfer_timeout(self, size_bytes: float) -> float:
        """Seconds one Telegram file transfer (download, getFile on a local server, upload) may take.

        A slow network moves ~1 MB in a few seconds, so a fixed 60 s cut big files off halfway
        ("Request timeout error"). Allow ~8 s per MB on top of 2 minutes, up to an hour.
        """
        mb = max(0.0, float(size_bytes or 0)) / 1048576
        return float(min(3600, 120 + int(mb * 8)))

    def as_cloud(self, note: str = "") -> "Settings":
        """The same settings on Telegram's cloud Bot API (its 20 MB / 50 MB limits)."""
        return dataclasses.replace(
            self,
            bot_api_url="",
            bot_api_files_dir=None,
            max_file_mb=min(self.max_file_mb, CLOUD_API_DOWNLOAD_MB),
            max_output_mb=min(self.max_output_mb, CLOUD_API_OUTPUT_MB),
            file_limit_note=note or self.file_limit_note,
        )


def _csv(raw: str | None) -> list[str]:
    return [item.strip() for item in (raw or "").split(",") if item.strip()]


# Characters a copy-paste can bring along that are never part of a key: quotes, backticks,
# zero-width spaces, the UTF-8 BOM Notepad writes.
_KEY_JUNK = "\"'`\u200b\u200c\u200d\u2060\ufeff\u00a0"
_KEY_SPLIT = re.compile(r"[,;\s]+")


def _api_keys(raw: str | None) -> list[str]:
    """Keys from one variable: separated by commas, ';' or spaces (no key contains those),
    with stray quotes and invisible characters removed. Order kept, repeats dropped."""
    keys: list[str] = []
    for item in _KEY_SPLIT.split(raw or ""):
        key = item.strip(_KEY_JUNK + " \t\r\n")
        for ch in _KEY_JUNK:
            key = key.replace(ch, "")
        if key and key not in keys:
            keys.append(key)
    return keys


def is_key_var(name: str) -> bool:
    """Environment variables that hold API keys."""
    return name == "API_KEYS" or name.endswith("_API_KEYS") or name.endswith("_API_KEY")


def parse_ai_settings(env: Mapping[str, str], sources: Mapping[str, str] | None = None) -> AiSettings:
    """Read providers, keys and chains from the environment.

    * `<PROVIDER>_API_KEYS` (or `_API_KEY`), comma-separated, for groq, gemini, mistral,
      openrouter, openai, or any provider declared with `AI_PROVIDER_<NAME>_URL`.
    * `AI_TRANSCRIBE`, `AI_EDIT`, `AI_LIGHT`, `AI_SCRIPT`: `provider:model` chains, tried in order.
    * Legacy single-provider settings (`API_KEYS`, `LLM_API_BASE_URL`, `LLM_MODEL`,
      `API_TRANSCRIBE_MODEL`) still work: they are mapped onto the matching provider.
    """
    urls: dict[str, str] = {}
    for key, value in env.items():
        m = re.fullmatch(r"AI_PROVIDER_([A-Z0-9_]+)_URL", key)
        if m and value.strip():
            urls[m.group(1).lower()] = value.strip().rstrip("/")
    all_urls = {**KNOWN_PROVIDERS, **urls}
    sources = sources or {}
    keys: dict[str, list[str]] = {}
    key_sources: dict[str, str] = {}

    def where(var: str) -> str:
        return f"{var} ({sources[var]})" if var in sources else var

    for name in all_urls:
        up = name.upper()
        # Both spellings count: a new key put on GROQ_API_KEY next to an old GROQ_API_KEYS
        # line is still used (a rejected key only makes the next one be tried).
        found = [(var, _api_keys(env.get(var))) for var in (f"{up}_API_KEYS", f"{up}_API_KEY")]
        keys[name] = list(dict.fromkeys(k for _var, ks in found for k in ks))
        used = [where(var) for var, ks in found if ks]
        if used:
            key_sources[name] = ", ".join(used)
    chains = {job: (env.get(f"AI_{job.upper()}") or "").strip() for job in JOBS}

    legacy_keys = _api_keys(env.get("API_KEYS"))
    if legacy_keys:
        legacy_url = (env.get("LLM_API_BASE_URL") or KNOWN_PROVIDERS["groq"]).strip().rstrip("/")
        name = next((n for n, u in all_urls.items() if u.rstrip("/") == legacy_url), None)
        if name is None:
            name = "legacy"
            urls[name] = legacy_url
        keys[name] = list(dict.fromkeys(keys.get(name, []) + legacy_keys))
        key_sources[name] = ", ".join(x for x in (key_sources.get(name, ""), where("API_KEYS")) if x)
        legacy_llm = (env.get("LLM_MODEL") or "").strip()
        legacy_stt = (env.get("API_TRANSCRIBE_MODEL") or "").strip()
        for job, model in (("edit", legacy_llm), ("light", legacy_llm), ("transcribe", legacy_stt)):
            if model and not chains[job]:
                chains[job] = f"{name}:{model},{DEFAULT_CHAINS[job]}"

    cache_path = (env.get("AI_CACHE_PATH") or "data/ai_cache.db").strip()
    return AiSettings(
        provider_urls=urls,
        provider_keys={k: v for k, v in keys.items() if v},
        key_sources={k: v for k, v in key_sources.items() if keys.get(k)},
        chains={k: v for k, v in chains.items() if v},
        timeout_sec=float((env.get("LLM_TIMEOUT_SEC") or "25").strip()),
        wait_for_best_sec=max(0.0, float((env.get("AI_WAIT_FOR_BEST_SEC") or "65").strip())),
        retry_rounds=max(0, int((env.get("AI_RETRY_ROUNDS") or "2").strip())),
        retry_wait_sec=max(0.0, float((env.get("AI_RETRY_WAIT_SEC") or "20").strip())),
        retry_max_sec=max(0.0, float((env.get("AI_RETRY_MAX_SEC") or "120").strip())),
        auto_languages=tuple(
            normalize_lang(x) or x for x in (_csv(env.get("AUTO_LANGUAGES")) or ["uz", "ru", "kk", "en"])
        ),
        key_cooldown_sec=int((env.get("KEY_COOLDOWN_SEC") or "120").strip()),
        cache_path=Path(cache_path) if cache_path else None,
        cache_days=float((env.get("AI_CACHE_DAYS") or "30").strip()),
        check_models=(env.get("AI_CHECK_MODELS") or "1").strip().lower() not in ("0", "false", "no", "off"),
        alert_cooldown_sec=int((env.get("AI_ALERT_COOLDOWN_SEC") or "3600").strip()),
    )


def _keys_from_env_file(env_file: str | Path) -> tuple[dict[str, str], list[str]]:
    """API keys: .env wins over a variable of the same name already set on the PC.

    A GROQ_API_KEYS set once in Windows (setx, System Properties) would otherwise hide the key
    written in .env forever, and the bot would keep sending the old key. Returns where each key
    variable came from, and a note for the admins for every variable .env replaced.
    """
    sources: dict[str, str] = {}
    notes: list[str] = []
    try:
        from dotenv import dotenv_values
    except ImportError:  # pragma: no cover - optional during minimal test runs
        return sources, notes
    path = Path(env_file)
    file_values = dotenv_values(path) if path.is_file() else {}
    for name, value in file_values.items():
        if not name or not is_key_var(name) or not (value or "").strip():
            continue
        sources[name] = ".env"
        current = os.environ.get(name)
        if current is not None and _api_keys(current) != _api_keys(value):
            os.environ[name] = value or ""
            notes.append(
                f"{name}: kompyuterda (Windows muhit o'zgaruvchisi) boshqa qiymat bor edi, "
                ".env dagisi ishlatildi. Eskisini o'chirish mumkin."
            )
    for name in os.environ:
        if is_key_var(name) and name not in sources and os.environ[name].strip():
            sources[name] = "kompyuter muhit o'zgaruvchisi, .env da yo'q"
    return sources, notes


def _utc_offset(raw: str | None, default: float) -> float:
    """"5", "+5", "UTC+5", "-3.5" -> hours; anything else (or out of range) -> default."""
    text = (raw or "").strip().upper().replace("UTC", "").replace("GMT", "")
    try:
        value = float(text.replace("+", "")) if text else default
    except ValueError:
        return default
    return value if -12 <= value <= 14 else default


def load_settings(env_file: str | Path | None = ".env", require_token: bool = True) -> Settings:
    """Load settings from `.env` and environment variables."""
    key_sources: dict[str, str] = {}
    key_notes: list[str] = []
    if env_file is not None:
        load_dotenv(dotenv_path=env_file, override=False)
        key_sources, key_notes = _keys_from_env_file(env_file)

    bot_token = os.getenv("BOT_TOKEN", "").strip()
    if require_token and not bot_token:
        raise ValueError("BOT_TOKEN is required. Set it in .env or environment variables.")

    whisper_lang = os.getenv("WHISPER_LANGUAGE", "").strip() or None
    local_api = os.getenv("BOT_API_URL", "").strip().rstrip("/")
    files_dir = os.getenv("BOT_API_FILES_DIR", "").strip()
    max_file_mb = _parse_int("MAX_FILE_MB", LOCAL_API_MAX_MB if local_api else CLOUD_API_DOWNLOAD_MB)
    max_output_mb = _parse_int("MAX_OUTPUT_MB", LOCAL_API_OUTPUT_MB if local_api else CLOUD_API_OUTPUT_MB)
    limit_note = ""
    if local_api and (max_file_mb <= OLD_CLOUD_FILE_MB or max_output_mb <= OLD_CLOUD_FILE_MB):
        # Lines such as MAX_FILE_MB=150 or 20 were written for the cloud server; with the local
        # server they would only hold big videos back, so the local limits are used instead.
        old_values = []
        if max_file_mb <= OLD_CLOUD_FILE_MB:
            old_values.append(f"MAX_FILE_MB={max_file_mb}")
            max_file_mb = LOCAL_API_MAX_MB
        if max_output_mb <= OLD_CLOUD_FILE_MB:
            old_values.append(f"MAX_OUTPUT_MB={max_output_mb}")
            max_output_mb = LOCAL_API_OUTPUT_MB
        logging.getLogger(__name__).info(
            "Local Bot API server: ignoring %s from .env (left from the cloud setup); using %d / %d MB.",
            " and ".join(old_values), max_file_mb, max_output_mb,
        )
    if not local_api and (max_file_mb > CLOUD_API_DOWNLOAD_MB or max_output_mb > CLOUD_API_OUTPUT_MB):
        # Telegram's cloud server refuses bigger files whatever .env says ("file is too big"),
        # so an old MAX_FILE_MB=150 only let big videos into the queue to fail there.
        limit_note = (
            f"Chatga hozir {CLOUD_API_DOWNLOAD_MB} MB gacha video yuborsa bo'ladi: Telegram botlarga shuncha "
            f"ruxsat beradi, .env dagi MAX_FILE_MB={max_file_mb} buni o'zgartirmaydi. Ilovadan kattaroq video ham ketadi."
        )
        if not (os.getenv("TELEGRAM_API_ID", "").strip() and os.getenv("TELEGRAM_API_HASH", "").strip()):
            limit_note += (
                " Chatda ham 2 GB gacha ochish uchun my.telegram.org saytidan ikkita kalit olib, botga yuboring:\n"
                "/setkey TELEGRAM_API_ID raqam\n/setkey TELEGRAM_API_HASH kalit"
            )
        max_file_mb = min(max_file_mb, CLOUD_API_DOWNLOAD_MB)
        max_output_mb = min(max_output_mb, CLOUD_API_OUTPUT_MB)

    return Settings(
        bot_token=bot_token,
        db_path=Path(os.getenv("DB_PATH", "data/bot.db")),
        tmp_dir=Path(os.getenv("TMP_DIR", "tmp")),
        log_dir=Path(os.getenv("LOG_DIR", "logs")),
        log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper(),
        max_duration_sec=_parse_int("MAX_DURATION_SEC", 120),
        max_file_mb=max_file_mb,
        max_output_mb=max_output_mb,
        max_queue_size=_parse_int("MAX_QUEUE_SIZE", 25),
        user_max_active_jobs=_parse_int("USER_MAX_ACTIVE_JOBS", 1),
        job_timeout_sec=_parse_int("JOB_TIMEOUT_SEC", 600),
        worker_poll_interval_sec=_parse_float("WORKER_POLL_INTERVAL_SEC", 1.5),
        whisper_model=os.getenv("WHISPER_MODEL", Settings.whisper_model).strip(),
        whisper_model_uz=os.getenv("WHISPER_MODEL_UZ", Settings.whisper_model_uz).strip(),
        whisper_model_kk=os.getenv("WHISPER_MODEL_KK", Settings.whisper_model_kk).strip(),
        whisper_compute_type=os.getenv("WHISPER_COMPUTE_TYPE", "int8").strip(),
        whisper_threads=_parse_int("WHISPER_THREADS", 4),
        whisper_language=whisper_lang,
        whisper_beam_size=_parse_int("WHISPER_BEAM_SIZE", 5),
        ffmpeg_threads=_parse_int("FFMPEG_THREADS", 2),
        ffmpeg_preset=os.getenv("FFMPEG_PRESET", "veryfast").strip(),
        video_crf=_parse_int("VIDEO_CRF", 20),
        ffmpeg_bin=_detect_binary("FFMPEG_BIN", "ffmpeg"),
        ffprobe_bin=_detect_binary("FFPROBE_BIN", "ffprobe"),
        fonts_dir=Path(os.getenv("FONTS_DIR", "fonts")),
        transcribe_backend=os.getenv("TRANSCRIBE_BACKEND", "auto").strip().lower(),
        bot_api_url=local_api,
        bot_api_files_dir=Path(files_dir).expanduser().resolve() if files_dir else None,
        bot_api_wait_sec=_parse_float("BOT_API_WAIT_SEC", 45.0),
        file_limit_note=limit_note,
        ai=dataclasses.replace(parse_ai_settings(os.environ, key_sources), key_notes=key_notes),
        ai_full_review=os.getenv("AI_FULL_REVIEW", "1").strip().lower() not in {"0", "false", "no", "off"},
        ai_listen_max_min=float(os.getenv("AI_LISTEN_MAX_MIN", "20").strip() or 20),
        ai_listen_window_sec=max(30.0, float(os.getenv("AI_LISTEN_WINDOW_SEC", "60").strip() or 60)),
        stt_vocabulary=tuple(dict.fromkeys(_parse_csv("STT_VOCABULARY")))[:60],
        admin_ids=_parse_int_set("ADMIN_IDS"),
        admin_usernames=frozenset(
            u.lstrip("@").lower()
            for u in (_parse_csv("ADMIN_USERNAMES") if "ADMIN_USERNAMES" in os.environ else ["khissabcom", "khissab"])
        ),
        stats_daily_hour=_parse_int("STATS_DAILY_HOUR", -1),
        unlimited_users=frozenset(
            u.lstrip("@").lower() for u in _parse_csv("UNLIMITED_USERS") or ["khissab"]
        ),
        subscription=SubscriptionSettings(
            channel=normalize_channel(os.getenv("REQUIRED_CHANNEL")),
            url=os.getenv("REQUIRED_CHANNEL_URL", "").strip(),
            cache_sec=_parse_float("REQUIRED_CHANNEL_CACHE_SEC", 600.0),
        ),
        links=parse_link_settings(os.environ),
        retention=parse_retention_settings(os.environ),
        payments=parse_payment_settings(os.environ),
        user_daily_limit=_free_videos_per_day(os.getenv("FREE_VIDEOS_PER_DAY")),
        free_day_utc_offset=_utc_offset(os.getenv("FREE_DAY_UTC_OFFSET"), 5.0),
        scripts=parse_script_settings(os.environ, _utc_offset(os.getenv("FREE_DAY_UTC_OFFSET"), 5.0)),
        teleprompter=parse_teleprompter_settings(os.environ),
        miniapp=parse_miniapp_settings(os.environ),
        app_upload=parse_app_upload_settings(os.environ),
    )


def ensure_directories(settings: Settings) -> None:
    """Create required runtime directories if they do not exist."""
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    settings.tmp_dir.mkdir(parents=True, exist_ok=True)
    settings.log_dir.mkdir(parents=True, exist_ok=True)


def setup_logging(settings: Settings) -> None:
    """Configure structured console and rotating file logging (`logs/bot.log`)."""
    ensure_directories(settings)
    log_file = settings.log_dir / "bot.log"

    level = getattr(logging, settings.log_level, logging.INFO)
    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    root_logger = logging.getLogger()
    root_logger.setLevel(level)
    root_logger.handlers.clear()

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=5 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setLevel(level)
    file_handler.setFormatter(formatter)

    console_handler = logging.StreamHandler()
    console_handler.setLevel(level)
    console_handler.setFormatter(formatter)

    root_logger.addHandler(file_handler)
    root_logger.addHandler(console_handler)

    # Keep noisy third-party loggers reasonable
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
