"""Telegram's official local Bot API server, started next to the bot so it can take files up to 2 GB.

Telegram's cloud Bot API lets a bot download at most 20 MB and upload 50 MB. The open-source
`telegram-bot-api` server in `--local` mode lifts both to 2000 MB. run.py starts it before the
bot when all of these hold:

- TELEGRAM_API_ID and TELEGRAM_API_HASH are set (in .env or the environment; from my.telegram.org),
- the program is found: BOT_API_BIN, or bot-api/telegram-bot-api.exe (Windows) /
  bot-api/telegram-bot-api, or `telegram-bot-api` on PATH,
- BOT_API_URL is empty or points to this PC (127.0.0.1 / localhost),
- BOT_API_LOCAL_SERVER is not 0.

The server listens on 127.0.0.1 only, keeps its files in data/bot-api-server and is started
again if it stops. When BOT_API_URL is empty the bot is pointed at it automatically.

A missing program (Windows, 64-bit Linux) is downloaded by itself (get_bot_api.py: this repository's own
build, SHA-256 checked). If run.py did not start the server (an older run.py that was running
when /update installed this), bot.py starts it instead, so nothing has to be restarted by hand.

Only the standard library is used here: run.py imports this module.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

DEFAULT_PORT = 8081
SERVER_DIR = Path("data") / "bot-api-server"
# Downloaded files older than this are removed when the server starts (they are only kept so
# "another style" on a recent video does not download it again).
KEEP_FILES_DAYS = 3.0
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}
NOT_FOUND = "telegram-bot-api program not found"
# Set for bot.py by whoever started the server, so it is not started twice.
STARTED_ENV = "EDITORBOT_BOT_API_STARTED"


def read_env_file(path: Path) -> dict[str, str]:
    """KEY=value lines of a .env file (no variable expansion), like python-dotenv reads them."""
    values: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return values
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        if key:
            values[key] = value
    return values


def merged_env(root: Path, environ: dict[str, str] | None = None) -> dict[str, str]:
    """The environment the bot will see: real environment variables win, .env fills the rest.

    Empty values in the environment count as unset, so an empty Windows variable does not hide
    a value written in .env.
    """
    env = dict(os.environ if environ is None else environ)
    for key, value in read_env_file(root / ".env").items():
        if not env.get(key, "").strip():
            env[key] = value
    return env


def find_binary(root: Path, env: dict[str, str]) -> Path | None:
    explicit = env.get("BOT_API_BIN", "").strip().strip('"')
    if explicit:
        path = Path(explicit).expanduser()
        if not path.is_absolute():
            path = root / path
        return path if path.is_file() else None
    names = ["telegram-bot-api.exe", "telegram-bot-api"] if os.name == "nt" else ["telegram-bot-api"]
    for folder in (root / "bot-api", root / "bot-api" / "bin"):
        for name in names:
            candidate = folder / name
            if candidate.is_file():
                return candidate
    found = shutil.which("telegram-bot-api")
    return Path(found) if found else None


@dataclass
class ServerPlan:
    """What run.py should do about the local server, and why (for the console)."""

    start: bool
    reason: str
    binary: Path | None = None
    port: int = DEFAULT_PORT
    url: str = ""  # BOT_API_URL to give the bot when .env has none
    workdir: Path | None = None
    env: dict[str, str] = field(default_factory=dict)

    def command(self) -> list[str]:
        assert self.binary is not None and self.workdir is not None
        return [
            str(self.binary),
            "--local",
            f"--http-port={self.port}",
            "--http-ip-address=127.0.0.1",
            f"--dir={self.workdir}",
            f"--temp-dir={self.workdir / 'temp'}",
            f"--log={self.workdir / 'server.log'}",
            "--verbosity=1",
        ]


def plan(root: Path, env: dict[str, str]) -> ServerPlan:
    api_id = env.get("TELEGRAM_API_ID", "").strip()
    api_hash = env.get("TELEGRAM_API_HASH", "").strip()
    if env.get("BOT_API_LOCAL_SERVER", "").strip().lower() in {"0", "false", "no", "off"}:
        return ServerPlan(False, "BOT_API_LOCAL_SERVER=0")
    if not api_id or not api_hash:
        return ServerPlan(False, "no TELEGRAM_API_ID / TELEGRAM_API_HASH")
    if not api_id.isdigit():
        return ServerPlan(False, "TELEGRAM_API_ID must be a number (from my.telegram.org)")
    url = env.get("BOT_API_URL", "").strip().rstrip("/")
    port = DEFAULT_PORT
    if url:
        parsed = urlparse(url)
        if (parsed.hostname or "").lower() not in _LOCAL_HOSTS:
            return ServerPlan(False, f"BOT_API_URL points to another machine ({parsed.hostname})")
        port = parsed.port or DEFAULT_PORT
    binary = find_binary(root, env)
    if binary is None:
        return ServerPlan(
            False,
            f"{NOT_FOUND}: put it in the bot-api folder (see README, "
            "\"Large videos\") or set BOT_API_BIN",
        )
    server_env = {"TELEGRAM_API_ID": api_id, "TELEGRAM_API_HASH": api_hash}
    return ServerPlan(
        True,
        "ok",
        binary=binary,
        port=port,
        url="" if url else f"http://127.0.0.1:{port}",
        workdir=(root / SERVER_DIR).resolve(),
        env=server_env,
    )


def clean_old_files(workdir: Path, days: float = KEEP_FILES_DAYS, now: float | None = None) -> int:
    """Delete videos the server downloaded more than `days` ago. Returns how many were removed."""
    if not workdir.is_dir():
        return 0
    cutoff = (time.time() if now is None else now) - days * 86400
    removed = 0
    for path in workdir.rglob("*"):
        try:
            if path.is_file() and path.suffix.lower() not in {".binlog", ".db", ".log"} \
                    and "temp" not in path.relative_to(workdir).parts[:1] \
                    and path.parent != workdir and path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except OSError:
            continue
    return removed


class LocalServer:
    """Runs the server as a child process and starts it again if it stops."""

    def __init__(self, server_plan: ServerPlan, log=print) -> None:  # noqa: ANN001
        self.plan = server_plan
        self.log = log
        self.proc: subprocess.Popen | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._console = None

    def _spawn(self) -> None:
        workdir = self.plan.workdir
        assert workdir is not None
        (workdir / "temp").mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env.update(self.plan.env)  # api id/hash go by environment, not on the command line
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
        if self._console is None:
            self._console = open(workdir / "console.log", "ab")  # noqa: SIM115 - kept open while running
        self.proc = subprocess.Popen(
            self.plan.command(), env=env, stdout=self._console, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, creationflags=flags,
        )

    def start(self) -> None:
        assert self.plan.workdir is not None
        removed = clean_old_files(self.plan.workdir)
        if removed:
            self.log(f"Local Bot API server: removed {removed} old downloaded file(s).")
        self._spawn()
        self.log(f"Local Bot API server started ({self.plan.binary.name}, port {self.plan.port}); "
                 "videos up to 2 GB.")
        self._thread = threading.Thread(target=self._watch, name="bot-api-server", daemon=True)
        self._thread.start()

    def _watch(self) -> None:
        delay = 2.0
        while not self._stop.wait(2.0):
            proc = self.proc
            if proc is None or proc.poll() is None:
                continue
            self.log(f"Local Bot API server stopped (exit code {proc.returncode}); starting it again "
                     f"in {int(delay)} s. Details: {self.plan.workdir / 'server.log'}")
            if self._stop.wait(delay):
                break
            try:
                self._spawn()
            except OSError as exc:
                self.log(f"Could not start the local Bot API server: {exc}")
            delay = min(delay * 2, 120.0)

    def stop(self) -> None:
        self._stop.set()
        proc = self.proc
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        if self._console is not None:
            self._console.close()
            self._console = None


def _has_download() -> bool:
    try:
        from get_bot_api import release_for
    except Exception:  # noqa: BLE001 - a separate file that could be missing
        return sys.platform == "win32"
    return release_for() is not None


def can_download(server_plan: ServerPlan, env: dict[str, str]) -> bool:
    """True when only the program is missing and there is a download for this computer."""
    return (not server_plan.start and server_plan.reason.startswith(NOT_FOUND)
            and _has_download() and not env.get("BOT_API_BIN", "").strip()
            # On Linux an address of its own means Docker (docker-compose.yml): leave that alone.
            and (sys.platform == "win32" or not env.get("BOT_API_URL", "").strip()))


def download_program(root: Path, log=print) -> tuple[bool, str]:  # noqa: ANN001
    """get_bot_api.download, never raising (it is a separate file that could be missing)."""
    try:
        sys.path.insert(0, str(root))
        try:
            import get_bot_api
        finally:
            sys.path.pop(0)
        return get_bot_api.download(root, log=log)
    except Exception as exc:  # noqa: BLE001
        return False, f"download failed: {exc}"


def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    try:
        with socket.create_connection((host, port), timeout=1.0):
            return True
    except OSError:
        return False


def start_if_configured(root: Path, child_env, log=print, *, download=None):  # noqa: ANN001
    """Start the server when it is set up; add BOT_API_URL to `child_env` if .env has none.

    `download(root, log) -> (ok, message)` is called once when only the program is missing
    (Windows). Returns the LocalServer, or None when it was not started here.
    """
    try:
        env = merged_env(root)
        server_plan = plan(root, env)
        if download is not None and can_download(server_plan, env):
            log("Local Bot API server: the program is not here yet, downloading it...")
            ok, message = download(root, log)
            log(f"Local Bot API server: {'downloaded, ' if ok else 'not downloaded: '}{message}")
            server_plan = plan(root, env)
    except Exception as exc:  # noqa: BLE001 - never stop the bot over this
        log(f"Local Bot API server: skipped ({exc}).")
        return None
    if not server_plan.start:
        own_server = bool(env.get("BOT_API_URL", "").strip())  # e.g. Docker
        if "must be" in server_plan.reason or (NOT_FOUND in server_plan.reason and not own_server):
            log(f"Local Bot API server: {server_plan.reason}. Videos stay limited to 20 MB.")
        return None
    if port_in_use(server_plan.port):
        # One left running (e.g. after a crash) or started by someone else: use it, don't start a second.
        log(f"Local Bot API server: something already answers on port {server_plan.port}; using it.")
        if server_plan.url:
            child_env["BOT_API_URL"] = server_plan.url
        child_env[STARTED_ENV] = "1"
        return None
    server = LocalServer(server_plan, log)
    try:
        server.start()
    except OSError as exc:
        log(f"Could not start the local Bot API server: {exc}. Videos stay limited to 20 MB.")
        return None
    if server_plan.url:
        child_env["BOT_API_URL"] = server_plan.url
    child_env[STARTED_ENV] = "1"
    return server


def waiting_for_download(root: Path) -> bool:
    """Keys set, Windows, program still missing: worth trying the download again later."""
    try:
        env = merged_env(root)
        return can_download(plan(root, env), env)
    except Exception:  # noqa: BLE001
        return False


if __name__ == "__main__":  # `python bot_api_server.py` shows what would happen
    here = Path(__file__).resolve().parent
    p = plan(here, merged_env(here))
    print(("will start: " + " ".join(p.command())) if p.start else f"will not start: {p.reason}")
    sys.exit(0)
