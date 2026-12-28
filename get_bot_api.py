#!/usr/bin/env python3
"""Download Telegram's local Bot API server (Windows, 64-bit Linux) into the bot-api folder.

    python get_bot_api.py

The program is built from Telegram's open source (github.com/tdlib/telegram-bot-api) by this
repository's GitHub Actions (.github/workflows/bot-api-windows.yml) and put on its releases
"bot-api-windows" and "bot-api-linux". This script downloads the zip, checks its SHA-256 and unpacks
it into bot-api/. The bot does the same by itself when the keys are set and the program is missing,
so running this by hand is optional. run.py (start.bat, systemd) or the bot then starts the server
when TELEGRAM_API_ID and TELEGRAM_API_HASH are in .env. On macOS use docker-compose.yml.
"""

from __future__ import annotations

import hashlib
import io
import platform
import re
import shutil
import ssl
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEFAULT_REPO = "diyorbek-khisabiddinov/editorbot"
TAG = "bot-api-windows"
ASSET = "telegram-bot-api-windows-x64.zip"


def release_for(system: str | None = None, machine: str | None = None) -> tuple[str, str, str] | None:
    """(release tag, zip, program in it) for this computer; None when there is no build for it."""
    system, machine = system or sys.platform, (machine or platform.machine()).lower()
    if system == "win32":
        return TAG, ASSET, "telegram-bot-api.exe"
    cpu = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(machine)
    if system.startswith("linux") and cpu:
        return "bot-api-linux", f"telegram-bot-api-linux-{cpu}.zip", "telegram-bot-api"
    return None


def repo_slug(root: Path = ROOT) -> str:
    """owner/name of this checkout's GitHub repository (a fork downloads its own build)."""
    try:
        url = subprocess.run(["git", "remote", "get-url", "origin"], cwd=root, capture_output=True,
                             text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        url = ""
    m = re.search(r"github\.com[:/]([\w.-]+/[\w.-]+?)(?:\.git)?/?$", url)
    return m.group(1) if m else DEFAULT_REPO


def ssl_context() -> ssl.SSLContext:
    try:  # the PC's own certificates too (university/office networks), like the bot
        import truststore

        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:  # noqa: BLE001
        return ssl.create_default_context()


def fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "editorbot-get-bot-api"})
    with urllib.request.urlopen(req, timeout=120, context=ssl_context()) as resp:
        return resp.read()


def expected_hash(text: str) -> str:
    m = re.match(r"\s*([0-9a-fA-F]{64})\b", text)
    if not m:
        raise ValueError("the .sha256 file has no hash")
    return m.group(1).lower()


def unpack(data: bytes, dest: Path, program: str = "telegram-bot-api.exe") -> list[str]:
    """Unzip into dest (replacing the old program); refuses paths that leave the folder."""
    names: list[str] = []
    tmp = dest.with_name(dest.name + ".new")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for info in zf.infolist():
            target = (tmp / info.filename).resolve()
            if tmp.resolve() not in target.parents:
                raise ValueError(f"unsafe path in zip: {info.filename}")
            if info.is_dir():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(zf.read(info))
            if target.name == program:
                target.chmod(0o755)
            names.append(info.filename)
    if not any(Path(n).name == program for n in names):
        shutil.rmtree(tmp, ignore_errors=True)
        raise ValueError(f"{program} is not in the zip")
    old = dest.with_name(dest.name + ".old")
    shutil.rmtree(old, ignore_errors=True)
    if dest.exists():
        dest.rename(old)  # fails while the server is running: stop the bot first
    tmp.rename(dest)
    shutil.rmtree(old, ignore_errors=True)
    return names


def download(root: Path = ROOT, log=print) -> tuple[bool, str]:  # noqa: ANN001
    """Download, check and unpack the server for this computer into root/bot-api. Returns (ok, message)."""
    tag, asset, program = release_for() or (TAG, ASSET, "telegram-bot-api.exe")  # --force elsewhere
    base = f"https://github.com/{repo_slug(root)}/releases/download/{tag}/"
    log(f"Downloading {base}{asset} ...")
    try:
        data = fetch(base + asset)
        want = expected_hash(fetch(base + asset + ".sha256").decode("ascii", "replace"))
    except Exception as exc:  # noqa: BLE001
        return False, (f"download failed: {exc}. Is the release \"{tag}\" there? GitHub Actions "
                       "(workflow bot-api-windows) makes it after the change is merged into main.")
    got = hashlib.sha256(data).hexdigest()
    if got != want:
        return False, f"the file is damaged or not the right one (SHA-256 {got}, expected {want}); nothing changed"
    try:
        names = unpack(data, root / "bot-api", program)
    except PermissionError:
        return False, "the old server is still running: stop the bot (Ctrl+C in its window) and try again"
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        return False, f"could not unpack: {exc}; nothing changed"
    return True, f"{len(names)} files in {root / 'bot-api'} (SHA-256 checked)"


def main() -> int:
    if release_for() is None and "--force" not in sys.argv:
        print("There is no build for this computer. Use docker-compose.yml "
              "(see README, \"Large videos\"), or run with --force to download the Windows program anyway.")
        return 1
    ok, message = download()
    print(("OK: " if ok else "Not done: ") + message)
    if ok:
        print("Next: put TELEGRAM_API_ID and TELEGRAM_API_HASH (from my.telegram.org) in .env, "
              "then start the bot with start.bat. The bot also downloads this by itself.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
