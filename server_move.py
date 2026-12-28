"""Moving the bot to another computer (an always-on server) with everything it knows.

The owner sends /server to the running bot (server_bot.py) and gets one line to paste on the new
server. The line holds a one-time code: the bot's address (tunnel.py) and a random key. Then:

1. The new server installs the bot (install.sh) and asks the old one to start (`fetch` below).
2. The old bot stops taking messages, finishes the videos in its queue and packs its database, .env
   and cookies into one file, encrypted with the key from the code. New messages wait at Telegram.
3. The new server downloads and checks the file, and says so. From that moment the old copy counts as
   moved (home.py): it stops and stays off. Only after its answer is the new copy put in place.

If the new server never says so, the old bot goes on as before after WAIT_FOR_SERVER seconds, and
what the server has downloaded is of no use any more. So there is always exactly one bot.

The file goes from computer to computer; Cloudflare passes it on encrypted and can't open it.
The database on the old computer is never changed or deleted.

On the new server:  python server_move.py fetch CODE
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import sys
import tarfile
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

import home

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent
CODE_LIVES = 3 * 3600.0
FINISH_QUEUE = 15 * 60.0  # longer, and the rest of the queue goes along to the server
WAIT_FOR_SERVER = 20 * 60.0
ANSWER_AGAIN = 20.0  # the old bot still answers this long, in case its last answer got lost
MAX_CACHE = 200 * 1024 * 1024
_CODE = re.compile(r"([a-z0-9][a-z0-9.-]{2,200}(?::\d{1,5})?)/([A-Za-z0-9_-]{43})")
_AAD = b"editorbot-move-1"

# Settings of the old computer only: its paths, programs and address.
LEFT_BEHIND = frozenset({
    "DB_PATH", "TMP_DIR", "LOG_DIR", "FONTS_DIR", "FFMPEG_BIN", "FFPROBE_BIN", "CA_BUNDLE", "BOT_API_URL",
    "BOT_API_FILES_DIR", "BOT_API_BIN", "YTDLP_BIN", "YTDLP_JS_RUNTIME", "YTDLP_COOKIES_DIR",
    "YTDLP_COOKIES_FROM_BROWSER", "AI_CACHE_PATH", "APP_UPLOAD_URL", "APP_UPLOAD_PORT",
})
COOKIES_FILE = re.compile(r"([A-Z]+)_COOKIES_FILE")


class MoveError(Exception):
    """Told to the person as it is (Uzbek)."""


# --- The code and the file ---------------------------------------------------------------------


def make_code(address: str, key: bytes) -> str:
    return address.split("://", 1)[-1].rstrip("/") + "/" + base64.urlsafe_b64encode(key).decode("ascii").rstrip("=")


def read_code(code: str) -> tuple[str, bytes]:
    """(address, key)"""
    m = _CODE.fullmatch(code.strip())
    if m is None:
        raise MoveError("Kod to'liq emas. Botdagi qatorni boshidan oxirigacha nusxalang.")
    here = m[1].split(":")[0] in ("127.0.0.1", "localhost")
    return f"{'http' if here else 'https'}://{m[1]}", base64.urlsafe_b64decode(m[2] + "=")


def room(key: bytes) -> str:
    """The part of the key that is said aloud, in addresses."""
    return hashlib.sha256(b"editorbot move room\0" + key).hexdigest()[:32]


def seal(data: bytes, key: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, data, _AAD)


def unseal(data: bytes, key: bytes) -> bytes:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    try:
        return AESGCM(key).decrypt(data[:12], data[12:], _AAD)
    except (InvalidTag, ValueError):
        raise MoveError("Yuklangan fayl buzilgan.") from None


def _name_of(line: str) -> str | None:
    m = re.match(r"\s*(?:export\s+)?([A-Z][A-Z0-9_]*)\s*=", line)
    return m[1] if m else None


def env_for_move(text: str, environ: Mapping[str, str], known: Iterable[str]) -> str:
    """The .env to take along: without this computer's own paths, and with the settings and keys
    that were set in Windows instead of the file."""
    from config import is_key_var

    lines, filled = [], set()
    for line in text.lstrip("\ufeff").splitlines():
        name = _name_of(line)
        if name in LEFT_BEHIND or (name and COOKIES_FILE.fullmatch(name)):
            continue
        if name and line.partition("=")[2].strip():
            filled.add(name)
        lines.append(line)
    extra = sorted(
        name for name in environ
        if name not in filled and name not in LEFT_BEHIND and not COOKIES_FILE.fullmatch(name)
        and (name in known or is_key_var(name)) and environ[name].strip() and not re.search(r"[\r\n\0]", environ[name])
    )
    # The last line of a name counts, so these win over an empty one in the file.
    lines += [f"{name}={environ[name].strip()}" for name in extra]
    return "\n".join(lines) + "\n"


def known_settings(example: Path) -> set[str]:
    try:
        text = example.read_text(encoding="utf-8")
    except OSError:
        return set()
    return set(re.findall(r"(?m)^#?\s?([A-Z][A-Z0-9_]+)=", text))


def copy_database(src: Path) -> bytes:
    """The whole database at one moment, also while it is open elsewhere."""
    copy = src.with_name(src.name + ".move")
    copy.unlink(missing_ok=True)
    try:
        with contextlib.closing(sqlite3.connect(src, timeout=30)) as a, contextlib.closing(sqlite3.connect(copy)) as b:
            a.backup(b)
            b.execute("PRAGMA journal_mode=DELETE")
            check_database(b)
        return copy.read_bytes()
    finally:
        copy.unlink(missing_ok=True)


def check_database(conn: sqlite3.Connection) -> None:
    if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise MoveError("Bazaning nusxasi buzilgan chiqdi.")


def pack(*, db_path: Path, env_file: Path, cookies: Mapping[str, Path], environ: Mapping[str, str],
         cache: Path | None = None, example: Path | None = None) -> bytes:
    """A .tar.gz with everything the new server needs."""
    files: dict[str, bytes] = {"bot.db": copy_database(db_path)}
    text = env_file.read_text(encoding="utf-8-sig", errors="replace") if env_file.is_file() else ""
    files["env"] = env_for_move(text, environ, known_settings(example or ROOT / ".env.example")).encode()
    sync = db_path.with_name(".editorbot-sync.json")
    if sync.is_file():
        files[sync.name] = sync.read_bytes()
    if cache is not None and cache.is_file() and cache.stat().st_size < MAX_CACHE:
        with contextlib.suppress(sqlite3.Error, MoveError, OSError):  # only saves repeated AI requests
            files["ai_cache.db"] = copy_database(cache)
    for name, path in cookies.items():
        with contextlib.suppress(OSError):
            files[f"cookies/{name}.txt"] = path.read_bytes()
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz", compresslevel=6) as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode, info.mtime = len(data), 0o600, int(time.time())
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


_ALLOWED = re.compile(r"bot\.db|env|ai_cache\.db|\.editorbot-sync\.json|cookies/[a-z0-9_-]{1,40}\.txt")


def unpack(data: bytes, folder: Path) -> None:
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True, mode=0o700)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for info in tar:
            if not info.isfile() or not _ALLOWED.fullmatch(info.name):
                raise MoveError("Yuklangan faylda kutilmagan narsa bor.")
            target = folder / info.name
            target.parent.mkdir(mode=0o700, exist_ok=True)
            source = tar.extractfile(info)
            assert source is not None
            target.touch(mode=0o600)
            target.write_bytes(source.read())
    if not (folder / "bot.db").is_file() or "BOT_TOKEN" not in {
            _name_of(line) for line in (folder / "env").read_text(encoding="utf-8").splitlines()}:
        raise MoveError("Yuklangan faylda baza yoki bot kaliti yo'q.")
    with contextlib.closing(sqlite3.connect(folder / "bot.db")) as conn:
        check_database(conn)


# --- The old computer ----------------------------------------------------------------------------


class Handover:
    """Lives in the running bot. `handle` answers the new server (app_upload.serve asks it)."""

    def __init__(self, *, data_dir: Path, make_pack: Callable[[], bytes], jobs_left: Callable[[], Awaitable[int]],
                 worker: Any, stop_polling: Callable[[], None], notify: Callable[[str], Awaitable[None]],
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        self.folder = data_dir
        self._make_pack, self._jobs_left, self._worker = make_pack, jobs_left, worker
        self._stop_polling, self._notify = stop_polling, notify
        self._clock, self._sleep = clock, sleep
        self.state = "off"  # off | offered | finishing | ready | done
        self.left = 0
        self._key = b""
        self._until = 0.0
        self._file = b""

    @property
    def started(self) -> bool:
        return self.state in ("finishing", "ready", "done")

    def offer(self, address: str) -> str:
        """A new one-time code; the one before it stops working."""
        if self.started:
            raise MoveError("Ko'chirish allaqachon ketmoqda.")
        self._key, self._until, self.state = secrets.token_bytes(32), self._clock() + CODE_LIVES, "offered"
        return make_code(address, self._key)

    def _knows(self, name: str) -> bool:
        return bool(self._key) and name.isascii() and hmac.compare_digest(name, room(self._key))

    def handle(self, method: str, path: str) -> tuple[int, dict | bytes]:
        m = re.fullmatch(r"/move/([0-9a-f]{32})/(start|state|file|done)", path)
        if m is None or not self._knows(m[1]) or (self.state == "offered" and self._clock() > self._until):
            return 404, {"e": "gone"}
        step = f"{method} {m[2]}"
        if step == "POST start":
            if self.state == "offered":
                self.state = "finishing"
                logger.info("The new server asked for the bot; no more messages are taken here.")
                self._stop_polling()
            return 200, self._told()
        if step == "GET state":
            return 200, self._told()
        if step == "GET file" and self.state == "ready":
            return 200, self._file
        if step == "POST done" and self.state in ("ready", "done"):
            if self.state == "ready":
                home.mark_moved(self.folder)  # before the answer: from now on this copy stays off
                self.state = "done"
            return 200, self._told()
        return 409, self._told()

    def _told(self) -> dict:
        told: dict[str, Any] = {"s": self.state, "left": self.left}
        if self.state == "ready":
            told |= {"size": len(self._file), "sha256": hashlib.sha256(self._file).hexdigest()}
        return told

    async def run(self, background: Iterable[asyncio.Task | None] = ()) -> bool:
        """After polling has ended. True: the server has everything, this copy is done.
        False: it did not come back for it, the bot goes on here."""
        try:
            for task in (tasks := [t for t in background if t is not None]):
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            until = self._clock() + FINISH_QUEUE
            while self._clock() < until:
                self.left = await self._jobs_left()
                if not self.left and not self._worker.busy:
                    break
                await self._sleep(1.0)
            self._worker.pause()
            await self._worker.wait_idle()
            self.left = 0
            data = await asyncio.to_thread(self._make_pack)
            self._file = await asyncio.to_thread(seal, data, self._key)
            self.state = "ready"
            until = self._clock() + WAIT_FOR_SERVER
            while self.state == "ready" and self._clock() < until:
                await self._sleep(0.5)
            if self.state == "done":
                await self._sleep(ANSWER_AGAIN)
                logger.info("The bot has moved to the new server; this copy stays off.")
                return True
            problem = "yangi server javob bermadi"
        except Exception as exc:  # noqa: BLE001 - nothing was given away yet: the bot goes on here
            logger.exception("Moving to the server failed.")
            problem = str(exc) if isinstance(exc, MoveError) else f"{type(exc).__name__}: {exc}"[:200]
            if self.state == "done":
                return True
        self.state, self._key, self._file = "off", b"", b""
        with contextlib.suppress(Exception):
            await self._notify(f"⚠️ Bot serverga ko'chmadi: {problem}. Bot shu kompyuterda ishlashda davom etadi. "
                               "Qayta urinish uchun /server yuboring.")
        return False


# --- The new server --------------------------------------------------------------------------------


class Fetch:
    """`python server_move.py fetch CODE`. Safe to run again with the same code after a break."""

    def __init__(self, code: str, *, root: Path = ROOT, say: Callable[[str], None] = print,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
                 confirm: Callable[[str], bool] | None = None) -> None:
        self.address, self.key = read_code(code)
        self.room = room(self.key)
        self.root, self.data = root, root / "data"
        self.incoming = self.data / "incoming"
        self.note = self.data / "incoming.json"
        self.say, self._sleep, self._clock = say, sleep, clock
        self._confirm = confirm or (lambda _question: False)

    def _stage(self) -> str:
        with contextlib.suppress(OSError, ValueError, AttributeError):
            note = json.loads(self.note.read_text(encoding="utf-8"))
            if note.get("room") == self.room:
                return str(note.get("stage"))
        return ""

    def _set_stage(self, stage: str) -> None:
        self.data.mkdir(parents=True, exist_ok=True)
        self.note.write_text(json.dumps({"room": self.room, "stage": stage}), encoding="utf-8")

    def _ask(self, method: str, step: str, *, patience: float = 120.0) -> Any:
        """One request, tried again while the old bot can't be reached. Returns httpx.Response."""
        import httpx

        until, wait = self._clock() + patience, 2.0
        while True:
            try:
                resp = httpx.request(method, f"{self.address}/move/{self.room}/{step}", timeout=60.0)
                # 502, 530...: Cloudflare is there, the bot behind it is not (yet)
                if resp.status_code < 500:
                    return resp
                problem = f"HTTP {resp.status_code}"
            except httpx.HTTPError as exc:
                problem = type(exc).__name__
            if self._clock() > until:
                raise MoveError(f"Eski kompyuterdagi botga ulanib bo'lmadi ({problem}). U yoniq va bot ishlayotgan bo'lsin, "
                                "keyin shu buyruqni qayta yuboring.")
            self._sleep(wait)
            wait = min(wait * 1.5, 10.0)

    def _gone(self) -> MoveError:
        return MoveError("Kod eskirgan yoki ishlatilgan. Botga /server yuborib, yangi qator oling.")

    def run(self) -> None:
        stage = self._stage()
        if stage == "finished":
            self.say("Bot bu serverga allaqachon ko'chirilgan.")
            return
        if stage not in ("downloaded", "confirmed"):
            self._download()
            self._set_stage(stage := "downloaded")
        if stage == "downloaded":
            self._done()
            self._set_stage("confirmed")
        self._put_in_place()
        self._set_stage("finished")

    def _download(self) -> None:
        self.say("Eski kompyuterdagi botga ulanyapman...")
        resp = self._ask("POST", "start")
        if resp.status_code != 200:
            raise self._gone()
        told, said = resp.json(), None
        while told["s"] == "finishing":
            if said != (said := told["left"]):
                self.say(f"Eski bot navbatdagi videolarni tugatyapti: {said} ta qoldi." if said
                         else "Eski bot ma'lumotlarni tayyorlayapti...")
            self._sleep(2.0)
            resp = self._ask("GET", "state")
            if resp.status_code != 200:
                raise self._gone()
            told = resp.json()
        if told["s"] != "ready":
            raise self._gone()
        for _ in range(3):
            resp = self._ask("GET", "file")
            if resp.status_code != 200:
                raise self._gone()
            if hashlib.sha256(resp.content).hexdigest() == told["sha256"]:
                break
        else:
            raise MoveError("Fayl uch marta ham butun kelmadi. Shu buyruqni qayta yuboring.")
        unpack(unseal(resp.content, self.key), self.incoming)
        self.say("Baza va sozlamalar olindi, tekshirildi.")

    def _done(self) -> None:
        try:
            resp = self._ask("POST", "done", patience=60.0)
        except MoveError:
            # Its answer may have got lost, and it is off by now. Only a person can see that.
            if not self._confirm("Eski kompyuterda bot to'xtaganini ko'rdingizmi? To'xtagan bo'lsa «ha» deb yozing: "):
                raise
            return
        if resp.status_code != 200:
            shutil.rmtree(self.incoming, ignore_errors=True)
            self.note.unlink(missing_ok=True)
            raise MoveError("Eski bot kutib bo'lib, o'zida ishlashda davom etgan. Botga /server yuborib, yangi qator oling.")

    def _put_in_place(self) -> None:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        for old in (self.data / "bot.db", self.root / ".env"):
            if old.exists() and (self.incoming / ("env" if old.name == ".env" else old.name)).exists():
                kept = self.data / f"{old.name.lstrip('.')}.before-{stamp}"
                old.replace(kept)
        for name in ("bot.db-wal", "bot.db-shm"):
            (self.data / name).unlink(missing_ok=True)
        for file in sorted(self.incoming.rglob("*")):
            if not file.is_file():
                continue
            name = file.relative_to(self.incoming)
            target = self.root / ".env" if str(name) == "env" else self.data / name
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(file, target)
        shutil.rmtree(self.incoming, ignore_errors=True)
        env = self.root / ".env"
        env.write_text(faster_env(env.read_text(encoding="utf-8"), os.cpu_count() or 2), encoding="utf-8")
        env.chmod(0o600)
        home.claim(self.data)
        with contextlib.closing(sqlite3.connect(self.data / "bot.db")) as conn:
            users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        self.say(f"Ko'chirildi: {users} ta foydalanuvchi, balanslari va sozlamalar bilan.")


def faster_env(text: str, cpus: int) -> str:
    """The PC was left some room for its own work; a server has nothing else to do."""
    from env_edit import apply_text

    now = {name: line.partition("=")[2].strip() for line in text.splitlines() if (name := _name_of(line))}
    use = str(max(2, min(cpus, 8)))
    values = {name: use for name in ("FFMPEG_THREADS", "LINK_FFMPEG_THREADS", "WHISPER_THREADS")
              if not now.get(name, "").isdigit() or int(now[name]) in (2, 4)}
    return apply_text(text, values)


def _ask_person(question: str) -> bool:
    try:
        with open("/dev/tty", encoding="utf-8") as tty:
            print(question, end="", flush=True)
            return tty.readline().strip().lower() in ("ha", "xa", "da", "yes")
    except OSError:
        return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("what", choices=["fetch"])
    parser.add_argument("code")
    args = parser.parse_args(argv)
    try:
        Fetch(args.code, confirm=_ask_person).run()
    except MoveError as exc:
        print(f"\n❌ {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
