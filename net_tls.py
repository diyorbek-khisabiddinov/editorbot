"""Which certificates every HTTPS call trusts: AI and speech services, Telegram, link downloads.

Python libraries normally trust only their own certificate list (certifi). Some networks,
such as a university or office network, check all traffic and re-sign it with their own
root certificate. The computer itself trusts that certificate (the network's admins put it
into Windows), but certifi does not, so every call fails with
"CERTIFICATE_VERIFY_FAILED: self-signed certificate in certificate chain".

`setup_tls()` runs once at start, before any connection is made:

- SYSTEM_CERTS=1 (default): every HTTPS call also trusts the certificates of the operating
  system (Windows certificate store, macOS keychain, Linux system list) through the
  `truststore` package. Without `truststore` the system certificates are added another way.
- CA_BUNDLE=path: also trust these certificate files (.pem / .crt / .cer, PEM or DER; several
  paths separated by ';'). For a network certificate that is not in Windows. The same list is
  given to pip and git (through SSL_CERT_FILE, REQUESTS_CA_BUNDLE, PIP_CERT, GIT_SSL_CAINFO) so
  /update works on that network too.

Verification is never turned off: a connection whose certificate no trusted list vouches for
still fails.
"""

from __future__ import annotations

import logging
import os
import re
import ssl
import sys
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

_ORIGINAL_SSL_CONTEXT = ssl.SSLContext
_ORIGINAL_CREATE_DEFAULT_CONTEXT = ssl.create_default_context
_PEM_BLOCK = re.compile(
    rb"-----BEGIN (?:TRUSTED )?CERTIFICATE-----.+?-----END (?:TRUSTED )?CERTIFICATE-----", re.DOTALL
)
_SERVER_AUTH = "1.3.6.1.5.5.7.3.1"
# Child processes (pip, git) read these. Set only when CA_BUNDLE is used.
CHILD_ENV_VARS = ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "PIP_CERT", "GIT_SSL_CAINFO")

# Words in an error that mean "the certificate of the other side was not trusted".
CERT_ERROR = re.compile(
    r"CERTIFICATE_VERIFY_FAILED|self[- ]signed certificate|unable to get local issuer certificate"
    r"|certificate verify failed|SSLCertVerificationError",
    re.IGNORECASE,
)


LAST_STATUS: "TlsStatus | None" = None  # what the last setup_tls did (for /version)


@dataclass
class TlsStatus:
    """What `setup_tls` did, for the log, /version and the admins."""

    system: str = "off"  # "truststore", "bundle" (system list copied in), "off"
    extra_files: list[str] = field(default_factory=list)  # CA_BUNDLE files that were loaded
    extra_certs: int = 0
    bundle_path: str = ""  # combined file given to pip/git, when CA_BUNDLE is used
    problems: list[str] = field(default_factory=list)

    def describe(self) -> str:
        """One short Uzbek line for /version."""
        parts = {
            "truststore": "kompyuterning o'z sertifikatlari (truststore)",
            "bundle": "kompyuterning o'z sertifikatlari (nusxa)",
            "off": "faqat certifi ro'yxati",
        }
        text = parts.get(self.system, self.system)
        if self.extra_files:
            text += f" + CA_BUNDLE ({self.extra_certs} ta sertifikat)"
        if self.problems:
            text += " · ⚠️ " + "; ".join(self.problems)
        return text


def is_cert_error(error: object) -> bool:
    """True when an exception (or its causes) or an error text is a certificate check failure."""
    seen: set[int] = set()
    exc = error
    while isinstance(exc, BaseException) and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, ssl.SSLCertVerificationError):
            return True
        if CERT_ERROR.search(str(exc)):
            return True
        exc = exc.__cause__ or exc.__context__
    return isinstance(error, str) and bool(CERT_ERROR.search(error))


def cert_error_advice() -> str:
    """What an admin can do about a certificate error (Uzbek, plain text)."""
    status = LAST_STATUS
    if status is not None and status.system == "off":
        trust = ("Bot hozir kompyuterning o'z sertifikatlariga ishonmayapti (SYSTEM_CERTS=0 yoki "
                 "truststore o'rnatilmagan). Avval .env da SYSTEM_CERTS=1 qilib /restart qiling.")
    else:
        trust = ("Bot kompyuterning o'z sertifikatlariga ham ishonadi, demak bu tarmoqning "
                 "sertifikati kompyuterda o'rnatilmagan.")
    return (
        "🔒 Internetga ulanishda sertifikat xatosi (CERTIFICATE_VERIFY_FAILED). Odatda bu tarmoq "
        "(universitet yoki ofis Wi-Fi'si) trafikni o'z sertifikati bilan o'tkazayotganini bildiradi. "
        + trust + "\n"
        "Nima qilish mumkin:\n"
        "1) Boshqa internetda (telefon hotspoti yoki uy Wi-Fi'si) ishlatib ko'rish.\n"
        "2) Tarmoq adminlaridan ularning root sertifikatini (.cer yoki .pem) olib, .env ga "
        "CA_BUNDLE=C:\\yo'l\\sertifikat.cer deb yozish va /restart qilish.\n"
        "Bot sertifikat tekshiruvini hech qachon o'chirmaydi, shuning uchun kalitlar xavfsiz qoladi."
    )


# -- certificates ----------------------------------------------------------------


def read_cert_file(path: Path) -> list[str]:
    """PEM certificates in a .pem/.crt/.cer file (PEM or DER). Raises ValueError if none."""
    raw = path.read_bytes()
    blocks = _PEM_BLOCK.findall(raw)
    if blocks:
        pems = [b.decode("ascii", "replace").replace("TRUSTED CERTIFICATE", "CERTIFICATE") for b in blocks]
    else:
        try:
            pems = [ssl.DER_cert_to_PEM_cert(raw)]
        except (ValueError, TypeError) as exc:  # pragma: no cover - DER_cert_to_PEM_cert rarely raises
            raise ValueError("not a certificate") from exc
    good: list[str] = []
    for pem in pems:
        try:
            _ORIGINAL_SSL_CONTEXT(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=pem)
        except (ssl.SSLError, ValueError):
            continue
        good.append(pem if pem.endswith("\n") else pem + "\n")
    if not good:
        raise ValueError("no certificate could be read")
    return good


def split_paths(raw: str) -> list[str]:
    """CA_BUNDLE may hold several paths: ';' always separates them, ',' too."""
    parts = re.split(r"[;,]", raw or "")
    return [p.strip().strip('"').strip("'") for p in parts if p.strip().strip('"').strip("'")]


def system_store_pems() -> list[str]:
    """The operating system's trusted root certificates as PEM, without `truststore`."""
    pems: list[str] = []
    enum = getattr(ssl, "enum_certificates", None)
    if sys.platform == "win32" and enum is not None:
        for store in ("ROOT", "CA"):
            try:
                certs = enum(store)
            except (OSError, ssl.SSLError):  # pragma: no cover - Windows only
                continue
            for cert, encoding, trust in certs:
                if encoding != "x509_asn" or not (trust is True or _SERVER_AUTH in trust):
                    continue
                pems.append(ssl.DER_cert_to_PEM_cert(cert))
        return pems
    paths = ssl.get_default_verify_paths()
    for candidate in (paths.cafile, paths.openssl_cafile):
        if candidate and os.path.isfile(candidate):
            try:
                return read_cert_file(Path(candidate))
            except (OSError, ValueError):
                continue
    return pems


def _certifi_pems() -> list[str]:
    try:
        import certifi
    except ImportError:  # pragma: no cover - httpx and aiogram both need certifi
        return []
    try:
        return read_cert_file(Path(certifi.where()))
    except (OSError, ValueError):  # pragma: no cover
        return []


# -- installing --------------------------------------------------------------------


def _load_truststore() -> type | None:
    try:
        import truststore
    except ImportError:  # missing package, or Python older than 3.10
        return None
    return truststore.SSLContext


def _context_class(base: type, extra_pem: str) -> type:
    """truststore's context class that also trusts `extra_pem` in every context made from it.

    Only for truststore's class: it keeps its own inner context, so it can be subclassed and
    put in place of `ssl.SSLContext`. A subclass of the plain `ssl.SSLContext` cannot (its
    property setters call `super(ssl.SSLContext, ...)` and would loop forever).
    """
    if not extra_pem:
        return base

    class ExtraTrustSSLContext(base):  # type: ignore[misc, valid-type]
        def __init__(self, protocol: int | None = None) -> None:
            super().__init__(protocol)
            try:
                self.load_verify_locations(cadata=extra_pem)
            except (ssl.SSLError, ValueError):  # pragma: no cover - checked when the file was read
                logger.warning("Could not add CA_BUNDLE certificates to a connection", exc_info=True)

    return ExtraTrustSSLContext


def _patched_create_default_context(extra_pem: str):  # type: ignore[no-untyped-def]
    """`ssl.create_default_context` that also trusts `extra_pem` (when truststore is missing).

    httpx, aiohttp and aiogram all build their contexts with it."""

    def create_default_context(*args: object, **kwargs: object) -> ssl.SSLContext:
        ctx = _ORIGINAL_CREATE_DEFAULT_CONTEXT(*args, **kwargs)  # type: ignore[arg-type]
        try:
            ctx.load_verify_locations(cadata=extra_pem)
        except (ssl.SSLError, ValueError):  # pragma: no cover - checked when the file was read
            logger.warning("Could not add extra certificates to a connection", exc_info=True)
        return ctx

    create_default_context.editorbot_tls = True  # type: ignore[attr-defined]
    return create_default_context


def install_context_class(cls: type) -> None:
    """Make `ssl.SSLContext` (and urllib3's copy of it) create `cls` from now on."""
    ssl.SSLContext = cls  # type: ignore[misc]
    try:
        import urllib3.util.ssl_ as urllib3_ssl
    except ImportError:
        pass
    else:
        urllib3_ssl.SSLContext = cls  # type: ignore[attr-defined]
    try:
        import requests.adapters
    except ImportError:
        pass
    else:
        if getattr(requests.adapters, "_preloaded_ssl_context", None) is not None:
            requests.adapters._preloaded_ssl_context = cls(ssl.PROTOCOL_TLS_CLIENT)  # type: ignore[attr-defined]


def restore_ssl() -> None:
    """Undo `setup_tls` (tests, or a second call with other settings)."""
    ssl.create_default_context = _ORIGINAL_CREATE_DEFAULT_CONTEXT
    if ssl.SSLContext is not _ORIGINAL_SSL_CONTEXT:
        install_context_class(_ORIGINAL_SSL_CONTEXT)


def _truthy(raw: str | None, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off", "yo'q"}


def setup_tls(
    *,
    ca_bundle: str | None = None,
    system_certs: bool | None = None,
    data_dir: Path = Path("data"),
    environ: dict[str, str] | os._Environ[str] | None = None,
    write_bundle: bool = True,
) -> TlsStatus:
    """Set up trust for every HTTPS connection made after this call. Never raises."""
    env = os.environ if environ is None else environ
    if ca_bundle is None:
        ca_bundle = env.get("CA_BUNDLE", "")
    if system_certs is None:
        system_certs = _truthy(env.get("SYSTEM_CERTS"), True)
    status = TlsStatus()

    extra: list[str] = []
    for raw_path in split_paths(ca_bundle):
        path = Path(os.path.expandvars(os.path.expanduser(raw_path)))
        try:
            pems = read_cert_file(path)
        except FileNotFoundError:
            status.problems.append(f"CA_BUNDLE fayli topilmadi: {raw_path}")
            continue
        except (OSError, ValueError) as exc:
            status.problems.append(f"CA_BUNDLE faylini o'qib bo'lmadi ({raw_path}): {exc}")
            continue
        extra.extend(pems)
        status.extra_files.append(str(path))
    status.extra_certs = len(extra)

    base: type = _ORIGINAL_SSL_CONTEXT
    system_pems: list[str] = []
    if system_certs:
        trust_cls = _load_truststore()
        if trust_cls is not None:
            base = trust_cls
            status.system = "truststore"
        else:
            system_pems = system_store_pems()
            status.system = "bundle" if system_pems else "off"
            if not system_pems:
                status.problems.append("kompyuter sertifikatlarini o'qib bo'lmadi (truststore o'rnatilmagan)")

    extra_pem = "".join(system_pems + extra)
    restore_ssl()
    if base is not _ORIGINAL_SSL_CONTEXT:
        install_context_class(_context_class(base, extra_pem))
    elif extra_pem:
        ssl.create_default_context = _patched_create_default_context(extra_pem)

    if extra and write_bundle:
        # pip and git (run by /update) read one file, so they get certifi + CA_BUNDLE together.
        try:
            data_dir.mkdir(parents=True, exist_ok=True)
            bundle = data_dir / "ca-bundle.pem"
            bundle.write_text("".join(_certifi_pems() + system_pems + extra), encoding="ascii")
        except OSError as exc:
            status.problems.append(f"data/ca-bundle.pem yozilmadi: {exc}")
        else:
            status.bundle_path = str(bundle.resolve())
            for name in CHILD_ENV_VARS:
                if not env.get(name):  # a value the PC already set is kept
                    env[name] = status.bundle_path

    global LAST_STATUS
    LAST_STATUS = status
    logger.info("TLS: %s", status.describe())
    for problem in status.problems:
        logger.warning("TLS: %s", problem)
    return status


# -- child processes ---------------------------------------------------------------


def module_command(module: str) -> tuple[str, ...]:
    """Run `python -m module` with the same certificate trust as the bot (yt-dlp)."""
    return (sys.executable, str(Path(__file__).resolve()), module)


def _run_module(argv: list[str]) -> None:
    """`python net_tls.py MODULE ARGS...`: set up trust, then run MODULE like `python -m`.

    The bot's CA_BUNDLE / SYSTEM_CERTS reach this process through the environment."""
    import runpy

    if not argv:
        raise SystemExit("usage: net_tls.py MODULE [ARGS...]")
    logger.setLevel(logging.ERROR)  # the bot already told the admins about any CA_BUNDLE problem
    setup_tls(write_bundle=False)
    sys.argv = [argv[0], *argv[1:]]
    runpy.run_module(argv[0], run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    _run_module(sys.argv[1:])
