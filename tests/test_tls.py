"""Certificates: the PC's own store, CA_BUNDLE, and clear errors on networks that re-sign traffic.

A real HTTPS server runs on 127.0.0.1 with a certificate from a temporary test root, the way a
university network re-signs traffic. Without trusting that root the call must fail; with it in
CA_BUNDLE the call must work. Verification is never switched off.
"""

from __future__ import annotations

import asyncio
import contextlib
import http.server
import json
import os
import ssl
import subprocess
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

import trustme

import net_tls
from ai_router import AiRouter, AiSettings, HttpResponse, HttpxTransport
from key_manager import RetryableKeyError

CA_PEM: Path
CA_DER: Path
SERVER_CERT: Path

try:
    import truststore  # noqa: F401

    HAVE_TRUSTSTORE = True
except ImportError:  # pragma: no cover - Python < 3.10 or not installed
    HAVE_TRUSTSTORE = False


def setUpModule() -> None:
    """Use a fresh, short-lived certificate so macOS accepts its validity period."""
    global CA_PEM, CA_DER, SERVER_CERT
    tmp = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(tmp.cleanup)
    root = Path(tmp.name)
    CA_PEM, CA_DER, SERVER_CERT = root / "ca.pem", root / "ca.cer", root / "server.pem"
    ca = trustme.CA()
    now = datetime.now(timezone.utc)
    server = ca.issue_cert(
        "localhost", "127.0.0.1",
        not_before=now - timedelta(minutes=5), not_after=now + timedelta(days=1),
    )
    ca.cert_pem.write_to_path(CA_PEM)
    CA_DER.write_bytes(ssl.PEM_cert_to_DER_cert(CA_PEM.read_text(encoding="ascii")))
    server.private_key_and_cert_chain_pem.write_to_path(SERVER_CERT)


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        self.server.hits += 1  # type: ignore[attr-defined]
        body = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: Any) -> None:
        pass


@contextlib.contextmanager
def https_server() -> Iterator[tuple[str, list[int]]]:
    """An HTTPS server on 127.0.0.1 signed by the test root. Yields (url, [handshakes])."""
    ctx = net_tls._ORIGINAL_SSL_CONTEXT(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(SERVER_CERT)
    handshakes = [0]

    class Server(http.server.ThreadingHTTPServer):
        hits = 0
        daemon_threads = True

        def get_request(self):  # type: ignore[no-untyped-def]
            sock, addr = super().get_request()
            handshakes[0] += 1
            return ctx.wrap_socket(sock, server_side=True, do_handshake_on_connect=False), addr

        def handle_error(self, request: Any, client_address: Any) -> None:
            pass  # a client that refuses our certificate is expected here

    server = Server(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"https://localhost:{server.server_address[1]}/", handshakes
    finally:
        server.shutdown()
        server.server_close()


class TlsCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(net_tls.restore_ssl)
        self.env: dict[str, str] = {}

    def setup(self, **kwargs: Any) -> net_tls.TlsStatus:
        kwargs.setdefault("environ", self.env)
        kwargs.setdefault("data_dir", Path(self.tmp.name))
        return net_tls.setup_tls(**kwargs)


class ReadCertTests(TlsCase):
    def test_pem_and_der_files(self) -> None:
        pem = net_tls.read_cert_file(CA_PEM)
        der = net_tls.read_cert_file(CA_DER)  # a Windows-exported .cer is usually DER
        self.assertEqual(len(pem), 1)
        self.assertEqual(ssl.PEM_cert_to_DER_cert(pem[0]), ssl.PEM_cert_to_DER_cert(der[0]))

    def test_many_certificates_in_one_file(self) -> None:
        path = Path(self.tmp.name) / "two.pem"
        text = CA_PEM.read_text()
        path.write_text(text + "\n" + text, encoding="ascii")
        self.assertEqual(len(net_tls.read_cert_file(path)), 2)

    def test_not_a_certificate(self) -> None:
        path = Path(self.tmp.name) / "notes.txt"
        path.write_text("hello", encoding="ascii")
        with self.assertRaises(ValueError):
            net_tls.read_cert_file(path)

    def test_split_paths(self) -> None:
        self.assertEqual(net_tls.split_paths(r'"C:\certs\a.cer"; b.pem , '), [r"C:\certs\a.cer", "b.pem"])
        self.assertEqual(net_tls.split_paths(""), [])


class SetupTests(TlsCase):
    def test_nothing_asked_changes_nothing(self) -> None:
        status = self.setup(ca_bundle="", system_certs=False)
        self.assertIs(ssl.SSLContext, net_tls._ORIGINAL_SSL_CONTEXT)
        self.assertEqual(status.system, "off")
        self.assertEqual(self.env, {})

    def test_ca_bundle_reaches_every_new_context_and_child_processes(self) -> None:
        status = self.setup(ca_bundle=str(CA_DER), system_certs=False)
        self.assertEqual(status.extra_certs, 1)
        self.assertEqual(status.problems, [])
        ctx = ssl.create_default_context()
        self.assertTrue(ctx.check_hostname)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        der = ssl.PEM_cert_to_DER_cert(CA_PEM.read_text())
        self.assertIn(der, ctx.get_ca_certs(binary_form=True))
        bundle = Path(status.bundle_path)
        self.assertTrue(bundle.is_file())
        self.assertGreater(len(net_tls.read_cert_file(bundle)), 10)  # certifi + the test root
        for name in net_tls.CHILD_ENV_VARS:
            self.assertEqual(self.env[name], status.bundle_path)

    def test_existing_env_value_is_kept(self) -> None:
        self.env["PIP_CERT"] = "C:/mine.pem"
        self.setup(ca_bundle=str(CA_PEM), system_certs=False)
        self.assertEqual(self.env["PIP_CERT"], "C:/mine.pem")

    def test_missing_or_bad_file_is_reported_not_raised(self) -> None:
        bad = Path(self.tmp.name) / "bad.pem"
        bad.write_text("nope", encoding="ascii")
        status = self.setup(ca_bundle=f"{self.tmp.name}/missing.cer;{bad}", system_certs=False)
        self.assertEqual(len(status.problems), 2)
        self.assertIn("topilmadi", status.problems[0])
        self.assertIn("⚠️", status.describe())
        self.assertEqual(self.env, {})

    def test_env_settings_are_read(self) -> None:
        self.env.update({"CA_BUNDLE": str(CA_PEM), "SYSTEM_CERTS": "0"})
        status = self.setup()
        self.assertEqual((status.system, status.extra_certs), ("off", 1))

    @unittest.skipUnless(HAVE_TRUSTSTORE, "truststore not installed")
    def test_system_store_through_truststore(self) -> None:
        status = self.setup(ca_bundle="", system_certs=True)
        self.assertEqual(status.system, "truststore")
        self.assertTrue(issubclass(ssl.SSLContext, truststore.SSLContext))
        self.assertIs(net_tls.LAST_STATUS, status)
        self.assertIn("truststore", status.describe())

    def test_system_store_without_truststore(self) -> None:
        original = net_tls._load_truststore
        net_tls._load_truststore = lambda: None  # type: ignore[assignment]
        self.addCleanup(setattr, net_tls, "_load_truststore", original)
        status = self.setup(ca_bundle=str(CA_PEM), system_certs=True)
        self.assertIn(status.system, ("bundle", "off"))
        self.assertGreaterEqual(len(ssl.create_default_context().get_ca_certs()), 1)


class RealConnectionTests(TlsCase):
    """httpx (AI calls) and aiohttp (Telegram) against a server signed by an unknown root."""

    def fetch_httpx(self, url: str) -> int:
        import httpx

        async def go() -> int:
            async with httpx.AsyncClient(timeout=10) as client:
                return (await client.get(url)).status_code

        return asyncio.run(go())

    def fetch_aiohttp(self, url: str) -> int:
        import aiohttp
        import certifi

        async def go() -> int:
            # The same context aiogram makes for Telegram: certifi only.
            ctx = ssl.create_default_context(cafile=certifi.where())
            async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=ctx)) as session:
                async with session.get(url) as resp:
                    return resp.status

        return asyncio.run(go())

    def test_unknown_root_fails_like_on_the_university_network(self) -> None:
        import httpx

        with https_server() as (url, _):
            with self.assertRaises(httpx.ConnectError) as caught:
                self.fetch_httpx(url)
        self.assertTrue(net_tls.is_cert_error(caught.exception))

    def test_ca_bundle_fixes_httpx_and_aiohttp(self) -> None:
        self.setup(ca_bundle=str(CA_PEM), system_certs=False)
        with https_server() as (url, _):
            self.assertEqual(self.fetch_httpx(url), 200)
            self.assertEqual(self.fetch_aiohttp(url), 200)

    @unittest.skipUnless(HAVE_TRUSTSTORE, "truststore not installed")
    def test_ca_bundle_together_with_system_store(self) -> None:
        self.setup(ca_bundle=str(CA_DER), system_certs=True)
        with https_server() as (url, _):
            self.assertEqual(self.fetch_httpx(url), 200)
            self.assertEqual(self.fetch_aiohttp(url), 200)

    @unittest.skipUnless(HAVE_TRUSTSTORE, "truststore not installed")
    def test_system_store_alone_still_rejects_an_unknown_root(self) -> None:
        import httpx

        self.setup(ca_bundle="", system_certs=True)
        with https_server() as (url, _):
            with self.assertRaises(httpx.ConnectError):
                self.fetch_httpx(url)

    def test_transport_tries_once_more_then_reports_a_certificate_error(self) -> None:
        async def go(url: str) -> None:
            await HttpxTransport().request("GET", url, headers={}, timeout=10)

        with https_server() as (url, handshakes):
            with self.assertRaises(RetryableKeyError) as caught:
                asyncio.run(go(url))
        self.assertIn("certificate", str(caught.exception))
        self.assertTrue(net_tls.is_cert_error(str(caught.exception)))
        self.assertEqual(handshakes[0], 2)


class ChildProcessTests(unittest.TestCase):
    """yt-dlp runs as `python net_tls.py yt_dlp ...`: the child must trust the same roots."""

    def probe(self, url: str, **env: str) -> subprocess.CompletedProcess[str]:
        full = {k: v for k, v in os.environ.items() if k not in ("CA_BUNDLE", "SYSTEM_CERTS")}
        full.update(env)
        cmd = [*net_tls.module_command("tests.tls_probe"), url]
        return subprocess.run(cmd, capture_output=True, text=True, timeout=60, env=full,
                              cwd=Path(net_tls.__file__).resolve().parent)

    def test_child_trusts_ca_bundle_from_the_environment(self) -> None:
        with https_server() as (url, _):
            refused = self.probe(url, SYSTEM_CERTS="0")
            trusted = self.probe(url, CA_BUNDLE=str(CA_PEM))
        self.assertEqual(refused.returncode, 1, refused.stdout + refused.stderr)
        self.assertIn("CERTIFICATE_VERIFY_FAILED", refused.stdout)
        self.assertEqual(trusted.returncode, 0, trusted.stdout + trusted.stderr)
        self.assertEqual(trusted.stdout.strip(), "200")

    def test_exit_code_of_the_module_is_kept(self) -> None:
        res = subprocess.run([*net_tls.module_command("yt_dlp"), "--no-such-option"],
                             capture_output=True, text=True, timeout=120)
        self.assertEqual(res.returncode, 2)


class ErrorTextTests(unittest.TestCase):
    def test_is_cert_error(self) -> None:
        inner = ssl.SSLCertVerificationError(1, "certificate verify failed")
        try:
            try:
                raise inner
            except ssl.SSLError as exc:
                raise ConnectionError("connect failed") from exc
        except ConnectionError as outer:
            self.assertTrue(net_tls.is_cert_error(outer))
        screenshot = ("groq:whisper-large-v3: network: ConnectError: [SSL: CERTIFICATE_VERIFY_FAILED] "
                      "certificate verify failed: self-signed certificate in certificate chain (_ssl.c:1010)")
        self.assertTrue(net_tls.is_cert_error(screenshot))
        self.assertFalse(net_tls.is_cert_error('HTTP 401: {"error":{"message":"Invalid API Key"}}'))
        self.assertFalse(net_tls.is_cert_error(TimeoutError("timed out")))

    def test_admins_get_the_fix_once(self) -> None:
        def handler(_call: dict[str, Any]) -> HttpResponse:
            raise RetryableKeyError(
                "network: certificate: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: "
                "self-signed certificate in certificate chain"
            )

        class Transport:
            async def request(self, *_a: Any, **_k: Any) -> HttpResponse:
                return handler({})

        cfg = AiSettings(provider_keys={"groq": ["g1"]}, chains={"edit": "groq:openai/gpt-oss-120b"}, cache_days=0)
        router = AiRouter(cfg, transport=Transport())
        alerts: list[str] = []

        async def notify(text: str) -> None:
            alerts.append(text)

        router.set_notifier(notify)

        async def go() -> None:
            for _ in range(2):
                await router.chat_json("edit", "system", json.dumps({"x": 1}))
                router.providers["groq"].keys_for("openai/gpt-oss-120b").reset_cooldowns()

        asyncio.run(go())
        tls_alerts = [a for a in alerts if a.startswith("🔒")]
        self.assertEqual(len(tls_alerts), 1)
        self.assertIn("CA_BUNDLE", tls_alerts[0])
        self.assertFalse(any("hamma API kalitlar rad etildi" in a for a in alerts))
        self.assertFalse(any("cooling down" in a for a in alerts))  # the second try reached the network

    def test_advice_when_system_store_is_off(self) -> None:
        self.addCleanup(setattr, net_tls, "LAST_STATUS", net_tls.LAST_STATUS)
        net_tls.LAST_STATUS = net_tls.TlsStatus(system="off")
        self.assertIn("SYSTEM_CERTS=1", net_tls.cert_error_advice())
        net_tls.LAST_STATUS = net_tls.TlsStatus(system="truststore")
        self.assertNotIn("SYSTEM_CERTS=0", net_tls.cert_error_advice())


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
