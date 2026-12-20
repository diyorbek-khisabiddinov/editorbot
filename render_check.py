"""Local checks on the actual upload, after the final bitrate/size pass."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class RenderError(RuntimeError):
    """The encoded file cannot be delivered as requested."""


class LayoutError(RenderError):
    """A retry should also change framing and typography."""


class FaceOverlapError(LayoutError):
    """Text touches the speaker's face, or faces can't be checked on this PC.

    The retry makes the text smaller and lower but keeps the full frame: shrinking
    the picture into a box looks worse than a caption near the chin.
    """


def check_streams(info: dict[str, Any], size: tuple[int, int], duration: float,
                  audio: bool, fps: float) -> tuple[int, int]:
    streams = {s.get("codec_type"): s for s in info.get("streams", [])}
    if "video" not in streams or ("audio" in streams) != audio:
        raise RenderError("Missing or unexpected media stream")
    video = streams["video"]
    w, h = int(video.get("width", 0)), int(video.get("height", 0))
    # Telegram's size fallback may shrink 1080p to 720p.
    if (w, h) not in (size, (720, round(720 * size[1] / size[0]))) or (
        video.get("sample_aspect_ratio") not in (None, "N/A", "1:1")
        or any(float(sd.get("rotation", 0)) % 360 for sd in video.get("side_data_list", []))
    ):
        raise RenderError(f"Incorrect display geometry: {w}x{h}")
    tolerance = max(.16, 2 / max(5., fps))
    for kind in ("video", "audio") if audio else ("video",):
        stream = streams[kind]
        start = float(stream.get("start_time", 0))
        length = float(stream.get("duration", 0))
        if not (math.isfinite(length) and length > 0 and abs(length - duration) <= tolerance
                and abs(start) <= tolerance):
            raise RenderError(f"Unexpected {kind} timing: start={start}, length={length}, planned={duration}")
    return w, h


def _off_center(frame: Any, diameter: float) -> bool:
    """Look for the circular edge, not the speaker, who may move or leave the shot."""
    import numpy as np

    h, w = frame.shape
    angles = np.arange(96) * (2 * math.pi / 96)
    radii = diameter / 2 + np.array([-5, -1.5, 1.5, 5])[:, None]
    x = np.rint((w - 1) / 2 + radii * np.cos(angles)).astype(int)
    y = np.rint((h - 1) / 2 + radii * np.sin(angles)).astype(int)
    inner, a, b, outer = frame[y, x].astype(np.int16)
    # At the rim there is usually a sharp transition into a smooth dark backdrop.
    edge = (np.abs(a - b) >= 7) & (np.abs(b - outer) < 8)
    if edge.mean() >= .16:
        return False
    # Low contrast / dark fades give too little evidence to insist on an edge.
    return bool(np.mean(np.abs(inner - outer) > 15) > .26 or np.mean(np.abs(b - outer) > 8) > .20
                or abs(frame[:h // 5].mean() - frame[-h // 5:].mean()) > 55
                or (np.ptp(outer) > 65 and np.std(outer) > 28))


@dataclass
class Samples:
    diameter: float | None = None
    protected_height: float | None = None
    faces: Callable | None = None
    count: int = 0
    misplaced: int = 0
    checked: int = 0
    missing: int = 0
    consecutive_misses: int = 0
    consecutive_offsets: int = 0

    def inspect(self, raw: bytes, w: int, h: int, overlay: bool) -> None:
        import numpy as np

        pair = np.frombuffer(raw, dtype=np.uint8).reshape(h, -1)
        frame = pair[:, :w]
        self.count += 1
        if self.diameter and _off_center(frame, self.diameter):
            self.misplaced += 1
            self.consecutive_offsets += 1
            if self.consecutive_offsets >= 4:
                raise LayoutError("Video note moved away from centre")
        else:
            self.consecutive_offsets = 0
        if not overlay:
            return
        # The right side is the same ASS track on neutral grey at this exact PTS.
        guide = pair[:, w:].astype(np.float32) - 128
        mask = np.abs(guide) > 32
        ys, xs = np.nonzero(mask)
        if len(xs) < 12:
            self.consecutive_misses = 0
            return  # no cue, or the start of a fade
        if xs.min() < 2 or xs.max() >= w - 2 or ys.min() < 2 or ys.max() >= h - 2:
            raise LayoutError("Text touches the frame boundary")
        if self.diameter and np.any(np.abs(ys - h / 2) < self.diameter / 2):
            raise LayoutError("Text covers the video note")
        if self.protected_height and np.any(np.abs(ys - h / 2) < self.protected_height / 2):
            raise LayoutError("Text overlaps the reserved picture")
        if self.faces:
            for _, cx, cy, fh, fw, _ in self.faces(frame):
                if np.count_nonzero((np.abs(xs / w - cx) < fw * .48) &
                                    (np.abs(ys / h - cy) < fh * .48)) >= 8:
                    raise FaceOverlapError("Rendered text overlaps a face")
        # Compare contrasts, not exact colours: lossy compression, antialiasing
        # and the underlying picture all affect semi-transparent glyph edges.
        ink = guide[mask]
        contrast = ink.std()
        if contrast < 30:
            self.consecutive_misses = 0
            return
        actual = frame[mask].astype(np.float32)
        score = np.mean((ink - ink.mean()) * (actual - actual.mean())) / (contrast * max(1., actual.std()))
        self.checked += 1
        if score < .18:
            self.missing += 1
            self.consecutive_misses += 1
            if self.consecutive_misses >= 4:
                raise LayoutError("Captions disappeared from the encoded video")
        else:
            self.consecutive_misses = 0

    def finish(self) -> None:
        if not self.count:
            raise RenderError("No video frames decoded")
        if self.misplaced > self.count * .40:
            raise LayoutError("Video note is not centred")
        if self.checked and self.missing > self.checked * .45:
            raise LayoutError("Caption contrast missing from the encoded video")


async def inspect_frames(path: Path, ffmpeg: str, size: tuple[int, int], audio: bool,
                         subtitles: str | None, samples: Samples, threads: int) -> None:
    """Decode both streams fully. Feed only sampled frames to Python, one at a time."""
    w, h = 360, round(360 * size[1] / size[0])
    graph = "[0:v]select='isnan(prev_selected_t)+gte(t-prev_selected_t,0.24)',settb=1/1000"
    scale = f"scale={w}:{h}:flags=area,format=gray"
    if subtitles:
        graph += (f",split[original][ref];[original]{scale}[a];"
                  f"[ref]scale={size[0]}:{size[1]},drawbox=color=gray:t=fill,"
                  f"{subtitles},{scale}[b];[a][b]hstack[out]")
    else:
        graph += f",{scale}[out]"
    cmd = [ffmpeg, "-v", "error", "-xerror", "-threads", str(threads), "-i", str(path),
           "-filter_complex_threads", str(threads), "-filter_complex", graph, "-map", "[out]",
           "-fps_mode", "passthrough", "-threads", "1", "-f", "rawvideo", "-"]
    if audio:
        cmd += ["-map", "0:a:0", "-f", "null", "-"]
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, cwd=str(path.parent)
    )
    assert proc.stdout is not None
    try:
        while True:
            try:
                raw = await proc.stdout.readexactly(w * h * (2 if subtitles else 1))
            except asyncio.IncompleteReadError as exc:
                if exc.partial:
                    raise RenderError("Incomplete decoded frame") from exc
                break
            await asyncio.to_thread(samples.inspect, raw, w, h, bool(subtitles))
        if await proc.wait():
            raise RenderError("Final video or audio did not decode cleanly")
        samples.finish()
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.communicate()
