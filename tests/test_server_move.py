"""Moving the bot to a server (server_move.py), one running copy (home.py), /server and /autostart."""

from __future__ import annotations

import asyncio
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import autostart
import home
import server_bot
import server_move
from app_upload import serve
from home import Home
from i18n import LANGS, t
from menu import ADMIN_COMMANDS
from server_move import Fetch, Handover, MoveError, env_for_move, faster_env, make_code, read_code, room, seal, unseal

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "123456:" + "A" * 35


class TmpCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)


def make_db(path: Path, people: int = 3) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE users (user_id INTEGER PRIMARY KEY, bonus INTEGER)")
        conn.executemany("INSERT INTO users VALUES (?, ?)", [(i, i * 10) for i in range(people)])
        conn.commit()


class EnvTests(unittest.TestCase):
    def test_leaves_this_computers_paths_behind(self) -> None:
        text = ("\ufeff# mine\r\nBOT_TOKEN=1:abc\r\nFFMPEG_BIN=C:\\ffmpeg\\bin\\ffmpeg.exe\r\nBOT_API_URL=http://localhost:8081\r\n"
                "INSTAGRAM_COOKIES_FILE=C:\\c.txt\r\nMAX_DURATION_SEC=180\r\nGROQ_API_KEYS=\r\n")
        environ = {"GROQ_API_KEYS": "gsk_windows", "MAX_DURATION_SEC": "1", "GEMINI_API_KEY": "g", "PATH": "C:\\x",
                   "STATS_DAILY_HOUR": "9", "EDITORBOT_SUPERVISOR": "1", "BOT_API_URL": "http://127.0.0.1:8081"}
        got = env_for_move(text, environ, {"STATS_DAILY_HOUR", "MAX_DURATION_SEC", "GROQ_API_KEYS", "BOT_API_URL"})
        lines = got.splitlines()
        for gone in ("FFMPEG_BIN", "BOT_API_URL", "COOKIES_FILE", "PATH", "SUPERVISOR", "\r"):
            self.assertNotIn(gone, got)
        self.assertIn("MAX_DURATION_SEC=180", lines)
        self.assertNotIn("MAX_DURATION_SEC=1", lines)
        self.assertIn("STATS_DAILY_HOUR=9", lines)
        self.assertIn("GEMINI_API_KEY=g", lines)
        # A key set in Windows wins over the empty line in the file: the last line counts.
        self.assertGreater(lines.index("GROQ_API_KEYS=gsk_windows"), lines.index("GROQ_API_KEYS="))

    def test_threads_for_the_server(self) -> None:
        got = faster_env("FFMPEG_THREADS=2\nWHISPER_THREADS=6\n", 4).splitlines()
        self.assertEqual(got, ["FFMPEG_THREADS=4", "WHISPER_THREADS=6", "LINK_FFMPEG_THREADS=4"])


class CodeTests(unittest.TestCase):
    def test_code(self) -> None:
        key = bytes(range(32))
        code = make_code("https://a-b-c.trycloudflare.com", key)
        self.assertRegex(code, r"^[A-Za-z0-9._/-]+$")  # needs no quotes in a shell
        self.assertEqual(read_code(f" {code}\n"), ("https://a-b-c.trycloudflare.com", key))
        self.assertNotIn(room(key), code)
        for bad in ("", code[:-1], "https://" + code, code.replace("/", ";rm/")):
            with self.assertRaises(MoveError):
                read_code(bad)

    def test_file_opens_only_with_the_key(self) -> None:
        data = seal(b"secret", b"k" * 32)
        self.assertNotIn(b"secret", data)
        self.assertEqual(unseal(data, b"k" * 32), b"secret")
        with self.assertRaises(MoveError):
            unseal(data, b"x" * 32)
        with self.assertRaises(MoveError):
            unseal(data[:-1] + b"\0", b"k" * 32)


class Old:
    """The old computer: a receiver on 127.0.0.1 in a thread of its own, like the bot's."""

    def __init__(self, folder: Path, jobs: int = 0) -> None:
        self.folder = folder
        make_db(folder / "data" / "bot.db")
        (folder / ".env").write_text(f"BOT_TOKEN={TOKEN}\nFFMPEG_BIN=C:\\f.exe\n", encoding="utf-8")
        (folder / "cook.txt").write_text("c", encoding="utf-8")
        self.jobs, self.told, self.result = jobs, [], None
        self.worker = SimpleNamespace(busy=False, pause=lambda: None, wait_idle=self._idle)
        self.loop = asyncio.new_event_loop()
        self.asked = asyncio.Event()
        self.handover = Handover(
            data_dir=folder / "data", jobs_left=self._left, worker=self.worker, notify=self._notify,
            stop_polling=self.asked.set, sleep=lambda sec: asyncio.sleep(min(sec, 0.02)),
            make_pack=lambda: server_move.pack(db_path=folder / "data" / "bot.db", env_file=folder / ".env",
                                               cookies={"instagram": folder / "cook.txt"}, environ={}))
        self.thread = threading.Thread(target=self.loop.run_until_complete, args=(self._live(),), daemon=True)
        self.ready, self.quit = threading.Event(), asyncio.Event()
        self.thread.start()
        self.ready.wait(10)

    async def _idle(self) -> None: ...

    async def _notify(self, text: str) -> None:
        self.told.append(text)

    async def _left(self) -> int:
        self.jobs = max(0, self.jobs - 1)
        return self.jobs

    async def _live(self) -> None:
        async def handle(*_a, **_k):  # type: ignore[no-untyped-def]
            return 200, {"id": "x"}

        uploads = SimpleNamespace(move=self.handover.handle, closed=False, cors=lambda _o: {}, handle=handle)
        runner, self.port = await serve(uploads)  # type: ignore[arg-type]
        self.code = self.handover.offer(f"http://127.0.0.1:{self.port}")
        self.ready.set()
        waits = [asyncio.ensure_future(self.asked.wait()), asyncio.ensure_future(self.quit.wait())]
        await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
        if self.asked.is_set():
            self.result = await self.handover.run()
        await asyncio.wait_for(self.quit.wait(), 60)
        for wait in waits:
            wait.cancel()
        await runner.cleanup()

    def close(self) -> None:
        self.loop.call_soon_threadsafe(self.quit.set)
        self.thread.join(20)
        self.loop.close()


class MoveTests(TmpCase):
    def old(self, **over) -> Old:  # type: ignore[no-untyped-def]
        old = Old(self.tmp / "old", **over)
        self.addCleanup(old.close)
        return old

    def fetch(self, code: str, **over) -> Fetch:  # type: ignore[no-untyped-def]
        self.said: list[str] = []
        return Fetch(code, root=self.tmp / "new", say=self.said.append, sleep=lambda _s: threading.Event().wait(0.02), **over)

    def test_whole_move(self) -> None:
        old, new = self.old(jobs=4), self.tmp / "new"
        before = (old.folder / "data" / "bot.db").read_bytes()
        self.fetch(old.code).run()
        with closing(sqlite3.connect(new / "data" / "bot.db")) as conn:
            self.assertEqual(conn.execute("SELECT SUM(bonus) FROM users").fetchone()[0], 30)
        env = (new / ".env").read_text(encoding="utf-8")
        self.assertIn(TOKEN, env)
        self.assertNotIn("FFMPEG_BIN", env)
        self.assertEqual((new / "data" / "cookies" / "instagram.txt").read_text(encoding="utf-8"), "c")
        if os.name != "nt":
            self.assertEqual((new / ".env").stat().st_mode & 0o777, 0o600)
        self.assertTrue((new / "data" / home.CLAIM_FILE).exists())
        self.assertFalse((new / "data" / "incoming").exists())
        self.assertTrue(any("3 ta foydalanuvchi" in line for line in self.said))
        # The old copy stays off, its database is as it was, and the code works no second time.
        self.assertEqual(Home(old.folder / "data").why_not(), home.MOVED)
        self.assertEqual((old.folder / "data" / "bot.db").read_bytes(), before)
        for _ in range(500):
            if old.result is not None:
                break
            threading.Event().wait(0.02)
        self.assertIs(old.result, True)
        self.fetch(old.code).run()  # pasted again: nothing happens
        self.assertIn("allaqachon", self.said[0])

    def test_break_after_the_download_goes_on(self) -> None:
        old = self.old()
        first = self.fetch(old.code)
        with patch.object(first, "_done", side_effect=MoveError("net")), self.assertRaises(MoveError):
            first.run()
        self.assertFalse((self.tmp / "new" / ".env").exists())  # not in place: the old bot is still the one
        with patch.object(Fetch, "_download", side_effect=AssertionError("downloaded twice")):
            self.fetch(old.code).run()
        self.assertTrue((self.tmp / "new" / ".env").exists())

    def test_server_that_never_comes_back(self) -> None:
        old = self.old()
        first = self.fetch(old.code)
        with patch.object(first, "_done", side_effect=MoveError("net")), self.assertRaises(MoveError):
            first.run()
        old.handover._clock = lambda: time.monotonic() + server_move.WAIT_FOR_SERVER  # the wait is over
        for _ in range(500):
            if old.result is not None:
                break
            threading.Event().wait(0.02)
        self.assertIs(old.result, False)
        self.assertIn("davom etadi", old.told[0])
        self.assertEqual(Home(old.folder / "data").why_not(), "")
        with self.assertRaisesRegex(MoveError, "davom etgan"):  # too late: what it has is old
            self.fetch(old.code).run()
        self.assertFalse((self.tmp / "new" / ".env").exists())

    def test_an_earlier_database_on_the_server_is_kept(self) -> None:
        make_db(self.tmp / "new" / "data" / "bot.db", people=1)
        self.fetch(self.old().code).run()
        kept = list((self.tmp / "new" / "data").glob("bot.db.before-*"))
        self.assertEqual(len(kept), 1)

    def test_strangers_get_nothing(self) -> None:
        old = self.old()
        for path in (f"/move/{'0' * 32}/start", f"/move/{room(b'x' * 32)}/file", "/move/", "/move/x/start"):
            self.assertEqual(old.handover.handle("POST", path), (404, {"e": "gone"}))
        here = f"/move/{room(read_code(old.code)[1])}"
        self.assertEqual(old.handover.handle("GET", here + "/file")[0], 409)  # nothing before "start"
        self.assertEqual(old.handover.handle("POST", here + "/done")[0], 409)
        self.assertFalse(old.handover.started)
        with patch.object(old.handover, "_clock", lambda: 1e12):
            self.assertEqual(old.handover.handle("POST", here + "/start")[0], 404)  # after three hours

    def test_a_bad_archive_is_refused(self) -> None:
        import io
        import tarfile

        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode="w:gz") as tar:
            tar.addfile(tarfile.TarInfo("../evil"), io.BytesIO())
        with self.assertRaises(MoveError):
            server_move.unpack(out.getvalue(), self.tmp / "in")
        self.assertFalse((self.tmp / "evil").exists())

    def test_command_line(self) -> None:
        done = subprocess.run([sys.executable, "server_move.py", "fetch", "nonsense"], cwd=ROOT, capture_output=True,
                              text=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=60)
        self.assertEqual(done.returncode, 1)
        self.assertIn("Kod to'liq emas", done.stderr)


class MarkBot:
    """Telegram's memory of the mark, shared by two copies."""

    def __init__(self) -> None:
        self.mark = ""
        self.broken = False

    async def get_my_commands(self, scope, language_code):  # type: ignore[no-untyped-def]
        if self.broken:
            raise RuntimeError("Telegram said no")
        assert (scope.type, language_code) == ("all_chat_administrators", "is")
        return [SimpleNamespace(command="home", description=self.mark)] if self.mark else []

    async def set_my_commands(self, commands, scope, language_code):  # type: ignore[no-untyped-def]
        if self.broken:
            raise RuntimeError("Telegram said no")
        assert (scope.type, language_code) == ("all_chat_administrators", "is")
        self.mark = commands[0].description


class HomeTests(TmpCase):
    def test_one_copy_in_a_folder(self) -> None:
        first = Home(self.tmp)
        self.assertEqual(first.why_not(), "")
        code = "import sys, home; from pathlib import Path; print(home.Home(Path(sys.argv[1])).why_not() == home.RUNNING)"

        def second() -> str:
            return subprocess.run([sys.executable, "-c", code, str(self.tmp)], cwd=ROOT, capture_output=True, text=True,
                                  timeout=60).stdout.strip()

        self.assertEqual(second(), "True")
        first.release()
        self.assertEqual(second(), "False")

    def test_only_the_home_runs(self) -> None:
        async def go() -> None:
            telegram = MarkBot()
            pc, server = Home(self.tmp / "pc"), Home(self.tmp / "server")
            for h in (pc, server):
                h.folder.mkdir()
            self.assertTrue(await pc.may_run(telegram))  # nobody was the home yet
            self.assertTrue(await pc.may_run(telegram))
            self.assertFalse(await server.may_run(telegram))
            home.claim(server.folder)
            self.assertTrue(await server.may_run(telegram))
            self.assertFalse(await pc.may_run(telegram))  # the old PC is switched on again
            self.assertTrue(await server.may_run(telegram))
            left: list[int] = []

            async def leave() -> None:
                left.append(1)

            async def sleep(_s: float) -> None:
                if len(left) > 3:
                    raise AssertionError

            await asyncio.wait_for(pc.watch(telegram, leave, sleep=sleep), 5)
            self.assertEqual(left, [1])

        asyncio.run(go())

    def test_telegram_not_answering_never_keeps_the_bot_off(self) -> None:
        telegram = MarkBot()
        telegram.broken = True
        self.assertTrue(asyncio.run(Home(self.tmp).may_run(telegram)))
        home.claim(self.tmp)
        self.assertTrue(asyncio.run(Home(self.tmp).may_run(telegram)))
        self.assertTrue((self.tmp / home.CLAIM_FILE).exists())  # tried again at the next start

    def test_here_brings_a_moved_copy_back(self) -> None:
        home.mark_moved(self.tmp)
        h = Home(self.tmp)
        self.assertEqual(h.why_not(), home.MOVED)
        home.claim(self.tmp)
        self.assertEqual(h.why_not(), "")
        self.assertTrue(asyncio.run(h.may_run(MarkBot())))
        self.assertFalse((self.tmp / home.MOVED_FILE).exists())
        h.release()

    def test_run_py_writes_the_same_claim(self) -> None:
        text = (ROOT / "run.py").read_text(encoding="utf-8")
        self.assertIn(f'"{home.HERE_FLAG}" in sys.argv', text)
        self.assertIn(f'"data" / "{home.CLAIM_FILE}"', text)


class AutostartTests(TmpCase):
    def test_file(self) -> None:
        with patch.object(autostart.sys, "platform", "win32"), patch.dict(os.environ, {"APPDATA": str(self.tmp)}):
            self.assertFalse(autostart.is_on())
            self.assertIn("/autostart", server_bot.autostart_hint(self.tmp) or "")
            self.assertIsNone(server_bot.autostart_hint(self.tmp))  # said once
            autostart.turn_on()
            self.assertTrue(autostart.is_on())
            self.assertEqual(autostart.startup_file().parent.name, "Startup")
            autostart.turn_off()
            self.assertFalse(autostart.is_on())
        with patch.object(autostart.sys, "platform", "linux"):
            self.assertIsNone(autostart.startup_file())

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_it_really_starts_the_bot(self) -> None:
        folder = self.tmp / "bot 100% o\u02bbzbek"
        folder.mkdir()
        shutil.copy(ROOT / "start.bat", folder)
        (folder / "run.py").write_text("open('started.txt', 'w').close()", encoding="utf-8")
        file = self.tmp / "EditorBot.cmd"
        file.write_bytes(autostart.script(folder).replace(b"-n 16", b"-n 1"))
        subprocess.run(["cmd", "/c", str(file)], stdin=subprocess.DEVNULL, timeout=60)
        for _ in range(200):
            if (folder / "started.txt").exists():
                return
            threading.Event().wait(0.1)
        self.fail("start.bat was not opened")


class CommandTests(TmpCase):
    def test_server_command(self) -> None:
        async def go() -> None:
            said: list[tuple[str, dict]] = []

            async def answer(text: str, **kw) -> None:  # type: ignore[no-untyped-def]
                said.append((text, kw))

            address = [""]
            handover = Handover(data_dir=self.tmp, make_pack=bytes, jobs_left=None, worker=None,  # type: ignore[arg-type]
                                stop_polling=lambda: None, notify=None)  # type: ignore[arg-type]
            router = server_bot.create_server_router(admin_ids={7}, handover=handover, address=lambda: address[0])
            press = next(h.callback for h in router.message.handlers if h.callback.__name__ == "cmd_server")

            def message(uid: int, kind: str = "private") -> SimpleNamespace:
                return SimpleNamespace(from_user=SimpleNamespace(id=uid), chat=SimpleNamespace(type=kind), answer=answer)

            with patch.object(server_bot, "Message", SimpleNamespace):
                await press(message(8))
                await press(message(7, "group"))
                self.assertEqual(said, [])
                await press(message(7))
                self.assertIn("/camera", said[-1][0])
                address[0] = "https://x-y.trycloudflare.com"
                await press(message(7))
            text = said[-1][0]
            self.assertIn("/main/install.sh | sudo bash -s -- x-y.trycloudflare.com/", text)
            code = text.split("bash -s -- ")[1].split("<")[0].strip()
            self.assertEqual(handover.handle("GET", f"/move/{room(read_code(code)[1])}/state"), (200, {"s": "offered", "left": 0}))

        asyncio.run(go())

    def test_menu(self) -> None:
        self.assertIn("server", ADMIN_COMMANDS)
        for lang in LANGS:
            self.assertTrue(t(lang, "cmd.server"))


class InstallerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = (ROOT / "install.sh").read_text(encoding="utf-8")

    @unittest.skipUnless(shutil.which("bash") and os.name != "nt", "needs bash")
    def test_reads_as_bash(self) -> None:
        done = subprocess.run(["bash", "-n", str(ROOT / "install.sh")], capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_stays_off_when_the_bot_has_moved(self) -> None:
        # run.py ends with 0 then; "always" would start it again for ever.
        self.assertIn("Restart=on-failure", self.text)
        self.assertNotIn("Restart=always", self.text)

    def test_runs_only_when_it_came_whole(self) -> None:
        self.assertTrue(self.text.rstrip().endswith('main "$@"'))


if __name__ == "__main__":
    unittest.main()
