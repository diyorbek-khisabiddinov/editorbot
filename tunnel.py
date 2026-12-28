"""A free https address for the video receiver on this PC (app_upload.py): Cloudflare Quick Tunnel.

`cloudflared tunnel --url http://127.0.0.1:PORT` opens an outgoing connection to Cloudflare, which
gives a random https://....trycloudflare.com address that leads to that port and nowhere else on
the PC. No account, card, domain or router change. Cloudflare means it for testing and promises no
uptime; the address changes whenever cloudflared starts. So cloudflared is left running while the
bot restarts itself (/update, /restart, /setkey): the next bot listens on the same port, finds it
and goes on with the same address. The address changes only when the PC or cloudflared restarts.

Installing cloudflared means accepting Cloudflare's licence, terms and privacy policy, so nothing
is downloaded or started until an admin presses the button that says so (camera_bot.py). The
program comes from Cloudflare's own GitHub releases, checked against the SHA-256 published there.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

RELEASE_API = "https://api.github.com/repos/cloudflare/cloudflared/releases/latest"
DOWNLOAD = "https://github.com/cloudflare/cloudflared/releases/download/"
LICENSE_URL = "https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/downloads/license/"
TERMS_URL = "https://www.cloudflare.com/terms/"
PRIVACY_URL = "https://www.cloudflare.com/privacypolicy/"
ADDRESS = re.compile(r"https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com\b")
CONNECTED = "Registered tunnel connection"
CHECK_EVERY = 120.0
START_WITHIN = 60.0

# address -> the instance id it answers with; raises when it can't be reached
Ping = Callable[[str], Awaitable[str]]


class Gone(Exception):
    """Cloudflare answers, but the tunnel behind the address is closed."""


def asset_name(system: str | None = None, machine: str | None = None) -> str | None:
    """The release file for this computer, or None when it has to be installed by hand (macOS)."""
    system = system or sys.platform
    arm = (machine or platform.machine()).lower() in ("arm64", "aarch64")
    if system == "win32":
        return "cloudflared-windows-amd64.exe"  # also runs on Windows for ARM
    if system.startswith("linux"):
        return f"cloudflared-linux-{'arm64' if arm else 'amd64'}"
    return None


def release_file(release: dict, name: str) -> tuple[str, str]:
    """(download address, SHA-256) of one file of Cloudflare's release."""
    asset = next((a for a in release.get("assets") or [] if a.get("name") == name), None)
    url = str((asset or {}).get("browser_download_url") or "")
    if not url.startswith(DOWNLOAD):
        raise ValueError(f"{name} is not in Cloudflare's release")
    digest = re.fullmatch(r"sha256:([0-9a-f]{64})", str(asset.get("digest") or "").lower())
    listed = digest or re.search(rf"(?m)^\W*{re.escape(name)}\s*:\s*([0-9a-f]{{64}})\b", str(release.get("body") or "").lower())
    if listed is None:
        raise ValueError("Cloudflare's release names no SHA-256 for the file")
    return url, listed[1]


async def download_program(folder: Path) -> Path:
    import httpx

    name = asset_name()
    if name is None:
        raise RuntimeError("install cloudflared by hand on this system (brew install cloudflared)")
    async with httpx.AsyncClient(timeout=120.0, follow_redirects=True,
                                 headers={"User-Agent": "editorbot-tunnel"}) as client:
        resp = await client.get(RELEASE_API)
        resp.raise_for_status()
        url, want = release_file(resp.json(), name)
        file = await client.get(url)
        file.raise_for_status()
    if hashlib.sha256(file.content).hexdigest() != want:
        raise ValueError("the downloaded file is damaged (SHA-256 differs)")

    def write() -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / ("cloudflared.exe" if sys.platform == "win32" else "cloudflared")
        fresh = path.with_name(path.name + ".new")
        fresh.write_bytes(file.content)
        fresh.chmod(0o755)
        fresh.replace(path)
        return path

    return await asyncio.to_thread(write)


async def http_ping(url: str) -> str:
    import httpx

    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.get(url + "/up/ping")
    if resp.status_code != 200:
        raise Gone(f"HTTP {resp.status_code}")
    return str(resp.json().get("id"))


def _other_config() -> bool:
    """Quick tunnels refuse to start beside the user's own cloudflared configuration."""
    home = Path.home() / ".cloudflared"
    return any((home / n).is_file() for n in ("config.yml", "config.yaml"))


class Tunnel:
    """Keeps one tunnel open while an admin has it switched on. `url` is "" while there is none."""

    def __init__(self, folder: Path, *, port: int, instance: str, ping: Ping = http_ping,
                 download: Callable[[Path], Awaitable[Path]] = download_program,
                 command: Callable[[Path, int], list[str]] | None = None,
                 clock: Callable[[], float] = time.monotonic, settle: float = 4.0) -> None:
        self.folder, self.port, self.instance = folder, port, instance
        self._ping, self._download, self._clock, self._settle = ping, download, clock, settle
        self._command = command or self._default_command
        self.url = ""
        self.error = ""
        self.state = "off"  # off | loading | starting | on | failed
        self.on_url: Callable[[str], None] | None = None  # told every new address, "" when switched off
        self.changed = asyncio.Event()  # set at every new state (camera_bot.py waits for it)
        self._proc: subprocess.Popen | None = None
        self._pid = 0  # of the cloudflared that runs now, also when an earlier bot started it
        self._keep = False
        self._task: asyncio.Task | None = None

    # --- The owner's decision ----------------------------------------------------------------
    @property
    def _file(self) -> Path:
        return self.folder / "accepted.json"

    @property
    def accepted(self) -> bool:
        try:
            return json.loads(self._file.read_text(encoding="utf-8")).get("on") is True
        except (OSError, ValueError, AttributeError):
            return False

    def _decide(self, on: bool, user_id: int) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        self._file.write_text(json.dumps({"on": on, "by": user_id, "at": int(time.time()),
                                          "terms": [LICENSE_URL, TERMS_URL, PRIVACY_URL]}), encoding="utf-8")

    async def turn_on(self, user_id: int) -> None:
        """An admin accepted Cloudflare's terms just now."""
        self._decide(True, user_id)
        await self.stop()
        self.start()

    async def turn_off(self, user_id: int) -> None:
        self._decide(False, user_id)
        await self.stop()
        if self.on_url is not None:
            self.on_url("")

    def start(self) -> None:
        if self.accepted and (self._task is None or self._task.done()):
            self._set("starting")
            self._task = asyncio.create_task(self._run(), name="tunnel")

    async def stop(self, *, keep: bool = False) -> None:
        """`keep`: the bot comes back in a moment; cloudflared and its address wait for it."""
        self._keep = keep and self.state == "on"
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if not self._keep:
            await self._kill()
        self._set("off")

    # --- Running ------------------------------------------------------------------------------
    def _set(self, state: str, error: str = "") -> None:
        self.state, self.error = state, error
        if state != "on":
            self.url = ""
        self.changed.set()

    def program(self) -> Path | None:
        own = self.folder / ("cloudflared.exe" if os.name == "nt" else "cloudflared")
        found = str(own) if own.is_file() else shutil.which("cloudflared")
        return Path(found) if found else None

    def _default_command(self, program: Path, port: int) -> list[str]:
        args = [str(program), "tunnel", "--no-autoupdate"]
        if _other_config():
            config = self.folder / "config.yml"
            config.write_text("no-autoupdate: true\n", encoding="utf-8")
            args += ["--config", str(config)]
        return [*args, "--url", f"http://127.0.0.1:{port}"]

    async def _run(self) -> None:
        delay = 5.0
        self._keep = False
        try:
            if url := await self._adopt():
                await self._watch(url, lambda: self._ours(self._pid))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a new one then
            logger.info("The tunnel left running is of no use (%s); opening a new one.", exc)
        finally:
            if not self._keep:
                await self._kill()
        while True:
            started = self._clock()
            try:
                program = self.program()
                if program is None:
                    self._set("loading")
                    program = await self._download(self.folder)
                self._set("starting")
                await self._session(program)
                error = "cloudflared stopped"
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - tried again below
                error = f"{type(exc).__name__}: {exc}"[:200]
            finally:
                if not self._keep:
                    await self._kill()
            logger.warning("Tunnel for app videos is down: %s", error)
            self._set("failed", error)
            # Up for a while = a fresh problem: start again soon. Else ever more slowly: Cloudflare
            # limits how often new addresses are given.
            delay = 5.0 if self._clock() - started > 600 else min(delay * 2, 900.0)
            await asyncio.sleep(delay)

    async def _session(self, program: Path) -> None:
        """One run of cloudflared; returns when it ends or its address stops leading here."""
        # Its own console and a file for its messages: it must outlive this bot (stop(keep=True)).
        flags: dict[str, Any] = ({"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
                                 if os.name == "nt" else {"start_new_session": True})
        self.folder.mkdir(parents=True, exist_ok=True)
        with self._log_file.open("wb") as log:
            self._proc = proc = subprocess.Popen(
                self._command(program, self.port), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log, **flags)
        self._pid = proc.pid
        self._remember()
        url, until = "", self._clock() + START_WITHIN
        while True:
            text, ended = self._log(), proc.poll() is not None
            if m := ADDRESS.search(text):
                url = m[0]
            if url and CONNECTED in text:
                break
            if ended or self._clock() > until:
                raise RuntimeError(self._last_error() or ("cloudflared stopped" if ended else "no answer from Cloudflare"))
            await asyncio.sleep(0.2)
        # Asking for a brand-new name too early makes Windows remember "no such name".
        await asyncio.sleep(self._settle)
        await self._first_look(url)
        await self._watch(url, lambda: proc.poll() is None)
        if problem := self._last_error():
            raise RuntimeError(problem)

    async def _watch(self, url: str, running: Callable[[], bool]) -> None:
        """The address is up. Returns when cloudflared ended, raises when the address leads nowhere."""
        self._remember(url)
        self.url = url
        self._set("on")
        if self.on_url is not None:
            self.on_url(url)
        logger.info("App videos can come in through the tunnel.")
        closed, look = 0, self._clock() + CHECK_EVERY
        while await asyncio.to_thread(running):
            await asyncio.sleep(min(5.0, CHECK_EVERY))
            if self._clock() < look:
                continue
            look = self._clock() + CHECK_EVERY
            try:
                closed = 0 if await self._ping(url) == self.instance else closed + 1
            except Gone:
                closed += 1
            except Exception:  # noqa: BLE001 - no internet: cloudflared comes back by itself, same address
                continue
            if closed >= 3:
                raise RuntimeError("the address stopped working")

    async def _adopt(self) -> str:
        """The address of the cloudflared that the bot before this one left running, or ""."""
        run = self._run_info()
        self._pid = int(run.get("pid") or 0)
        url = str(run.get("url") or "")
        if not self._pid or not await asyncio.to_thread(self._ours, self._pid):
            self._pid = 0
            self._forget()
            return ""
        if run.get("port") != self.port or not ADDRESS.fullmatch(url):
            return ""  # ended by _run: it leads to a port nobody listens on
        self._set("starting")
        await self._first_look(url)
        return url

    @property
    def _log_file(self) -> Path:
        return self.folder / "cloudflared.log"

    def _log(self) -> str:
        """The start of its messages: the address and "connected" are there."""
        try:
            with self._log_file.open("rb") as f:
                return f.read(65536).decode("utf-8", "replace")
        except OSError:
            return ""

    def _last_error(self) -> str:
        try:
            with self._log_file.open("rb") as f:
                f.seek(max(0, self._log_file.stat().st_size - 16384))
                lines = f.read().decode("utf-8", "replace").splitlines()
        except OSError:
            return ""
        return next((line.strip()[-200:] for line in reversed(lines) if " ERR " in line), "")

    async def _first_look(self, url: str) -> None:
        for wait in (3, 5, 8, 0):
            try:
                if await self._ping(url) == self.instance:
                    return
                raise RuntimeError("the address leads somewhere else")
            except Gone as exc:
                problem = str(exc)
            except RuntimeError:
                raise
            except Exception as exc:  # noqa: BLE001
                problem = ""  # this PC can't look the name up yet; phones ask other servers
                logger.info("Tunnel address not reachable from this PC yet (%s).", type(exc).__name__)
            if wait:
                await asyncio.sleep(wait * self._settle / 4)
        if problem:
            raise RuntimeError(f"the address does not answer ({problem})")

    async def _kill(self) -> None:
        proc, self._proc = self._proc, None
        pid, self._pid = self._pid, 0
        if proc is not None:
            if proc.poll() is None:
                with contextlib.suppress(OSError):
                    proc.terminate()
                try:
                    await asyncio.to_thread(proc.wait, 5)
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(OSError):
                        proc.kill()
                    await asyncio.to_thread(proc.wait)
        elif pid:
            await asyncio.to_thread(self._end, pid)
        if proc is not None or pid:
            self._forget()

    # What runs now, for the next bot: after a restart it goes on with it, after a crash it ends it
    # when it can't. Only a program with cloudflared's name is ever touched.
    @property
    def _run_file(self) -> Path:
        return self.folder / "run.json"

    def _run_info(self) -> dict:
        try:
            info = json.loads(self._run_file.read_text(encoding="utf-8"))
            return info if isinstance(info, dict) else {}
        except (OSError, ValueError):
            pass
        try:  # written by the bot before December 29
            return {"pid": int((self.folder / "cloudflared.pid").read_text(encoding="ascii"))}
        except (OSError, ValueError):
            return {}

    def last_port(self) -> int:
        """Where the bot before this one listened: the same port keeps the address alive."""
        port = self._run_info().get("port")
        return port if type(port) is int and 1024 <= port <= 65535 else 0

    def _remember(self, url: str = "") -> None:
        with contextlib.suppress(OSError):
            self.folder.mkdir(parents=True, exist_ok=True)
            self._run_file.write_text(json.dumps({"pid": self._pid, "port": self.port, "url": url}), encoding="utf-8")

    def _forget(self) -> None:
        for name in ("run.json", "cloudflared.pid"):
            with contextlib.suppress(OSError):
                (self.folder / name).unlink(missing_ok=True)

    def _ours(self, pid: int) -> bool:
        """Is `pid` a cloudflared that still runs?"""
        with contextlib.suppress(Exception):
            if os.name == "nt":
                found = subprocess.run(["tasklist", "/NH", "/FO", "CSV", "/FI", f"PID eq {pid}"], capture_output=True,
                                       text=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW).stdout
                return found.lower().lstrip().startswith('"cloudflared')
            name = subprocess.run(["ps", "-p", str(pid), "-o", "comm="], capture_output=True, text=True,
                                  timeout=15).stdout.strip()
            return Path(name).name == "cloudflared"
        return False

    def _end(self, pid: int) -> None:
        if not self._ours(pid):
            return
        with contextlib.suppress(Exception):
            if os.name == "nt":
                subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, timeout=15,
                               creationflags=subprocess.CREATE_NO_WINDOW)
            else:
                os.kill(pid, 15)
