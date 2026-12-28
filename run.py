#!/usr/bin/env python3
"""Supervisor: keeps bot.py running, so the bot can be updated and restarted from Telegram.

Start it with start.bat (Windows) or ./start.sh (Linux/macOS), or `python run.py`.

- Exit code 42 (after /update) or 43 (/restart): the bot is started again at once.
- Exit code 0: the bot was stopped on purpose; the supervisor stops too.
- Any other exit is a crash: the bot is started again after a short pause that grows when it
  keeps crashing (5 s up to 5 min), and the admins get the last error lines on the next start.
- If the version that /update just installed crashes before it confirmed a good start, the
  checkout goes back to the previous commit and that version is started instead.

- When TELEGRAM_API_ID / TELEGRAM_API_HASH are set and the telegram-bot-api program is in the
  bot-api folder, Telegram's local Bot API server is started first, so the bot can take videos
  up to 2 GB (bot_api_server.py). On Windows the program is downloaded by itself if missing.

- `--here`: run the bot on this computer although it was moved to another one (home.py).

Only the standard library is used, so a broken update can never break the supervisor.
Press Ctrl+C to stop both.
"""

from __future__ import annotations

import collections
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
EXIT_UPDATE = 42
EXIT_RESTART = 43
SUPERVISOR_ENV = "EDITORBOT_SUPERVISOR"
STATE_FILE = ROOT / "data" / "update_state.json"
CRASH_FILE = ROOT / "data" / "last_crash.txt"

FIRST_DELAY = 5.0
MAX_DELAY = 300.0
STABLE_SEC = 60.0  # a run this long resets the crash pause
# Ctrl+C: Windows STATUS_CONTROL_C_EXIT (two spellings), SIGINT on Linux/macOS.
CTRL_C_CODES = {3221225786, -1073741510, 130, -2}


def log(msg: str) -> None:
    print(f"[run.py {time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", file=sys.stderr, flush=True)


def git(*args: str) -> tuple[int, str]:
    try:
        res = subprocess.run(
            ["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=120,
            encoding="utf-8", errors="replace",
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)
    return res.returncode, (res.stdout + res.stderr).strip()


def read_state(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


class Supervisor:
    def __init__(self, *, state_file: Path = STATE_FILE, crash_file: Path = CRASH_FILE, git_fn=git) -> None:
        self.state_file = state_file
        self.crash_file = crash_file
        self.git = git_fn
        self.delay = FIRST_DELAY

    def after_exit(self, code: int, ran_sec: float, error_tail: str) -> float | None:
        """What to do after the bot exited: seconds to wait before starting it again, or None to stop."""
        if code == 0 or code in CTRL_C_CODES:
            return None
        if code in (EXIT_UPDATE, EXIT_RESTART):
            self.delay = FIRST_DELAY
            return 0.0
        if self._roll_back_failed_update(code, error_tail):
            return 1.0
        write_text(self.crash_file, f"exit code {code} after {int(ran_sec)} s\n{error_tail}")
        if ran_sec >= STABLE_SEC:
            self.delay = FIRST_DELAY
        wait = self.delay
        self.delay = min(self.delay * 2, MAX_DELAY)
        return wait

    def _roll_back_failed_update(self, code: int, error_tail: str) -> bool:
        state = read_state(self.state_file)
        if not state or state.get("phase") != "restarting" or not state.get("old"):
            return False
        rc, head = self.git("rev-parse", "HEAD")
        if rc != 0 or head.strip() != state.get("new"):
            return False
        log(f"The new version exited with code {code} before it started; going back to {state['old'][:7]}.")
        rc, out = self.git("reset", "--hard", state["old"])
        state.update(phase="rolled_back", exit_code=code, error=error_tail[-3000:], reset_ok=rc == 0,
                     reset_output=out[-500:])
        write_text(self.state_file, json.dumps(state, ensure_ascii=False, indent=1))
        if rc != 0:
            log(f"git reset failed: {out}")
        return True


def run_bot_once(tail: collections.deque, stop: threading.Event, extra_env: dict | None = None) -> int:
    """Start bot.py with this Python, show its output and keep the last error lines."""
    env = dict(os.environ)
    env.update(extra_env or {})
    env[SUPERVISOR_ENV] = "1"
    proc = subprocess.Popen([sys.executable, "bot.py"], cwd=ROOT, env=env, stderr=subprocess.PIPE)

    def pump() -> None:
        assert proc.stderr is not None
        out = getattr(sys.stderr, "buffer", None)
        for raw in iter(proc.stderr.readline, b""):
            if out is not None:
                out.write(raw)
                out.flush()
            tail.append(raw.decode("utf-8", "replace").rstrip())

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()

    def on_term(*_args: object) -> None:
        stop.set()
        proc.terminate()

    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, on_term)
    try:
        while True:  # short waits, so Ctrl+C reaches us on Windows too
            try:
                code = proc.wait(timeout=0.5)
                break
            except subprocess.TimeoutExpired:
                continue
    except KeyboardInterrupt:
        stop.set()
        try:
            code = proc.wait(timeout=30)  # Ctrl+C reached the bot too; let it shut down
        except subprocess.TimeoutExpired:
            proc.kill()
            code = proc.wait()
    reader.join(timeout=2)
    return code


def start_local_bot_api(extra_env: dict) -> object | None:
    """Telegram's local Bot API server for big videos, when it is set up (see bot_api_server.py)."""
    try:
        import bot_api_server
    except Exception as exc:  # noqa: BLE001 - a broken module must never stop the bot
        log(f"Local Bot API server: skipped ({exc}).")
        return None
    return bot_api_server.start_if_configured(ROOT, extra_env, log=log,
                                              download=bot_api_server.download_program)


def main() -> int:
    os.chdir(ROOT)
    if "--here" in sys.argv[1:]:  # this copy becomes the bot's home (home.py)
        write_text(ROOT / "data" / "claim.json", json.dumps({"at": int(time.time())}))
    sup = Supervisor()
    stop = threading.Event()
    extra_env: dict = {}
    server = start_local_bot_api(extra_env)
    try:
        return _loop(sup, stop, extra_env)
    finally:
        if server is not None:
            server.stop()
            log("Local Bot API server stopped.")


def _loop(sup: Supervisor, stop: threading.Event, extra_env: dict) -> int:
    log(f"Starting bot.py with {sys.executable}. Press Ctrl+C to stop.")
    while not stop.is_set():
        tail: collections.deque = collections.deque(maxlen=40)
        started = time.monotonic()
        code = run_bot_once(tail, stop, extra_env)
        ran = time.monotonic() - started
        if stop.is_set():
            break
        wait = sup.after_exit(code, ran, "\n".join(tail))
        if wait is None:
            log("bot.py stopped (exit code 0).")
            break
        if code == EXIT_UPDATE:
            log("Update installed, starting the new version.")
        elif code == EXIT_RESTART:
            log("Restart requested, starting again.")
        else:
            log(f"bot.py exited with code {code}; starting again in {int(wait)} s.")
        try:
            time.sleep(wait)
        except KeyboardInterrupt:
            break
    log("Stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
