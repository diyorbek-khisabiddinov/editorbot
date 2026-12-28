"""Windows: the bot starts by itself when somebody signs in to this computer.

A small file in the user's own Startup folder opens start.bat. No administrator rights and nothing
hidden: it is seen (and can be switched off) in Task Manager -> Startup apps. It is written only when
an admin asks for it (/autostart). On a Linux server systemd does the same job (install.sh).
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NAME = "EditorBot.cmd"


def startup_file(environ: Mapping[str, str] | None = None) -> Path | None:
    """Where the file goes; None when this isn't Windows."""
    appdata = (os.environ if environ is None else environ).get("APPDATA", "").strip()
    if sys.platform != "win32" or not appdata:
        return None
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / NAME


def script(root: Path = ROOT) -> bytes:
    # chcp: the folder's name may hold letters outside the console's own code page. A % is doubled in a
    # batch file. The pause gives the network time to come up.
    folder = str(root).replace("%", "%%")
    return "\r\n".join([
        "@echo off", "chcp 65001 >nul", "ping -n 16 127.0.0.1 >nul", f'cd /d "{folder}" || exit /b 1',
        "set EDITORBOT_AUTOSTART=1", 'start "Editor bot" /min cmd /c start.bat', "",
    ]).encode("utf-8")


def is_on(root: Path = ROOT) -> bool:
    path = startup_file()
    try:
        return path is not None and path.read_bytes() == script(root)
    except OSError:
        return False


def turn_on(root: Path = ROOT) -> None:
    path = startup_file()
    if path is None:
        raise OSError("not Windows")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(script(root))


def turn_off() -> None:
    path = startup_file()
    if path is not None:
        path.unlink(missing_ok=True)
