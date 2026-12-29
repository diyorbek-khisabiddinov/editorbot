"""What the admins were told already, so that a start doesn't repeat the same warnings.

Kept in data/told.json. A warning is said again when its text changes, when .env changes (a new key
is being tried: its result must be told), or after some days.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import time
from collections.abc import Callable
from pathlib import Path


class Told:
    def __init__(self, file: Path, *, env_file: Path | None = None, clock: Callable[[], float] = time.time) -> None:
        self.file, self.env_file, self._clock = file, env_file, clock
        self._seen: dict[str, list] | None = None

    def _load(self) -> dict[str, list]:
        if self._seen is None:
            self._seen = {}
            with contextlib.suppress(OSError, ValueError):
                data = json.loads(self.file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    self._seen = {k: v for k, v in data.items() if isinstance(v, list) and len(v) == 2}
        return self._seen

    def _mark(self, text: str) -> str:
        changed = ""
        if self.env_file is not None:
            with contextlib.suppress(OSError):
                changed = str(self.env_file.stat().st_mtime_ns)
        return hashlib.sha256(f"{changed}\0{text}".encode()).hexdigest()[:16]

    def is_new(self, key: str, text: str, days: float = 1.0) -> bool:
        """True (and remembered) when this has to be said now."""
        seen, mark, now = self._load(), self._mark(text), self._clock()
        before = seen.get(key)
        with contextlib.suppress(TypeError):
            if before is not None and before[0] == mark and 0 <= now - before[1] < days * 86400:
                return False
        seen[key] = [mark, now]
        self._save()
        return True

    def forget(self, key: str) -> None:
        """It didn't reach anybody: say it at the next chance."""
        if self._load().pop(key, None) is not None:
            self._save()

    def _save(self) -> None:
        with contextlib.suppress(OSError):
            self.file.parent.mkdir(parents=True, exist_ok=True)
            fresh = self.file.with_name(self.file.name + ".tmp")
            fresh.write_text(json.dumps(self._load()), encoding="utf-8")
            os.replace(fresh, self.file)
