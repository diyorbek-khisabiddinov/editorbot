"""Update the bot from GitHub without touching the PC: check, pull, install, test, or roll back.

Used by the admin `/update` command (see update_bot.py). The bot itself never restarts here:
after a good update it exits with EXIT_UPDATE and the supervisor (run.py, started by
start.bat / start.sh) starts the new version, and rolls back if that version will not start.

The state file is the hand-off between the old process, the supervisor and the new process:
  phase "restarting"  - written by the bot before it exits for an update (old -> new commit)
  phase "rolled_back" - written by the supervisor when the new version crashed on start
  phase "restart"     - written by the bot before `/restart`
The next bot process reads it, tells the admins what happened and removes it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

# Keep these in step with run.py (tests/test_update.py checks it).
EXIT_UPDATE = 42
EXIT_RESTART = 43
SUPERVISOR_ENV = "EDITORBOT_SUPERVISOR"
ROOT = Path(__file__).resolve().parent
STATE_FILE = ROOT / "data" / "update_state.json"
CRASH_FILE = ROOT / "data" / "last_crash.txt"

MAX_LISTED = 15  # commit titles shown before "...and N more"


@dataclass
class CmdResult:
    code: int
    out: str


Runner = Callable[[Sequence[str], float], Awaitable[CmdResult]]


def make_runner(cwd: Path, env: dict[str, str] | None = None) -> Runner:
    """Runs a command in `cwd`, stdout and stderr together, killed after `timeout` seconds."""

    async def run(args: Sequence[str], timeout: float) -> CmdResult:
        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                cwd=str(cwd),
                env=env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
        except OSError as exc:
            return CmdResult(127, f"{args[0]}: {exc}")
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            return CmdResult(-1, f"{' '.join(args[:3])} did not finish in {int(timeout)} s")
        return CmdResult(proc.returncode or 0, out.decode("utf-8", "replace"))

    return run


def is_supervised() -> bool:
    """True when run.py started this process, so exiting with EXIT_UPDATE brings it back."""
    return os.environ.get(SUPERVISOR_ENV) == "1"


@dataclass(frozen=True)
class Commit:
    sha: str
    short: str
    subject: str
    date: str = ""


@dataclass
class UpdateCheck:
    current: Commit | None = None
    target: Commit | None = None
    incoming: list[Commit] = field(default_factory=list)
    more: int = 0  # incoming commits beyond the listed ones
    branch: str = ""
    dirty: list[str] = field(default_factory=list)
    error: str = ""

    @property
    def can_update(self) -> bool:
        return not self.error and not self.dirty and bool(self.incoming) and self.target is not None


@dataclass
class UpdateResult:
    old: Commit
    new: Commit
    changed_files: list[str]
    installed: bool  # requirements.txt changed and pip ran
    tested: bool


class UpdateError(Exception):
    """A step failed; the repository is back on the old commit (rolled_back tells if that worked)."""

    def __init__(self, step: str, detail: str, rolled_back: bool = True) -> None:
        super().__init__(f"{step}: {detail}")
        self.step = step
        self.detail = detail
        self.rolled_back = rolled_back


_FMT = "%H%x1f%h%x1f%s%x1f%cd"


def _parse_commits(out: str) -> list[Commit]:
    commits = []
    for line in out.splitlines():
        parts = line.split("\x1f")
        if len(parts) >= 3 and parts[0].strip():
            commits.append(Commit(parts[0].strip(), parts[1], parts[2], parts[3] if len(parts) > 3 else ""))
    return commits


def tail(text: str, limit: int = 1500) -> str:
    text = text.strip()
    return text if len(text) <= limit else "…" + text[-(limit - 1):]


def test_summary(out: str, limit: int = 1500) -> str:
    """Each failing test with the last line of its traceback (the reason), and the final line.

    unittest prints every failure as a block: "ERROR: name", a dashed line, the traceback,
    then a "====" or "----" line; the last text line of the traceback says what went wrong.
    """
    rows = out.splitlines()
    picked: list[str] = []
    seen: set[str] = set()
    for i, ln in enumerate(rows):
        if not re.match(r"^(FAIL|ERROR): ", ln):
            continue
        reason = ""
        j = i + 1
        if j < len(rows) and rows[j].startswith("---"):
            j += 1
        while j < len(rows) and not rows[j].startswith(("=====", "-----", "Ran ", "FAIL: ", "ERROR: ")):
            if rows[j].strip() and not rows[j].startswith(" "):
                reason = rows[j].strip()
            j += 1
        if ln in seen:
            continue
        seen.add(ln)
        picked.append(ln)
        if reason and not reason.startswith("Traceback"):
            picked.append("  → " + (reason if len(reason) <= 180 else reason[:179] + "…"))
        if len(seen) >= 12:
            break
    last = [ln for ln in rows if ln.startswith(("FAILED", "Ran "))]
    picked += last[-2:]
    if not picked:
        return tail(out, limit)
    text = "\n".join(picked)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def hang_summary(progress: Path, timeout: float, repo_dir: Path | None = None, limit: int = 1500) -> str:
    """For a test run that was killed: the test still running, the slowest ones, where it waited."""
    lines: list[str] = [f"tests did not finish in {int(timeout)} s"]
    try:
        rows = progress.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        rows = []
    started: list[str] = []
    done: dict[str, float] = {}
    for row in rows:
        kind, _, rest = row.partition(" ")
        if kind == "S" and rest:
            started.append(rest)
        elif kind == "E" and rest:
            name, _, sec = rest.rpartition(" ")
            try:
                done[name] = float(sec)
            except ValueError:
                pass
    running = [name for name in started if name not in done]
    if running:
        lines.append(f"stuck in: {running[-1]}")
    if rows:
        lines.append(f"finished: {len(done)} tests, {sum(done.values()):.0f} s")
    slow = sorted(((sec, name) for name, sec in done.items() if sec >= 5), reverse=True)[:5]
    if slow:
        lines.append("slowest: " + ", ".join(f"{name.rsplit('.', 1)[-1]} {sec:.0f} s" for sec, name in slow))
    try:
        stack = progress.with_name(progress.name + ".stack").read_text(encoding="utf-8", errors="replace")
    except OSError:
        stack = ""
    # The main thread's frames, innermost first: the few lines that say what it waited for.
    blocks = [b for b in stack.split("\n\n") if "run_tests.py" in b] or stack.split("\n\n")
    frames = [ln.strip() for ln in blocks[-1].splitlines() if ln.strip().startswith("File ")]
    # unittest's own frames say nothing about the test.
    frames = [ln for ln in frames if not re.search(r"[\\/]unittest[\\/]", ln)]
    if frames:
        lines.append("waiting at:")
        root = str(repo_dir) if repo_dir is not None else None
        lines += ["  " + (ln.replace(root + os.sep, "") if root else ln) for ln in frames[:6]]
    text = "\n".join(lines)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def clean_test_env(repo_dir: Path, base: dict[str, str] | None = None) -> dict[str, str]:
    """The environment for the test run, without the bot's own .env settings.

    The bot loaded .env into its environment; tests expect defaults, so a key such as
    REQUIRED_CHANNEL must not leak into them and fail a good update.
    """
    env = dict(os.environ if base is None else base)
    names: set[str] = set()
    for name in (".env", ".env.example"):
        path = repo_dir / name
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("export "):
                line = line[7:].lstrip()
            if line and not line.startswith("#") and "=" in line:
                names.add(line.split("=", 1)[0].strip())
    # Set by run.py / bot.py when they start the local Bot API server (bot_api_server.py).
    for key in names | {SUPERVISOR_ENV, "BOT_API_URL", "EDITORBOT_BOT_API_STARTED"}:
        env.pop(key, None)
    return env


class Updater:
    """git + pip + unittest steps for one repository checkout."""

    def __init__(
        self,
        repo_dir: Path,
        *,
        python: str | None = None,
        runner: Runner | None = None,
        test_runner: Runner | None = None,
        git_timeout: float = 120.0,
        pip_timeout: float = 900.0,
        test_timeout: float = 900.0,
    ) -> None:
        self.repo_dir = Path(repo_dir)
        self.python = python or sys.executable
        self.run = runner or make_runner(self.repo_dir)
        self.run_tests_cmd = test_runner or runner or make_runner(self.repo_dir, clean_test_env(self.repo_dir))
        self.git_timeout = git_timeout
        self.pip_timeout = pip_timeout
        self.test_timeout = test_timeout
        self.lock = asyncio.Lock()  # one update or restart at a time

    async def _git(self, *args: str, step: str = "git", timeout: float | None = None) -> str:
        res = await self.run(["git", *args], timeout or self.git_timeout)
        if res.code != 0:
            raise UpdateError(step, tail(res.out) or f"git {args[0]} exited with {res.code}", rolled_back=False)
        return res.out

    async def current(self) -> Commit:
        commits = _parse_commits(await self._git("log", "-1", f"--format={_FMT}", "--date=format:%Y-%m-%d %H:%M"))
        if not commits:
            raise UpdateError("git", "no commit found", rolled_back=False)
        return commits[0]

    async def dirty_files(self) -> list[str]:
        """Tracked files changed on this PC. Untracked ones (.env, data, cookies) are left alone."""
        out = await self._git("status", "--porcelain", "--untracked-files=no")
        files = []
        for line in out.splitlines():
            if len(line) > 3:
                name = line[3:].strip()
                files.append(name.split(" -> ")[-1].strip('"'))
        return files

    async def branch(self) -> str:
        return (await self._git("rev-parse", "--abbrev-ref", "HEAD")).strip()

    async def check(self) -> UpdateCheck:
        """Fetch and list what an update would bring. Never changes the working tree."""
        result = UpdateCheck()
        if not (self.repo_dir / ".git").exists():
            result.error = "bu papka git clone emas (.git yo'q), shuning uchun GitHub'dan yangilab bo'lmaydi"
            return result
        try:
            result.current = await self.current()
            result.branch = await self.branch()
            if result.branch == "HEAD":
                result.error = "git hech qaysi branch'da emas (detached HEAD). Kompyuterda: git checkout main"
                return result
            up = await self.run(
                ["git", "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"], self.git_timeout
            )
            if up.code != 0:
                result.error = f"'{result.branch}' branch'i GitHub'dagi branch'ga ulanmagan (upstream yo'q)"
                return result
            await self._git("fetch", "--quiet", step="fetch")
            targets = _parse_commits(await self._git("log", "-1", f"--format={_FMT}", "@{u}"))
            result.target = targets[0] if targets else None
            ahead = int((await self._git("rev-list", "--count", "@{u}..HEAD")).strip() or 0)
            if ahead:
                result.error = (
                    f"kompyuterda GitHub'da yo'q {ahead} ta commit bor; ularni yo'qotmaslik uchun yangilamadim"
                )
                return result
            total = int((await self._git("rev-list", "--count", "HEAD..@{u}")).strip() or 0)
            if total:
                listed = await self._git("log", f"--max-count={MAX_LISTED}", f"--format={_FMT}", "HEAD..@{u}")
                result.incoming = _parse_commits(listed)
                result.more = max(0, total - len(result.incoming))
                result.dirty = await self.dirty_files()
        except UpdateError as exc:
            result.error = f"{exc.step}: {exc.detail}"
        return result

    async def rollback(self, sha: str) -> bool:
        res = await self.run(["git", "reset", "--hard", sha], self.git_timeout)
        if res.code != 0:
            logger.error("Rollback to %s failed: %s", sha, res.out)
        return res.code == 0

    async def apply(
        self,
        target_sha: str,
        *,
        run_tests: bool = True,
        progress: Callable[[str], Awaitable[None]] | None = None,
    ) -> UpdateResult:
        """Fast-forward to `target_sha`, install changed requirements, run the tests.

        Any failure puts the checkout back on the old commit and raises UpdateError.
        """

        async def say(step: str) -> None:
            if progress is not None:
                try:
                    await progress(step)
                except Exception:  # noqa: BLE001 - a progress message must never stop the update
                    logger.debug("Progress message failed.", exc_info=True)

        old = await self.current()
        if old.sha == target_sha:
            raise UpdateError("git", "bot allaqachon shu versiyada", rolled_back=False)
        dirty = await self.dirty_files()
        if dirty:
            raise UpdateError("git", "o'zgartirilgan fayllar: " + ", ".join(dirty[:10]), rolled_back=False)

        await say("pull")
        known = await self.run(["git", "cat-file", "-e", f"{target_sha}^{{commit}}"], self.git_timeout)
        if known.code != 0:
            await self.run(["git", "fetch", "--quiet"], self.git_timeout)
        merged = await self.run(["git", "merge", "--ff-only", target_sha], self.git_timeout)
        if merged.code != 0:
            ok = await self.rollback(old.sha)
            raise UpdateError("git pull", tail(merged.out), rolled_back=ok)
        try:
            changed = (await self._git("diff", "--name-only", old.sha, target_sha)).split()
            installed = False
            if "requirements.txt" in changed:
                await say("pip")
                res = await self.run(
                    [self.python, "-m", "pip", "install", "--disable-pip-version-check", "-r", "requirements.txt"],
                    self.pip_timeout,
                )
                if res.code != 0:
                    raise UpdateError("pip install", tail(res.out))
                installed = True
            if run_tests:
                await say("tests")
                await self._run_tests()
            new = await self.current()
        except UpdateError as exc:
            exc.rolled_back = await self.rollback(old.sha)
            raise
        return UpdateResult(old=old, new=new, changed_files=changed, installed=installed, tested=run_tests)

    async def _run_tests(self) -> None:
        """The new version's tests. Its run_tests.py, when it has one, writes which test is
        running, so a run killed for taking too long still says where it got stuck."""
        if not (self.repo_dir / "run_tests.py").is_file():
            res = await self.run_tests_cmd(
                [self.python, "-m", "unittest", "discover", "-s", "tests"], self.test_timeout
            )
            if res.code != 0:
                raise UpdateError("tests", test_summary(res.out))
            return
        with tempfile.TemporaryDirectory(prefix="editorbot-tests-", ignore_cleanup_errors=True) as tmp:
            progress = Path(tmp) / "progress.txt"
            dump_after = max(1, int(self.test_timeout - min(60.0, self.test_timeout / 10)))
            res = await self.run_tests_cmd(
                [self.python, "run_tests.py", "--progress", str(progress), "--dump-after", str(dump_after)],
                self.test_timeout,
            )
            if res.code == 0:
                return
            if res.code == -1:  # killed: did not finish in time
                raise UpdateError("tests", hang_summary(progress, self.test_timeout, self.repo_dir))
            raise UpdateError("tests", test_summary(res.out))


# --- state file shared with run.py -------------------------------------------------------------


def read_state(path: Path = STATE_FILE) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_state(state: dict, path: Path = STATE_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def clear_state(path: Path = STATE_FILE) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def update_state(result: UpdateResult, chat_id: int | None) -> dict:
    return {
        "phase": "restarting",
        "old": result.old.sha,
        "old_title": f"{result.old.short} {result.old.subject}",
        "new": result.new.sha,
        "new_title": f"{result.new.short} {result.new.subject}",
        "chat_id": chat_id,
        "at": time.time(),
    }
