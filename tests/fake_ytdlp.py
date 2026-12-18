"""A stand-in for `yt-dlp` used by tests/test_links.py (no network).

Behaviour comes from FAKE_YTDLP_MODE; every call appends its arguments to FAKE_YTDLP_LOG.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time


def make_video(path: str, codec: str, seconds: int, size: str) -> None:
    v = ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"] if codec == "h264" else [
        "-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-b:v", "300k"]
    a = ["-c:a", "aac"] if codec == "h264" else ["-c:a", "libopus"]
    subprocess.run(
        [os.environ.get("FAKE_FFMPEG", "ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=25:duration={seconds}",
         "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
         *v, *a, "-shortest", path],
        check=True,
    )


def main(argv: list[str]) -> int:
    log = os.environ.get("FAKE_YTDLP_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps(argv) + "\n")
    if "--version" in argv:
        print(os.environ.get("FAKE_YTDLP_VERSION", "2026.12.12"))
        return 0
    mode = os.environ.get("FAKE_YTDLP_MODE", "ok")
    template = argv[argv.index("-o") + 1]
    if mode == "hang":
        time.sleep(30)
        return 0
    if mode == "private":
        print("ERROR: [Instagram] abc: This account is private", file=sys.stderr)
        return 1
    if mode == "filter":
        print("[download] abc: Long video does not pass filter (!is_live & duration <=? 600), skipping ..")
        return 0
    if mode == "login_unless_cookies" and "--cookies" not in argv:
        print("WARNING: [Instagram] something\nERROR: [Instagram] abc: Requested content is not available, "
              "rate-limit reached or login required. Use --cookies, --cookies-from-browser",
              file=sys.stderr)
        return 1
    if mode == "always_login":
        print("ERROR: [Instagram] abc: login required", file=sys.stderr)
        return 1
    if "--progress-template" in argv:  # like yt-dlp with --newline: one line per update
        for pct in ("12.5", "47.0", "100.0"):
            print(f"DLPROG {pct}%", flush=True)
    codec = "vp9" if mode == "vp9" else "h264"
    ext = "webm" if codec == "vp9" else "mp4"
    path = template.replace("%(ext)s", ext)
    seconds = int(os.environ.get("FAKE_YTDLP_SECONDS", "3"))
    make_video(path, codec, seconds, os.environ.get("FAKE_YTDLP_SIZE", "320x240"))
    w, h = (int(x) for x in os.environ.get("FAKE_YTDLP_SIZE", "320x240").split("x"))
    print(json.dumps({"filepath": path, "extractor_key": "Fake", "id": "abc", "duration": seconds,
                      "width": w, "height": h, "title": "Test"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
