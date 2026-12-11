"""Application configuration and structured logging setup."""

from __future__ import annotations

import logging
import os
import shutil
from dataclasses import dataclass, field
from logging.handlers import RotatingFileHandler
from pathlib import Path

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
    user_hourly_limit: int = 1
    job_timeout_sec: int = 600
    worker_poll_interval_sec: float = 1.5

    # Local transcription & FFmpeg tuning
    whisper_model: str = "small"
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
    # auto = cloud whisper-large-v3 when API_KEYS are set, else local; local = always local
    transcribe_backend: str = "auto"
    api_transcribe_model: str = "whisper-large-v3"
    bot_api_url: str = ""
    # Host folder where the local Bot API server's working dir (/var/lib/telegram-bot-api) is mounted.
    bot_api_files_dir: Path | None = None

    # Optional lightweight LLM API key rotation (for caption/subtitle polish)
    api_keys: list[str] = field(default_factory=list)
    llm_api_base_url: str = "https://api.groq.com/openai/v1"
    llm_model: str = "llama-3.3-70b-versatile"
    key_cooldown_sec: int = 120
    llm_timeout_sec: float = 25.0

    # Optional admin user IDs for /stats
    admin_ids: set[int] = field(default_factory=set)
    # Users without per-user limits: Telegram usernames (without @, any case) or numeric user IDs.
    unlimited_users: frozenset[str] = frozenset({"khissab"})

    def is_unlimited(self, user_id: int, username: str | None) -> bool:
        """True for users exempt from per-user limits (matched by username or numeric ID)."""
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


def load_settings(env_file: str | Path | None = ".env", require_token: bool = True) -> Settings:
    """Load settings from `.env` and environment variables."""
    if env_file is not None:
        load_dotenv(dotenv_path=env_file, override=False)

    bot_token = os.getenv("BOT_TOKEN", "").strip()
    if require_token and not bot_token:
        raise ValueError("BOT_TOKEN is required. Set it in .env or environment variables.")

    whisper_lang = os.getenv("WHISPER_LANGUAGE", "").strip() or None
    local_api = os.getenv("BOT_API_URL", "").strip().rstrip("/")
    files_dir = os.getenv("BOT_API_FILES_DIR", "").strip()

    return Settings(
        bot_token=bot_token,
        db_path=Path(os.getenv("DB_PATH", "data/bot.db")),
        tmp_dir=Path(os.getenv("TMP_DIR", "tmp")),
        log_dir=Path(os.getenv("LOG_DIR", "logs")),
        log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper(),
        max_duration_sec=_parse_int("MAX_DURATION_SEC", 120),
        max_file_mb=_parse_int("MAX_FILE_MB", LOCAL_API_MAX_MB if local_api else CLOUD_API_DOWNLOAD_MB),
        max_output_mb=_parse_int("MAX_OUTPUT_MB", LOCAL_API_OUTPUT_MB if local_api else CLOUD_API_OUTPUT_MB),
        max_queue_size=_parse_int("MAX_QUEUE_SIZE", 25),
        user_max_active_jobs=_parse_int("USER_MAX_ACTIVE_JOBS", 1),
        user_hourly_limit=_parse_int("USER_HOURLY_LIMIT", 1),
        job_timeout_sec=_parse_int("JOB_TIMEOUT_SEC", 600),
        worker_poll_interval_sec=_parse_float("WORKER_POLL_INTERVAL_SEC", 1.5),
        whisper_model=os.getenv("WHISPER_MODEL", "small").strip(),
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
        api_transcribe_model=os.getenv("API_TRANSCRIBE_MODEL", "whisper-large-v3").strip(),
        bot_api_url=local_api,
        bot_api_files_dir=Path(files_dir).expanduser().resolve() if files_dir else None,
        api_keys=_parse_csv("API_KEYS"),
        llm_api_base_url=os.getenv("LLM_API_BASE_URL", "https://api.groq.com/openai/v1").strip().rstrip("/"),
        llm_model=os.getenv("LLM_MODEL", "llama-3.3-70b-versatile").strip(),
        key_cooldown_sec=_parse_int("KEY_COOLDOWN_SEC", 120),
        llm_timeout_sec=_parse_float("LLM_TIMEOUT_SEC", 25.0),
        admin_ids=_parse_int_set("ADMIN_IDS"),
        unlimited_users=frozenset(
            u.lstrip("@").lower() for u in _parse_csv("UNLIMITED_USERS") or ["khissab"]
        ),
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
