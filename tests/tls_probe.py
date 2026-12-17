"""Run as `python net_tls.py tests.tls_probe URL` by test_tls: one HTTPS GET the way yt-dlp
makes it (its own SSLContext + certifi). Exit 0 = the certificate was trusted."""

from __future__ import annotations

import ssl
import sys
import urllib.request

import certifi

if __name__ == "__main__":
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cafile=certifi.where())
    try:
        with urllib.request.urlopen(sys.argv[1], context=ctx, timeout=10) as resp:
            print(resp.status)
    except Exception as exc:  # noqa: BLE001 - the test reads the reason
        print(f"failed: {exc}")
        raise SystemExit(1)
