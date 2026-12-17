#!/usr/bin/env python3
"""Download Telegram's local Bot API server for Windows into the bot-api folder.

    python get_bot_api.py

The program is built from Telegram's open source (github.com/tdlib/telegram-bot-api) by this
repository's GitHub Actions (.github/workflows/bot-api-windows.yml) and put on its release
"bot-api-windows". This script downloads that zip, checks its SHA-256 and unpacks it into
bot-api/. run.py (start.bat) then starts the server by itself when TELEGRAM_API_ID and
TELEGRAM_API_HASH are in .env. On Linux/macOS use docker-compose.yml or build it yourself.
"""

from __future__ import annotations

import hashlib
import io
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


def repo_slug() -> str:
    """owner/name of this checkout's GitHub repository (a fork downloads its own build)."""
    try:
        url = subprocess.run(["git", "remote", "get-url", "origin"], cwd=ROOT, capture_output=True,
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


def unpack(data: bytes, dest: Path) -> list[str]:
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
            names.append(info.filename)
    if not any(Path(n).name == "telegram-bot-api.exe" for n in names):
        shutil.rmtree(tmp, ignore_errors=True)
        raise ValueError("telegram-bot-api.exe is not in the zip")
    old = dest.with_name(dest.name + ".old")
    shutil.rmtree(old, ignore_errors=True)
    if dest.exists():
        dest.rename(old)  # fails while the server is running: stop the bot first
    tmp.rename(dest)
    shutil.rmtree(old, ignore_errors=True)
    return names


def main() -> int:
    if sys.platform != "win32" and "--force" not in sys.argv:
        print("This download is the Windows program. On Linux/macOS use docker-compose.yml "
              "(see README, \"Large videos\"), or run with --force to download it anyway.")
        return 1
    base = f"https://github.com/{repo_slug()}/releases/download/{TAG}/"
    print(f"Downloading {base}{ASSET} ...")
    try:
        data = fetch(base + ASSET)
        want = expected_hash(fetch(base + ASSET + ".sha256").decode("ascii", "replace"))
    except Exception as exc:  # noqa: BLE001
        print(f"Download failed: {exc}\nIs the release \"{TAG}\" there? It is made by GitHub Actions "
              "(workflow bot-api-windows) after the change is merged into main.")
        return 1
    got = hashlib.sha256(data).hexdigest()
    if got != want:
        print(f"The file is damaged or not the right one (SHA-256 {got}, expected {want}). Nothing changed.")
        return 1
    try:
        names = unpack(data, ROOT / "bot-api")
    except PermissionError:
        print("The old server is still running. Stop the bot (Ctrl+C in its window), then run this again.")
        return 1
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        print(f"Could not unpack: {exc}. Nothing changed.")
        return 1
    print(f"OK: {len(names)} files in {ROOT / 'bot-api'} (SHA-256 checked).")
    print("Next: put TELEGRAM_API_ID and TELEGRAM_API_HASH (from my.telegram.org) in .env, "
          "then start the bot with start.bat.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
