"""Safe edits of the bot's `.env` file, for /setkey (setkey_bot.py).

Only the lines of the names being set change: every other line, comment and blank line stays
as it was, and so do the file's line endings (CRLF from Notepad) and a UTF-8 BOM. The new file
is written next to the old one and swapped in with one `os.replace`, so a crash or a full disk
never leaves a half-written `.env`. The previous version is kept as `data/.env.bak` (inside
`data/`, which git ignores, so it can never be committed by mistake).

Which names may be set, and what a value may look like, is decided here too: only keys the bot
reads from `.env` for its services (TELEGRAM_API_ID, TELEGRAM_API_HASH and the *_API_KEYS of
the AI and speech services). BOT_TOKEN and every other setting are left to the PC: a wrong
token cannot be fixed from Telegram once the bot no longer starts.

Only the standard library is used.
"""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

TELEGRAM_KEYS = ("TELEGRAM_API_ID", "TELEGRAM_API_HASH")
# Shown by /setkey with no arguments even when .env has no line for them yet.
KNOWN_KEYS = TELEGRAM_KEYS + (
    "GROQ_API_KEYS", "GEMINI_API_KEYS", "MISTRAL_API_KEYS", "OPENROUTER_API_KEYS", "OPENAI_API_KEYS",
    "ELEVENLABS_API_KEYS", "GLADIA_API_KEYS", "DEEPGRAM_API_KEYS", "CLOUDFLARE_API_KEYS",
)
NEVER = frozenset({"BOT_TOKEN"})
CLEAR = "-"  # `/setkey NAME -` empties the value

_NAME = re.compile(r"[A-Z][A-Z0-9_]{1,59}")
# Characters API keys are made of (letters, digits, base64's + / =, and - _ . : as used by
# Gemini, OpenRouter and Cloudflare's ACCOUNT_ID:TOKEN). No spaces, quotes, # or $, so a value
# can never end a line early, start a comment or be expanded by python-dotenv.
_KEY_VALUE = re.compile(r"[A-Za-z0-9_\-.:+/=]{8,512}")
_HASH = re.compile(r"[0-9a-fA-F]{32}")
MAX_KEYS_PER_NAME = 10
# Characters a copy-paste can bring along that are never part of a key.
_JUNK = "\"'`\u200b\u200c\u200d\u2060\ufeff\u00a0<>"
BACKUP = Path("data") / ".env.bak"


class EnvEditError(ValueError):
    """A name that may not be set, or a value that does not look right (message in Uzbek)."""


def is_key_list(name: str) -> bool:
    return name == "API_KEYS" or name.endswith("_API_KEYS") or name.endswith("_API_KEY")


def allowed(name: str) -> bool:
    return name not in NEVER and bool(_NAME.fullmatch(name)) and (name in TELEGRAM_KEYS or is_key_list(name))


def clean_token(token: str) -> str:
    for ch in _JUNK:
        token = token.replace(ch, "")
    return token.strip().strip(",;")


def mask(value: str) -> str:
    """`…abcd (32 belgi)`: never more than the last 4 characters."""
    value = value or ""
    if not value:
        return "bo'sh"
    tail = value[-4:] if len(value) >= 6 else ""
    return f"…{tail} ({len(value)} belgi)"


def mask_list(value: str) -> str:
    keys = [k for k in re.split(r"[,;\s]+", value or "") if k]
    if len(keys) <= 1:
        return mask(value)
    return f"{len(keys)} ta: " + ", ".join(mask(k) for k in keys)


def validate(name: str, value: str) -> str:
    """The value to write for `name`, or EnvEditError saying what is wrong with it."""
    if name in NEVER:
        raise EnvEditError(f"{name} ni Telegram'dan o'zgartirib bo'lmaydi: noto'g'ri bo'lsa, bot umuman yonmay qoladi.")
    if not allowed(name):
        raise EnvEditError(
            f"{name}: faqat TELEGRAM_API_ID, TELEGRAM_API_HASH va ..._API_KEYS kalitlarini yozish mumkin."
        )
    if value == "":
        return ""
    if name == "TELEGRAM_API_ID":
        if not value.isdigit() or not 3 <= len(value) <= 12:
            raise EnvEditError("TELEGRAM_API_ID faqat raqamlardan iborat bo'ladi (my.telegram.org dagi api_id).")
        return value
    if name == "TELEGRAM_API_HASH":
        if not _HASH.fullmatch(value):
            raise EnvEditError(
                "TELEGRAM_API_HASH 32 ta belgi (0-9, a-f) bo'ladi (my.telegram.org dagi api_hash). "
                f"Yuborilgani {len(value)} belgi."
            )
        return value.lower()
    keys = [k for k in value.split(",") if k]
    if len(keys) > MAX_KEYS_PER_NAME:
        raise EnvEditError(f"{name}: ko'pi bilan {MAX_KEYS_PER_NAME} ta kalit.")
    for i, key in enumerate(keys, 1):
        if not _KEY_VALUE.fullmatch(key):
            raise EnvEditError(
                f"{name}: {i}-kalit kalitga o'xshamaydi ({len(key)} belgi; bo'sh joy, qo'shtirnoq, # yoki $ "
                "bo'lmasligi kerak). To'liq nusxa olinganini tekshiring."
            )
    return ",".join(dict.fromkeys(keys))


@dataclass
class Change:
    name: str
    value: str  # the new value (empty = cleared)
    old: str | None  # what .env had (None = no line)
    appended: bool = False  # `+key`: added to the keys already there

    @property
    def same(self) -> bool:
        return self.old == self.value


def parse_args(text: str) -> list[tuple[str, str, bool]]:
    """`NAME value`, `NAME=value`, several per message (each on its own line or one after another).

    Returns (NAME, raw value, append) in order. A value of several keys may be written with
    commas or spaces between them; `+value` adds to the keys already in .env; `-` empties it.
    """
    pairs: list[list] = []
    for raw in re.split(r"\s+", text or ""):
        token = clean_token(raw)
        if not token:
            continue
        head, eq, rest = token.partition("=")
        name = head.upper()
        # A new name: a known one in any case, or NAME=... written in capitals with an underscore.
        # (A key value with "=" in it, like base64, is not taken for a name.)
        known = allowed(name) or name in NEVER
        if _NAME.fullmatch(name) and (known or (eq and head == name and "_" in head)):
            pairs.append([name, [], False])
            token = rest
            if not token:
                continue
        if not pairs:
            raise EnvEditError("Avval kalit nomini yozing, masalan: /setkey TELEGRAM_API_ID 1234567")
        if not pairs[-1][1] and token.startswith("+"):
            pairs[-1][2] = True
            token = token[1:]
        pairs[-1][1].extend(p for p in (clean_token(x) for x in token.split(",")) if p)
    return [(name, ",".join(parts), append) for name, parts, append in pairs]


def plan_changes(text: str, current: dict[str, str]) -> list[Change]:
    """Validated changes for the message `text`, given the values .env has now."""
    parsed = parse_args(text)
    if not parsed:
        raise EnvEditError("Kalit nomi va qiymatini yozing.")
    changes: dict[str, Change] = {}
    for name, raw, append in parsed:
        if not raw:
            raise EnvEditError(f"{name} uchun qiymat yozilmagan.")
        old = current.get(name)
        if raw == CLEAR:
            value = ""
        elif append:
            if not is_key_list(name):
                raise EnvEditError(f"{name} ga + bilan qo'shib bo'lmaydi: u bitta qiymat.")
            value = validate(name, ",".join(x for x in ((old or "").split(",") + raw.split(",")) if x.strip()))
        else:
            value = validate(name, raw)
        changes[name] = Change(name, value, old, appended=append)
    return list(changes.values())


# --- reading and writing the file ---------------------------------------------


def _line_name(line: str) -> str | None:
    stripped = line.strip()
    if not stripped or stripped.startswith("#") or "=" not in stripped:
        return None
    if stripped.startswith("export "):
        stripped = stripped[len("export "):].lstrip()
    return stripped.partition("=")[0].strip() or None


def _line_value(line: str) -> str:
    value = line.strip()
    if value.startswith("export "):
        value = value[len("export "):].lstrip()
    value = value.partition("=")[2].strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    if " #" in value:
        value = value.split(" #", 1)[0].rstrip()
    return value


def read_values(path: Path) -> dict[str, str]:
    """NAME -> value of a .env file; a name written twice counts by its last line (like dotenv)."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}
    values: dict[str, str] = {}
    for line in text.splitlines():
        name = _line_name(line)
        if name:
            values[name] = _line_value(line)
    return values


def apply_text(text: str, values: dict[str, str]) -> str:
    """`text` with each NAME's line set to `values[NAME]`: the first line of that name is
    rewritten in place, later repeats are dropped (they would win otherwise), and names with no
    line yet are added at the end. Everything else is kept byte for byte."""
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)
    done: set[str] = set()
    out: list[str] = []
    for line in lines:
        name = _line_name(line)
        if name in values:
            if name in done:
                continue
            ending = line[len(line.rstrip("\r\n")):] or newline
            indent = line[: len(line) - len(line.lstrip())]
            export = "export " if line.lstrip().startswith("export ") else ""
            out.append(f"{indent}{export}{name}={values[name]}{ending}")
            done.add(name)
        else:
            out.append(line)
    missing = [n for n in values if n not in done]
    if missing:
        if out and not out[-1].endswith(("\n", "\r")):
            out[-1] += newline
        out.extend(f"{n}={values[n]}{newline}" for n in missing)
    return "".join(out)


def _replace(tmp: Path, path: Path, tries: int = 10) -> None:
    """os.replace, a few more times on Windows where an editor or antivirus can hold the file."""
    for attempt in range(tries):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == tries - 1:
                raise
            time.sleep(0.2)


def write_values(path: Path, values: dict[str, str], *, backup: Path | None = None) -> None:
    """Set NAME=value lines in the .env at `path` (created if missing), atomically."""
    for name, value in values.items():
        if not _NAME.fullmatch(name) or any(c in value for c in "\r\n\x00"):
            raise EnvEditError(f"{name}: noto'g'ri qiymat.")  # validate() never lets these through
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raw = b""
    bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig", errors="surrogateescape")
    new = apply_text(text, values)
    data = (b"\xef\xbb\xbf" if bom else b"") + new.encode("utf-8", errors="surrogateescape")
    if backup is not None and raw:
        backup.parent.mkdir(parents=True, exist_ok=True)
        btmp = backup.with_name(backup.name + ".tmp")
        btmp.write_bytes(raw)
        _replace(btmp, backup)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        _replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
