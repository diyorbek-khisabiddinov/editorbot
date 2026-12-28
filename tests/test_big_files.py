"""Big videos: cloud limits that .env can't raise, the local Bot API server, transfer timeouts."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError

import bot_api_client
import bot_api_server
from config import CLOUD_API_DOWNLOAD_MB, LOCAL_API_MAX_MB, load_settings
from i18n import LANGS, t
from stats import classify_failure

TOKEN = "123456:secret-part"


def _settings(**env: str):  # type: ignore[no-untyped-def]
    clean = {k: v for k, v in os.environ.items()
             if k not in {"MAX_FILE_MB", "MAX_OUTPUT_MB", "BOT_API_URL", "BOT_API_FILES_DIR"}}
    clean.update(env)
    with mock.patch.dict(os.environ, clean, clear=True):
        return load_settings(env_file=None, require_token=False)


class CloudLimitTests(unittest.TestCase):
    def test_old_max_file_mb_is_capped_on_the_cloud_api(self) -> None:
        s = _settings(MAX_FILE_MB="150", MAX_OUTPUT_MB="200")
        self.assertEqual(s.max_file_mb, CLOUD_API_DOWNLOAD_MB)
        self.assertEqual(s.max_output_mb, 48)
        self.assertIn("MAX_FILE_MB=150", s.file_limit_note)
        self.assertFalse(s.local_bot_api)

    def test_defaults_without_a_server(self) -> None:
        s = _settings()
        self.assertEqual((s.max_file_mb, s.max_output_mb, s.file_limit_note), (20, 48, ""))

    def test_local_server_lifts_the_limit(self) -> None:
        s = _settings(BOT_API_URL="http://127.0.0.1:8081/")
        self.assertEqual(s.max_file_mb, LOCAL_API_MAX_MB)
        self.assertEqual(s.bot_api_url, "http://127.0.0.1:8081")
        self.assertTrue(s.local_bot_api)

    def test_local_server_ignores_values_left_from_the_cloud_setup(self) -> None:
        old = _settings(BOT_API_URL="http://localhost:8081", MAX_FILE_MB="150", MAX_OUTPUT_MB="48")
        self.assertEqual((old.max_file_mb, old.max_output_mb), (LOCAL_API_MAX_MB, 1900))
        own = _settings(BOT_API_URL="http://localhost:8081", MAX_FILE_MB="500", MAX_OUTPUT_MB="400")
        self.assertEqual((own.max_file_mb, own.max_output_mb), (500, 400))

    def test_as_cloud_goes_back_to_cloud_limits(self) -> None:
        s = _settings(BOT_API_URL="http://127.0.0.1:8081").as_cloud("why")
        self.assertEqual((s.bot_api_url, s.max_file_mb, s.max_output_mb, s.file_limit_note), ("", 20, 48, "why"))

    def test_transfer_timeout_grows_with_size(self) -> None:
        s = _settings()
        self.assertEqual(s.transfer_timeout(0), 120)
        self.assertGreater(s.transfer_timeout(40 * 1048576), 400)
        self.assertEqual(s.transfer_timeout(2000 * 1048576), 3600)

    def test_messages_exist_in_every_language(self) -> None:
        for lang in LANGS:
            self.assertIn("20", t(lang, "too_big", size=23.4, max_mb=20))
            self.assertIn("20", t(lang, "e.too_big", max_mb=20))
            self.assertTrue(t(lang, "st.send"))

    def test_size_limit_is_not_called_a_bot_error(self) -> None:
        self.assertEqual(classify_failure("FileTooBig: file is too big (23.4 MB)", "download"), "too_big")
        self.assertEqual(classify_failure("TelegramNetworkError: Request timeout error", "send"), "send")


class EnvFileTests(unittest.TestCase):
    def test_reads_values_like_dotenv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / ".env"
            p.write_text('\ufeff# c\nA=1\nB="two words"\nexport C=3\nD=4 # note\nE=\nbad line\n', encoding="utf-8")
            self.assertEqual(bot_api_server.read_env_file(p), {"A": "1", "B": "two words", "C": "3", "D": "4", "E": ""})
            self.assertEqual(bot_api_server.read_env_file(Path(tmp) / "missing"), {})

    def test_empty_environment_variable_does_not_hide_env_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".env").write_text("TELEGRAM_API_ID=111\nX=file\n", encoding="utf-8")
            env = bot_api_server.merged_env(Path(tmp), {"TELEGRAM_API_ID": " ", "X": "real"})
            self.assertEqual((env["TELEGRAM_API_ID"], env["X"]), ("111", "real"))


class ServerPlanTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.env = {"TELEGRAM_API_ID": "12345", "TELEGRAM_API_HASH": "abc", "PATH": ""}

    def _binary(self) -> Path:
        name = "telegram-bot-api.exe" if os.name == "nt" else "telegram-bot-api"
        path = self.root / "bot-api" / name
        path.parent.mkdir(parents=True)
        path.write_bytes(b"")
        return path

    def test_not_started_without_api_id(self) -> None:
        p = bot_api_server.plan(self.root, {"PATH": ""})
        self.assertFalse(p.start)
        self.assertIn("TELEGRAM_API_ID", p.reason)

    def test_not_started_without_the_program(self) -> None:
        with mock.patch.object(bot_api_server.shutil, "which", return_value=None):
            p = bot_api_server.plan(self.root, self.env)
        self.assertFalse(p.start)
        self.assertIn("not found", p.reason)

    def test_started_from_the_bot_api_folder(self) -> None:
        binary = self._binary()
        p = bot_api_server.plan(self.root, self.env)
        self.assertTrue(p.start, p.reason)
        self.assertEqual(p.binary, binary)
        self.assertEqual(p.url, "http://127.0.0.1:8081")
        cmd = p.command()
        self.assertIn("--local", cmd)
        self.assertIn("--http-ip-address=127.0.0.1", cmd)
        self.assertNotIn("abc", " ".join(cmd))  # the hash goes by environment, not command line
        self.assertEqual(p.env["TELEGRAM_API_HASH"], "abc")

    def test_port_from_bot_api_url_and_no_url_override(self) -> None:
        self._binary()
        p = bot_api_server.plan(self.root, {**self.env, "BOT_API_URL": "http://localhost:9090"})
        self.assertTrue(p.start)
        self.assertEqual((p.port, p.url), (9090, ""))

    def test_remote_server_and_switch_off_are_left_alone(self) -> None:
        self._binary()
        self.assertFalse(bot_api_server.plan(self.root, {**self.env, "BOT_API_URL": "http://10.0.0.5:8081"}).start)
        self.assertFalse(bot_api_server.plan(self.root, {**self.env, "BOT_API_LOCAL_SERVER": "0"}).start)
        self.assertFalse(bot_api_server.plan(self.root, {**self.env, "TELEGRAM_API_ID": "abc"}).start)

    def test_explicit_binary(self) -> None:
        other = self.root / "x" / "server.bin"
        other.parent.mkdir()
        other.write_bytes(b"")
        p = bot_api_server.plan(self.root, {**self.env, "BOT_API_BIN": "x/server.bin"})
        self.assertEqual(p.binary, other)
        self.assertFalse(bot_api_server.plan(self.root, {**self.env, "BOT_API_BIN": "nope"}).start)

    def test_old_downloads_are_cleaned_but_server_data_stays(self) -> None:
        work = self.root / "srv"
        old = work / "bot123" / "videos" / "file_1.mp4"
        new = work / "bot123" / "videos" / "file_2.mp4"
        db = work / "bot123" / "td.binlog"
        log = work / "server.log"
        for f in (old, new, db, log):
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(b"x")
        week_ago = time.time() - 7 * 86400
        for f in (old, db, log):
            os.utime(f, (week_ago, week_ago))
        self.assertEqual(bot_api_server.clean_old_files(work), 1)
        self.assertFalse(old.exists())
        self.assertTrue(new.exists() and db.exists() and log.exists())


class LocalServerProcessTests(unittest.TestCase):
    def test_restarts_a_stopped_server_and_stops_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan = bot_api_server.ServerPlan(True, "ok", binary=Path(sys.executable), workdir=Path(tmp),
                                             env={"TELEGRAM_API_ID": "1", "TELEGRAM_API_HASH": "h"})
            runs = Path(tmp) / "runs.txt"
            script = (
                "import os,sys,time\n"
                f"open({str(runs)!r},'a').write(os.environ['TELEGRAM_API_HASH'])\n"
                "n=len(open(" + repr(str(runs)) + ").read())\n"
                "sys.exit(1) if n==1 else time.sleep(60)\n"
            )
            plan.command = lambda: [sys.executable, "-c", script]  # type: ignore[method-assign]
            logs: list[str] = []
            server = bot_api_server.LocalServer(plan, logs.append)
            server.start()
            try:
                deadline = time.time() + 20
                while time.time() < deadline and not (runs.exists() and len(runs.read_text()) >= 2):
                    time.sleep(0.2)
                self.assertEqual(runs.read_text(), "hh")  # crashed once, started again
                self.assertTrue(any("starting it again" in m for m in logs))
            finally:
                server.stop()
            self.assertIsNotNone(server.proc.poll())

    def test_start_if_configured_sets_the_url(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            started: list[bool] = []
            with mock.patch.object(bot_api_server, "merged_env", return_value={"TELEGRAM_API_ID": "5", "TELEGRAM_API_HASH": "h"}), \
                    mock.patch.object(bot_api_server, "find_binary", return_value=Path(sys.executable)), \
                    mock.patch.object(bot_api_server, "port_in_use", return_value=False), \
                    mock.patch.object(bot_api_server.LocalServer, "start", lambda self: started.append(True)):
                env: dict[str, str] = {}
                server = bot_api_server.start_if_configured(root, env, log=lambda m: None)
            self.assertIsNotNone(server)
            self.assertEqual(env["BOT_API_URL"], "http://127.0.0.1:8081")
            self.assertEqual(started, [True])
            logs: list[str] = []
            with mock.patch.object(bot_api_server, "merged_env", return_value={}):
                self.assertIsNone(bot_api_server.start_if_configured(root, {}, log=logs.append))
            self.assertEqual(logs, [])  # not set up at all: nothing to say


class FakeSession:
    closed = False

    async def close(self) -> None:
        self.closed = True


def _fake_bot_factory(*, local_ok, cloud_logout):  # type: ignore[no-untyped-def]
    calls: list[str] = []

    class FakeBot:
        def __init__(self, token, session=None):  # type: ignore[no-untyped-def]
            self.token = token
            self.local = session is not None
            self.session = session or FakeSession()

        async def get_me(self, request_timeout=None):  # type: ignore[no-untyped-def]
            calls.append("getMe")
            result = local_ok() if callable(local_ok) else local_ok
            if isinstance(result, Exception):
                raise result
            return SimpleNamespace(id=1)

        async def log_out(self):  # type: ignore[no-untyped-def]
            calls.append("logOut")
            if isinstance(cloud_logout, Exception):
                raise cloud_logout
            return True

    return FakeBot, calls


async def _no_sleep(_s: float) -> None:
    return None


class ConnectTests(unittest.TestCase):
    def _settings(self, tmp: str, **kw):  # type: ignore[no-untyped-def]
        s = _settings(BOT_API_URL="http://127.0.0.1:8081")
        kw.setdefault("bot_api_wait_sec", 0)
        return dataclasses.replace(s, bot_token=TOKEN, db_path=Path(tmp) / "bot.db", **kw)

    def _connect(self, settings, fake_bot):  # type: ignore[no-untyped-def]
        return asyncio.run(bot_api_client.connect(settings, make_local=lambda s: FakeSession(),
                                                  make_bot=fake_bot, sleep=_no_sleep))

    def test_cloud_only(self) -> None:
        conn = asyncio.run(bot_api_client.connect(_settings(MAX_FILE_MB="150")))
        self.assertIsNone(conn.session)
        self.assertFalse(conn.local)
        self.assertEqual(len(conn.notes), 1)

    def test_local_server_works_and_cloud_logout_happens_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake, calls = _fake_bot_factory(local_ok=True, cloud_logout=None)
            conn = self._connect(self._settings(tmp), fake)
            self.assertTrue(conn.local)
            self.assertIsNotNone(conn.session)
            self.assertEqual(calls, ["getMe", "logOut"])  # local login first, then leave the cloud
            state = json.loads((Path(tmp) / bot_api_client.STATE_FILE).read_text(encoding="utf-8"))
            self.assertEqual(state["cloud_logged_out"], "123456")
            self.assertNotIn("secret", json.dumps(state))
            calls.clear()
            self._connect(self._settings(tmp), fake)
            self.assertEqual(calls, ["getMe"])

    def test_already_logged_out_counts_as_done(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake, _ = _fake_bot_factory(local_ok=True,
                                        cloud_logout=TelegramBadRequest(mock.Mock(), "Logged out"))
            self._connect(self._settings(tmp), fake)
            self.assertTrue((Path(tmp) / bot_api_client.STATE_FILE).exists())

    def test_logout_network_error_is_tried_again_next_start(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake, _ = _fake_bot_factory(local_ok=True, cloud_logout=TelegramNetworkError(mock.Mock(), "timeout"))
            conn = self._connect(self._settings(tmp), fake)
            self.assertTrue(conn.local)
            self.assertFalse((Path(tmp) / bot_api_client.STATE_FILE).exists())

    def test_server_down_falls_back_to_cloud(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake, calls = _fake_bot_factory(local_ok=TelegramNetworkError(mock.Mock(), "connection refused"),
                                            cloud_logout=None)
            conn = self._connect(self._settings(tmp), fake)
            self.assertFalse(conn.local)
            self.assertIsNone(conn.session)
            self.assertEqual(conn.settings.max_file_mb, 20)
            self.assertNotIn("logOut", calls)  # never leave the cloud while the local server is down
            self.assertIn("did not answer", conn.notes[-1])

    def test_waits_for_a_server_that_is_still_starting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            answers = [TelegramNetworkError(mock.Mock(), "refused"), TelegramNetworkError(mock.Mock(), "refused"), True]
            fake, calls = _fake_bot_factory(local_ok=lambda: answers.pop(0), cloud_logout=None)
            conn = self._connect(self._settings(tmp, bot_api_wait_sec=60), fake)
            self.assertTrue(conn.local)
            self.assertEqual(calls.count("getMe"), 3)


class WorkerTransferTests(unittest.TestCase):
    def _worker(self, tmp: str, bot):  # type: ignore[no-untyped-def]
        from worker import JobWorker

        class FakeDb:
            failed: list[tuple] = []

            async def get_ui_lang(self, user_id):  # type: ignore[no-untyped-def]
                return "uz"

            async def mark_failed(self, job_id, msg, stage=None):  # type: ignore[no-untyped-def]
                self.failed.append((msg, stage))

        settings = dataclasses.replace(_settings(), tmp_dir=Path(tmp), admin_ids={1})
        db = FakeDb()
        return JobWorker(bot=bot, db=db, editor=None, settings=settings), db  # type: ignore[arg-type]

    def _job(self, size: int = 23 * 1048576):  # type: ignore[no-untyped-def]
        from db import Job

        return Job(id=51, user_id=100, chat_id=100, status_message_id=5, file_id="f", file_unique_id=None,
                   file_size_bytes=size, duration_sec=26.0, style="reels_dynamic", status="processing",
                   error_message=None, created_at=0.0, started_at=0.0, finished_at=None)

    def test_too_big_file_gets_a_friendly_message_and_no_admin_alarm(self) -> None:
        statuses: list[str] = []
        alerts: list[str] = []
        timeouts: list[int] = []

        class Bot:
            async def get_file(self, file_id, request_timeout=None):  # type: ignore[no-untyped-def]
                timeouts.append(request_timeout)
                raise TelegramBadRequest(mock.Mock(), "Bad Request: file is too big")

            async def edit_message_text(self, *, text, **kw):  # type: ignore[no-untyped-def]
                statuses.append(text)

            async def send_message(self, chat_id, text, **kw):  # type: ignore[no-untyped-def]
                alerts.append(text)

        with tempfile.TemporaryDirectory() as tmp:
            worker, db = self._worker(tmp, Bot())
            asyncio.run(worker._execute_job(self._job()))
        self.assertEqual(alerts, [])
        self.assertIn("linkini", statuses[-1])
        self.assertEqual(db.failed[-1][1], "download")
        self.assertEqual(classify_failure(db.failed[-1][0], "download"), "too_big")
        self.assertGreater(timeouts[0], 60)

    def test_upload_retries_once_after_a_timeout(self) -> None:
        tries: list[dict] = []

        class Bot:
            async def send_video(self, **kw):  # type: ignore[no-untyped-def]
                tries.append(kw)
                if len(tries) == 1:
                    raise TelegramNetworkError(mock.Mock(), "HTTP Client says - Request timeout error")

        with tempfile.TemporaryDirectory() as tmp:
            worker, _ = self._worker(tmp, Bot())
            out = Path(tmp) / "out.mp4"
            out.write_bytes(b"0" * 1024)
            with mock.patch("worker.asyncio.sleep", _no_sleep):
                asyncio.run(worker._send_video(self._job(), {"chat_id": 1}, out))
        self.assertEqual(len(tries), 2)
        self.assertGreater(tries[1]["request_timeout"], tries[0]["request_timeout"])

    def test_upload_gives_up_after_two_timeouts(self) -> None:
        class Bot:
            async def send_video(self, **kw):  # type: ignore[no-untyped-def]
                raise TelegramNetworkError(mock.Mock(), "Request timeout error")

        with tempfile.TemporaryDirectory() as tmp:
            worker, _ = self._worker(tmp, Bot())
            out = Path(tmp) / "out.mp4"
            out.write_bytes(b"0")
            with mock.patch("worker.asyncio.sleep", _no_sleep), self.assertRaises(TelegramNetworkError):
                asyncio.run(worker._send_video(self._job(), {"chat_id": 1}, out))

    def test_local_server_file_is_read_from_disk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            server_copy = Path(tmp) / "srv" / "videos" / "file_0.mp4"
            server_copy.parent.mkdir(parents=True)
            server_copy.write_bytes(b"video")

            class Bot:
                async def get_file(self, file_id, request_timeout=None):  # type: ignore[no-untyped-def]
                    return SimpleNamespace(file_path=str(server_copy))

                async def download_file(self, *a, **kw):  # type: ignore[no-untyped-def]
                    raise AssertionError("must not download over HTTP")

            worker, _ = self._worker(tmp, Bot())
            worker.settings = dataclasses.replace(worker.settings, bot_api_url="http://127.0.0.1:8081")
            dest = Path(tmp) / "in.mp4"
            asyncio.run(worker._download(self._job(), dest))
            self.assertEqual(dest.read_bytes(), b"video")


class GetBotApiTests(unittest.TestCase):
    def test_hash_and_unpack(self) -> None:
        import io
        import zipfile

        import get_bot_api

        self.assertEqual(get_bot_api.expected_hash("AB" * 32 + "  x.zip"), "ab" * 32)
        with self.assertRaises(ValueError):
            get_bot_api.expected_hash("nope")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("telegram-bot-api.exe", b"exe")
            zf.writestr("libssl-3-x64.dll", b"dll")
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "bot-api"
            dest.mkdir()
            (dest / "old.txt").write_text("old")
            names = get_bot_api.unpack(buf.getvalue(), dest)
            self.assertEqual(sorted(names), ["libssl-3-x64.dll", "telegram-bot-api.exe"])
            self.assertFalse((dest / "old.txt").exists())
            self.assertEqual((dest / "telegram-bot-api.exe").read_bytes(), b"exe")
            bad = io.BytesIO()
            with zipfile.ZipFile(bad, "w") as zf:
                zf.writestr("../evil.exe", b"x")
            with self.assertRaises(ValueError):
                get_bot_api.unpack(bad.getvalue(), dest)
            self.assertFalse((Path(tmp) / "evil.exe").exists())
            self.assertTrue((dest / "telegram-bot-api.exe").exists())  # old program kept

    def test_repo_slug(self) -> None:
        import get_bot_api

        self.assertRegex(get_bot_api.repo_slug(), r"^[\w.-]+/[\w.-]+$")


class AutoSetupTests(unittest.TestCase):
    """The program is downloaded and the server started without the user running anything."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        (self.root / ".env").write_text("TELEGRAM_API_ID=12345\nTELEGRAM_API_HASH=abc\n", encoding="utf-8")
        clean = {k: v for k, v in os.environ.items()
                 if not k.startswith(("TELEGRAM_API", "BOT_API")) and k != bot_api_server.STARTED_ENV}
        clean["PATH"] = ""
        patcher = mock.patch.dict(os.environ, clean, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.logs: list[str] = []

    def _put_binary(self, *_a) -> tuple[bool, str]:  # noqa: ANN002
        name = "telegram-bot-api.exe" if os.name == "nt" else "telegram-bot-api"
        path = self.root / "bot-api" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
        return True, "1 file"

    def test_missing_program_is_downloaded_then_started(self) -> None:
        started = []

        class FakeServer:
            def __init__(self, plan, log) -> None:  # noqa: ANN001
                self.plan = plan

            def start(self) -> None:
                started.append(self.plan.binary)

        child_env: dict[str, str] = {}
        download = mock.Mock(side_effect=self._put_binary)
        with mock.patch.object(bot_api_server.sys, "platform", "win32"), \
                mock.patch.object(bot_api_server, "LocalServer", FakeServer), \
                mock.patch.object(bot_api_server, "port_in_use", return_value=False):
            server = bot_api_server.start_if_configured(self.root, child_env, self.logs.append, download=download)
        download.assert_called_once()
        self.assertIsNotNone(server)
        self.assertEqual(len(started), 1)
        self.assertEqual(child_env["BOT_API_URL"], "http://127.0.0.1:8081")
        self.assertEqual(child_env[bot_api_server.STARTED_ENV], "1")

    def test_failed_download_leaves_the_cloud_api(self) -> None:
        child_env: dict[str, str] = {}
        download = mock.Mock(return_value=(False, "release not there"))
        with mock.patch.object(bot_api_server.sys, "platform", "win32"):
            self.assertIsNone(bot_api_server.start_if_configured(self.root, child_env, self.logs.append,
                                                                 download=download))
            self.assertTrue(bot_api_server.waiting_for_download(self.root))
        download.assert_called_once()
        self.assertEqual(child_env, {})
        self.assertTrue(any("release not there" in line for line in self.logs))

    def test_linux_server_downloads_it_too_but_leaves_docker_alone(self) -> None:
        import get_bot_api

        self.assertEqual(get_bot_api.release_for("linux", "x86_64"),
                         ("bot-api-linux", "telegram-bot-api-linux-x64.zip", "telegram-bot-api"))
        self.assertIn("arm64", get_bot_api.release_for("linux", "aarch64")[1])
        self.assertIsNone(get_bot_api.release_for("linux", "riscv64"))
        with mock.patch.object(bot_api_server.sys, "platform", "linux"), \
                mock.patch.object(get_bot_api.platform, "machine", return_value="x86_64"):
            self.assertTrue(bot_api_server.waiting_for_download(self.root))
            with (self.root / ".env").open("a", encoding="utf-8") as env:
                env.write("BOT_API_URL=http://localhost:8081\n")
            self.assertFalse(bot_api_server.waiting_for_download(self.root))

    def test_no_download_on_a_mac_or_without_keys(self) -> None:
        download = mock.Mock(return_value=(False, ""))
        with mock.patch.object(bot_api_server.sys, "platform", "darwin"):
            bot_api_server.start_if_configured(self.root, {}, self.logs.append, download=download)
            self.assertFalse(bot_api_server.waiting_for_download(self.root))
        (self.root / ".env").write_text("BOT_TOKEN=x\n", encoding="utf-8")
        with mock.patch.object(bot_api_server.sys, "platform", "win32"):
            bot_api_server.start_if_configured(self.root, {}, self.logs.append, download=download)
            self.assertFalse(bot_api_server.waiting_for_download(self.root))
        download.assert_not_called()

    def test_a_server_already_running_is_used_not_started_twice(self) -> None:
        import socket

        self._put_binary()
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        self.addCleanup(listener.close)
        port = listener.getsockname()[1]
        child_env: dict[str, str] = {}
        with mock.patch.object(bot_api_server, "DEFAULT_PORT", port), \
                mock.patch.object(bot_api_server, "LocalServer", side_effect=AssertionError("started twice")):
            self.assertIsNone(bot_api_server.start_if_configured(self.root, child_env, self.logs.append))
        self.assertEqual(child_env["BOT_API_URL"], f"http://127.0.0.1:{port}")
        self.assertEqual(child_env[bot_api_server.STARTED_ENV], "1")

    def test_download_program_never_raises(self) -> None:
        with mock.patch.dict(sys.modules, {"get_bot_api": None}):
            ok, message = bot_api_server.download_program(self.root, self.logs.append)
        self.assertFalse(ok)
        self.assertIn("download failed", message)

    def test_get_bot_api_download_reports_a_missing_release(self) -> None:
        import get_bot_api

        with mock.patch.object(get_bot_api, "fetch", side_effect=OSError("HTTP Error 404")):
            ok, message = get_bot_api.download(self.root, log=self.logs.append)
        self.assertFalse(ok)
        self.assertIn("404", message)
        self.assertFalse((self.root / "bot-api").exists())

    def test_test_run_does_not_see_the_server_address(self) -> None:
        from updater import clean_test_env

        env = clean_test_env(self.root, {"BOT_API_URL": "http://127.0.0.1:8081",
                                         bot_api_server.STARTED_ENV: "1", "KEEP": "1"})
        self.assertEqual(env, {"KEEP": "1"})


class ProgramRetryTests(unittest.TestCase):
    def _run(self, downloads, supervised: bool = True, busy=(False,)):  # noqa: ANN001
        import bot

        notes: list[str] = []
        exits: list[int] = []
        states = iter(busy)

        class Worker:
            @property
            def busy(self) -> bool:
                return next(states, False)

        async def notify(text: str) -> None:
            notes.append(text)

        async def go() -> bool:
            with mock.patch.object(bot.bot_api_server, "waiting_for_download", return_value=True), \
                    mock.patch.object(bot.bot_api_server, "download_program", side_effect=downloads), \
                    mock.patch.object(bot.asyncio, "sleep", new=mock.AsyncMock()):
                return await bot.program_download_loop(notify, Worker(), exits.append, every=0, tries=5,
                                                       supervised=lambda: supervised)

        return asyncio.run(go()), notes, exits

    def test_restarts_once_the_program_is_there(self) -> None:
        done, notes, exits = self._run([(False, "404"), (True, "ok")], busy=(True, False))
        self.assertTrue(done)
        self.assertEqual(exits, [43])
        self.assertEqual(len(notes), 1)

    def test_without_run_py_it_asks_for_a_restart(self) -> None:
        done, notes, exits = self._run([(True, "ok")], supervised=False)
        self.assertTrue(done)
        self.assertEqual(exits, [])
        self.assertIn("start.bat", notes[0])

    def test_gives_up_after_its_tries(self) -> None:
        done, notes, exits = self._run([(False, "404")] * 5)
        self.assertFalse(done)
        self.assertEqual((notes, exits), ([], []))


if __name__ == "__main__":
    unittest.main()
