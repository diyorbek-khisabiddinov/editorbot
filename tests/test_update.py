"""Tests for /update: git check and apply, rollback, the run.py supervisor, worker pause, reports."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import run as supervisor
import updater
from update_bot import create_update_router, format_check, report_last_run
from updater import Commit, CmdResult, UpdateCheck, Updater, UpdateError, make_runner
from updater import test_summary as summarize_tests  # not a test: keep pytest from collecting it

OLD = "a" * 40
NEW = "b" * 40


def arun(coro):
    return asyncio.run(coro)


def log_line(sha: str, subject: str) -> str:
    return f"{sha}\x1f{sha[:7]}\x1f{subject}\x1f2026-12-16 10:00\n"


class FakeGit:
    """A scripted runner: answers git/pip/unittest commands and records every call."""

    def __init__(self, *, head=OLD, incoming=1, ahead=0, dirty="", changed="bot.py\n",
                 pip_code=0, test_code=0, merge_code=0, fetch_code=0, upstream_code=0) -> None:
        self.head = head
        self.calls: list[list[str]] = []
        self.incoming = incoming
        self.ahead = ahead
        self.dirty = dirty
        self.changed = changed
        self.pip_code = pip_code
        self.test_code = test_code
        self.merge_code = merge_code
        self.fetch_code = fetch_code
        self.upstream_code = upstream_code

    async def __call__(self, args, timeout):  # noqa: ANN001
        args = list(args)
        self.calls.append(args)
        if args[0] != "git":
            if "pip" in args:
                return CmdResult(self.pip_code, "pip ok" if self.pip_code == 0 else "ERROR: no matching dist")
            if "unittest" in args:
                out = "Ran 5 tests\n\nOK" if self.test_code == 0 else "FAIL: test_x (tests.test_a.T)\nRan 5 tests\nFAILED (failures=1)"
                return CmdResult(self.test_code, out)
            return CmdResult(1, "unknown")
        cmd = args[1]
        if cmd == "log":
            if args[-1] == "@{u}":
                return CmdResult(0, log_line(NEW, "New feature"))
            if args[-1] == "HEAD..@{u}":
                return CmdResult(0, "".join(log_line(NEW if i == 0 else f"{i:040d}", f"Change {i}")
                                            for i in range(self.incoming)))
            return CmdResult(0, log_line(self.head, "Current" if self.head == OLD else "New feature"))
        if cmd == "rev-parse":
            if "@{u}" in args:
                return CmdResult(self.upstream_code, "origin/main" if self.upstream_code == 0 else "fatal: no upstream")
            return CmdResult(0, "main\n")
        if cmd == "fetch":
            return CmdResult(self.fetch_code, "" if self.fetch_code == 0 else "fatal: unable to access github.com")
        if cmd == "rev-list":
            return CmdResult(0, f"{self.ahead}\n" if "@{u}..HEAD" in args else f"{self.incoming}\n")
        if cmd == "status":
            return CmdResult(0, self.dirty)
        if cmd == "merge":
            if self.merge_code == 0:
                self.head = args[-1]
            return CmdResult(self.merge_code, "" if self.merge_code == 0 else "fatal: Not possible to fast-forward")
        if cmd == "diff":
            return CmdResult(0, self.changed)
        if cmd in ("cat-file",):
            return CmdResult(0, "")
        if cmd == "reset":
            self.head = args[-1]
            return CmdResult(0, "HEAD is now at")
        return CmdResult(1, f"unexpected git {cmd}")

    def ran(self, word: str) -> bool:
        return any(word in call for call in self.calls)


def make_updater(tmp: Path, git: FakeGit) -> Updater:
    (tmp / ".git").mkdir(exist_ok=True)
    return Updater(tmp, python="python", runner=git)


class CheckTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_up_to_date(self) -> None:
        check = arun(make_updater(self.tmp, FakeGit(incoming=0)).check())
        self.assertFalse(check.error)
        self.assertEqual(check.incoming, [])
        self.assertFalse(check.can_update)
        text, markup = format_check(check, supervised=True)
        self.assertIn("eng yangi versiyada", text)
        self.assertIsNone(markup)

    def test_lists_incoming_and_offers_button(self) -> None:
        check = arun(make_updater(self.tmp, FakeGit(incoming=3)).check())
        self.assertTrue(check.can_update)
        self.assertEqual(len(check.incoming), 3)
        self.assertEqual(check.target.sha, NEW)
        text, markup = format_check(check, supervised=True)
        self.assertIn("3 ta yangilanish", text)
        self.assertIn("Change 1", text)
        self.assertEqual(markup.inline_keyboard[0][0].callback_data, f"UPD:go:{NEW}")
        self.assertLessEqual(len(markup.inline_keyboard[0][0].callback_data), 64)

    def test_local_changes_block_the_update(self) -> None:
        check = arun(make_updater(self.tmp, FakeGit(dirty=" M editor.py\n M styles.py\n")).check())
        self.assertEqual(check.dirty, ["editor.py", "styles.py"])
        self.assertFalse(check.can_update)
        text, markup = format_check(check, supervised=True)
        self.assertIn("editor.py", text)
        self.assertIsNone(markup)

    def test_local_commits_block_the_update(self) -> None:
        check = arun(make_updater(self.tmp, FakeGit(ahead=2)).check())
        self.assertIn("2 ta commit", check.error)

    def test_no_git_folder(self) -> None:
        check = arun(Updater(self.tmp, runner=FakeGit()).check())
        self.assertIn("git clone emas", check.error)

    def test_network_and_upstream_errors(self) -> None:
        self.assertIn("unable to access", arun(make_updater(self.tmp, FakeGit(fetch_code=128)).check()).error)
        self.assertIn("upstream", arun(make_updater(self.tmp, FakeGit(upstream_code=128)).check()).error)

    def test_not_supervised_shows_no_button(self) -> None:
        check = arun(make_updater(self.tmp, FakeGit()).check())
        text, markup = format_check(check, supervised=False)
        self.assertIsNone(markup)
        self.assertIn("start.bat", text)


class ApplyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_success_without_requirements_change(self) -> None:
        git = FakeGit()
        result = arun(make_updater(self.tmp, git).apply(NEW))
        self.assertEqual(result.new.sha, NEW)
        self.assertFalse(result.installed)
        self.assertFalse(git.ran("pip"))
        self.assertTrue(git.ran("unittest"))
        self.assertFalse(git.ran("reset"))

    def test_requirements_change_runs_pip_with_same_python(self) -> None:
        git = FakeGit(changed="bot.py\nrequirements.txt\n")
        result = arun(make_updater(self.tmp, git).apply(NEW))
        self.assertTrue(result.installed)
        pip = next(c for c in git.calls if "pip" in c)
        self.assertEqual(pip[:4], ["python", "-m", "pip", "install"])

    def test_failing_tests_roll_back(self) -> None:
        git = FakeGit(test_code=1)
        with self.assertRaises(UpdateError) as ctx:
            arun(make_updater(self.tmp, git).apply(NEW))
        self.assertEqual(ctx.exception.step, "tests")
        self.assertTrue(ctx.exception.rolled_back)
        self.assertIn("FAIL: test_x", ctx.exception.detail)
        self.assertIn(["git", "reset", "--hard", OLD], git.calls)
        self.assertEqual(git.head, OLD)

    def test_failing_pip_rolls_back(self) -> None:
        git = FakeGit(changed="requirements.txt\n", pip_code=1)
        with self.assertRaises(UpdateError) as ctx:
            arun(make_updater(self.tmp, git).apply(NEW))
        self.assertEqual(ctx.exception.step, "pip install")
        self.assertEqual(git.head, OLD)
        self.assertFalse(git.ran("unittest"))

    def test_failing_merge_rolls_back(self) -> None:
        git = FakeGit(merge_code=128)
        with self.assertRaises(UpdateError) as ctx:
            arun(make_updater(self.tmp, git).apply(NEW))
        self.assertEqual(ctx.exception.step, "git pull")
        self.assertIn(["git", "reset", "--hard", OLD], git.calls)

    def test_skip_tests(self) -> None:
        git = FakeGit(test_code=1)
        result = arun(make_updater(self.tmp, git).apply(NEW, run_tests=False))
        self.assertFalse(result.tested)
        self.assertFalse(git.ran("unittest"))

    def test_run_tests_py_is_used_with_a_progress_file(self) -> None:
        (self.tmp / "run_tests.py").write_text("", encoding="utf-8")
        seen: list[list[str]] = []

        async def tests(args, timeout):  # noqa: ANN001
            seen.append(list(args))
            return CmdResult(0, "Ran 5 tests\n\nOK")

        (self.tmp / ".git").mkdir(exist_ok=True)
        updater = Updater(self.tmp, python="python", runner=FakeGit(), test_runner=tests)
        arun(updater.apply(NEW))
        self.assertEqual(seen[0][:3], ["python", "run_tests.py", "--progress"])
        self.assertIn("--dump-after", seen[0])

    def test_timeout_names_the_stuck_test(self) -> None:
        (self.tmp / "run_tests.py").write_text("", encoding="utf-8")

        async def tests(args, timeout):  # noqa: ANN001
            progress = Path(args[args.index("--progress") + 1])
            progress.write_text(
                "S test_a.T.test_ok\nE test_a.T.test_ok 0.10\n"
                "S test_b.T.test_slow\nE test_b.T.test_slow 42.00\n"
                "S test_links.QueueTests.test_hangs\n",
                encoding="utf-8",
            )
            progress.with_name(progress.name + ".stack").write_text(
                'Thread 0x1 (most recent call first):\n'
                '  File "' + str(self.tmp / "downloader.py") + '", line 690 in update\n'
                '  File "' + str(self.tmp / "run_tests.py") + '", line 58 in main\n',
                encoding="utf-8",
            )
            return CmdResult(-1, f"python run_tests.py --progress did not finish in {int(timeout)} s")

        (self.tmp / ".git").mkdir(exist_ok=True)
        git = FakeGit()
        updater = Updater(self.tmp, python="python", runner=git, test_runner=tests, test_timeout=900)
        with self.assertRaises(UpdateError) as ctx:
            arun(updater.apply(NEW))
        detail = ctx.exception.detail
        self.assertEqual(ctx.exception.step, "tests")
        self.assertIn("did not finish in 900 s", detail)
        self.assertIn("stuck in: test_links.QueueTests.test_hangs", detail)
        self.assertIn("test_slow 42 s", detail)
        self.assertIn('File "downloader.py", line 690 in update', detail)
        self.assertEqual(git.head, OLD)  # rolled back

    def test_real_run_tests_py_reports_a_hung_test(self) -> None:
        """run_tests.py itself, killed by the real runner: the progress file still names the test."""
        repo = Path(__file__).resolve().parent.parent
        shutil.copy(repo / "run_tests.py", self.tmp / "run_tests.py")
        tests = self.tmp / "tests"
        tests.mkdir()
        (tests / "__init__.py").write_text("", encoding="utf-8")
        (tests / "test_h.py").write_text(
            "import time, unittest\n\nclass T(unittest.TestCase):\n"
            "    def test_fast(self):\n        pass\n\n"
            "    def test_zz_hangs(self):\n        time.sleep(60)\n",
            encoding="utf-8",
        )
        updater = Updater(self.tmp, python=sys.executable, test_timeout=6)
        with self.assertRaises(UpdateError) as ctx:
            arun(updater._run_tests())
        detail = ctx.exception.detail
        self.assertIn("stuck in: test_h.T.test_zz_hangs", detail)
        self.assertIn("finished: 1 tests", detail)
        self.assertIn("test_zz_hangs", detail.split("waiting at:")[-1])

    def test_refuses_dirty_tree_and_same_version(self) -> None:
        with self.assertRaises(UpdateError):
            arun(make_updater(self.tmp, FakeGit(dirty=" M bot.py\n")).apply(NEW))
        git = FakeGit(head=NEW)
        with self.assertRaises(UpdateError):
            arun(make_updater(self.tmp, git).apply(NEW))
        self.assertFalse(git.ran("merge"))

    def test_test_summary_and_env(self) -> None:
        out = "....F\n======\nFAIL: test_a (x.T)\nTraceback...\nERROR: test_b (y.T)\n\nRan 9 tests in 1s\n\nFAILED (failures=1, errors=1)"
        summary = summarize_tests(out)
        self.assertIn("FAIL: test_a", summary)
        self.assertIn("ERROR: test_b", summary)
        self.assertIn("FAILED", summary)
        real = (
            "E.\n======================================================================\n"
            "ERROR: test_cache (test_ai_router.RouterTests.test_cache)\n"
            "----------------------------------------------------------------------\n"
            "Traceback (most recent call last):\n  File \"x.py\", line 3, in test_cache\n    rmtree(tmp)\n"
            "PermissionError: [WinError 32] The process cannot access the file\n\n"
            "----------------------------------------------------------------------\n"
            "Ran 2 tests in 0.1s\n\nFAILED (errors=1)\n"
        )
        summary = summarize_tests(real)
        self.assertIn("ERROR: test_cache", summary)
        self.assertIn("→ PermissionError: [WinError 32]", summary)
        self.assertTrue(summary.endswith("FAILED (errors=1)"))
        (self.tmp / ".env").write_text("BOT_TOKEN=x\n# COMMENT=1\nexport REQUIRED_CHANNEL=@c\n", encoding="utf-8")
        env = updater.clean_test_env(self.tmp, {"BOT_TOKEN": "x", "REQUIRED_CHANNEL": "@c", "PATH": "/bin",
                                                updater.SUPERVISOR_ENV: "1"})
        self.assertEqual(env, {"PATH": "/bin"})


class GitFailed(AssertionError):
    pass


def _git(cwd: Path, *args: str) -> str:
    # utf-8: a git that speaks Russian or Uzbek must not break the decoding on Windows.
    res = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                         encoding="utf-8", errors="replace")
    if res.returncode != 0:
        lines = [ln for ln in (res.stderr + res.stdout).splitlines() if ln.strip()]
        raise GitFailed(f"git {' '.join(args[:2])}: {lines[-1] if lines else f'exit {res.returncode}'}")
    return res.stdout.strip()


def git_sandbox_env(home: Path) -> dict[str, str]:
    """An environment where git ignores this PC's own settings.

    The tests make throwaway repos; a global hook, signing, autocrlf, a missing name and
    email, or "dubious ownership" (a bot started as Administrator on Windows) must not
    decide whether they pass.
    """
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    (home / "gitconfig").write_text("", encoding="utf-8")
    (home / "nohooks").mkdir(exist_ok=True)
    settings = {
        "safe.directory": "*",
        "core.autocrlf": "false",
        "core.hooksPath": str(home / "nohooks"),
        "commit.gpgsign": "false",
        "init.defaultBranch": "main",
        "user.name": "t",
        "user.email": "t@example.com",
    }
    env.update({
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": str(home / "gitconfig"),
        "GIT_CONFIG_COUNT": str(len(settings)),
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
        "GIT_TERMINAL_PROMPT": "0",
        "LC_ALL": "C", "LANGUAGE": "C",
    })
    for i, (key, value) in enumerate(settings.items()):
        env[f"GIT_CONFIG_KEY_{i}"] = key
        env[f"GIT_CONFIG_VALUE_{i}"] = value
    return env


def _remove_tree(path: Path) -> None:
    def retry(func, name, _exc):  # noqa: ANN001  # git makes read-only object files on Windows
        try:
            os.chmod(name, stat.S_IWRITE)
            func(name)
        except OSError:
            pass

    for _ in range(3):
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=retry)
        else:
            shutil.rmtree(path, onerror=retry)
        if not path.exists():
            return
        time.sleep(0.3)  # an antivirus or a git process may still hold a file


@unittest.skipUnless(shutil.which("git"), "git is not installed")
class RealGitTests(unittest.TestCase):
    """End to end with a real git remote and a real test run, as on the bot's PC."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(_remove_tree, self.tmp)
        env = mock.patch.dict(os.environ, git_sandbox_env(self.tmp), clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.origin = self.tmp / "origin.git"
        self.dev = self.tmp / "dev"
        self.bot = self.tmp / "bot"
        try:
            _git(self.tmp, "init", "--bare", "-q", str(self.origin))
            _git(self.origin, "symbolic-ref", "HEAD", "refs/heads/main")
            _git(self.tmp, "clone", "-q", str(self.origin), str(self.dev))
            self.commit("bot.py", "VERSION = 1\n", "First", tests_pass=True)
            _git(self.dev, "push", "-q", "origin", "HEAD:main")
            _git(self.tmp, "clone", "-q", str(self.origin), str(self.bot))
            self.first = _git(self.bot, "rev-parse", "HEAD")
        except (GitFailed, OSError) as exc:
            # Plain git, not the bot's code: a PC where git itself can't make a repo skips these.
            self.skipTest(f"git does not work in a temp folder here: {exc}")

    def commit(self, name: str, text: str, subject: str, tests_pass: bool) -> None:
        (self.dev / name).write_text(text, encoding="utf-8")
        tests = self.dev / "tests"
        tests.mkdir(exist_ok=True)
        (tests / "__init__.py").write_text("", encoding="utf-8")
        (tests / "test_ok.py").write_text(
            "import unittest\n\nclass T(unittest.TestCase):\n    def test_it(self):\n"
            f"        self.assertTrue({tests_pass})\n",
            encoding="utf-8",
        )
        _git(self.dev, "add", "-A")
        _git(self.dev, "commit", "-q", "--no-verify", "-m", subject)

    def push(self, subject: str, tests_pass: bool) -> str:
        self.commit("bot.py", f"VERSION = '{subject}'\n", subject, tests_pass)
        _git(self.dev, "push", "-q", "origin", "HEAD:main")
        return _git(self.dev, "rev-parse", "HEAD")

    def updater(self) -> Updater:
        return Updater(self.bot, python=sys.executable, runner=make_runner(self.bot))

    def test_update_and_rollback(self) -> None:
        up = self.updater()
        self.assertEqual(arun(up.check()).incoming, [])

        good = self.push("Good change", tests_pass=True)
        check = arun(up.check())
        self.assertEqual([c.subject for c in check.incoming], ["Good change"])
        result = arun(up.apply(check.target.sha))
        self.assertEqual(result.new.sha, good)
        self.assertEqual(_git(self.bot, "rev-parse", "HEAD"), good)

        bad = self.push("Broken change", tests_pass=False)
        check = arun(up.check())
        self.assertEqual(check.target.sha, bad)
        with self.assertRaises(UpdateError) as ctx:
            arun(up.apply(bad))
        self.assertEqual(ctx.exception.step, "tests")
        self.assertTrue(ctx.exception.rolled_back)
        self.assertEqual(_git(self.bot, "rev-parse", "HEAD"), good)
        self.assertIn("Good change", (self.bot / "bot.py").read_text(encoding="utf-8"))

    def test_local_edit_is_never_overwritten(self) -> None:
        self.push("Change", tests_pass=True)
        (self.bot / "bot.py").write_text("my own edit\n", encoding="utf-8")
        (self.bot / ".env").write_text("BOT_TOKEN=x\n", encoding="utf-8")  # untracked: not a problem
        check = arun(self.updater().check())
        self.assertEqual(check.dirty, ["bot.py"])
        with self.assertRaises(UpdateError):
            arun(self.updater().apply(check.target.sha))
        self.assertEqual((self.bot / "bot.py").read_text(encoding="utf-8"), "my own edit\n")
        self.assertEqual(_git(self.bot, "rev-parse", "HEAD"), self.first)

    def test_supervisor_rolls_back_a_version_that_crashes(self) -> None:
        new = self.push("Crashes on start", tests_pass=True)
        arun(self.updater().apply(new))
        state_file = self.bot / "data" / "update_state.json"
        updater.write_state({"phase": "restarting", "old": self.first, "new": new,
                             "old_title": "x First", "new_title": "y Crashes"}, state_file)

        def git_fn(*args: str) -> tuple[int, str]:
            res = subprocess.run(["git", *args], cwd=self.bot, capture_output=True, text=True,
                                 encoding="utf-8", errors="replace")
            return res.returncode, (res.stdout + res.stderr).strip()

        sup = supervisor.Supervisor(state_file=state_file, crash_file=self.bot / "data" / "crash.txt", git_fn=git_fn)
        with mock.patch.object(supervisor, "log"):
            wait = sup.after_exit(1, 2.0, "ImportError: boom")
        self.assertIsNotNone(wait)
        self.assertEqual(_git(self.bot, "rev-parse", "HEAD"), self.first)
        state = json.loads(state_file.read_text(encoding="utf-8"))
        self.assertEqual(state["phase"], "rolled_back")
        self.assertTrue(state["reset_ok"])
        self.assertIn("boom", state["error"])


class SupervisorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.state = self.tmp / "state.json"
        self.crash = self.tmp / "crash.txt"
        self.git_calls: list[tuple[str, ...]] = []
        self.head = NEW
        patcher = mock.patch.object(supervisor, "log")
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def git(self, *args: str) -> tuple[int, str]:
        self.git_calls.append(args)
        if args[0] == "rev-parse":
            return 0, self.head
        return 0, "ok"

    def sup(self) -> supervisor.Supervisor:
        return supervisor.Supervisor(state_file=self.state, crash_file=self.crash, git_fn=self.git)

    def test_constants_match_the_bot(self) -> None:
        self.assertEqual(supervisor.EXIT_UPDATE, updater.EXIT_UPDATE)
        self.assertEqual(supervisor.EXIT_RESTART, updater.EXIT_RESTART)
        self.assertEqual(supervisor.SUPERVISOR_ENV, updater.SUPERVISOR_ENV)
        self.assertEqual(supervisor.STATE_FILE, updater.STATE_FILE)
        self.assertEqual(supervisor.CRASH_FILE, updater.CRASH_FILE)

    def test_exit_codes(self) -> None:
        sup = self.sup()
        self.assertIsNone(sup.after_exit(0, 100, ""))
        self.assertIsNone(sup.after_exit(3221225786, 100, ""))  # Ctrl+C on Windows
        self.assertEqual(sup.after_exit(updater.EXIT_UPDATE, 100, ""), 0.0)
        self.assertEqual(sup.after_exit(updater.EXIT_RESTART, 100, ""), 0.0)
        self.assertFalse(self.crash.exists())

    def test_crash_restarts_with_growing_pause(self) -> None:
        sup = self.sup()
        waits = [sup.after_exit(1, 3, "Traceback: X") for _ in range(9)]
        self.assertEqual(waits[:4], [5.0, 10.0, 20.0, 40.0])
        self.assertEqual(waits[-1], supervisor.MAX_DELAY)
        self.assertEqual(sup.after_exit(1, 3600, "later"), 5.0)  # a long run resets the pause
        self.assertIn("later", self.crash.read_text(encoding="utf-8"))
        self.assertFalse(any(c[0] == "reset" for c in self.git_calls))

    def test_crash_after_update_rolls_back(self) -> None:
        self.state.write_text(json.dumps({"phase": "restarting", "old": OLD, "new": NEW}), encoding="utf-8")
        self.assertEqual(self.sup().after_exit(1, 2, "SyntaxError"), 1.0)
        self.assertIn(("reset", "--hard", OLD), self.git_calls)
        state = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual(state["phase"], "rolled_back")
        self.assertEqual(state["error"], "SyntaxError")
        # A second crash of the old version is an ordinary crash, not another rollback.
        self.git_calls.clear()
        self.sup().after_exit(1, 2, "again")
        self.assertFalse(any(c[0] == "reset" for c in self.git_calls))

    def test_no_rollback_when_checkout_changed_by_hand(self) -> None:
        self.state.write_text(json.dumps({"phase": "restarting", "old": OLD, "new": NEW}), encoding="utf-8")
        self.head = "c" * 40
        self.sup().after_exit(1, 2, "x")
        self.assertFalse(any(c[0] == "reset" for c in self.git_calls))


class FakeWorker:
    def __init__(self, busy: bool = False) -> None:
        self.paused = False
        self.busy = busy
        self.current_job_id = 7 if busy else None
        self.events: list[str] = []

    def pause(self) -> None:
        self.paused = True
        self.events.append("pause")

    def resume(self) -> None:
        self.paused = False
        self.events.append("resume")

    async def wait_idle(self) -> None:
        self.events.append("wait")
        self.busy = False


class FakeMessage:
    def __init__(self, user_id: int = 1, date: float | None = None) -> None:
        self.from_user = SimpleNamespace(id=user_id)
        self.chat = SimpleNamespace(id=user_id)
        self.date = None if date is None else SimpleNamespace(timestamp=lambda: date)
        self.texts: list[str] = []
        self.markup = None

    async def edit_text(self, text: str, parse_mode=None, reply_markup=None) -> None:  # noqa: ANN001
        self.texts.append(text)
        self.markup = reply_markup

    async def answer(self, text: str, parse_mode=None, reply_markup=None):  # noqa: ANN001, ANN201
        self.texts.append(text)
        return self


class FakeCallback:
    def __init__(self, data: str, user_id: int = 1) -> None:
        self.data = data
        self.from_user = SimpleNamespace(id=user_id)
        self.message = FakeMessage(user_id)
        self.answers: list[str | None] = []

    async def answer(self, text: str | None = None, show_alert: bool = False) -> None:
        self.answers.append(text)


def handler(router, kind: str, index: int = 0):  # noqa: ANN001, ANN201
    return getattr(router, kind).handlers[index].callback


class RouterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.state = self.tmp / "state.json"
        self.exits: list[int] = []

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def router(self, git: FakeGit, worker: FakeWorker, supervised: bool = True):  # noqa: ANN201
        return create_update_router(
            admin_ids={1}, updater=make_updater(self.tmp, git), worker=worker,
            request_exit=self.exits.append, started_at=time.time() - 60,
            supervised=lambda: supervised, state_file=self.state,
        )

    def test_version_reports_launch_status(self) -> None:
        for supervised, status in ((True, "ha"), (False, "yo'q (/update qayta yoqa olmaydi)")):
            with self.subTest(supervised=supervised):
                message = FakeMessage()
                router = self.router(FakeGit(), FakeWorker(), supervised=supervised)
                arun(handler(router, "message")(message))
                self.assertIn(f"start.bat/start.sh orqali: {status}", message.texts[-1])

    def test_update_button_waits_for_job_then_exits(self) -> None:
        git, worker = FakeGit(), FakeWorker(busy=True)
        cb = FakeCallback(f"UPD:go:{NEW}")
        arun(handler(self.router(git, worker), "callback_query")(cb))
        self.assertEqual(worker.events[:2], ["pause", "wait"])
        self.assertTrue(any("#7" in t for t in cb.message.texts))
        self.assertEqual(self.exits, [updater.EXIT_UPDATE])
        state = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual((state["phase"], state["old"], state["new"]), ("restarting", OLD, NEW))
        self.assertTrue(git.ran("unittest"))

    def test_failed_tests_resume_worker_and_offer_skip(self) -> None:
        git, worker = FakeGit(test_code=1), FakeWorker()
        cb = FakeCallback(f"UPD:go:{NEW}")
        arun(handler(self.router(git, worker), "callback_query")(cb))
        self.assertEqual(self.exits, [])
        self.assertIn("resume", worker.events)
        self.assertIn("eski versiyada qoldim", cb.message.texts[-1])
        self.assertEqual(cb.message.markup.inline_keyboard[0][0].callback_data, f"UPD:nt:{NEW}")
        self.assertEqual(git.head, OLD)
        self.assertFalse(self.state.exists())

        cb2 = FakeCallback(f"UPD:nt:{NEW}")
        arun(handler(self.router(git, FakeWorker()), "callback_query")(cb2))
        self.assertEqual(self.exits, [updater.EXIT_UPDATE])

    def test_same_version_press_is_ignored(self) -> None:
        git = FakeGit(head=NEW)
        cb = FakeCallback(f"UPD:go:{NEW}")
        arun(handler(self.router(git, FakeWorker()), "callback_query")(cb))
        self.assertEqual(self.exits, [])
        self.assertFalse(git.ran("merge"))

    def test_non_admin_gets_nothing(self) -> None:
        git = FakeGit()
        cb = FakeCallback(f"UPD:go:{NEW}", user_id=99)
        arun(handler(self.router(git, FakeWorker()), "callback_query")(cb))
        self.assertEqual(cb.message.texts, [])
        self.assertEqual(git.calls, [])
        msg = FakeMessage(user_id=99)
        router = self.router(git, FakeWorker())
        for i in range(len(router.message.handlers)):
            arun(handler(router, "message", i)(msg))
        self.assertEqual(msg.texts, [])

    def test_unsupervised_bot_refuses(self) -> None:
        cb = FakeCallback(f"UPD:go:{NEW}")
        arun(handler(self.router(FakeGit(), FakeWorker(), supervised=False), "callback_query")(cb))
        self.assertEqual(self.exits, [])
        self.assertIn("start.bat", cb.message.texts[-1])

    def test_restart_command(self) -> None:
        router = self.router(FakeGit(), FakeWorker())
        restart = next(h.callback for h in router.message.handlers if h.callback.__name__ == "cmd_restart")
        arun(restart(FakeMessage(date=time.time())))
        self.assertEqual(self.exits, [updater.EXIT_RESTART])
        # The same /restart resent by Telegram after the restart is not acted on again.
        self.exits.clear()
        router = create_update_router(admin_ids={1}, updater=make_updater(self.tmp, FakeGit()), worker=FakeWorker(),
                                      request_exit=self.exits.append, started_at=time.time(),
                                      supervised=lambda: True, state_file=self.state)
        restart = next(h.callback for h in router.message.handlers if h.callback.__name__ == "cmd_restart")
        arun(restart(FakeMessage(date=time.time() - 120)))
        self.assertEqual(self.exits, [])


class ReportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.state = self.tmp / "state.json"
        self.crash = self.tmp / "crash.txt"
        self.sent: list[str] = []

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    async def notify(self, text: str, parse_mode=None) -> None:  # noqa: ANN001
        self.sent.append(text)

    def report(self, head: str = NEW) -> None:
        arun(report_last_run(self.notify, make_updater(self.tmp, FakeGit(head=head)),
                             state_file=self.state, crash_file=self.crash, confirm_after=0))

    def test_success_after_update(self) -> None:
        updater.write_state({"phase": "restarting", "old": OLD, "new": NEW, "new_title": "b New"}, self.state)
        self.report()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("✅ Yangilandi", self.sent[0])
        self.assertIn("New feature", self.sent[0])
        self.assertFalse(self.state.exists())

    def test_rolled_back_and_crash(self) -> None:
        self.crash.write_text("exit code 1\nMemoryError", encoding="utf-8")
        updater.write_state({"phase": "rolled_back", "old_title": "a Old", "new_title": "b New",
                             "error": "ImportError: no module", "reset_ok": True}, self.state)
        self.report(head=OLD)
        self.assertIn("MemoryError", self.sent[0])
        self.assertIn("eski versiyaga qaytdim", self.sent[1])
        self.assertIn("ImportError", self.sent[1])
        self.assertFalse(self.state.exists())
        self.assertFalse(self.crash.exists())

    def test_restart_report_and_nothing(self) -> None:
        self.report()
        self.assertEqual(self.sent, [])
        updater.write_state({"phase": "restart"}, self.state)
        self.report()
        self.assertEqual(self.sent, ["✅ Bot qayta ishga tushdi."])


class WorkerPauseTests(unittest.TestCase):
    def test_pause_waits_for_running_job_and_starts_no_new_one(self) -> None:
        from worker import JobWorker

        async def scenario() -> list[str]:
            events: list[str] = []
            release = asyncio.Event()
            queue = [SimpleNamespace(id=1), SimpleNamespace(id=2)]

            class DB:
                async def claim_next_job(self):  # noqa: ANN201
                    return queue.pop(0) if queue else None

            settings = SimpleNamespace(worker_poll_interval_sec=0.01)
            worker = JobWorker(bot=None, db=DB(), editor=None, settings=settings)  # type: ignore[arg-type]

            async def execute(job) -> None:  # noqa: ANN001
                events.append(f"start {job.id}")
                await release.wait()
                events.append(f"end {job.id}")

            worker._execute_job = execute  # type: ignore[method-assign]
            task = asyncio.create_task(worker.run())
            while not worker.busy:
                await asyncio.sleep(0.001)
            self.assertEqual(worker.current_job_id, 1)
            worker.pause()
            waiter = asyncio.create_task(worker.wait_idle())
            await asyncio.sleep(0.05)
            self.assertFalse(waiter.done())
            release.set()
            await asyncio.wait_for(waiter, 1)
            await asyncio.sleep(0.05)
            events.append("idle")
            self.assertEqual(queue, [SimpleNamespace(id=2)])  # job 2 stays queued while paused
            worker.resume()
            await asyncio.sleep(0.05)
            worker.stop()
            await asyncio.wait_for(task, 1)
            return events

        self.assertEqual(arun(scenario()), ["start 1", "end 1", "idle", "start 2", "end 2"])


if __name__ == "__main__":
    unittest.main()
