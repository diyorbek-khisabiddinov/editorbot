"""Local video editor powered by FFmpeg, faster-whisper and Silero VAD.

Pipeline
--------
1. ``ffprobe``  -> size (rotation aware), fps, duration, audio presence.
2. Extract 16 kHz mono WAV.
3. ``faster-whisper`` -> word timestamps (+ hallucination filtering).
4. Speech map: Silero VAD (fine grained) refined with an RMS energy envelope so word
   tails are never clipped. Filler sounds ("eee", "mmm", "uh") are treated as silence.
5. Keep-intervals: long silences shortened to a natural pause, short pauses kept,
   boundaries snapped to the video frame grid (keeps A/V in sync after many cuts).
6. Words are remapped onto the new timeline -> captions are built *after* cutting, so they
   stay perfectly in sync.
7. Face tracking (YuNet) picks the crop and zoom anchor, then one FFmpeg pass: per-piece trim ->
   fit to frame -> optional punch-in zoom -> concat ->
   colour -> ASS captions. Audio processing follows the selected mode.
"""

from __future__ import annotations

import asyncio
import difflib
import hashlib
import json
import logging
import math
import os
import re
import shutil
import subprocess
import wave
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, NamedTuple

from config import Settings
from ai_router import AiRouter, cache_key, fit_language
from ai_tasks import GAP_TEXT, EditPlan, edit_transcript, listen_windows, transcribe_via_api
from render_check import FaceOverlapError, LayoutError, RenderError, Samples, check_streams, inspect_frames
import sfx
from styles import (CAMERAS, SOUNDS, Camera, CaptionStyle, CutProfile, EditOptions, PRO_STYLES, apply_preset,
                    choose_style)
from textfit import cap_height_px, fit_font_size, text_width_px, supported_font

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[str, float], Awaitable[None]]

SAMPLE_RATE = 16000
ENERGY_HOP_SEC = 0.01
CUT_FADE_SEC = 0.015
ZOOM_FACTOR = 1.10
PREVIEW_SEC = 10


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class VideoProbe:
    """Basic media metadata extracted via ffprobe (display orientation)."""

    duration_sec: float
    width: int
    height: int
    has_audio: bool
    fps: float = 30.0
    note_crop: tuple[int, int, int] | None = None  # x, y, diameter in source pixels
    channels: int = 0  # of the sound; 0 = not known


@dataclass(frozen=True)
class Word:
    start: float
    end: float
    text: str
    estimated: bool = False  # text added or split by AI, without a word timestamp
    stressed: bool = False


@dataclass(frozen=True)
class SubtitleCue:
    """A timed caption made of one or more words."""

    start: float
    end: float
    text: str
    words: tuple[Word, ...] = ()


@dataclass(frozen=True)
class Piece:
    """A slice of the source video kept in the output."""

    start: float
    end: float
    zoom: bool = False
    fade_in: bool = False
    fade_out: bool = False
    center: tuple[float, float] | None = None  # speaker's face, normalised to the source frame
    face_h: float | None = None
    faces: tuple[FaceSample, ...] = ()
    bright: bool = False
    contain: bool = False
    matte: bool = False
    near: bool = False  # the face already fills the frame
    # The camera inside this piece, as zoom factors: (zoom it comes from, first, last, seconds of
    # the way to the first), or (share, seconds already on that clock) for one slow in-and-out move.
    move: tuple[float, ...] | None = None


@dataclass(frozen=True)
class CaptionPlan:
    """The final timeline, in output time for words and source time for video pieces."""

    words: list[Word]
    pieces: list[Piece]
    duration: float
    cut_count: int
    removed_sentences: int
    language: str | None
    title: str | None
    emphasis: list[str] | None
    noise_floor_db: float | None
    selected_style: str | None = None
    voice_db: float | None = None  # how loud the speaker is, for the level of the effects

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, separators=(",", ":"))

    @classmethod
    def from_json(cls, raw: str) -> CaptionPlan:
        data = json.loads(raw)
        data["words"] = [Word(**word) for word in data["words"]]
        pieces = []
        for piece in data["pieces"]:
            if piece.get("center") is not None:
                piece["center"] = tuple(piece["center"])
            if piece.get("move") is not None:
                piece["move"] = tuple(piece["move"])
            piece["faces"] = tuple(tuple(f) for f in piece.get("faces", ()))
            pieces.append(Piece(**piece))
        data["pieces"] = pieces
        return cls(**data)


@dataclass
class EditResult:
    """Outcome of editing a single video job."""

    output_path: Path
    original_duration_sec: float
    edited_duration_sec: float
    subtitle_count: int
    cut_count: int = 0
    width: int = 1080
    height: int = 1920
    language: str | None = None
    srt_path: Path | None = None
    post_caption: str | None = None
    notes: list[str] = field(default_factory=list)
    removed_sentences: int = 0
    caption_plan: CaptionPlan | None = None


# ---------------------------------------------------------------------------
# Helpers: temp dirs, subprocess, probe
# ---------------------------------------------------------------------------


def cleanup_stale_tmp(tmp_dir: Path) -> int:
    """Remove leftover `job_*` directories in `tmp_dir` on bot startup."""
    if not tmp_dir.exists():
        return 0
    removed = 0
    for entry in tmp_dir.iterdir():
        if entry.is_dir() and entry.name.startswith("job_"):
            shutil.rmtree(entry, ignore_errors=True)
            removed += 1
    if removed > 0:
        logger.info("Startup cleanup removed %d stale temp job directory(ies).", removed)
    return removed


async def _run_binary(cmd: list[str], cwd: Path | None = None) -> tuple[int, bytes, str]:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=str(cwd) if cwd else None,
    )
    try:
        stdout_b, stderr_b = await proc.communicate()
    except asyncio.CancelledError:
        proc.kill()
        await proc.wait()
        raise
    return proc.returncode or 0, stdout_b, stderr_b.decode("utf-8", errors="replace")


async def _run_subprocess(cmd: list[str], cwd: Path | None = None) -> tuple[int, str, str]:
    rc, data, err = await _run_binary(cmd, cwd)
    return rc, data.decode("utf-8", errors="replace"), err


async def _run_ffmpeg_with_progress(
    cmd: list[str],
    *,
    total_sec: float,
    cwd: Path | None,
    on_progress: Callable[[float], Awaitable[None]] | None,
) -> tuple[int, str]:
    """Run ffmpeg with `-progress pipe:1`, reporting 0..1 progress while draining stderr."""
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=str(cwd) if cwd else None,
    )
    stderr_chunks: list[bytes] = []

    async def drain_stderr() -> None:
        assert proc.stderr is not None
        while True:
            chunk = await proc.stderr.read(8192)
            if not chunk:
                break
            stderr_chunks.append(chunk)
            # Keep memory bounded; only the tail matters for error messages.
            if len(stderr_chunks) > 64:
                del stderr_chunks[:32]

    async def read_progress() -> None:
        assert proc.stdout is not None
        while True:
            line = await proc.stdout.readline()
            if not line:
                break
            text = line.decode("utf-8", errors="replace").strip()
            if text.startswith("out_time_us="):
                try:
                    us = int(text.split("=", 1)[1])
                except ValueError:
                    continue
                if on_progress and total_sec > 0:
                    await on_progress(min(1.0, max(0.0, us / 1_000_000 / total_sec)))

    try:
        await asyncio.gather(drain_stderr(), read_progress())
        rc = await proc.wait()
    except asyncio.CancelledError:
        proc.kill()
        await proc.wait()
        raise
    return rc or 0, b"".join(stderr_chunks).decode("utf-8", errors="replace")


def _parse_fps(raw: str | None) -> float:
    if not raw or raw in ("0/0", "0"):
        return 0.0
    try:
        if "/" in raw:
            num, den = raw.split("/", 1)
            return float(num) / float(den) if float(den) else 0.0
        return float(raw)
    except ValueError:
        return 0.0


def _stream_rotation(stream: dict[str, Any]) -> int:
    for sd in stream.get("side_data_list") or []:
        if "rotation" in sd:
            try:
                return int(float(sd["rotation"]))
            except (TypeError, ValueError):
                pass
    tag = (stream.get("tags") or {}).get("rotate")
    try:
        return int(float(tag)) if tag is not None else 0
    except (TypeError, ValueError):
        return 0


def parse_probe_json(data: dict[str, Any]) -> VideoProbe:
    streams = data.get("streams", [])
    fmt = data.get("format", {})
    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video_stream is None:
        raise RuntimeError("No video stream found in uploaded file.")

    sound = next((s for s in streams if s.get("codec_type") == "audio"), None)
    has_audio = sound is not None
    duration = float(fmt.get("duration") or video_stream.get("duration") or 0.0)
    width = int(video_stream.get("width") or 0)
    height = int(video_stream.get("height") or 0)
    # Phones store portrait video as landscape + rotation metadata; ffmpeg auto-rotates
    # when decoding, so we must reason about the *displayed* orientation.
    if abs(_stream_rotation(video_stream)) % 180 == 90:
        width, height = height, width

    fps = _parse_fps(video_stream.get("avg_frame_rate")) or _parse_fps(video_stream.get("r_frame_rate"))
    if not (5.0 <= fps <= 240.0):
        fps = 30.0
    return VideoProbe(duration_sec=duration, width=width, height=height, has_audio=has_audio, fps=fps,
                      channels=int(sound.get("channels") or 0) if sound else 0)


async def _probe_info(input_path: Path, ffprobe_bin: str) -> dict[str, Any]:
    cmd = [
        ffprobe_bin, "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(input_path),
    ]
    rc, stdout, stderr = await _run_subprocess(cmd)
    if rc != 0:
        raise RuntimeError(f"ffprobe failed (rc={rc}): {stderr.strip()}")
    return json.loads(stdout)


async def probe_video(input_path: Path, ffprobe_bin: str = "ffprobe") -> VideoProbe:
    """Inspect video duration, resolution, fps and audio presence with ffprobe."""
    return parse_probe_json(await _probe_info(input_path, ffprobe_bin))


# ---------------------------------------------------------------------------
# Subject tracking: where is the speaker's face? (YuNet face detector on onnxruntime)
# ---------------------------------------------------------------------------

FACE_MODEL_PATH = Path(__file__).resolve().parent / "models" / "face_detection_yunet_2023mar.onnx"
# RNNoise voice denoiser ("somnolent-hogwash" model: speech against recording noise), run by
# FFmpeg's arnndn filter. Without the file the bot falls back to the FFT denoiser.
DENOISE_MODEL_PATH = Path(__file__).resolve().parent / "models" / "rnnoise_speech.rnnn"
FACE_INPUT = 640  # the bundled YuNet model takes a fixed 640x640 BGR image
# (time, cx, cy, height, width, time radius) in seconds and normalised display coordinates.
FaceSample = tuple[float, ...]
_face_session: Any = None


def _get_face_session() -> Any:
    global _face_session
    if _face_session is None:
        import onnxruntime as ort  # ships with faster-whisper

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        opts.log_severity_level = 3
        _face_session = ort.InferenceSession(str(FACE_MODEL_PATH), opts, providers=["CPUExecutionProvider"])
    return _face_session


def decode_yunet(outputs: dict[str, Any], size: int = FACE_INPUT, threshold: float = 0.6) -> list[tuple[float, ...]]:
    """Decode raw YuNet heads into (x, y, w, h, score) boxes in input pixels (same maths as OpenCV)."""
    import numpy as np

    boxes: list[tuple[float, ...]] = []
    for stride in (8, 16, 32):
        cols = size // stride
        cls = np.clip(outputs[f"cls_{stride}"].reshape(-1), 0.0, 1.0)
        obj = np.clip(outputs[f"obj_{stride}"].reshape(-1), 0.0, 1.0)
        score = np.sqrt(cls * obj)
        bbox = outputs[f"bbox_{stride}"].reshape(-1, 4)
        for idx in np.nonzero(score >= threshold)[0]:
            r, c = divmod(int(idx), cols)
            cx = (c + bbox[idx, 0]) * stride
            cy = (r + bbox[idx, 1]) * stride
            w = math.exp(float(bbox[idx, 2])) * stride
            h = math.exp(float(bbox[idx, 3])) * stride
            boxes.append((float(cx - w / 2), float(cy - h / 2), w, h, float(score[idx])))
    return boxes


def _unique_faces(boxes: list[tuple[float, ...]]) -> list[tuple[float, ...]]:
    """Suppress duplicate YuNet proposals, retaining distinct people."""
    keep: list[tuple[float, ...]] = []
    for box in sorted(boxes, key=lambda b: -b[4]):
        x, y, w, h, _ = box
        for a, b, c, d, _score in keep:
            area = max(0, min(x + w, a + c) - max(x, a)) * max(0, min(y + h, b + d) - max(y, b))
            if area > .32 * (w * h + c * d - area):
                break
        else:
            keep.append(box)
    return sorted(keep, key=lambda b: -b[2] * b[3])


def _detect_faces_in_frames(raw: bytes, fw: int, fh: int, rate: float, offset: int = 0,
                            lights: list[tuple[float, float]] | None = None) -> list[FaceSample]:
    """Decode a bounded batch. The largest face comes first for each frame."""
    import numpy as np

    session = _get_face_session()
    names = [o.name for o in session.get_outputs()]
    input_name = session.get_inputs()[0].name
    frame_bytes = FACE_INPUT * FACE_INPUT * 3
    samples: list[FaceSample] = []
    for k in range(len(raw) // frame_bytes):
        timestamp = (offset + k + .5) / rate
        img = np.frombuffer(raw, dtype=np.uint8, count=frame_bytes, offset=k * frame_bytes)
        pixels = img.reshape(FACE_INPUT, FACE_INPUT, 3)
        if lights is not None:
            region = pixels[:fh:8, fw // 8:fw * 7 // 8:8]
            lights.append((timestamp, round(float(region.mean()), 1)))
        blob = pixels.transpose(2, 0, 1)[None].astype(np.float32)
        outputs = dict(zip(names, session.run(None, {input_name: blob})))
        boxes = [b for b in decode_yunet(outputs) if b[2] * b[3] >= fw * fh * 0.0025]
        for x, y, bw, bh, _score in _unique_faces(boxes):
            cx, cy = (x + bw / 2) / fw, (y + bh / 2) / fh
            if 0 <= cx <= 1 and 0 <= cy <= 1:
                samples.append((timestamp, cx, cy, min(1., bh / fh), min(1., bw / fw), 1.2 / rate))
    return samples


async def detect_face_track(input_path: Path, probe: VideoProbe, ffmpeg_bin: str,
                            lights: list[tuple[float, float]] | None = None) -> list[FaceSample]:
    """Local CPU inference. Keep short appearances too, even in a long video."""
    if not FACE_MODEL_PATH.is_file() or probe.width <= 0 or probe.height <= 0:
        return []
    fit = FACE_INPUT / max(probe.width, probe.height)
    fw = max(2, int(probe.width * fit) // 2 * 2)
    fh = max(2, int(probe.height * fit) // 2 * 2)
    rate = min(probe.fps or 30., min(12., max(6., 480. / max(1., probe.duration_sec))))
    cmd = [
        ffmpeg_bin, "-v", "error", "-i", str(input_path), "-an",
        "-vf", f"fps={rate:.5f}:round=up,scale={fw}:{fh},pad={FACE_INPUT}:{FACE_INPUT}:0:0",
        "-f", "rawvideo", "-pix_fmt", "bgr24", "-",
    ]
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
    )
    assert proc.stdout is not None
    frame_bytes = FACE_INPUT * FACE_INPUT * 3
    offset = 0
    samples: list[FaceSample] = []
    try:
        while True:
            try:
                raw = await proc.stdout.readexactly(6 * frame_bytes)
            except asyncio.IncompleteReadError as exc:
                raw = exc.partial
            if len(raw) < frame_bytes:
                break
            samples.extend(await asyncio.to_thread(_detect_faces_in_frames, raw, fw, fh, rate, offset, lights))
            offset += len(raw) // frame_bytes
        if await proc.wait():
            if lights is not None:
                lights.clear()
            samples.clear()
            logger.warning("Face sampling incomplete after %d frames", offset)
    except Exception:
        samples.clear()
        if lights is not None:
            lights.clear()
        logger.exception("Face tracking failed after %d frames", offset)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.communicate()
    return _bridge_faces(samples)


def _bridge_faces(samples: list[FaceSample]) -> list[FaceSample]:
    """Cover the swept area of moving faces and brief detection dropouts.

    Only link adjacent timestamps. Require mutual nearest neighbours so crossing
    speakers cannot make the tracker chase two people as one.
    """
    frames: dict[float, list[FaceSample]] = {}
    for box in samples:
        frames.setdefault(box[0], []).append(box)
    result = []
    prev: list[FaceSample] = []
    for group in frames.values():
        if prev and group[0][0] - prev[0][0] <= .55:
            def distance(a: FaceSample, b: FaceSample) -> float:
                return math.hypot(a[1] - b[1], a[2] - b[2]) + abs(a[3] - b[3])
            for box in group:
                old = min(prev, key=lambda a: distance(a, box))
                if min(group, key=lambda b: distance(b, old)) is not box:
                    continue
                dt = box[0] - old[0]
                displacement = distance(old, box)
                if displacement > .18 + dt * 1.6 or (displacement < .035 and dt < box[5] * 1.6):
                    continue
                # A conservative box over the intervening path, including the time
                # error from decoding a variable-rate stream at a fixed sample rate.
                result.append(((old[0] + box[0]) / 2, (old[1] + box[1]) / 2,
                               (old[2] + box[2]) / 2, min(1., max(old[3], box[3]) + abs(box[2] - old[2])),
                               min(1., max(old[4], box[4]) + abs(box[1] - old[1])), dt / 2 + .04))
        result.extend(group)
        prev = group
    return result


def _median(values: list[float]) -> float:
    s = sorted(values)
    mid = len(s) // 2
    return s[mid] if len(s) % 2 else (s[mid - 1] + s[mid]) / 2.0


def subject_center(
    track: list[FaceSample], start: float | None = None, end: float | None = None
) -> tuple[float, float] | None:
    """Median face centre inside [start, end] (whole video when no samples fall inside)."""
    if not track:
        return None
    overall = (_median([s[1] for s in track]), _median([s[2] for s in track]))
    if start is None or end is None:
        return overall
    inside = [s for s in track if start - 0.25 <= s[0] <= end + 0.25]
    if not inside:
        return overall
    local = (_median([s[1] for s in inside]), _median([s[2] for s in inside]))
    # Ignore small wobble so the framing does not twitch between pieces.
    if abs(local[0] - overall[0]) < 0.04 and abs(local[1] - overall[1]) < 0.04:
        return overall
    return local


def subject_size(track: list[FaceSample], start: float | None = None, end: float | None = None) -> float | None:
    """Median face height (share of the frame) inside [start, end], or over the whole video."""
    sized = [s for s in track if len(s) > 3]
    if not sized:
        return None
    inside = [s for s in sized if start is None or end is None or start - 0.25 <= s[0] <= end + 0.25]
    return _median([s[3] for s in (inside or sized)])


# ---------------------------------------------------------------------------
# Audio analysis: energy envelope + VAD
# ---------------------------------------------------------------------------


def load_wav_mono(path: Path) -> Any:
    """Load a 16-bit mono WAV into a float32 numpy array in [-1, 1]."""
    import numpy as np

    with wave.open(str(path), "rb") as wf:
        frames = wf.readframes(wf.getnframes())
    return np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0


def energy_envelope_db(audio: Any, sr: int = SAMPLE_RATE, hop_sec: float = ENERGY_HOP_SEC) -> Any:
    """Frame RMS level in dBFS, one value per `hop_sec`."""
    import numpy as np

    hop = max(1, int(sr * hop_sec))
    n = len(audio) // hop
    if n == 0:
        return np.zeros(0, dtype=np.float32)
    frames = audio[: n * hop].reshape(n, hop)
    rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
    return 20.0 * np.log10(rms + 1e-9)


def noise_floor_from_envelope(env_db: Any) -> float | None:
    """Room noise level (dBFS): the quiet 10% of the recording, i.e. the pauses."""
    import numpy as np

    if env_db is None or len(env_db) < 50:
        return None
    return float(np.percentile(env_db, 10))


def detect_speech_vad(audio: Any, sr: int = SAMPLE_RATE) -> list[tuple[float, float]] | None:
    """Fine-grained speech intervals from Silero VAD (bundled with faster-whisper)."""
    try:
        from faster_whisper.vad import VadOptions, get_speech_timestamps
    except Exception:  # pragma: no cover - depends on installed version
        return None
    try:
        opts = VadOptions(
            threshold=0.45,
            min_speech_duration_ms=80,
            min_silence_duration_ms=120,
            speech_pad_ms=30,
        )
        stamps = get_speech_timestamps(audio, vad_options=opts, sampling_rate=sr)
    except Exception:
        logger.warning("Silero VAD failed; falling back to word timestamps.", exc_info=True)
        return None
    return [(s["start"] / sr, s["end"] / sr) for s in stamps if s["end"] > s["start"]]


def refine_with_energy(
    intervals: list[tuple[float, float]],
    env_db: Any,
    *,
    hop_sec: float = ENERGY_HOP_SEC,
    max_extend_end: float = 0.30,
    max_extend_start: float = 0.15,
) -> list[tuple[float, float]]:
    """Grow speech boundaries while the signal is still clearly above the noise floor.

    VAD tends to cut decaying consonants ("s", "t", breathy endings); this keeps them.
    """
    import numpy as np

    if len(env_db) == 0 or not intervals:
        return intervals
    floor = float(np.percentile(env_db, 15))
    peak = float(np.percentile(env_db, 95))
    # Threshold sits between floor and speech level, but never too close to the floor.
    thresh = max(floor + 8.0, floor + (peak - floor) * 0.25)
    n = len(env_db)
    out: list[tuple[float, float]] = []
    for start, end in intervals:
        i_end = min(n - 1, int(end / hop_sec))
        limit = min(n - 1, int((end + max_extend_end) / hop_sec))
        while i_end < limit and env_db[i_end] > thresh:
            i_end += 1
        i_start = max(0, int(start / hop_sec))
        limit_s = max(0, int((start - max_extend_start) / hop_sec))
        while i_start > limit_s and env_db[i_start - 1] > thresh:
            i_start -= 1
        out.append((min(start, i_start * hop_sec), max(end, i_end * hop_sec)))
    return _merge_overlapping(out)


def _merge_overlapping(intervals: list[tuple[float, float]], gap: float = 0.0) -> list[tuple[float, float]]:
    items = sorted((s, e) for s, e in intervals if e > s)
    if not items:
        return []
    merged = [items[0]]
    for s, e in items[1:]:
        ps, pe = merged[-1]
        if s <= pe + gap:
            merged[-1] = (ps, max(pe, e))
        else:
            merged.append((s, e))
    return merged


def subtract_spans(
    intervals: list[tuple[float, float]],
    spans: list[tuple[float, float]],
) -> list[tuple[float, float]]:
    """Remove `spans` from `intervals` (both lists of (start, end))."""
    result = list(intervals)
    for cs, ce in spans:
        nxt: list[tuple[float, float]] = []
        for s, e in result:
            if ce <= s or cs >= e:
                nxt.append((s, e))
                continue
            if cs > s:
                nxt.append((s, cs))
            if ce < e:
                nxt.append((ce, e))
        result = nxt
    # Slivers left next to a removed span are breath/decay noise, never real speech.
    return [(s, e) for s, e in result if e - s >= 0.15]


# ---------------------------------------------------------------------------
# Fillers & hallucinations
# ---------------------------------------------------------------------------

_FILLER_RE = re.compile(
    r"^(?:"
    r"e{2,}|э+|ээ+|a{2,}|а{2,}|m{2,}|м{2,}|mhm+|hm+|hmm+|хм+|uh+|um+|uhm+|umm+|erm+|"
    r"ehm+|эм+|эмм+|ммм+|aha|ага"
    r")$",
    re.IGNORECASE,
)

_HALLUCINATION_PATTERNS = re.compile(
    r"(субтитр|subtitles? by|amara\.org|продолжение следует|thanks? for watching|"
    r"спасибо за просмотр|подпишитесь на канал|dimatorzok|редактор субтитров|"
    r"obuna bo'ling|like and subscribe)",
    re.IGNORECASE,
)


def _clean_token(text: str) -> str:
    return re.sub(r"[^\w]+", "", text, flags=re.UNICODE).lower()


def is_filler(text: str) -> bool:
    token = _clean_token(text)
    return bool(token) and bool(_FILLER_RE.match(token))


# Spoken fillers that are also real words ("anu odam" = "that person"). They are cut only when
# they stand alone between pauses or are doubled ("haligi... haligi"), i.e. the speaker hesitates.
VERBAL_FILLERS = frozenset({
    "haligi", "haligina", "anu", "anuv", "anaqa", "anaqangi", "xullas", "xullasi",
    "халиги", "ану", "анув", "анақа", "хуллас",
    "ну", "короче", "типа", "жаңағы", "әлгі", "эээ", "umm", "erm",
})


def find_verbal_fillers(words: list[Word], min_pause: float = 0.18) -> list[int]:
    """Indices of hesitation fillers: isolated by pauses on both sides, or immediately doubled."""
    out: list[int] = []
    for i, w in enumerate(words):
        token = _clean_token(w.text)
        if token not in VERBAL_FILLERS:
            continue
        prev_w = words[i - 1] if i > 0 else None
        next_w = words[i + 1] if i + 1 < len(words) else None
        doubled = next_w is not None and _clean_token(next_w.text) == token
        gap_before = w.start - prev_w.end if prev_w else math.inf
        gap_after = next_w.start - w.end if next_w else math.inf
        if doubled or (gap_before >= min_pause and gap_after >= min_pause):
            out.append(i)
    return out


def is_hallucination(text: str) -> bool:
    return bool(_HALLUCINATION_PATTERNS.search(text))


# ---------------------------------------------------------------------------
# Uzbek Cyrillic -> Latin (Whisper often writes Uzbek in Cyrillic)
# ---------------------------------------------------------------------------

_UZ_MAP = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "ё": "yo", "ж": "j", "з": "z",
    "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p",
    "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "x", "ц": "s", "ч": "ch",
    "ш": "sh", "щ": "sh", "ъ": "'", "ы": "i", "ь": "", "э": "e", "ю": "yu", "я": "ya",
    "ў": "o'", "қ": "q", "ғ": "g'", "ҳ": "h",
}
_VOWELS_CYR = set("аеёиоуэюяўы")


_RU_ONLY = re.compile(r"[ыщ]", re.IGNORECASE)
_UZ_CYR_ONLY = re.compile(r"[ўқғҳ]", re.IGNORECASE)
_KK_ONLY = re.compile(r"[әңөұүһі]", re.IGNORECASE)
_RU_WORDS = frozenset(
    "и в не на что это я мы вы ты он она они как но так есть для меня тебя все всё уже если "
    "только очень вот когда тоже просто там тут здесь можно нужно надо будет было был была".split()
)


def looks_russian(text: str) -> bool:
    """Cyrillic text that is Russian (or Kazakh), not Uzbek written in Cyrillic.

    Used so a Russian phrase inside an Uzbek video is not transliterated into Latin nonsense.
    """
    # Kazakh shares қ and ғ with Uzbek. Its distinctive letters take precedence.
    if _KK_ONLY.search(text):
        return True
    if not re.search(r"[\u0400-\u04FF]", text) or _UZ_CYR_ONLY.search(text):
        return False
    if _RU_ONLY.search(text):
        return True
    tokens = re.findall(r"[\u0400-\u04FF]+", text.lower())
    return sum(1 for t in tokens if t in _RU_WORDS) >= max(1, len(tokens) // 6)


def uz_cyr_to_lat(text: str) -> str:
    if not re.search(r"[\u0400-\u04FF]", text):
        return text
    out: list[str] = []
    prev = ""
    for ch in text:
        low = ch.lower()
        if low == "е":
            lat = "ye" if (not prev or not prev.isalpha() or prev.lower() in _VOWELS_CYR or prev in "ъь") else "e"
        else:
            lat = _UZ_MAP.get(low)
        if lat is None:
            out.append(ch)
        else:
            out.append(lat.capitalize() if ch.isupper() and lat else lat)
        prev = ch
    return "".join(out)


# ---------------------------------------------------------------------------
# Cutting
# ---------------------------------------------------------------------------


def compute_keep_intervals(
    speech_intervals: list[tuple[float, float]],
    total_duration: float,
    profile: CutProfile,
    filler_spans: list[tuple[float, float]] | None = None,
    *, phrasing: list[Word] | None = None,
) -> list[tuple[float, float]]:
    """Timeline intervals to keep.

    * gaps shorter than ``min_silence_to_trim_sec`` are natural pauses -> kept untouched;
    * longer gaps are shortened to ``keep_pause_sec`` (split ~55% after the previous word,
      ~45% before the next one, because word endings decay slower than onsets);
    * gaps that contain a filler sound are always tightened;
    * kept pieces shorter than ``min_segment_sec`` are merged into a neighbour.
    """
    if total_duration <= 0:
        return []
    if not profile.enabled:
        return [(0.0, total_duration)]

    fillers = filler_spans or []
    speech = [(max(0.0, s), min(total_duration, e)) for s, e in speech_intervals]
    speech = subtract_spans(_merge_overlapping(speech), fillers)
    if not speech:
        return [(0.0, total_duration)]

    def gap_has_filler(a: float, b: float) -> bool:
        return any(fs < b and fe > a for fs, fe in fillers)

    keep: list[list[float]] = [[max(0.0, speech[0][0] - profile.lead_in_sec), speech[0][1]]]
    for start, end in speech[1:]:
        prev_end = keep[-1][1]
        gap = start - prev_end
        forced = gap_has_filler(prev_end, start)
        if gap <= profile.min_silence_to_trim_sec and not forced:
            keep[-1][1] = end
            continue
        pause = min(profile.keep_pause_sec, 0.15) if forced else profile.keep_pause_sec
        if phrasing and not forced:
            # Leave more room for questions, breaths and the end of a thought.
            terminal = next((w.text for w in reversed(phrasing) if w.end <= prev_end + .08), "")
            if terminal.endswith(("?", "!", "…")):
                pause = min(gap, pause * 1.45)
            elif terminal.endswith("."):
                pause = min(gap, pause * 1.18)
        if gap <= pause:
            keep[-1][1] = end
            continue
        keep[-1][1] = prev_end + pause * 0.55
        keep.append([start - pause * 0.45, end])
    keep[-1][1] = min(total_duration, keep[-1][1] + profile.tail_out_sec)

    # Merge micro pieces into a *close* neighbour so the viewer never sees a flash frame.
    # A short piece far from both neighbours (e.g. a lone "Yes.") stays as it is.
    near = profile.keep_pause_sec * 2.5
    changed = True
    while changed and len(keep) > 1:
        changed = False
        for i, (s, e) in enumerate(keep):
            if e - s >= profile.min_segment_sec:
                continue
            gap_prev = s - keep[i - 1][1] if i > 0 else math.inf
            gap_next = keep[i + 1][0] - e if i + 1 < len(keep) else math.inf
            if min(gap_prev, gap_next) > near:
                continue
            if gap_next <= gap_prev:
                keep[i + 1][0] = s
            else:
                keep[i - 1][1] = e
            del keep[i]
            changed = True
            break

    return [(round(s, 4), round(e, 4)) for s, e in keep if e - s > 0.02]


def snap_to_frames(
    intervals: list[tuple[float, float]],
    fps: float,
    total_duration: float,
) -> list[tuple[float, float]]:
    """Align cut points with the frame grid so audio and video pieces have equal length."""
    if fps <= 0:
        return intervals
    out: list[tuple[float, float]] = []
    for s, e in intervals:
        ss = round(s * fps) / fps
        ee = min(total_duration, round(e * fps) / fps)
        if out and ss < out[-1][1]:
            ss = out[-1][1]
        if ee - ss >= 1.0 / fps:
            out.append((ss, ee))
    return out


def plan_pieces(
    keep_intervals: list[tuple[float, float]],
    words: list[Word],
    *,
    zoom: bool,
    fps: float,
    min_shot_sec: float = 2.4,
    emphasis: set[str] | None = None,
) -> list[Piece]:
    """Turn keep intervals into render pieces.

    With ``zoom`` on, the frame alternates between normal and punched-in framing on every
    cut and additionally on sentence boundaries inside long takes, which hides jump cuts
    and keeps talking-head videos lively.
    """
    pieces: list[Piece] = []
    zoomed = False
    for idx, (start, end) in enumerate(keep_intervals):
        is_cut_before = idx > 0
        is_cut_after = idx < len(keep_intervals) - 1
        if not zoom:
            pieces.append(Piece(start, end, False, is_cut_before, is_cut_after))
            continue

        if is_cut_before:
            zoomed = not zoomed
        # Candidate split points: between sentences (or longer breaths) inside this interval.
        splits: list[float] = []
        last = start
        for a, b in zip(words, words[1:]):
            if not (start + 0.2 < a.end and b.start < end - 0.2):
                continue
            boundary = (a.end + b.start) / 2.0
            sentence_end = a.text.rstrip().endswith((".", "!", "?", "…"))
            breath = b.start - a.end > 0.22
            key_word = b.stressed or emphasis_index([b.text], emphasis) is not None
            if ((sentence_end or key_word) and boundary - last >= min_shot_sec) or (
                breath and boundary - last >= min_shot_sec * 1.6
            ):
                if end - boundary >= 1.2:
                    snapped = round(boundary * fps) / fps if fps > 0 else boundary
                    if last < snapped < end:
                        splits.append(snapped)
                        last = snapped
        bounds = [start, *splits, end]
        for j in range(len(bounds) - 1):
            if j > 0:
                zoomed = not zoomed
            opening = [w for w in words if bounds[j] <= w.start < bounds[j] + .6]
            if j and (any(w.stressed for w in opening)
                      or emphasis_index([w.text for w in opening], emphasis) is not None):
                zoomed = True
            pieces.append(
                Piece(
                    bounds[j],
                    bounds[j + 1],
                    zoomed,
                    fade_in=is_cut_before and j == 0,
                    fade_out=is_cut_after and j == len(bounds) - 2,
                )
            )
    return pieces


DRIFT_SEC = 9.0  # the slow camera goes in for this long, then out again


def peak_zoom(piece: Piece) -> float:
    """The closest the picture gets inside a piece."""
    if piece.move is None:
        return ZOOM_FACTOR if piece.zoom else 1.0
    return 1.0 + piece.move[0] if len(piece.move) == 2 else max(piece.move[:3])


def still(piece: Piece) -> Piece:
    return replace(piece, zoom=False, move=None)


def plan_camera(pieces: list[Piece], camera: Camera | None) -> list[Piece]:
    """Give every piece its camera move.

    Lively looks: each shot creeps closer, shots alternate between the whole frame and a closer
    one. Calm looks: one slow move over the whole video that real cuts don't interrupt. Faces
    that already fill the frame get a smaller move; letterboxed pictures stay still.
    """
    out: list[Piece] = []
    clock, last = 0.0, 1.0
    for i, p in enumerate(pieces):
        dur = p.end - p.start
        if camera is None or p.contain or p.matte:
            out.append(still(p))
            clock, last = clock + dur, 1.0
            continue
        share = camera.push * (0.6 if p.near else 1.0)
        if not camera.tight:
            out.append(replace(p, zoom=False, move=(round(share, 4), round(clock, 4))))
        else:
            first = 1.0 + (camera.tight if p.zoom else 0.0)
            # The same calm speed in short and long shots: the whole share takes about 4 seconds.
            final = first + share * min(1.0, dur / 4.0)
            came = last if i and not p.fade_in and abs(last - first) > 0.02 else first
            out.append(replace(p, move=(round(came, 4), round(first, 4), round(final, 4), camera.ramp)))
            last = final
        clock += dur
    return out


def remap_timestamp(t: float, keep_intervals: list[tuple[float, float]]) -> float:
    """Map an original-timeline timestamp `t` into the trimmed-timeline coordinate."""
    elapsed = 0.0
    for start, end in keep_intervals:
        if t <= start:
            return elapsed
        if t <= end:
            return elapsed + (t - start)
        elapsed += end - start
    return elapsed


def remap_words(words: list[Word], keep_intervals: list[tuple[float, float]]) -> list[Word]:
    """Move words onto the edited timeline; words whose centre was cut out are dropped."""
    out: list[Word] = []
    for w in words:
        mid = (w.start + w.end) / 2.0
        host = next(((s, e) for s, e in keep_intervals if s <= mid <= e), None)
        if host is None:
            continue
        s = remap_timestamp(max(w.start, host[0]), keep_intervals)
        e = remap_timestamp(min(w.end, host[1]), keep_intervals)
        if e > s:
            out.append(replace(w, start=s, end=e))
    return out


def separate_word_times(words: list[Word]) -> list[Word]:
    """Some speech providers give several words a single time or the same onset."""
    result: list[Word] = []
    i = 0
    while i < len(words):
        j = i + 1
        while j < len(words) and words[j].start == words[i].start:
            j += 1
        if j == i + 1 and len(words[i].text.split()) == 1:
            result.append(words[i])
        else:
            text = " ".join(w.text for w in words[i:j])
            end = max(w.end for w in words[i:j])
            if j < len(words):
                end = min(end, words[j].start)
            result.extend(spread_words(text, words[i].start, end))
        i = j
    return result


def remap_cues(cues: list[SubtitleCue], keep_intervals: list[tuple[float, float]]) -> list[SubtitleCue]:
    """Remap whole cues onto the trimmed timeline (used only when no word timing exists)."""
    remapped: list[SubtitleCue] = []
    for cue in cues:
        new_start = remap_timestamp(cue.start, keep_intervals)
        new_end = remap_timestamp(cue.end, keep_intervals)
        if new_end - new_start >= 0.12 and cue.text.strip():
            remapped.append(SubtitleCue(start=new_start, end=new_end, text=cue.text.strip()))
    return remapped


# ---------------------------------------------------------------------------
# Captions
# ---------------------------------------------------------------------------


# Keep connected speech together across both line breaks and caption changes.
_BIND_RIGHT = frozenset("""
va yoki lekin chunki hamda agar ammo har eng bir juda emasmi
и а но или в на с к по от за для из до о у не ни это очень
және бірақ егер өйткені мен де ең өте әр
the a an of to and or but for with on at in from by if not no very
""".split())
_BIND_LEFT = frozenset("bilan uchun haqida kabi emas orqali keyin ham uchun үшін туралы бірге емес кейін ғана".split())
_UNITS = frozenset("""
ming million mln milliard som foiz yil ta kun soat daqiqa soniya dollar dona oy
тысяч тысячи миллионов млн рублей рубля тенге процентов минут минуты дней года лет часов
мың теңге пайыз жыл күн сағат минут секунд
million thousand billion percent dollars minutes days years hours seconds kg km kg кг км usd uzs kzt rub
""".split())


def _break_cost(left: str, right: str) -> float:
    """High cost means a break between these two words is hard to read."""
    if left.endswith((",", ";", ":", "—")):
        return -1.3
    a, b = _clean_token(left), _clean_token(right)
    if ((any(c.isdigit() for c in left) and (b in _UNITS or b.isdigit() or right in "%$€₽₸"))
            or (a in _UNITS and b in _UNITS) or (left in ("$", "€", "₽", "₸") and b.isdigit())):
        return 12.
    if a in _BIND_RIGHT or b in _BIND_LEFT:
        return 3.
    return 0.


def _phrase_groups(words: list[Word], style: CaptionStyle) -> list[list[Word]]:
    """Choose a sequence of breaks globally within each sentence, avoiding orphan words."""
    n = len(words)
    costs = [0.] * (n + 1)
    stops = [0] * n
    for i in range(n - 1, -1, -1):
        costs[i] = math.inf
        chars = 0
        for j in range(i, min(i + style.max_words, n)):
            chars += len(words[j].text) + int(j > i)
            if j > i and chars > style.max_chars_per_line * style.max_lines:
                break
            hard = (j + 1 == n or words[j].text.endswith((".", "!", "?", "…"))
                    or words[j + 1].start - words[j].end > .6)
            score = costs[j + 1] + 4. + (1. - (j + 1 - i) / style.max_words) ** 2
            if j == i and style.max_words > 1:
                score += 2.
            if not hard:
                score += _break_cost(words[j].text, words[j + 1].text)
                score -= min(1., (words[j + 1].start - words[j].end) * 3.)
            if score <= costs[i]:
                costs[i], stops[i] = score, j + 1
            if hard:
                break
    groups = []
    i = 0
    while i < n:
        groups.append(words[i:stops[i]])
        i = stops[i]
    return groups


def speech_accents(words: list[Word], env: Any) -> list[Word]:
    """Mark sustained loud syllables relative to nearby speech, ignoring transient spikes."""
    import numpy as np

    levels = []
    for w in words:
        section = env[max(0, round(w.start / ENERGY_HOP_SEC)):round(w.end / ENERGY_HOP_SEC)]
        levels.append(float(np.percentile(section, 70)) if len(section) >= 6 else -90.)
    marked = []
    for i, (w, level) in enumerate(zip(words, levels)):
        nearby = [v for v in levels[max(0, i - 5):i + 6] if v > -60.]
        accent = (len(nearby) >= 3 and level > _median(nearby) + 4. and level >= -42.
                  and _clean_token(w.text) not in _BIND_RIGHT)
        marked.append(replace(w, stressed=accent))
    return marked


def _split_lines(tokens: list[str], max_chars: int, max_lines: int, *,
                 font: str = "Montserrat Black", size: float = 70, room: float = 800) -> list[list[int]]:
    """Balance actual glyph widths. Avoid dangling prepositions and split quantities."""
    def width(items: list[str]) -> float:
        return text_width_px(" ".join(items), size, font=font)

    n = len(tokens)
    if n <= 1 or max_lines <= 1 or (len(" ".join(tokens)) <= max_chars and width(tokens) <= room):
        return [list(range(n))]

    def penalty(i: int) -> float:
        a, b = width(tokens[:i]), width(tokens[i:])
        return (max(a, b) + abs(a - b) * .15 + max(0., max(a, b) - room) * 4
                + size * .85 * _break_cost(tokens[i - 1], tokens[i]))

    cut = min(range(1, n), key=penalty)
    return [list(range(cut)), list(range(cut, n))]


CAPTION_LEAD_SEC = 0.05


def build_cues(words: list[Word], style: CaptionStyle, total_duration: float) -> list[SubtitleCue]:
    """Group timed words into readable caption cues."""
    if not words:
        return []
    # Keep the next onset authoritative even if a recognizer overran a word ending.
    words = separate_word_times(sorted((w for w in words if w.start < total_duration and w.end > w.start),
                                       key=lambda w: w.start))
    words = [replace(w, start=max(0.0, w.start), end=min(w.end, stop))
             for w, stop in zip(words, [x.start for x in words[1:]] + [total_duration])
             if min(w.end, stop) > max(0.0, w.start)]
    groups = _phrase_groups(words, style)

    # Show each caption a moment before its first word is heard: the eye needs a few frames
    # to land on new text, so captions that start exactly on the sound feel late.
    starts: list[float] = []
    for i, g in enumerate(groups):
        floor = groups[i - 1][-1].end if i > 0 else 0.0
        starts.append(max(floor, g[0].start - CAPTION_LEAD_SEC))

    cues: list[SubtitleCue] = []
    for i, g in enumerate(groups):
        start = starts[i]
        end = g[-1].end
        next_start = starts[i + 1] if i + 1 < len(groups) else total_duration
        hold = 0.5 if style.mode == "word" else 0.35
        if next_start - end <= hold:
            end = next_start  # no flicker between consecutive captions
        else:
            end = min(next_start, end + 0.25)
        end = max(end, min(next_start, start + 0.3))
        cues.append(SubtitleCue(start=start, end=end, text=" ".join(w.text for w in g), words=tuple(g)))
    return cues


def _format_ass_time(seconds: float) -> str:
    cs_total = int(round(max(0.0, seconds) * 100))
    hours, rem = divmod(cs_total, 360000)
    minutes, rem = divmod(rem, 6000)
    secs, centis = divmod(rem, 100)
    return f"{hours}:{minutes:02d}:{secs:02d}.{centis:02d}"


def _format_srt_time(seconds: float) -> str:
    ms_total = int(round(max(0.0, seconds) * 1000))
    hours, rem = divmod(ms_total, 3600000)
    minutes, rem = divmod(rem, 60000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def _escape_ass_text(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}").replace("\n", "\\N")


@dataclass(frozen=True)
class CaptionLayout:
    """Where captions and the hook title go, clear of the Reels / TikTok / Shorts buttons.

    In a 9:16 frame the apps cover about the top 12-15% (account name, tabs), the bottom
    25-35% (description, music, progress) and ~120 px on the right (like, comment, share), so
    professional edits keep text in the lower-middle and centred. Posts (4:5, 1:1) have no
    overlay on the picture and only need ordinary margins.
    """

    side: int  # left/right margin
    anchor_y: float  # bottom edge of the caption block, or its top edge when `from_top`
    from_top: bool
    title_top: float  # top edge of the hook title


def caption_layout(position: str, width: int, height: int) -> CaptionLayout:
    tall = height >= width * 1.6
    side = round(width * (0.11 if tall else 0.065))
    title_top = height * (0.14 if tall else 0.065)
    if position == "top":
        return CaptionLayout(side, height * (0.20 if tall else 0.09), True, title_top)
    if position == "middle":
        return CaptionLayout(side, height * 0.62, False, title_top)
    return CaptionLayout(side, height * (0.70 if tall else 0.88), False, title_top)


def _caption_alignment(position: str, height: int, width: int = 1080) -> tuple[int, int]:
    """(ASS alignment, MarginV) equivalent of :func:`caption_layout` (kept for callers)."""
    lay = caption_layout(position, width, height)
    if lay.from_top:
        return 8, int(lay.anchor_y)
    return 2, int(height - lay.anchor_y)


BOLD_FAMILIES = ("Editor Serif", "Onest", "Oswald", "Inter Display")
TITLE_FONT = "Montserrat Black"
TITLE_FONT_SIZE = 70
TITLE_BOX_COLOR = "&H00FFFFFF"
TITLE_TEXT_COLOR = "&H00111111"
# Kept for callers of the old layout; captions now use caption_layout().
CAPTION_SIDE_MARGIN = 60
TITLE_SIDE_MARGIN = 80


def _line_step(style_font: str, size: float, uppercase: bool, leading: float = 0.0) -> float:
    """Distance between the centres of two caption lines (tight, like edited Reels)."""
    if leading > 0:
        return size * leading
    return cap_height_px(size, style_font) * (1.85 if uppercase else 2.2)


def _line_centres(n: int, size: float, style: CaptionStyle, lay: CaptionLayout) -> list[float]:
    step = _line_step(style.font_name, size, style.uppercase, style.leading)
    cap = cap_height_px(size, style.font_name)
    if lay.from_top:
        first = lay.anchor_y + cap / 2
        return [first + i * step for i in range(n)]
    last = lay.anchor_y - cap / 2
    return [last - (n - 1 - i) * step for i in range(n)]


def rounded_rect(w: float, h: float, r: float) -> str:
    """ASS drawing (\\p1) of a w x h rectangle with rounded corners."""
    w, h = round(max(w, 1.0)), round(max(h, 1.0))
    r = round(max(0.0, min(r, w / 2, h / 2)))
    if r == 0:
        return f"m 0 0 l {w} 0 l {w} {h} l 0 {h}"
    return (
        f"m {r} 0 l {w - r} 0 b {w} 0 {w} 0 {w} {r} l {w} {h - r} b {w} {h} {w} {h} {w - r} {h} "
        f"l {r} {h} b 0 {h} 0 {h} 0 {h - r} l 0 {r} b 0 0 0 0 {r} 0"
    )


def _box_event(start: float, end: float, cx: float, cy: float, w: float, h: float, r: float,
               color: str, *, layer: int, extra: str = "", rise_ms: int = 0) -> str:
    """A filled rounded box centred on (cx, cy)."""
    alpha = color[2:4] if len(color) == 10 else "00"
    position = (f"\\move({cx:.0f},{cy + 14:.0f},{cx:.0f},{cy:.0f},0,{rise_ms})" if rise_ms
                else f"\\pos({cx:.0f},{cy:.0f})")
    tags = f"{{\\an5{position}\\bord0\\shad0\\1c{_ass_color_tag(color)}\\1a&H{alpha}&{extra}\\p1}}"
    return _dialogue(start, end, tags + rounded_rect(w, h, r) + "{\\p0}", style="Box", layer=layer)


def _ass_header(style: CaptionStyle, width: int, height: int, position: str) -> str:
    align, margin_v = _caption_alignment(position, height, width)
    bold = -1 if style.bold else 0
    fmt = (
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
    )
    m = caption_layout(position, width, height).side
    caption = (
        f"Style: Default,{style.font_name},{style.font_size},{style.primary_color},&H000000FF,"
        f"{style.outline_color},{style.back_color},{bold},0,0,0,100,100,0,0,"
        f"{style.border_style},{style.outline_width},{style.shadow_depth},{align},{m},{m},{margin_v},1\n"
    )
    title = (
        f"Style: Title,{TITLE_FONT},{TITLE_FONT_SIZE},{TITLE_TEXT_COLOR},&H000000FF,&H00000000,&H00000000,"
        f"0,0,0,0,100,100,0,0,1,0,0,5,{m},{m},0,1\n"
    )
    box = "Style: Box,Arial,20,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1\n"
    return (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {width}\n"
        f"PlayResY: {height}\n"
        "WrapStyle: 2\n"
        "ScaledBorderAndShadow: yes\n"
        "YCbCr Matrix: TV.709\n\n"
        "[V4+ Styles]\n" + fmt + caption + title + box + "\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )


def _dialogue(start: float, end: float, text: str, style: str = "Default", layer: int = 0) -> str:
    return f"Dialogue: {layer},{_format_ass_time(start)},{_format_ass_time(end)},{style},,0,0,0,,{text}\n"


def _ass_color_tag(color: str) -> str:
    # Style colours are &HAABBGGRR; inline \1c wants &HBBGGRR&.
    return "&H" + color[-6:] + "&"


def _ass_alpha(color: str) -> str:
    return "&H" + (color[2:4] if len(color) == 10 else "00") + "&"


def _render_words(tokens: list[str], lines: list[list[int]], active: int | None, style: CaptionStyle) -> str:
    """All lines in one event (\\N between them); the active word in the highlight colour."""
    return "\\N".join(_render_line(tokens, line, active, style) for line in lines)


def _render_line(tokens: list[str], line: list[int], active: int | None, style: CaptionStyle,
                 reset: str = "") -> str:
    hi = _ass_color_tag(style.highlight_color)
    base = _ass_color_tag(style.primary_color)
    parts: list[str] = []
    for idx in line:
        tok = _escape_ass_text(tokens[idx])
        if active is not None and idx == active:
            if style.active == "pill":
                # Dark letters on the pill: no outline or shadow around them.
                parts.append(f"{{\\1c{_ass_color_tag(style.pill_text_color)}\\3a&HFF&\\4a&HFF&}}{tok}"
                             f"{{\\r{reset}}}")
            elif style.active in ("color", "keyword"):
                parts.append(f"{{\\1c{hi}}}{tok}{{\\1c{base}}}")
            else:
                parts.append(tok)
        else:
            parts.append(tok)
    return _word_gap(style).join(parts)


def _word_gap(style: CaptionStyle) -> str:
    """Two spaces where a box sits behind one word, so that it never touches its neighbours."""
    return "  " if style.active == "pill" else " "


def _word_box(tokens: list[str], line: list[int], idx: int, size: float, font: str, cx: float,
              gap: str = " ") -> tuple[float, float]:
    """(centre x, width) of word `idx` on a centred line."""
    words = [tokens[i] for i in line]
    k = line.index(idx)
    line_w = text_width_px(gap.join(words), size, font=font)
    before = text_width_px(gap.join(words[:k]) + gap, size, font=font) if k else 0.0
    word_w = text_width_px(words[k], size, font=font)
    x0 = cx - line_w / 2 + before
    return x0 + word_w / 2, word_w


def _highlight_spans(cue: SubtitleCue, words: list[Word]) -> list[tuple[float, float, int | None]]:
    """The phrase can stay on screen between words, but the accent must go out."""
    spans: list[tuple[float, float, int | None]] = []
    cursor = cue.start
    for i, word in enumerate(words):
        start = max(cursor, word.start)
        stop = min(cue.end, word.end, words[i + 1].start if i + 1 < len(words) else cue.end)
        if stop <= start:
            continue
        if cursor < start:
            spans.append((cursor, start, None))
        spans.append((start, stop, i))
        cursor = stop
    if cursor < cue.end:
        spans.append((cursor, cue.end, None))
    # ASS stores centiseconds. Never leave two competing events at the same time.
    return [(s, e, k) for s, e, k in spans if round(s * 100) < round(e * 100)]


class KeyWords(NamedTuple):
    """The big part of a caption: word indices [first, last) and whether it was really stressed."""
    first: int
    last: int
    strong: bool


def key_rows(cues: list[SubtitleCue], style: CaptionStyle, emphasis: set[str] | None) -> list[KeyWords | None]:
    """Which words are set big, caption by caption.

    Strong picks: a number (with its unit), a word the AI chose, a word the speaker leaned on.
    Without one the longest word may take the place, but never next to another big caption: when
    everything is large, nothing is.
    """
    out: list[KeyWords | None] = []
    for cue in cues:
        words = list(cue.words) or [Word(cue.start, cue.end, cue.text)]
        tokens = [w.text.strip() for w in words]
        k = emphasis_index(tokens, emphasis)
        if k is None:
            k = emphasis_index(tokens, None)
        if k is None:
            k = next((i for i, w in enumerate(words) if w.stressed and len(_clean_token(w.text)) > 3), None)
        strong = k is not None
        if k is None:
            k = max(range(len(tokens)), key=lambda i: len(_clean_token(tokens[i])))
            tired = (out and out[-1] is not None) or _clean_token(tokens[k]) in _BIND_RIGHT
            if tired or len(_clean_token(tokens[k])) < 5 or len(tokens) < 2:
                out.append(None)
                continue
        elif len(out) >= 2 and out[-1] is not None and out[-2] is not None and not any(c.isdigit() for c in tokens[k]):
            out.append(None)  # a rest after two big ones
            continue
        last = k + 1
        if any(c.isdigit() for c in tokens[k]) and last < len(tokens) and len(tokens[k] + tokens[last]) <= 11 and (
                _clean_token(tokens[last]) in _UNITS or tokens[last][:1] in "%$€₽₸"):
            last += 1
        out.append(KeyWords(k, last, strong))
    return out


class _Row(NamedTuple):
    """One line of a caption with a big key word."""
    words: list[int]
    font: str
    size: int
    cap: float
    key: bool


def _key_text(token: str) -> str:
    """A comma or a full stop is only dirt next to letters this big."""
    return token.rstrip(",.:;") or token


_DEEP = frozenset("gjpqyQ,;дзруфцщДЦЩҒғҚқҢңҰұҮүҲҳӨ")


def _stack_rows(tokens: list[str], key: KeyWords, style: CaptionStyle, size: float, room: float,
                small_font: str, key_font: str) -> list[_Row]:
    """Small words above and below, the key word between them on a row of its own."""
    cap = cap_height_px(size, small_font)
    rows = []
    for ids, is_key in ((range(0, key.first), False), (range(key.first, key.last), True),
                        (range(key.last, len(tokens)), False)):
        if not len(ids):
            continue
        font = key_font if is_key else small_font
        nominal = round(cap * (style.key_scale if is_key else 1.0) / cap_height_px(1, font))
        fitted = fit_font_size([" ".join(_key_text(tokens[i]) if is_key else tokens[i] for i in ids)], nominal, room, outline=style.outline_width,
                               min_scale=.01, font=font)
        rows.append(_Row(list(ids), font, fitted, cap_height_px(fitted, font), is_key))
    return rows


def _stack_centres(rows: list[_Row], tokens: list[str]) -> list[float]:
    """Centre of each row's capitals, from 0 at the top of the first ones. The gaps look even to
    the eye because they allow for letters that hang below the line."""
    centres, y = [], 0.0
    for i, row in enumerate(rows):
        if i:
            above = rows[i - 1]
            hangs = any(c in _DEEP for j in above.words for c in tokens[j])
            y += above.cap * (.42 if hangs else .16) + row.cap * .18 + min(above.cap, row.cap) * .30
        centres.append(y + row.cap / 2)
        y += row.cap
    return centres


def write_ass_subtitles(
    cues: list[SubtitleCue],
    style: CaptionStyle,
    path: Path,
    *,
    width: int = 1080,
    height: int = 1920,
    position: str = "bottom",
    title: str | None = None,
    title_duration: float = 3.2,
    avoid: list[FaceZone] | None = None,
    emphasis: set[str] | None = None,
    bright: list[tuple[float, float]] | None = None,
) -> list[tuple[float, float]]:
    """Return the intervals where text had to sit near the face (a close-up with no clear place).

    Write an ASS file: karaoke word highlight (colour or pill), single-word pop, or phrases.

    `avoid`: where the speaker's face is (see `face_zones`); captions move off it.
    Speech timing controls word highlighting.

    Every caption line is its own event placed at an exact point (``\\an5\\pos``): lines get
    tight, even spacing, and boxes drawn behind a word or a line land exactly under it.
    Layers: 0 boxes, 1 captions, 2 title boxes, 3 title text.
    """
    def display_text(text: str) -> str:
        return re.sub(r"(?i)([og])['‘ʼ`ʻ](?=[a-z])", r"\1‘", text)

    if title:
        title = display_text(title)
    family = supported_font(style.font_name, display_text(" ".join(c.text for c in cues)))
    if family != style.font_name:
        cap = cap_height_px(style.font_size, style.font_name)
        style = replace(style, font_name=family, font_size=round(cap / cap_height_px(1, family)),
                        bold=True, leading=0.)
    occupied = list(avoid or ())
    pictures = [zone for zone in occupied if isinstance(zone, _PictureZone)]
    conflicts: list[tuple[float, float]] = []
    previous = None
    out = [_ass_header(style, width, height, position)]
    lay = caption_layout(position, width, height)
    cx = width / 2
    room = width - 2 * lay.side
    blur = f"\\blur{style.blur:g}" if style.blur > 0 else ""
    tall = height >= width * 1.6
    safe_lo = height * (0.15 if tall else 0.06)
    safe_hi = height * (0.745 if tall else 0.93)
    picture_inset = height * (.105 if tall else .032)
    title_end = min(title_duration, 3.2) if title and title_duration > 0 else (3.2 if title else 0.0)
    keys = key_rows(cues, style, emphasis) if style.key_scale > 1 else [None] * len(cues)
    key_family = supported_font(style.key_font, display_text(" ".join(c.text for c in cues))) if style.key_font else ""
    key_family = key_family or style.font_name
    # Captions of these looks differ in height, so they share a middle line: the eye stays put.
    half = cap_height_px(style.font_size, style.font_name) * (style.key_scale * .5 + 1.15)
    stack_middle = lay.anchor_y + (half if lay.from_top else -half)

    def fmt_token(t: str) -> str:
        t = display_text(t)
        return t.upper() if style.uppercase else t

    def place(y: float, rise_ms: int) -> str:
        if style.rise and rise_ms:
            return f"\\an5\\move({cx:.0f},{y + 14:.0f},{cx:.0f},{y:.0f},0,{rise_ms})"
        return f"\\an5\\pos({cx:.0f},{y:.0f})"

    if style.mode != "none":
        for cue, key in zip(cues, keys):
            words = list(cue.words) or [Word(cue.start, cue.end, cue.text)]
            tokens = [fmt_token(w.text.strip()) for w in words]
            accent = next((i for i, word in enumerate(words) if word.stressed), None)
            expressive = accent is not None or cue.text.endswith(("!", "?"))
            adaptive = style.adaptive and style.key in PRO_STYLES
            quick = len(words) / max(.1, cue.end - cue.start) > 3.25
            # The same entrance applies to the text and its backing shape.
            entrance_ms = 180
            fade = style.fade_ms
            pop_from, pop_ms = 80, 110
            if adaptive:
                entrance_ms = 90 if quick else (120 if expressive or style.key == "business" else 175)
                fade = round(fade * (.55 if quick else .75 if expressive else 1.))
                pop_from = (76 if expressive else 89) if style.key == "viral" else (84 if expressive else 93)
                pop_ms = 75 if quick else (100 if style.key == "viral" else 135)
            lines = _split_lines(tokens, style.max_chars_per_line, style.max_lines,
                                 font=style.font_name, size=style.font_size, room=room - 40)
            line_texts = [_word_gap(style).join(tokens[i] for i in line) for line in lines]
            # libass never wraps here (WrapStyle 2): shrink a line that would run off the frame.
            pad_x = style.font_size * 0.24 if (style.line_box or style.active == "pill") else 0.0
            base = round(style.font_size * _length_scale(line_texts, style))
            if style.key in PRO_STYLES and len(tokens) <= 2 and any(c.isdigit() for c in cue.text):
                base = round(base * 1.10)
            size = fit_font_size(line_texts, base, room * .97 - 2 * pad_x, min_scale=.01,
                                 outline=style.outline_width, font=style.font_name)
            # A centred picture has symmetric text lanes. Keep all lines (including
            # animated boxes) in the chosen lane for the entire cue.
            picture = next((p for p in pictures if p.start < cue.end and p.end > cue.start), None)
            lo, hi = safe_lo, safe_hi
            max_block = height * (.155 if tall else .26) - 16
            if picture:
                if position == "top":
                    lo, hi = picture_inset, picture.top - 14
                else:
                    lo, hi = picture.bottom + 14, height - picture_inset
                max_block = hi - lo - 2
            step = _line_step(style.font_name, 1, style.uppercase, style.leading)
            needed = (len(lines) - 1) * step + cap_height_px(1, style.font_name) + .7
            size = min(size, int((max_block - 14 * style.rise) / needed))
            size = max(1, size)

            def measure(sz: int) -> tuple[list[float], float, float, float]:
                centres = _line_centres(len(lines), sz, style, lay)
                cap_px = cap_height_px(sz, style.font_name)
                margin = max(sz * .35, 18)
                top_px = centres[0] - cap_px / 2 - margin
                return centres, cap_px, top_px, centres[-1] + cap_px / 2 + margin + (14 if style.rise else 0) - top_px

            # A close-up leaves no clear strip near the usual place: try a little smaller,
            # then a little lower (the chest), then anywhere clear, and only then sit low
            # over the chin. Never shrink the picture.
            low = hi if picture else max(hi, height * (.80 if tall else .94))
            near = not picture and position == "bottom"
            dest = None
            close_up = False
            stack: list[_Row] = []
            def stacked(scale: float) -> tuple[list[_Row], list[float], float]:
                """Rows, their centres below the block's top, and the block's height."""
                rows = _stack_rows(tokens, key, style, style.font_size * scale, room * .97, style.font_name, key_family)
                margin = max(rows[-1].cap * .5, 18)
                centres = [margin + c for c in _stack_centres(rows, tokens)]
                return rows, centres, centres[-1] + rows[-1].cap / 2 + margin + (14 if style.rise else 0)

            if key is not None and not picture and style.mode != "word":
                # The lowest part of a face zone is spare room under the chin: big rows may use it
                # before they give up their size.
                necks = [z if isinstance(z, _PictureZone) else (z[0], z[1], z[2], z[3] - .16 * (z[3] - z[2]))
                         for z in avoid or ()]
                for zones, limit, scale in ((avoid, hi, 1.), (avoid, hi, .86), (avoid, low, 1.), (avoid, low, .86),
                                            (necks, low, 1.), (necks, low, .86), (necks, low, .76)):
                    rows, centres, block = stacked(scale)
                    if block > height * (.20 if tall else .30):
                        continue
                    wanted = stack_middle - block / 2
                    dest = _free_top(wanted, block, cue.start, cue.end, zones or [],
                                     max(lo, wanted - height * .12) if near else lo, limit,
                                     previous[2] - block / 2 if previous and cue.start - previous[0] < .8 else None)
                    if dest is not None:
                        stack = rows
                        ys = [dest + c for c in centres]
                        break
            for nearby, limit, scale in () if stack else ((near, hi, 1.), (near, hi, .86), (near, low, 1.), (near, low, .86),
                                         (False, hi, 1.), (False, hi, .86), (False, low, .74)):
                if not nearby and near and key is not None and style.mode != "word":
                    # The face fills the frame. The look keeps its big word, low over the chin.
                    rows, centres, block = stacked(.86)
                    if block <= height * (.20 if tall else .30):
                        stack, close_up = rows, True
                        dest = max(lo, low - block)
                        ys = [dest + c for c in centres]
                        conflicts.append((cue.start, cue.end))
                        break
                sz = max(1, round(size * scale))
                ys, cap, top, block = measure(sz)
                last = None
                if previous and cue.start - previous[0] < .8:
                    last = previous[2] - block / 2 if style.key_scale > 1 else previous[1] - block
                if picture:
                    top_target = hi - block if position == "top" else lo
                    last = None
                elif style.key_scale > 1 and style.mode != "word":
                    top_target = stack_middle - block / 2
                else:
                    top_target = top
                floor = max(lo, top_target - height * .12) if nearby else lo
                dest = _free_top(top_target, block, cue.start, cue.end, avoid or [], floor, limit, last)
                if dest is not None:
                    break
            if dest is None:
                close_up = True
                dest = max(lo, low - block)
                conflicts.append((cue.start, cue.end))
            if stack:
                size = style.font_size
            else:
                size = sz
                ys = [y + dest - top for y in ys]
            fs = f"\\fs{size}" if size != style.font_size else ""
            high_key = close_up or any(a < cue.end and b > cue.start for a, b in (bright or ()))
            contrast = ""
            if high_key and not style.line_box:
                contrast = f"\\3a&H10&\\bord{max(4., style.outline_width):g}\\shad3"
            reset = fs + blur + contrast
            previous = (cue.end, dest + block, dest + block / 2)
            if title and cue.start < title_end:
                occupied.append((cue.start, cue.end, dest, dest + block))
            if stack or style.reveal or (style.key_scale > 1 and style.mode == "word"):
                out += _revealed_rows(cue, words, tokens, stack or [
                    _Row(line, style.font_name, size, cap, False) for line in lines], ys, cx, style, key,
                    blur + contrast, entrance_ms, fade)
                continue

            if style.active in ("none", "keyword"):
                idx = None
                if style.active == "keyword":
                    idx = emphasis_index(tokens, emphasis)
                    if idx is None:
                        idx = emphasis_index(tokens, None)
                    if idx is None and accent is not None:
                        idx = accent
                    if idx is None and len(tokens) >= 2:
                        idx = max(range(len(tokens)), key=lambda i: len(_clean_token(tokens[i])))
                spans = [(cue.start, cue.end, idx)]
            else:
                spans = _highlight_spans(cue, words)
            for n, (start, end, active) in enumerate(spans):
                # Animate the phrase once. Redrawing the active word must not restart it.
                ms = round((end - start) * 1000)
                entrance = min(entrance_ms, ms) if n == 0 else 0
                fade_in = min(fade, ms // 3) if n == 0 else 0
                fade_out = min(fade, ms // 3) if n == len(spans) - 1 else 0
                transition = f"\\fad({fade_in},{fade_out})" if fade_in or fade_out else ""
                if entrance and style.pop_animation:
                    transition += f"\\fscx{pop_from}\\fscy{pop_from}\\t(0,{min(pop_ms, ms)},\\fscx100\\fscy100)"
                for li, line in enumerate(lines):
                    tags = "{" + place(ys[li], entrance) + reset + transition + "}"
                    body = _render_line(tokens, line, active, style, reset)
                    out.append(_dialogue(start, end, tags + body, layer=1))
                    if style.active == "pill" and active is not None and active in line:
                        px, ww = _word_box(tokens, line, active, size, style.font_name, cx, _word_gap(style))
                        out.append(_box_event(
                            start, end, px, ys[li] - size * 0.02, ww + 2 * size * 0.2,
                            cap + 2 * size * 0.19, size * 0.18, style.highlight_color, layer=0,
                            extra=transition,
                            rise_ms=entrance if style.rise else 0,
                        ))
            if style.line_box:
                for li, y in enumerate(ys):
                    lw = text_width_px(line_texts[li], size, font=style.font_name)
                    step = _line_step(style.font_name, size, style.uppercase, style.leading)
                    ms = round((cue.end - cue.start) * 1000)
                    fade_ms = min(fade, ms // 3)
                    box_fx = f"\\fad({fade_ms},{fade_ms})" if fade_ms else ""
                    if style.pop_animation:
                        box_fx += f"\\fscx{pop_from}\\fscy{pop_from}\\t(0,{min(pop_ms, ms)},\\fscx100\\fscy100)"
                    out.append(_box_event(cue.start, cue.end, cx, y + size * 0.04, lw + 2 * pad_x,
                                          step * 0.98, size * 0.22, style.back_color, layer=0, extra=box_fx,
                                          rise_ms=min(entrance_ms, ms) if style.rise else 0))

    if title:
        if any(p.start < title_end for p in pictures):
            lay = replace(lay, title_top=picture_inset)
            safe_hi = height - picture_inset
        # In a close-up the hook may cover the forehead and hair, never the eyes or below.
        captions_only = occupied[len(avoid or ()):] + [
            (z[0], z[1], z[2] + .3 * (z[3] - z[2]), z[3]) for z in (avoid or ()) if not isinstance(z, _PictureZone)
        ] + [z for z in (avoid or ()) if isinstance(z, _PictureZone)]
        events, near_face = _title_events(title, width, lay, title_end, style, occupied, safe_hi, captions_only,
                                          emphasis)
        out += events
        if near_face:
            conflicts.append((0., title_end))
    path.write_text("".join(out), encoding="utf-8")
    return conflicts


def _title_events(title: str, width: int, lay: CaptionLayout, duration: float, style: CaptionStyle,
                  occupied: list[FaceZone], safe_hi: float,
                  captions: list[FaceZone] | None = None,
                  emphasis: set[str] | None = None) -> tuple[list[str], bool]:
    """The hook stays clear of the face and the subtitles.

    In a close-up with no clear place it may sit at the top, over the forehead and hair
    (never over the subtitles); the second value says so. Without a place it is dropped.
    """
    tokens = title.split()
    if not tokens:
        return [], False
    pro = style.key in PRO_STYLES
    font = supported_font(style.font_name if pro else TITLE_FONT, title)
    base = (106 if style.key in ("viral", "luxury", "business") else 96) if pro else TITLE_FONT_SIZE
    room = width - 2 * lay.side - base * .72
    wrapped = _split_lines(tokens, 18, 2, font=font, size=base, room=room)
    texts = [" ".join(tokens[i] for i in line) for line in wrapped]
    size = fit_font_size(texts, base, room * .97, min_scale=.01, font=font)
    cap = cap_height_px(size, font)
    if cap < 20:
        return [], False
    step = cap + size * .61
    top = _free_top(lay.title_top, step * len(texts), 0, duration, occupied, lay.title_top, safe_hi)
    near_face = False
    if top is None and captions is not None:
        top = _free_top(lay.title_top, step * len(texts), 0, duration, captions, lay.title_top, safe_hi)
        near_face = top is not None
    if top is None:
        return [], False
    cx = width / 2
    box, ink = TITLE_BOX_COLOR, TITLE_TEXT_COLOR
    if pro:
        box = "&H3017100E"
        ink = "&H00FFFFFF"
        if style.key in ("viral", "vlog"):
            box, ink = style.highlight_color, TITLE_TEXT_COLOR
    bold = int(font in BOLD_FAMILIES)
    # The word that matters is set in the look's second face and its colour, like in the captions.
    key = None
    if pro and style.key_font and len(tokens) > 1:
        key = emphasis_index(tokens, emphasis)
        if key is None:
            key = emphasis_index(tokens, None)
        if key is None:
            key = max(range(len(tokens)), key=lambda i: len(_clean_token(tokens[i])))
    second = supported_font(style.key_font, title) if key is not None else font
    second_size = round(size * cap_height_px(1, font) / cap_height_px(1, second) * 1.12)
    anim = f"\\fad(70,{min(180, round(duration * 250))})\\fscx94\\fscy94\\t(0,155,\\fscx100\\fscy100)"
    if not style.motion:
        anim = ""
    events: list[str] = []
    for i, text in enumerate(texts):
        cy = top + (i + .5) * step
        w = text_width_px(text, size, font=font) + size * .64
        plain = style.key in ("cinematic", "premium", "luxury", "podcast")
        if not plain:
            events.append(_box_event(0, duration, cx, cy, w, step - size * .06, size * .19, box, layer=2, extra=anim))
        tags = f"\\an5\\pos({cx:.0f},{cy - size * .02:.0f})\\fn{font}\\b{bold}\\fs{size}\\1c{_ass_color_tag(ink)}"
        if plain:
            tags += "\\bord5\\shad0\\blur5\\3a&H60&"
        body = " ".join(
            f"{{\\fn{second}\\b{int(second in BOLD_FAMILIES)}\\fs{second_size}\\1c{_ass_color_tag(style.highlight_color)}}}"
            f"{_escape_ass_text(tokens[j])}{{\\fn{font}\\b{bold}\\fs{size}\\1c{_ass_color_tag(ink)}}}"
            if j == key else _escape_ass_text(tokens[j]) for j in wrapped[i])
        events.append(_dialogue(0, duration, "{" + tags + anim + "}" + body,
                                style="Title", layer=3))
    return events, near_face


def _revealed_rows(cue: SubtitleCue, words: list[Word], tokens: list[str], rows: list[_Row], ys: list[float],
                   cx: float, style: CaptionStyle, key: KeyWords | None, look: str, entrance_ms: int,
                   fade: int) -> list[str]:
    """One event per row. Words fade in as they are said; their places are fixed from the start."""
    total = round((cue.end - cue.start) * 1000)
    hi, base = _ass_color_tag(style.highlight_color), _ass_color_tag(style.primary_color)
    alphas = (("1", _ass_alpha(style.primary_color)), ("3", _ass_alpha(style.outline_color)),
              ("4", _ass_alpha(style.back_color)))
    if "\\3a" in look:  # extra contrast on a bright picture or a close face
        alphas = (alphas[0], ("3", "&H10&"), alphas[2])
    out = []
    for row, y in zip(rows, ys):
        accent = style.active == "keyword" and key is not None and (row.key or (
            style.mode == "word" and key.strong))
        size = row.size
        if style.mode == "word" and accent:
            size = fit_font_size([tokens[i] for i in row.words], round(size * style.key_scale), 1080 * .78,
                                 min_scale=.5, font=row.font)
        begin = max(0, round((words[row.words[0]].start - .06 - cue.start) * 1000)) if style.reveal else 0
        begin = min(begin, max(0, total - 200))
        tags = f"\\an5\\pos({cx:.0f},{y:.0f})"
        if style.rise and entrance_ms and style.motion:
            tags = f"\\an5\\move({cx:.0f},{y + 14:.0f},{cx:.0f},{y:.0f},{begin},{begin + entrance_ms})"
        tags += f"\\fn{row.font}\\b{int(row.font in BOLD_FAMILIES)}\\fs{size}{look}"
        tags += f"\\1c{hi if accent else base}"
        fade_out = min(fade, total // 3) if style.motion else 0
        first_word = not style.reveal or not style.motion
        if first_word and fade_out:
            tags += f"\\fad({fade_out},{fade_out})"
        elif fade_out:
            tags += f"\\fad(0,{fade_out})"
        if style.motion and (style.pop_animation or (row.key and style.adaptive)):
            grow = 84 if row.key else 90
            tags += f"\\fscx{grow}\\fscy{grow}\\t({begin},{begin + 150},.6,\\fscx100\\fscy100)"
        body = []
        for i in row.words:
            text = _escape_ass_text(_key_text(tokens[i]) if row.key else tokens[i])
            if style.reveal and style.motion:
                # A number and its unit land together, or the row would hang to one side.
                said = words[row.words[0] if row.key else i].start
                t0 = min(max(0, round((said - .06 - cue.start) * 1000)), max(0, total - 200))
                hidden = "".join(f"\\{n}a&HFF&" for n, _a in alphas)
                shown = "".join(f"\\{n}a{a}" for n, a in alphas)
                text = (f"{{{shown}}}" if t0 <= 0 else f"{{{hidden}\\t({t0},{t0 + 110},{shown})}}") + text
            body.append(text)
        out.append(_dialogue(cue.start, cue.end, "{" + tags + "}" + " ".join(body), layer=1))
    return out


def plan_effects(pieces: list[Piece], cues: list[SubtitleCue], options: EditOptions, style: CaptionStyle,
                 emphasis: set[str] | None, title: str | None) -> list[sfx.Effect]:
    """Where the light sounds go: the title, moves into a closer shot, big key words."""
    sounds = SOUNDS.get(options.captions)
    if sounds is None or not options.sfx:
        return []
    found: list[sfx.Effect] = []
    if title and sounds.title is not None:
        found.append(sfx.Effect(0.06, "title", sounds.title))
    t, last = 0.0, None
    for p in pieces:
        first = p.move[1] if p.move and len(p.move) == 4 else peak_zoom(p)
        if sounds.air is not None and last is not None and first - last > 0.05 and t > 0.4:
            found.append(sfx.Effect(round(t, 3), "air", sounds.air))
        last = p.move[2] if p.move and len(p.move) == 4 else first
        t += p.end - p.start
    if sounds.tap is not None and style.key_scale > 1:
        for cue, key in zip(cues, key_rows(cues, style, emphasis)):
            if key is not None and key.strong and cue.words:
                found.append(sfx.Effect(round(max(0.0, cue.words[key.first].start - .05), 3), "tap", sounds.tap))
    return sfx.space_out(found, sounds.gap)


def write_srt(cues: list[SubtitleCue], path: Path) -> None:
    blocks = []
    for i, cue in enumerate(cues, start=1):
        blocks.append(f"{i}\n{_format_srt_time(cue.start)} --> {_format_srt_time(cue.end)}\n{cue.text}\n")
    path.write_text("\n".join(blocks), encoding="utf-8")


# ---------------------------------------------------------------------------
# Whisper
# ---------------------------------------------------------------------------

_whisper_model_cache: dict[tuple[str, str, int], Any] = {}

_INITIAL_PROMPTS = {
    "uz": "Assalomu alaykum, do'stlar! Bugun sizga bir muhim narsa haqida gapirib beraman.",
    "ru": "Привет, друзья! Сегодня я расскажу вам об одной важной вещи.",
    "en": "Hi everyone! Today I'm going to tell you about something important.",
    "kk": "Сәлеметсіздер ме, достар! Бүгін сіздерге бір маңызды нәрсе туралы айтып беремін.",
}


def stt_prompt(language: str | None, vocabulary: tuple[str, ...] = ()) -> str | None:
    """Speech-to-text hint: a sample sentence in the language plus the speaker's own names and
    terms, so Whisper spells "Khissab" or "Payme" right instead of guessing. Whisper reads at
    most ~224 tokens of prompt, so the list is capped."""
    base = _INITIAL_PROMPTS.get(language or "")
    terms = ""
    for term in vocabulary:
        nxt = f"{terms}, {term}" if terms else term
        if len(nxt) > 300:
            break
        terms = nxt
    if not terms:
        return base
    return f"{base} {terms}." if base else f"{terms}."


def _get_whisper_model(settings: Settings, *, local_only: bool = False) -> Any:
    """Lazily load and cache the faster-whisper model in memory."""
    cache_key = (settings.whisper_model, settings.whisper_compute_type, settings.whisper_threads)
    if cache_key not in _whisper_model_cache:
        from faster_whisper import WhisperModel

        logger.info(
            "Loading faster-whisper model=%s compute_type=%s cpu_threads=%d",
            settings.whisper_model, settings.whisper_compute_type, settings.whisper_threads,
        )
        _whisper_model_cache.clear()  # never keep two models in 8 GB RAM
        _whisper_model_cache[cache_key] = WhisperModel(
            settings.whisper_model,
            device="cpu",
            compute_type=settings.whisper_compute_type,
            cpu_threads=settings.whisper_threads,
            local_files_only=local_only,
        )
    return _whisper_model_cache[cache_key]


@dataclass
class Transcript:
    words: list[Word]
    segments: list[tuple[float, float, str]]
    language: str | None
    backend: str = "local"
    mean_logprob: float | None = None  # local language selection only


def _segment_is_noise(text: str, no_speech: float, logprob: float, compression: float) -> bool:
    if not text or is_hallucination(text):
        return True
    if no_speech > 0.6 and logprob < -1.0:
        return True
    return compression > 2.6


def _finalize_transcript(
    words: list[Word],
    segs: list[tuple[float, float, str]],
    language: str | None,
    backend: str,
) -> Transcript:
    words = sorted(words, key=lambda w: w.start)
    if language == "uz":
        # Uzbek is written in Latin, but only segments that are Uzbek: a Russian or Kazakh
        # phrase in the same video keeps its Cyrillic.
        keep_cyr = [(s, e) for s, e, t in segs if looks_russian(t)]

        def is_kept(w: Word) -> bool:
            mid = (w.start + w.end) / 2
            return any(s - 0.05 <= mid <= e + 0.05 for s, e in keep_cyr) or looks_russian(w.text)

        words = [w if is_kept(w) else Word(w.start, w.end, uz_cyr_to_lat(w.text)) for w in words]
        segs = [(s, e, t if looks_russian(t) else uz_cyr_to_lat(t)) for s, e, t in segs]
    return Transcript(words=words, segments=segs, language=language, backend=backend)


def transcript_from_api(payload: dict[str, Any], language: str | None) -> Transcript:
    """Convert an OpenAI/Groq `verbose_json` response into a filtered Transcript."""
    segs: list[tuple[float, float, str]] = []
    dropped: list[tuple[float, float]] = []
    for seg in payload.get("segments") or []:
        s, e = float(seg.get("start", 0.0)), float(seg.get("end", 0.0))
        text = str(seg.get("text", "")).strip()
        if _segment_is_noise(
            text,
            float(seg.get("no_speech_prob") or 0.0),
            float(seg.get("avg_logprob") or 0.0),
            float(seg.get("compression_ratio") or 0.0),
        ):
            dropped.append((s, e))
            continue
        segs.append((s, e, text))
    words: list[Word] = []
    for w in payload.get("words") or []:
        text = str(w.get("word", "")).strip()
        s, e = float(w.get("start", 0.0)), float(w.get("end", 0.0))
        mid = (s + e) / 2
        if not text or e <= s or any(ds <= mid <= de for ds, de in dropped):
            continue
        words.append(Word(s, e, text))
    lang = language or payload.get("language") or None
    return _finalize_transcript(words, segs, lang, "api")


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _transcript_to_cache(t: Transcript) -> dict[str, Any]:
    return {
        "words": [[w.start, w.end, w.text] for w in t.words],
        "segments": [list(seg) for seg in t.segments],
        "language": t.language,
        "backend": t.backend,
    }


def _transcript_from_cache(data: dict[str, Any]) -> Transcript:
    return Transcript(
        words=[Word(float(s), float(e), str(x)) for s, e, x in data.get("words") or []],
        segments=[(float(s), float(e), str(x)) for s, e, x in data.get("segments") or []],
        language=data.get("language"),
        backend=str(data.get("backend") or "cache"),
    )


def local_model(settings: Settings, language: str | None) -> str:
    if language == "uz" and settings.whisper_model_uz:
        return settings.whisper_model_uz
    if language == "kk" and settings.whisper_model_kk:
        return settings.whisper_model_kk
    return settings.whisper_model


def _local_transcript(audio_path: Path, settings: Settings, language: str | None,
                      duration: float, report: Callable[[float], None]) -> Transcript:
    """Prefer a language-specific model for monolingual speech, with a multilingual fallback."""
    first = None
    text = ""
    detected = language
    if language is None:
        first = _transcribe_sync(audio_path, settings, None, duration, report)
        detected = first.language
        text = " ".join(w.text for w in first.words)
        if re.search("[а-яА-Я]{2}", text) and re.search("[a-zA-Z]{2}", text):
            return first  # preserve the timing and scripts of mixed clips
    candidates = [detected]
    if first and detected in {"uz", "kk"}:
        # An unreliable multilingual decoder can hear Uzbek as Kazakh and emit
        # just one English word. Compare both readers in such cases.
        other = "uz" if detected == "kk" else "kk"
        expected = r"[а-яәғқңөұүһі]" if detected == "kk" else r"[a-z]"
        if (not re.search(expected, text, re.I) or (first.mean_logprob or 0.) < -.8):
            if other in settings.ai.auto_languages:
                candidates.append(other)
    readings = []
    for code in candidates:
        selected = local_model(settings, code)
        if selected == settings.whisper_model:
            continue
        try:
            tuned = _transcribe_sync(audio_path, replace(settings, whisper_model=selected),
                                     code, duration, report if language else None, specialist=True)
            if tuned.words:
                readings.append(tuned)
        except Exception:
            logger.warning("Local %s model unavailable, using multilingual speech recognition.",
                           code, exc_info=True)
    if readings:
        return max(readings, key=lambda r: r.mean_logprob if r.mean_logprob is not None else -math.inf)
    return first or _transcribe_sync(audio_path, settings, language, duration, report)


def _transcribe_sync(
    audio_path: Path,
    settings: Settings,
    language: str | None,
    duration: float,
    report: Callable[[float], None] | None = None,
    *, specialist: bool = False,
) -> Transcript:
    """Run faster-whisper synchronously (call through `asyncio.to_thread`)."""
    model = _get_whisper_model(settings)
    segments, info = model.transcribe(
        str(audio_path),
        language=language,
        beam_size=settings.whisper_beam_size,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 500, "speech_pad_ms": 200},
        word_timestamps=True,
        condition_on_previous_text=False,
        # Generic example sentences can suppress the entire result on a fine-tuned
        # checkpoint. Keep the glossary for the independent speech review.
        initial_prompt=None if specialist else stt_prompt(language, settings.stt_vocabulary),
        temperature=0. if specialist else (0.0, 0.2, 0.4),
        # No language chosen: detect it per segment, so a speaker who switches between
        # Russian and Uzbek is not forced into the language of the first 30 seconds.
        multilingual=language is None,
    )
    heard = getattr(info, "language", None)
    detected = language or fit_language(heard, settings.ai.auto_languages) or heard
    words: list[Word] = []
    segs: list[tuple[float, float, str]] = []
    scores: list[tuple[float, float]] = []
    for seg in segments:
        text = str(seg.text).strip()
        if report and duration > 0:
            report(min(1.0, float(seg.end) / duration))
        if _segment_is_noise(
            text,
            float(getattr(seg, "no_speech_prob", 0.0) or 0.0),
            float(getattr(seg, "avg_logprob", 0.0) or 0.0),
            float(getattr(seg, "compression_ratio", 0.0) or 0.0),
        ):
            continue
        # Fine-tuned decoders can invent several words in a fraction of a second
        # at the end of a strong utterance. Require acoustic and timing evidence.
        dt = max(.01, float(seg.end - seg.start))
        score = float(getattr(seg, "avg_logprob", -1.))
        if (specialist and segs and dt <= .30 and score < -.95 and len(_clean_token(text)) > 24 * dt
                and segs[-1][2].endswith((".", "?", "!")) and seg.start - segs[-1][1] < .4
                and not re.search(r"\d", text) and not _polarity(_norm_tokens(text))):
            continue
        scores.append((score, dt))
        segs.append((float(seg.start), float(seg.end), text))
        for w in getattr(seg, "words", None) or []:
            w_text = str(w.word).strip()
            if w_text and float(w.end) > float(w.start):
                words.append(Word(float(w.start), float(w.end), w_text))
    result = _finalize_transcript(words, segs, detected, "local")
    if scores:
        result.mean_logprob = sum(v * dt for v, dt in scores) / sum(dt for _, dt in scores)
    return result


# ---------------------------------------------------------------------------
# Meaning-aware editing: sentences, retakes, subtitle correction
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Sentence:
    start: float
    end: float
    words: tuple[Word, ...]
    gap: bool = False  # speech that recognition missed; the audio-hearing model writes its words

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)


def split_sentences(words: list[Word], max_gap: float = 0.7, max_words: int = 40) -> list[Sentence]:
    """Group words into sentences on punctuation, real pauses or excessive length."""
    out: list[Sentence] = []
    cur: list[Word] = []
    for w in words:
        if cur:
            prev = cur[-1]
            gap = w.start - prev.end
            if (
                prev.text.rstrip().endswith((".", "!", "?", "…"))
                or gap > max_gap
                or (gap > 0.35 and prev.text.rstrip().endswith((",", ";", ":", "—", "-")))
                or len(cur) >= max_words
            ):
                out.append(Sentence(cur[0].start, cur[-1].end, tuple(cur)))
                cur = []
        cur.append(w)
    if cur:
        out.append(Sentence(cur[0].start, cur[-1].end, tuple(cur)))
    return out


def review_flags(sentences: list[Sentence], cut: bool, fix: bool) -> tuple[bool, bool]:
    """Reserve model review for ambiguous restarts and unreliable recognition."""
    lines = [s.text for s in sentences if not s.gap]
    restart = any(re.search(r"\b(qaytadan|заново|қайтадан|retake|start again)\b|(?:…|--)$",
                            line, re.I) for line in lines)
    for a, b in zip(lines, lines[1:]):
        left, right = set(_norm_tokens(a)), set(_norm_tokens(b))
        shared = len(left & right)
        if shared >= 2 and .35 <= shared / max(1, len(left | right)) < .8:
            restart = True
    uncertain = any(
        re.search(r"[а-яёқғўҳ][a-z]|[a-z][а-яёқғўҳ]|\ufffd", line, re.I)
        or (len(line.split()) >= 12 and not re.search(r"[.,?!:;]", line))
        or (re.search(r"[а-яё]{3}", line, re.I) and re.search(r"[a-z]{3}", line, re.I))
        for line in lines
    )
    return bool(cut and len(lines) > 1 and restart), bool(fix and uncertain)


def _pack_gaps(source: Path, target: Path, gaps: list[Sentence]) -> list[tuple[float, float]]:
    """Pack only missed speech into a single request, preserving an index back to the source."""
    times = []
    with wave.open(str(source), "rb") as src, wave.open(str(target), "wb") as dst:
        dst.setparams(src.getparams())
        rate = src.getframerate()
        for gap in gaps:
            src.setpos(min(src.getnframes(), round(gap.start * rate)))
            start = dst.tell() / rate
            dst.writeframesraw(src.readframes(round((gap.end - gap.start) * rate)))
            times.append((start, dst.tell() / rate))
            dst.writeframesraw(bytes(round(.16 * rate) * src.getsampwidth() * src.getnchannels()))
    return times


def find_missed_speech(
    speech: list[tuple[float, float]],
    words: list[Word],
    *,
    min_len: float = 1.0,
    pad: float = 0.15,
    max_gaps: int = 40,
) -> list[tuple[float, float]]:
    """Stretches of real speech (VAD) that no recognised word covers.

    Speech-to-text drops segments it is unsure of (often whole Kazakh or Uzbek phrases, or
    a phrase in a second language), and those would never get captions. These stretches are
    sent to the model that hears the audio, which writes what is said there. Shorter blobs
    are left alone: they are usually fillers ("eee", "mmm") that are cut anyway.
    """
    merged = _merge_overlapping(sorted(speech), gap=0.3)
    covered = _merge_overlapping(sorted((w.start - pad, w.end + pad) for w in words))
    out: list[tuple[float, float]] = []
    for s, e in merged:
        for gs, ge in subtract_spans([(s, e)], covered):
            if ge - gs >= min_len:
                out.append((round(gs, 3), round(ge, 3)))
    if len(out) > max_gaps:  # recognition basically failed: keep the longest stretches
        out = sorted(sorted(out, key=lambda x: x[1] - x[0], reverse=True)[:max_gaps])
    return out


def gap_sentences(gaps: list[tuple[float, float]]) -> list[Sentence]:
    return [Sentence(s, e, (Word(s, e, GAP_TEXT),), gap=True) for s, e in gaps]


def spread_words(text: str, start: float, end: float) -> list[Word]:
    """Timed words for a line that has no recognised words: spread over the span by length."""
    toks = [t for t in text.split() if t.strip(" .…")]
    if not toks or end <= start:
        return []
    weights = [max(1, len(t)) for t in toks]
    total = float(sum(weights))
    out: list[Word] = []
    t = start
    for tok, wgt in zip(toks, weights):
        dur = (end - start) * wgt / total
        out.append(Word(t, t + dur, tok, estimated=True))
        t += dur
    return out


def _is_gap_text(text: str | None) -> bool:
    return not text or not text.strip(" .…-")


def _norm_tokens(text: str) -> list[str]:
    return [t for t in (_clean_token(x) for x in text.split()) if t]


def snap_words_to_speech(words: list[Word], speech: list[tuple[float, float]]) -> list[Word]:
    """Shrink word timings that Whisper stretched over silence to the actual voiced part.

    Makes karaoke highlighting land on the syllable and exposes the real pauses between
    words (needed to find sentence boundaries and retakes).
    """
    if not speech:
        return words
    out: list[Word] = []
    for w in words:
        overl = [(max(w.start, s), min(w.end, e)) for s, e in speech if s < w.end and e > w.start]
        if not overl:
            out.append(w)
            continue
        ns, ne = overl[0][0], overl[-1][1]
        if ne - ns < 0.06:
            out.append(w)
            continue
        out.append(Word(ns, ne, w.text))
    return out


def find_repeated_phrases(words: list[Word], min_len: int = 3, max_len: int = 12) -> list[tuple[int, int]]:
    """Find immediately repeated phrases ("I want to show you, I want to show you ...").

    Returns (first_index, end_index_exclusive) word ranges of the *earlier* copy, which is
    the abandoned take. At most one word may sit between the two copies (e.g. "sorry").
    """
    toks = [_clean_token(w.text) for w in words]
    n = len(toks)
    ranges: list[tuple[int, int]] = []
    i = 0
    while i < n:
        found = None
        for length in range(min(max_len, (n - i) // 2), min_len - 1, -1):
            a = toks[i : i + length]
            if not all(a):
                continue
            for skip in (0, 1):
                j = i + length + skip
                if j + length > n or words[j].start - words[j - 1].end > 1.4:
                    continue
                # Never swallow an intervening word such as "not" or a price.
                if skip and toks[j - 1] not in {"sorry", "kechirasiz", "заново", "кешіріңіз", "qaytadan"}:
                    continue
                if any(w.text.endswith((".", "!", "?")) for w in words[i:i + length]):
                    continue
                if toks[j : j + length] == a:
                    found = (i, i + length + skip)
                    break
            if found:
                break
        if found:
            ranges.append(found)
            i = found[1]
        else:
            i += 1
    return ranges


def find_retakes_local(sentences: list[Sentence]) -> set[int]:
    """Drop a restart only when the later take actually contains the earlier thought."""
    remove = set()
    norms = [_norm_tokens(s.text) if not s.gap else [] for s in sentences]
    for i, a in enumerate(norms):
        if len(a) < 2 or sentences[i].text.endswith(("?", "!")):
            continue
        for j in range(i + 1, min(len(norms), i + 3)):
            b = norms[j]
            if sentences[j].start - sentences[i].end > 4 or len(b) < len(a):
                continue
            if a[:2] != b[:2] or _polarity(a) != _polarity(b):
                continue
            if a == b and len(a) == 2 and sentences[i].text.endswith("."):
                continue
            # Insertions in the better take are fine. A substitution can be a new
            # claim even when the entire beginning of both sentences is identical.
            rest = iter(b)
            if all(tok in rest for tok in a):
                remove.add(i)
                break
    return remove


def _polarity(tokens: list[str]) -> bool:
    return any(t in {"not", "no", "never", "не", "нет", "ни", "жоқ", "емес", "emas", "yoq"}
               or t in {"dont", "isnt", "wont", "cant", "cannot", "wouldnt", "didnt", "hasnt", "doesnt"}
               or t.endswith(("maydi", "madi", "magan", "maslik", "майды", "мейді", "пейді"))
               for t in tokens)


def protect_cuts(sentences: list[Sentence], plan: EditPlan) -> set[int]:
    """Reject unsupported deletions of unique quantities, answers and negation."""
    if plan.cut is None:
        return find_retakes_local(sentences)
    lines = plan.lines or [s.text for s in sentences]
    keep = [line for i, line in enumerate(lines) if i not in plan.cut]
    accepted = set()
    for i in plan.cut:
        if i < 0 or i >= len(lines):
            continue
        line = lines[i]
        tokens = _norm_tokens(line)
        if line.endswith("?") or (len(tokens) == 1 and tokens[0] in {
            "ha", "yoq", "да", "нет", "иә", "жоқ", "yes", "no", "never"
        }):
            continue
        numbers = re.findall(r"[+−-]?\d+(?:[.,]\d+)*%?", line)
        if numbers and not any(numbers == re.findall(r"[+−-]?\d+(?:[.,]\d+)*%?", k) for k in keep):
            continue
        if _polarity(tokens) and not any(tokens == _norm_tokens(k) for k in keep):
            continue
        accepted.add(i)
    return accepted


def cap_removals(sentences: list[Sentence], remove: set[int], max_share: float = 0.4) -> set[int]:
    """Refuse cut plans that would delete too much of the talk (protects against bad AI output)."""
    total = sum(s.end - s.start for s in sentences) or 1.0
    removed = sum(sentences[i].end - sentences[i].start for i in remove)
    if removed / total > max_share or len(remove) >= len(sentences):
        logger.warning("Cut plan removes %.0f%% of speech; ignoring it.", 100 * removed / total)
        return set()
    return remove


def apply_text_corrections(
    original: list[Word], corrected_text: str, speech: list[tuple[float, float]] | None = None,
) -> list[Word]:
    """Keep measured timestamps, estimating only words with no one-to-one match."""
    tokens = corrected_text.split()
    if not original or not tokens:
        return list(original)
    if len(tokens) == len(original):
        return [replace(w, text=t) for w, t in zip(original, tokens)]

    a = [_clean_token(w.text) for w in original]
    b = [_clean_token(t) for t in tokens]
    out: list[Word] = []
    for op, i, stop, j, end in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "delete":
            continue
        if stop - i == end - j:
            out.extend(replace(w, text=t) for w, t in zip(original[i:stop], tokens[j:end]))
        elif op == "replace":
            out.extend(spread_words(" ".join(tokens[j:end]), original[i].start, original[stop - 1].end))
        else:
            # A missed word can occupy real speech between two reliable anchors.
            left = out[-1].end if out else original[0].start
            right = original[i].start if i < len(original) else original[-1].end
            if speech is not None:
                hits = [(max(s, left), min(e, right)) for s, e in speech if s < right and e > left]
                left, right = (hits[0][0], hits[-1][1]) if hits else (left, left)
            if right - left >= 0.06 * (end - j):
                out.extend(spread_words(" ".join(tokens[j:end]), left, right))
            elif out:
                # No spare gap. Re-align just the neighbouring span, never join two
                # words into one highlight or push every subsequent timestamp back.
                prev = out.pop()
                out.extend(spread_words(" ".join([prev.text, *tokens[j:end]]), prev.start, prev.end))
            else:
                # The first matched word will be emitted by the next opcode.
                first = original[0]
                prefix = spread_words(" ".join(tokens[j:end + 1]), first.start, first.end)
                if prefix:
                    out.extend(prefix[:-1])
                    original = [prefix[-1], *original[1:]]
    return out or list(original)


def _forced_times(model: Any, audio: Any, words: list[Word], language: str) -> list[Word] | None:
    """Align the supplied text with Whisper attention, without decoding a new transcript."""
    from faster_whisper.audio import pad_or_trim
    from faster_whisper.tokenizer import Tokenizer

    start = max(0, round((words[0].start - 0.2) * SAMPLE_RATE))
    stop = round((words[-1].end + 0.2) * SAMPLE_RATE)
    clip = audio[start:stop]
    if not 0.15 * SAMPLE_RATE <= len(clip) < 30 * SAMPLE_RATE:
        return None
    tokenizer = Tokenizer(model.hf_tokenizer, model.model.is_multilingual, task="transcribe", language=language)
    tokens = tokenizer.encode(" " + " ".join(w.text for w in words))
    if not tokens or len(tokens) > 420:
        return None
    features = model.feature_extractor(clip)
    result = model.find_alignment(tokenizer, [tokens], model.encode(pad_or_trim(features)), features.shape[-1])[0]
    # Punctuation and contractions can be returned as separate tokens. Group by
    # the actual text, rejecting ambiguous output instead of shifting later words.
    aligned: list[Word] = []
    idx = 0
    for word in words:
        text = ""
        first = idx
        while idx < len(result) and text != word.text:
            text += result[idx]["word"].strip()
            idx += 1
        if text != word.text:
            return None
        left = start / SAMPLE_RATE + float(result[first]["start"])
        last = idx - 1
        # Whisper often puts the following pause on a punctuation-only token.
        while last > first and not _clean_token(result[last]["word"]):
            last -= 1
        right = start / SAMPLE_RATE + float(result[last]["end"])
        aligned.append(Word(left, right, word.text))
    return aligned


def _refine_pauses(words: list[Word], env: Any) -> list[Word]:
    """Find pauses inside an estimated run, including pauses assigned to punctuation."""
    import numpy as np

    result = list(words)
    hop = ENERGY_HOP_SEC
    for k in range(1, len(result)):
        prev, cur = result[k - 1], result[k]
        mid = (prev.end + cur.start) / 2
        a = max(0, round(max(prev.start, mid - 0.5) / hop))
        b = round(min(cur.end, mid + 0.5) / hop)
        voiced = np.flatnonzero(env[a:b] > -45.0) + a
        pauses = [((u + 1) * hop, v * hop) for u, v in zip(voiced, voiced[1:])
                  if v - u > 10 and (u + 1) * hop > prev.start + 0.04 and v * hop < cur.end - 0.04]
        if pauses:
            end, start = min(pauses, key=lambda p: abs(sum(p) / 2 - mid))
            if abs((end + start) / 2 - mid) < 0.35:
                result[k - 1] = replace(prev, end=float(end))
                result[k] = replace(cur, start=float(start))
    for k, word in enumerate(result):
        a = max(0, round(word.start / hop))
        levels = env[a:round(word.end / hop)]
        if len(levels) < 5:
            continue
        voiced = np.flatnonzero(levels > max(-60.0, float(np.max(levels)) - 28))
        if len(voiced) >= 4:
            result[k] = replace(word, start=max(word.start, (a + int(voiced[0])) * hop),
                                end=min(word.end, (a + int(voiced[-1]) + 1) * hop))
    return result


def align_edited_words(
    words: list[Word], raw_audio: Any, keep: list[tuple[float, float]],
    settings: Settings, language: str | None,
) -> list[Word]:
    """Check estimated words against the retained audio, leaving timed neighbours fixed."""
    import numpy as np

    if not words or not any(w.estimated for w in words):
        return words
    audio = np.concatenate([raw_audio[round(s * SAMPLE_RATE):round(e * SAMPLE_RATE)] for s, e in keep])
    env = energy_envelope_db(audio)
    if not len(env):
        return words
    # Reuse a local model when available. Cloud-only installs must work offline
    # here too, without downloading a second model or sending another request.
    try:
        model = _get_whisper_model(replace(settings, whisper_model=local_model(settings, language)), local_only=True)
    except Exception:
        logger.info("No cached alignment model, refining caption estimates from the waveform.")
        model = None
    refined = list(words)
    lang = fit_language(language, settings.ai.auto_languages) or settings.whisper_language or "en"
    i = 0
    while i < len(words):
        if not words[i].estimated:
            i += 1
            continue
        j = i + 1
        while j < len(words) and words[j].estimated and words[j].start - words[j - 1].end < 0.5:
            j += 1
        # Give Whisper the neighbours as context, but replace only the unknown interval.
        left = max(0, i - 2)
        right = min(len(words), j + 2)
        if model is not None:
            try:
                aligned = _forced_times(model, audio, words[left:right], lang)
                if aligned:
                    block = [replace(w, start=max(words[i].start, w.start), end=min(words[j - 1].end, w.end))
                             for w in aligned[i - left:j - left]]
                    if all(w.end - w.start >= 0.04 for w in block):
                        refined[i:j] = block
            except Exception:
                logger.warning("Local word alignment unavailable, using acoustic timing.", exc_info=True)
                model = None
        refined[i:j] = _refine_pauses(refined[i:j], env)
        i = j
    return refined


# ---------------------------------------------------------------------------
# FFmpeg filtergraph
# ---------------------------------------------------------------------------


def _even(x: float) -> int:
    return int(math.ceil(x / 2.0)) * 2


def _filter_path(path: str) -> str:
    """Escape a path for use inside a quoted filter option.

    FFmpeg unescapes twice: the graph parser strips the quotes, then the filter's own option
    parser. A ``:`` (Windows drive letter) stays ``\\:`` inside the quotes for the second level.
    A ``'`` (a folder such as ``O'zbek``) has to close the quote, reach the second level as
    ``\\'`` and reopen the quote.
    """
    return path.replace("\\", "/").replace(":", "\\:").replace("'", "'\\\\\\''")


DEFAULT_SUBJECT_POS = (0.5, 0.35)  # no face found: punch in slightly above centre


def _has_round_border(data: bytes) -> bool:
    """Look for flat corners meeting moving picture at the inscribed circle."""
    import numpy as np

    if not data or len(data) % (128 * 128):
        return False
    y, x = np.ogrid[:128, :128]
    radius = np.hypot(x - 63.5, y - 63.5) / 64
    frames = np.frombuffer(data, dtype=np.uint8).reshape(-1, 128, 128)
    hits = 0
    for frame in frames:
        outside = frame[radius > 1.045]
        delta = np.abs(frame - np.median(outside))
        if (np.mean(delta[radius > 1.045] < 12) > .97
                and np.mean(delta[(radius > .94) & (radius < .98)] > 22) > .62):
            hits += 1
    return hits * 2 > len(frames)


async def note_crop(path: Path, probe: VideoProbe, ffmpeg: str, video_note: bool) -> tuple[int, int, int] | None:
    """Telegram knows the type. Saved MP4s may only have the visible circular edge."""
    w, h = probe.width, probe.height
    if min(w, h) < 16:
        return None
    if video_note:
        side = min(w, h) // 2 * 2
        return (w - side) // 4 * 2, (h - side) // 4 * 2, side
    candidates = [h] if abs(w - h) <= 2 else []
    # Older exports put the square at the top of a fixed caption matte.
    # Match the aspect ratio even when Telegram has resized the export.
    if any(abs(h - w * ratio) <= 2 for ratio in (1, 5 / 4, 16 / 9)):
        candidates.append(_even(h * (.59 if h >= 1.6 * w else .67)))
    for strip in candidates:
        side = min(strip, w) // 2 * 2
        x, y = (w - side) // 4 * 2, (strip - side) // 4 * 2
        rc, samples, _ = await _run_binary([
            ffmpeg, "-v", "error", "-i", str(path), "-an", "-frames:v", "3",
            "-vf", f"fps=3:round=up,crop={side}:{side}:{x}:{y},scale=128:128",
            "-f", "rawvideo", "-pix_fmt", "gray", "-",
        ])
        if not rc and _has_round_border(samples):
            return x, y, side
    return None


def _fit_chain(
    probe: VideoProbe,
    w: int,
    h: int,
    label_in: str,
    label_out: str,
    tag: str,
    center: tuple[float, float] | None = None,
    *, contain: bool = False,
) -> tuple[str, tuple[float, float]]:
    """Fill a WxH frame: crop when the shapes are close, blurred backdrop when far apart.

    The crop window follows ``center`` (the speaker's face) instead of the frame centre.
    Returns the filter chain and where the face lands in the output frame (normalised).
    """
    src_ar = probe.width / probe.height if probe.width and probe.height else w / h
    dst_ar = w / h
    if not contain and src_ar <= dst_ar * 1.3:
        if center is None or not (probe.width and probe.height):
            chain = (
                f"{label_in}scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={w}:{h},setsar=1{label_out}"
            )
            return chain, DEFAULT_SUBJECT_POS
        scale = max(w / probe.width, h / probe.height)
        sw, sh = max(w, round(probe.width * scale)), max(h, round(probe.height * scale))
        fx, fy = center[0] * sw, center[1] * sh
        # Keep the face around 40% from the top, the usual talking-head composition.
        x0 = int(min(max(fx - w / 2, 0), sw - w))
        y0 = int(min(max(fy - h * 0.4, 0), sh - h))
        chain = f"{label_in}scale={sw}:{sh}:flags=lanczos,crop={w}:{h}:{x0}:{y0},setsar=1{label_out}"
        return chain, ((fx - x0) / w, (fy - y0) / h)
    bw, bh = _even(w / 4), _even(h / 4)
    chain = (
        f"{label_in}split=2[bg{tag}][fg{tag}];"
        f"[bg{tag}]scale={bw}:{bh}:force_original_aspect_ratio=increase,crop={bw}:{bh},"
        f"boxblur=16:3,eq=brightness=-0.09:saturation=0.85,scale={w}:{h}[bb{tag}];"
        f"[fg{tag}]scale={w}:{h}:force_original_aspect_ratio=decrease:flags=lanczos[ff{tag}];"
        f"[bb{tag}][ff{tag}]overlay=(W-w)/2:(H-h)/2,setsar=1{label_out}"
    )
    if center is None:
        return chain, DEFAULT_SUBJECT_POS
    fg_h = min(h, w / src_ar)
    return chain, (.5 + (center[0] - .5) * fg_h * src_ar / w, ((h - fg_h) / 2 + center[1] * fg_h) / h)


FaceZone = tuple[float, float, float, float]  # (output start, output end, top px, bottom px)


class _PictureZone(NamedTuple):
    """A protected full picture with space for captions outside it."""
    start: float
    end: float
    top: float
    bottom: float


def frame_pieces(pieces: list[Piece], track: list[FaceSample], lights: list[tuple[float, float]],
                 probe: VideoProbe, w: int, h: int) -> list[Piece]:
    """Keep the crop stable but preserve every sampled face for timed text exclusion."""
    result = []
    scale = _fit_scale(probe, w, h)
    for p in pieces:
        local = tuple(s for s in track if s[0] + s[5] >= p.start and s[0] - s[5] <= p.end)
        primary = list({s[0]: s for s in reversed(local)}.values())
        center = subject_center(primary)
        levels = [v for ts, v in lights if p.start <= ts <= p.end]
        near = any(s[3] * probe.height * scale > .36 * h or s[4] * probe.width * scale > .60 * w
                   or s[2] - .6 * s[3] < .035 or s[2] + .66 * s[3] > .965 for s in local)
        multi = len(local) > len(primary)
        # A wide shot or a moving speaker may not fit a single fixed crop.
        contain = multi
        if center is not None:
            _, (ox, oy) = _fit_chain(probe, w, h, "[i]", "[o]", "bounds", center)
            for _, x, y, fh, fw, _ in local:
                cx = ox * w + (x - center[0]) * probe.width * scale
                cy = oy * h + (y - center[1]) * probe.height * scale
                if min(cx, w - cx) < fw * probe.width * scale * .55 or min(cy, h - cy) < fh * probe.height * scale * .6:
                    contain = True
                    break
        result.append(replace(p, center=center, face_h=subject_size(primary), faces=local, near=near,
                              contain=contain, zoom=p.zoom and not (near or contain),
                              bright=bool(levels and _median(levels) > 165)))
    return result


def _fit_scale(probe: VideoProbe, w: int, h: int, contain: bool = False) -> float:
    fit = min if contain or probe.width / probe.height > w / h * 1.3 else max
    return fit(w / probe.width, h / probe.height)


def _picture_height(w: int, h: int, circle: bool) -> int:
    # Even offsets on subsampled video, leaving room for two caption lines.
    ph = h * (.62 if w < h < 1.6 * w else .58)
    if circle:
        ph = min(.9 * w, ph)
    return h - 4 * round((h - ph) / 4)


def face_zones(pieces: list[Piece], probe: VideoProbe, w: int, h: int) -> list[FaceZone]:
    """Project timed face bounds through exactly the crop and zoom used by FFmpeg."""
    if not (probe.width and probe.height):
        return []
    zones: list[FaceZone] = []
    t = 0.
    for p in pieces:
        dur = p.end - p.start
        if probe.note_crop or p.matte:
            edge = (h - _picture_height(w, h, bool(probe.note_crop))) / 2
            zones.append(_PictureZone(t, t + dur, edge, h - edge))
        elif p.center is not None and p.face_h:
            _, (_, oy) = _fit_chain(probe, w, h, "[i]", "[o]", "f", p.center, contain=p.contain)
            scale = _fit_scale(probe, w, h, p.contain) * probe.height
            samples = p.faces or (((p.start + p.end) / 2, *p.center, p.face_h, 0, dur),)
            for ts, _, cy, fh, _, radius in samples:
                start = t + max(0, ts - radius - p.start)
                end = t + min(dur, ts + radius - p.start)
                delta = (cy - p.center[1]) * scale
                # Include the unzoomed fallback and every intermediate zoom frame.
                a, b = delta - .64 * fh * scale, delta + .73 * fh * scale
                z = peak_zoom(p)
                zones.append((start, end, oy * h + min(a, a * z) - 4, oy * h + max(b, b * z) + 4))
        t += dur
    return zones


def _free_top(preferred: float, height: float, start: float, end: float, zones: list[FaceZone],
              lo: float, hi: float, previous: float | None = None) -> float | None:
    """Closest legal position across the entire cue, with a bias against jumping."""
    bands = sorted((a - 14, b + 14) for s, e, a, b in zones if s < end and e > start)
    choices = []
    for a, b in [*bands, (hi, hi)]:
        last = min(hi, a) - height
        if last >= lo:
            choices.append(min(last, max(lo, preferred)))
            if previous is not None and lo <= previous <= last:
                choices.append(previous)
        lo = max(lo, b)
    return min(choices, key=lambda x: abs(x - preferred) + (min(160, abs(x - previous) * 1.3)
               if previous is not None else 0), default=None)


def _dodge_face(top: float, bottom: float, start: float, end: float, zones: list[FaceZone],
                lo: float, hi: float) -> float:
    target = _free_top(top, bottom - top, start, end, zones, lo, hi)
    return (target if target is not None else max(lo, hi - (bottom - top))) - top


def _length_scale(line_texts: list[str], style: CaptionStyle) -> float:
    """Short punchy captions a little bigger, full ones at the base size (fit still applies)."""
    if style.mode == "word" or len(line_texts) > 1:
        return 1.0
    ratio = len(line_texts[0]) / max(1, style.max_chars_per_line)
    if ratio <= 0.5:
        return 1.12
    if ratio <= 0.75:
        return 1.06
    return 1.0


def emphasis_words(raw: object) -> set[str] | None:
    """Lower-cased key words from the AI (both Uzbek scripts), or None to use the local rule."""
    if not raw or not isinstance(raw, (list, tuple, set)):
        return None
    out: set[str] = set()
    for item in raw:
        word = _clean_token(str(item)).lower()
        if word:
            out.add(word)
            out.add(uz_cyr_to_lat(word).lower())
    return out or None


def emphasis_index(tokens: list[str], emphasis: set[str] | None) -> int | None:
    """The one word of a caption painted in the accent colour.

    `emphasis` holds the key words the AI picked from the transcript text; without them only
    a number stands out (a safe, free rule).
    """
    if emphasis:
        for i, tok in enumerate(tokens):
            if _clean_token(tok).lower() in emphasis:
                return i
        return None
    for i, tok in enumerate(tokens):
        if any(c.isdigit() for c in tok):
            return i
    return None


LOUDNESS_TARGET = "I=-14:TP=-1.5"
HIGHPASS = "highpass=f=70"
DE_ESSER = "deesser=i=0.3:m=0.5:f=0.5"
SPEECH_LEVELLER = "dynaudnorm=f=300:g=15:p=0.9:m=6:s=0"
COMPRESSOR = "acompressor=threshold=-20dB:ratio=3:attack=5:release=150:makeup=2"
# Broadcast-style voice EQ, gentle so it suits any voice: less "boxy" low-mids (phone rooms),
# a little presence where consonants live (clearer words), a touch of air on top.
VOICE_EQ = "equalizer=f=250:t=q:w=1.1:g=-2,equalizer=f=3300:t=q:w=1.3:g=2,treble=g=1.5:f=9500"
# Final stage: one fixed gain to the target loudness plus a peak limiter. Unlike loudnorm,
# which falls back to "breathing" dynamic gain when a peak would go over, this never pumps.
# For recognition only (never heard by viewers): rumble cut, quiet speech evened out.
RECOGNITION_FILTER = "highpass=f=70,dynaudnorm=f=250:g=15:p=0.9:m=5:s=0"
START_FADE = "afade=t=in:d=0.03"
# Pauses between words: after levelling and compression the room noise sits only ~20 dB under
# the voice and is heard as hiss. A soft downward expander brings anything 16 dB under the
# measured speech level down by up to 20 dB; words open it in 5 ms and it holds 200 ms, so
# word endings and breaths are kept.
EXPANDER_BELOW_DB = 16.0
EXPANDER = "agate=threshold={th:.6f}:ratio=3:range=0.1:attack=5:release=200:knee=3:detection=rms"


def expander_filter(speech_lufs: float) -> str:
    return EXPANDER.format(th=10 ** ((speech_lufs - EXPANDER_BELOW_DB) / 20))
LOUDNESS_I = -14.0
# The limiter runs at 4x the sample rate so it also catches peaks between samples (true
# peaks) that would otherwise clip after AAC encoding; -2 dBFS leaves room for the codec.
PEAK_LIMIT = "aresample=192000,alimiter=limit=0.794:attack=1:release=50:level=false"
MAX_GAIN_DB = 24.0


# ---------------------------------------------------------------------------
# Which optional audio filters this FFmpeg build can run
# ---------------------------------------------------------------------------
# FFmpeg builds differ: old distro packages (Ubuntu 20.04 ships 4.2) have no arnndn, some
# builds lack deesser or an option, and the RNNoise model file may not load. Every optional
# filter is tried once at startup; the ones that fail are left out of the chain instead of
# failing every video.

_unusable_filters: set[str] = set()


def set_unusable_filters(names: Any) -> None:
    _unusable_filters.clear()
    _unusable_filters.update(names)


def filter_usable(name: str) -> bool:
    return name not in _unusable_filters


def _filter_tests(rnn_model: Path | None) -> dict[str, str]:
    tests = {
        "highpass": HIGHPASS,
        "afftdn": "afftdn=nf=-40:nr=14",
        "dynaudnorm": SPEECH_LEVELLER,
        "acompressor": COMPRESSOR,
        "deesser": DE_ESSER,
        "loudnorm": f"loudnorm={LOUDNESS_TARGET}:LRA=9",
        "voice_eq": VOICE_EQ,
        "alimiter": f"volume=3dB,{PEAK_LIMIT}",
        "agate": expander_filter(-20.0),
    }
    if rnn_model is not None:
        tests["arnndn"] = f"aresample=48000,arnndn=m='{_filter_path(str(rnn_model))}':mix=0.95"
    return tests


def _short_ffmpeg_error(stderr: str, limit: int = 300) -> str:
    """The line of FFmpeg's stderr that says what went wrong (not the banner or progress)."""
    lines = [ln.strip() for ln in stderr.splitlines() if ln.strip()]
    keys = ("no such filter", "error", "invalid", "unable", "failed", "not found", "cannot", "option")
    picked = [ln for ln in lines if any(k in ln.lower() for k in keys)]
    text = " | ".join((picked or lines)[-3:])
    return text[-limit:] if text else "no error text"


def probe_audio_filters(
    ffmpeg_bin: str, rnn_model: Path | None = None, timeout: float = 20.0
) -> dict[str, str]:
    """Run each optional audio filter once on a short tone. Returns {filter: "ok" or the error}
    and remembers the failing ones so renders skip them. Blocking: call it once at startup."""
    model = rnn_model if rnn_model is not None else _default_denoise_model()
    results: dict[str, str] = {}
    for name, chain in _filter_tests(model).items():
        cmd = [
            ffmpeg_bin, "-hide_banner", "-nostats", "-v", "error",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=0.5",
            "-af", chain, "-f", "null", "-",
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                                  encoding="utf-8", errors="replace")
            results[name] = "ok" if proc.returncode == 0 else _short_ffmpeg_error(proc.stderr)
        except (OSError, subprocess.SubprocessError) as exc:
            results[name] = f"{type(exc).__name__}: {exc}"[:300]
    cmd = [ffmpeg_bin, "-hide_banner", "-nostats", "-v", "error", "-f", "lavfi", "-i", "color=s=64x64:r=5:d=0.4",
           "-vf", _camera_filter(Piece(0., .4, move=(1., 1., 1.05, 0.)), 64, 64, .5, .5, 5.), "-f", "null", "-"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
        results["perspective"] = "ok" if proc.returncode == 0 else _short_ffmpeg_error(proc.stderr)
    except (OSError, subprocess.SubprocessError) as exc:
        results["perspective"] = f"{type(exc).__name__}: {exc}"[:300]
    if model is None:
        results["arnndn"] = "model file models/rnnoise_speech.rnnn not found"
    set_unusable_filters(name for name, res in results.items() if res != "ok")
    return results


_AUTO_MODEL = object()


def _default_denoise_model() -> Path | None:
    return DENOISE_MODEL_PATH if DENOISE_MODEL_PATH.is_file() else None


def denoise_filter(noise_floor_db: float | None, rnn_model: Any = _AUTO_MODEL) -> str | None:
    """Denoiser tuned to the recording's own noise floor.

    A clean mic (very low floor) gets none: denoising silence-quiet audio only smears the
    voice. Otherwise the RNNoise voice model removes the room (fan, hiss, street hum) while
    keeping the voice; the quieter the room, the more of the original is mixed back in so the
    voice stays natural. Without the model file (or when this FFmpeg cannot run it), the FFT
    denoiser anchored on the floor is used; when neither works, no denoiser.
    """
    model = _default_denoise_model() if rnn_model is _AUTO_MODEL else rnn_model
    if noise_floor_db is not None and noise_floor_db < -62.0:
        return None
    if model is not None and filter_usable("arnndn"):
        floor = -45.0 if noise_floor_db is None else noise_floor_db
        mix = 0.9 if floor < -50 else 0.95 if floor < -40 else 1.0
        # RNNoise works on 48 kHz frames; phone audio is often 44.1 kHz.
        rnn = f"aresample=48000,arnndn=m='{_filter_path(str(model))}':mix={mix:g}"
        # A light FFT pass after it takes the steady hiss RNNoise leaves (fan, mic hiss):
        # ~10 dB more quiet between words, voice level unchanged; nr kept low so it adds no
        # "underwater" artefacts.
        if filter_usable("afftdn"):
            rnn += f",afftdn=nf={min(-20.0, max(-80.0, floor + 2.0)):.0f}:nr=10"
        return rnn
    if not filter_usable("afftdn"):
        return None
    # The FFT denoiser's own noise-floor scale sits ~12 dB over the floor measured from the
    # speech map. No noise tracking (tn): in FFmpeg 5+ it leaves the noise almost untouched.
    if noise_floor_db is None:
        return "afftdn=nf=-36:nr=16"
    nf = min(-20.0, max(-80.0, noise_floor_db + 12.0))
    nr = 12 if noise_floor_db < -55 else 16 if noise_floor_db < -45 else 20
    return f"afftdn=nf={nf:.0f}:nr={nr}"


def natural_denoise(noise_floor_db: float | None) -> str | None:
    """One gentle noise reduction pass, only when there is measurable background noise."""
    if noise_floor_db is None or noise_floor_db < -55 or not filter_usable("afftdn"):
        return None
    return f"afftdn=nf={min(-30.0, noise_floor_db + 2):.0f}:nr=5"


def audio_post_chain(
    options: EditOptions,
    *,
    noise_floor_db: float | None = None,
    loudness: dict[str, float] | None = None,
    measure: bool = False,
    level: str = "full",
    normalize: bool = True,
) -> str:
    """Filters applied to the joined speech: clean-up, compression, loudness, 48 kHz.

    With `loudness` (numbers measured by a first pass over this same audio) loudnorm runs in
    linear mode: one steady gain for the whole clip, so the voice no longer "breathes" the way
    single-pass loudnorm makes it. `measure` builds that first pass (prints JSON stats).
    `level` "basic" / "plain" are the fallbacks used when the full chain fails to render.
    Filters this FFmpeg cannot run (see `probe_audio_filters`) are left out.
    """
    if options.audio_mode == "original":
        return ""
    if level == "plain":
        return "aresample=48000"
    if options.audio_mode == "natural":
        dn = natural_denoise(noise_floor_db) if level == "full" else None
        return f"{dn},aresample=48000" if dn else "aresample=48000"

    # Studio is the only mode that changes voice EQ, dynamics and overall loudness.
    chain: list[str] = []
    if level == "full":
        # 30 ms fade at the very start: a voice that starts on the first sample would hit the
        # leveller and limiter at full gain, and the clipped edge overshoots in the AAC encoder.
        chain.append(START_FADE)
    if filter_usable("highpass"):
        chain.append(HIGHPASS)
    if level == "full":
        dn = denoise_filter(noise_floor_db)
        if dn:
            chain.append(dn)
        if filter_usable("voice_eq"):
            chain.append(VOICE_EQ)
        # Speech leveller: a sentence said away from the mic comes up to the level of the rest
        # (4.5 s window, at most +15 dB, so pauses and breaths are not pumped up).
        if filter_usable("dynaudnorm"):
            chain.append(SPEECH_LEVELLER)
        if filter_usable("acompressor"):
            chain.append(COMPRESSOR)
        # Compression lifts harsh "s"/"sh"; tame them gently.
        if filter_usable("deesser"):
            chain.append(DE_ESSER)
    if loudness and not measure and level == "full" and filter_usable("agate"):
        chain.append(expander_filter(loudness["input_i"]))
    if normalize and loudness and not measure and level == "full" and filter_usable("alimiter"):
        gain = min(MAX_GAIN_DB, LOUDNESS_I - loudness["input_i"])
        chain.append(f"volume={gain:.2f}dB,{PEAK_LIMIT}")
    elif normalize and filter_usable("loudnorm"):
        norm = f"loudnorm={LOUDNESS_TARGET}:LRA=9"
        if measure:
            norm += ":print_format=json"
        elif loudness and level == "full":
            norm += (
                f":measured_I={loudness['input_i']:.2f}:measured_TP={loudness['input_tp']:.2f}"
                f":measured_LRA={loudness['input_lra']:.2f}:measured_thresh={loudness['input_thresh']:.2f}"
                f":offset={loudness['target_offset']:.2f}:linear=true"
            )
        chain.append(norm)
    chain.append("aresample=48000")
    return ",".join(chain)


def _audio_piece_parts(pieces: list[Piece]) -> tuple[list[str], list[str]]:
    parts: list[str] = []
    labels: list[str] = []
    for i, p in enumerate(pieces):
        dur = p.end - p.start
        chain = f"[0:a]atrim=start={p.start:.9f}:end={p.end:.9f},asetpts=PTS-STARTPTS"
        if p.fade_in:
            chain += f",afade=t=in:st=0:d={CUT_FADE_SEC}"
        if p.fade_out and dur > CUT_FADE_SEC * 2:
            chain += f",afade=t=out:st={dur - CUT_FADE_SEC:.4f}:d={CUT_FADE_SEC}"
        parts.append(chain + f"[a{i}]")
        labels.append(f"[a{i}]")
    return parts, labels


def build_audio_measure_graph(
    pieces: list[Piece], options: EditOptions, noise_floor_db: float | None = None
) -> str:
    """Audio-only graph (same cuts and clean-up as the render) whose loudnorm prints stats."""
    if options.audio_mode != "studio":
        raise ValueError("Only Studio audio uses loudness measurement")
    parts, labels = _audio_piece_parts(pieces)
    parts.append(f"{''.join(labels)}concat=n={len(pieces)}:v=0:a=1[ac]")
    chain = audio_post_chain(options, noise_floor_db=noise_floor_db, measure=True)
    parts.append(f"[ac]{chain}[aout]")
    return ";".join(parts)


_LOUDNORM_KEYS = ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")


def loudnorm_input_silent(stderr: str) -> bool:
    """True when loudnorm's measurement says the audio is silence (-inf or below -70 LUFS)."""
    start, end = stderr.rfind("{"), stderr.rfind("}")
    if start < 0 or end <= start:
        return False
    try:
        value = float(json.loads(stderr[start : end + 1])["input_i"])
    except (ValueError, KeyError, TypeError):
        return False
    return not math.isfinite(value) or value < -70


# loudnorm turns silence shorter than its 3 s window into NaN samples, which the AAC encoder
# rejects ("Error submitting audio frame to the encoder"): a muted video note or a clip whose
# speech was all cut. Such audio is not normalised at all.
LOUDNORM_MIN_SEC = 3.0


def parse_loudnorm_stats(stderr: str) -> dict[str, float] | None:
    """Pick loudnorm's JSON block out of ffmpeg's stderr. None for silence or junk."""
    start = stderr.rfind("{")
    end = stderr.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(stderr[start : end + 1])
        stats = {k: float(data[k]) for k in _LOUDNORM_KEYS}
    except (ValueError, KeyError, TypeError):
        return None
    if not all(math.isfinite(v) for v in stats.values()) or stats["input_i"] < -70:
        return None  # silent clip: nothing to normalise
    return stats


def _original_audio(parts: list[str], pieces: list[Piece], duration: float) -> str:
    """Copy an intact track, including across zoom changes. Only trim actual cuts.

    Concatenate audio separately so video frame rounding cannot pad it with silence.
    """
    intervals: list[tuple[float, float]] = []
    for p in pieces:
        if intervals and intervals[-1][1] == p.start:
            intervals[-1] = (intervals[-1][0], p.end)
        else:
            intervals.append((p.start, p.end))
    if intervals == [(0.0, duration)]:
        return "0:a:0"
    labels = []
    for i, (start, end) in enumerate(intervals):
        label = f"[orig{i}]"
        parts.append(f"[0:a:0]atrim=start={start:.9f}:end={end:.9f},asetpts=PTS-STARTPTS{label}")
        labels.append(label)
    parts.append(f"{''.join(labels)}concat=n={len(labels)}:v=0:a=1[aout]")
    return "[aout]"


def _note_diameter(w: int, h: int, text: bool) -> int:
    return _picture_height(w, h, True) if text else 4 * round(min(w, h) * .92 / 4)


def _framed_chain(src: str, dst: str, tag: str, w: int, h: int, *, circle: bool, text: bool = True) -> str:
    """Centre the whole picture on a soft, dark copy. Build the circle mask only once."""
    ph = _note_diameter(w, h, text) if circle else _picture_height(w, h, False)
    bw, bh = _even(w / 5), _even(h / 5)
    chain = (
        f"{src}split[bg{tag}][fg{tag}];"
        f"[bg{tag}]scale={bw}:{bh}:force_original_aspect_ratio=increase,crop={bw}:{bh},"
        f"boxblur=16:3,eq=saturation=0.72,lutyuv=y='val*0.45+7',scale={w}:{h},setsar=1[back{tag}];"
    )
    if circle:
        # A few pixels of overscan hide the encoded white rim of saved Telegram notes.
        side = _even(ph * 1.012)
        chain += (
            f"[fg{tag}]scale={side}:{side}:flags=lanczos,crop={ph}:{ph},setsar=1[disc{tag}];"
            f"nullsrc=s={ph}x{ph}:r=1,trim=end_frame=1,format=gray,"
            f"geq=lum='clip(({ph / 2}-hypot(X-(W-1)/2,Y-(H-1)/2))*255,0,255)'[mask{tag}];"
            f"[disc{tag}][mask{tag}]alphamerge[pic{tag}];"
        )
    else:
        chain += (f"[fg{tag}]scale={w}:{ph}:force_original_aspect_ratio=decrease:"
                  f"force_divisible_by=2:flags=lanczos,setsar=1[pic{tag}];")
    return chain + f"[back{tag}][pic{tag}]overlay=(W-w)/2:(H-h)/2,setsar=1{dst}"


def _ass_filter(ass_name: str, fonts_dir: str | None) -> str:
    value = f"ass=filename='{_filter_path(ass_name)}'"
    return value + (f":fontsdir='{_filter_path(fonts_dir)}'" if fonts_dir else "")


def _review_faces(frame: Any) -> list[FaceSample]:
    import numpy as np

    h, w = frame.shape
    try:
        pixels = np.zeros((FACE_INPUT, FACE_INPUT, 3), dtype=np.uint8)
        pixels[:h, :w] = frame[:, :, None]
        return _detect_faces_in_frames(pixels.tobytes(), w, h, 1)
    except Exception as exc:
        raise FaceOverlapError("Cannot verify face clearance") from exc


def _camera_filter(p: Piece, w: int, h: int, ox: float, oy: float, fps: float) -> str:
    """The camera move of one piece.

    `perspective` samples between pixels, so a move of a fraction of a pixel per frame stays smooth.
    Scaling to whole pixels would make a slow zoom tremble; that is only the spare way for an
    FFmpeg without the filter.
    """
    assert p.move is not None
    if len(p.move) == 2:
        share, clock = p.move

        def factor(t: str) -> str:
            return f"(1+{share / 2:.5f}*(1-cos(PI*({clock:.4f}+{t})/{DRIFT_SEC:g})))"
    else:
        came, first, final, ramp = p.move
        dur = max(0.04, p.end - p.start)
        ramp = min(ramp, dur * 0.6)

        def factor(t: str) -> str:
            creep = f"{first:.4f}+{final - first:.5f}*min({t}/{dur:.4f},1)"
            if came == first:
                return f"({creep})"
            return f"({creep}+{came - first:.5f}*(1+cos(PI*min({t}/{ramp:.4f},1)))/2)"
    if filter_usable("perspective"):
        z = factor(f"(in/{fps:.5f})")
        left, top = f"W*{ox:.5f}*(1-1/{z})", f"H*{oy:.5f}*(1-1/{z})"
        right, bottom = f"{left}+W/{z}", f"{top}+H/{z}"
        corners = ((left, top), (right, top), (left, bottom), (right, bottom))
        args = ":".join(f"x{k}='{x}':y{k}='{y}'" for k, (x, y) in enumerate(corners))
        return f"perspective={args}:interpolation=linear:eval=frame"
    z = factor("t")
    return (f"scale=w='2*round({w / 2:g}*{z})':h='2*round({h / 2:g}*{z})':eval=frame,"
            f"crop={w}:{h}:(iw-ow)*{ox:.6f}:(ih-oh)*{oy:.6f}")


def build_filtergraph(
    *,
    probe: VideoProbe,
    pieces: list[Piece],
    options: EditOptions,
    ass_name: str | None,
    fonts_dir: str | None,
    noise_floor_db: float | None = None,
    loudness: dict[str, float] | None = None,
    audio_level: str = "full",
    normalize: bool = True,
    effects: bool = False,
) -> tuple[str, str, str]:
    """Return `(filter_complex, video_label, audio_label)` for a single render pass.

    `effects`: input 1 is the finished track of sound effects, laid under the processed voice.
    """
    w, h = options.frame_size
    parts: list[str] = []
    concat_inputs: list[str] = []
    zw, zh = _even(w * ZOOM_FACTOR), _even(h * ZOOM_FACTOR)
    process_audio = probe.has_audio and options.audio_mode != "original"
    audio_parts, audio_labels = _audio_piece_parts(pieces) if process_audio else ([], [])

    for i, p in enumerate(pieces):
        parts.append(f"[0:v]trim=start={p.start:.9f}:end={p.end:.9f},setpts=PTS-STARTPTS[t{i}]")
        if probe.note_crop:
            # Every cut has the same source geometry. Composite once after concat.
            concat_inputs.append(f"[t{i}]")
            continue
        moving = (p.zoom or p.move is not None) and not p.matte
        fit_out = f"[z{i}]" if moving else f"[v{i}]"
        if p.matte:
            fit = _framed_chain(f"[t{i}]", fit_out, str(i), w, h, circle=False)
        else:
            fit, (ox, oy) = _fit_chain(probe, w, h, f"[t{i}]", fit_out, str(i), p.center, contain=p.contain)
        parts.append(fit)
        if moving:
            # Anchored on the face: it stays where it was while the frame grows around it.
            ox, oy = min(max(ox, 0.0), 1.0), min(max(oy, 0.0), 1.0)
            if p.move is not None:
                parts.append(f"[z{i}]{_camera_filter(p, w, h, ox, oy, probe.fps)},setsar=1[v{i}]")
            else:
                x0, y0 = int(round(ox * (zw - w))), int(round(oy * (zh - h)))
                parts.append(f"[z{i}]scale={zw}:{zh},crop={w}:{h}:{x0}:{y0},setsar=1[v{i}]")
        concat_inputs.append(f"[v{i}]")

    n = len(pieces)
    # A joint concat pads each short audio segment to the last video frame.
    # Keep the audio clock tied to the same cut intervals as remap_words.
    joined = f"{''.join(concat_inputs)}concat=n={n}:v=1:a=0"
    if probe.note_crop:
        x, y, side = probe.note_crop
        parts.append(f"{joined},crop={side}:{side}:{x}:{y}[note]")
        parts.append(_framed_chain("[note]", "[vc]", "n", w, h, circle=True, text=bool(ass_name)))
    else:
        parts.append(joined + "[vc]")
    if process_audio:
        parts.extend(audio_parts)
        parts.append(f"{''.join(audio_labels)}concat=n={n}:v=0:a=1[ac]")

    video_chain: list[str] = []
    if options.color:
        contrast, saturation, gamma = {
            "cinematic": (1.07, .87, 1.04), "luxury": (1.045, .95, 1.02),
            "business": (1.03, 1., 1.01), "premium": (1.04, 1.03, 1.015),
            "viral": (1.055, 1.11, 1.), "vlog": (1.025, 1.07, 1.03),
        }.get(options.captions, (1.035, 1.045, 1.))
        video_chain.append(f"eq=contrast={contrast}:saturation={saturation}:gamma={gamma}")
        if options.captions in ("viral", "karaoke", "pill", "word"):
            video_chain.append("unsharp=5:5:0.28:5:5:0.0")
    if ass_name:
        # concat emits microsecond PTS. Give libass rounded millisecond timestamps
        # so 399.999... ms cannot defer a 400 ms color change by an entire frame.
        video_chain.append("settb=1/1000")
        video_chain.append(_ass_filter(ass_name, fonts_dir))
    video_chain.append("format=yuv420p")
    parts.append("[vc]" + ",".join(video_chain) + "[vout]")

    a_out = ""
    if process_audio:
        chain = audio_post_chain(
            options, noise_floor_db=noise_floor_db, loudness=loudness, level=audio_level, normalize=normalize
        )
        if effects:
            # The voice keeps its level; the limiter only catches a shout that meets an effect.
            guard = ",alimiter=limit=0.97:attack=1:release=40:level=false" if filter_usable("alimiter") else ""
            parts.append(f"[ac]{chain}[voice]")
            parts.append(f"[voice][1:a]amix=inputs=2:duration=first:dropout_transition=0:normalize=0{guard}[aout]")
        else:
            parts.append(f"[ac]{chain}[aout]")
        a_out = "[aout]"
    elif probe.has_audio:
        a_out = _original_audio(parts, pieces, probe.duration_sec)

    return ";".join(parts), "[vout]", a_out


def video_bitrate_kbps(duration_sec: float, max_output_mb: int, audio_kbps: int = 160) -> int:
    """Max video bitrate that keeps the file under Telegram's bot upload limit."""
    if duration_sec <= 0:
        return 8000
    total_kbps = max_output_mb * 8 * 1024 * 1024 / 1000 / duration_sec * 0.92
    return int(max(600, min(8000, total_kbps - audio_kbps)))


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

# Phrase grouping used for the exported .srt file (sentence case, two lines of ~42 chars).
CaptionStyleForSrt = CaptionStyle(
    key="srt", title="srt", mode="phrase", font_name="", font_size=0, bold=False, uppercase=False,
    primary_color="", highlight_color="", outline_color="", back_color="", outline_width=0,
    shadow_depth=0, border_style=1, max_chars_per_line=42, max_lines=2, max_words=14,
    pop_animation=False, fade_ms=0,
)


class VideoEditor:
    """Coordinates analysis, transcription, AI editing, caption building and rendering."""

    def __init__(self, settings: Settings, ai: AiRouter) -> None:
        self.settings = settings
        self.ai = ai

    async def preview_source(self, input_path: Path, job_dir: Path) -> Path:
        """Take up to ten seconds around the first speech. Only the excerpt reaches STT."""
        probe = await probe_video(input_path, self.settings.ffprobe_bin)
        if probe.duration_sec <= 0 or probe.duration_sec > self.settings.duration_limit_with_grace:
            raise ValueError("Invalid source duration for preview")
        if probe.duration_sec <= PREVIEW_SEC:
            return input_path
        start = 0.
        ffmpeg = self.settings.ffmpeg_bin
        if probe.has_audio:
            scan = job_dir / "scan.wav"
            rc, _, _ = await _run_subprocess([
                ffmpeg, "-v", "error", "-y", "-i", str(input_path), "-vn", "-t", "120",
                "-ac", "1", "-ar", str(SAMPLE_RATE), str(scan),
            ])
            if not rc:
                samples = await asyncio.to_thread(load_wav_mono, scan)
                speech = await asyncio.to_thread(detect_speech_vad, samples)
                if speech:
                    start = max(0., min(speech[0][0] - .35, probe.duration_sec - PREVIEW_SEC))
        clip = job_dir / "preview.mkv"
        rc, _, err = await _run_subprocess([
            ffmpeg, "-v", "error", "-y", "-ss", f"{start:.3f}", "-i", str(input_path),
            "-t", str(PREVIEW_SEC), "-map", "0:v:0", "-map", "0:a:0?",
            "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-c:v", "libx264", "-preset", "veryfast",
            "-crf", "16", "-pix_fmt", "yuv420p", "-threads", str(self.settings.ffmpeg_threads),
            "-c:a", "pcm_s16le", "-ac", "2", str(clip),
        ])
        if rc:
            raise RuntimeError(f"Preview extraction failed: {err[-240:]}")
        return clip

    async def process_video(
        self,
        *,
        job_id: int,
        input_path: Path,
        job_dir: Path,
        options: EditOptions,
        progress: ProgressCallback | None = None,
        caption_plan: CaptionPlan | None = None,
        video_note: bool = False,
    ) -> EditResult:
        """Process a video end-to-end inside `job_dir`, bounded by a duration-scaled timeout."""
        probe = await probe_video(input_path, self.settings.ffprobe_bin)
        return await asyncio.wait_for(
            self._process_impl(
                job_id=job_id,
                input_path=input_path.resolve(),
                job_dir=job_dir.resolve(),
                options=options.normalized(),
                progress=progress,
                caption_plan=caption_plan,
                video_note=video_note,
            ),
            timeout=self.settings.timeout_for(probe.duration_sec),
        )

    async def _report(self, progress: ProgressCallback | None, stage: str, frac: float) -> None:
        if progress is None:
            return
        try:
            await progress(stage, frac)
        except Exception:  # progress must never break a render
            logger.debug("progress callback failed", exc_info=True)

    async def _transcribe(
        self,
        audio_wav: Path,
        language: str | None,
        duration: float,
        progress: ProgressCallback | None,
    ) -> Transcript:
        backend = self.settings.transcribe_backend
        use_api = backend in ("auto", "api") and self.ai.enabled("transcribe")
        # Same audio (a video sent again with other settings) => reuse the transcript: no API
        # call, no CPU-heavy local Whisper run.
        audio_sha = await asyncio.to_thread(_file_sha256, audio_wav)
        stt = self.ai.usable("transcribe")[0].label if use_api else "local"
        local_key = "|".join((self.settings.whisper_model, self.settings.whisper_model_uz,
                              self.settings.whisper_model_kk, str(self.settings.whisper_beam_size),
                              ",".join(self.settings.ai.auto_languages)))
        ckey = cache_key(
            "transcript-v3", audio_sha, language or "auto", stt,
            ",".join(self.settings.ai.auto_languages) if use_api else local_key,
            "|".join(self.settings.stt_vocabulary),
        )
        cached = await self.ai.cache.get(ckey)
        if isinstance(cached, dict) and cached.get("words"):
            self.ai.cache_hits += 1
            logger.info("Transcript served from cache.")
            return _transcript_from_cache(cached)
        if use_api:
            try:
                payload = await transcribe_via_api(
                    audio_wav, language=language, prompt=stt_prompt(language, self.settings.stt_vocabulary),
                    ai=self.ai,
                )
            except Exception:  # noqa: BLE001 - cloud STT is optional; local Whisper still works
                logger.exception("Cloud transcription crashed; using local faster-whisper.")
                payload = None
            if payload is not None:
                t = transcript_from_api(payload, language)
                if t.words:
                    if payload.get("stt_best", True):  # keep only the best service's transcript
                        await self.ai.cache.set(ckey, _transcript_to_cache(t))
                    return t
            logger.info("API transcription unavailable; using local faster-whisper.")
            ckey = cache_key(
                "transcript-v3", audio_sha, language or "auto", "local",
                local_key,
                "|".join(self.settings.stt_vocabulary),
            )

        loop = asyncio.get_running_loop()
        last_sent = [0.0]

        def report_sync(frac: float) -> None:
            if progress and frac - last_sent[0] >= 0.1:
                last_sent[0] = frac
                asyncio.run_coroutine_threadsafe(self._report(progress, "transcribe", frac), loop)

        t = await asyncio.to_thread(_local_transcript, audio_wav, self.settings, language, duration, report_sync)
        if t.words:
            await self.ai.cache.set(ckey, _transcript_to_cache(t))
        return t

    async def _recognition_audio(self, audio_wav: Path, job_dir: Path) -> Path:
        """A copy of the speech that is easier to recognise: rumble below 70 Hz cut and quiet
        sentences (said away from the mic, at the end of a breath) brought up to the level of
        the rest, at most +14 dB so pauses stay quiet. Same timeline, so word times hold.
        Any problem -> the raw track, never an error."""
        if not (filter_usable("highpass") and filter_usable("dynaudnorm")):
            return audio_wav
        out = job_dir / "voice.wav"
        rc, _out, err = await _run_subprocess(
            [self.settings.ffmpeg_bin, "-y", "-i", str(audio_wav), "-af", RECOGNITION_FILTER,
             "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le", str(out)]
        )
        if rc != 0 or not out.exists() or out.stat().st_size <= 44:
            logger.warning("Could not prepare audio for recognition; using it as is: %s", err.strip()[-200:])
            return audio_wav
        return out

    def _can_listen(self, audio_wav: Path | None, duration: float) -> bool:
        if audio_wav is None or not self.ai.enabled("listen"):
            return False
        if duration > self.settings.ai_listen_max_min * 60:
            logger.info("Audio check skipped: %.0f min is over AI_LISTEN_MAX_MIN.", duration / 60)
            return False
        return True

    async def _listen_audio(
        self, audio_wav: Path, job_dir: Path, start: float = 0.0, end: float | None = None, name: str = "listen.mp3"
    ) -> tuple[bytes, str] | None:
        """Small mono MP3 of the speech (or of one stretch of it) for a model that hears audio.
        Tokens are per second, so the size only matters for upload."""
        mp3 = job_dir / name
        cmd = [self.settings.ffmpeg_bin, "-y"]
        if start > 0:
            cmd += ["-ss", f"{start:.3f}"]
        cmd += ["-i", str(audio_wav)]
        if end is not None:
            cmd += ["-t", f"{max(0.5, end - start):.3f}"]
        # The audio check bills by seconds, not bytes: a cleaner 64k copy costs nothing extra
        # and keeps consonants (s/sh/ch, Kazakh қ ғ) distinct.
        cmd += ["-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", "64k", str(mp3)]
        rc, _out, err = await _run_subprocess(cmd)
        if rc != 0 or not mp3.exists():
            logger.warning("Could not prepare audio for the AI check: %s", err.strip()[-200:])
            return None
        return mp3.read_bytes(), "mp3"

    async def _listen_plan(
        self, sentences: list[Sentence], language: str | None, *, cut: bool, hook: bool,
        audio_wav: Path, job_dir: Path, raw_wav: Path | None = None,
    ) -> EditPlan:
        """Check the leveled speech, then verify each draft against the original recording."""
        texts = [s.text for s in sentences]
        times = [(s.start, s.end) for s in sentences]
        vocab = self.settings.stt_vocabulary
        windows = listen_windows(times, self.settings.ai_listen_window_sec)
        lines = list(texts)
        langs: list[str | None] = [None] * len(texts)
        heard_any = False
        audited = True
        for k, win in enumerate(windows):
            single = len(windows) == 1
            ws = 0. if single and times[win[-1]][1] <= self.settings.ai_listen_window_sec else max(0., times[win[0]][0] - .4)
            we = times[win[-1]][1] + .4
            window_times = [(times[i][0] - ws, times[i][1] - ws) for i in win]
            originals = [texts[i] for i in win]
            audio = await self._listen_audio(audio_wav, job_dir, ws, we, name=f"listen{k}.mp3")
            sub = EditPlan()
            if audio:
                sub = await edit_transcript(
                    originals, language=language, ai=self.ai, cut=single and cut, fix=True, hook=single and hook,
                    times=window_times, audio=audio, vocabulary=vocab,
                )
            # The original retains quiet consonants and transients affected by levelling.
            # A failure of the audit must not discard good work from the first pass.
            if raw_wav is not None and self.settings.ai_full_review:
                try:
                    raw = await self._listen_audio(raw_wav, job_dir, ws, we, name=f"audit{k}.mp3")
                    if raw:
                        check = await edit_transcript(
                            sub.lines or originals, language=language, ai=self.ai,
                            cut=single and cut, fix=True, hook=single and hook, times=window_times,
                            audio=raw, vocabulary=vocab, audit_source=originals,
                        )
                        if check.lines is not None:
                            check.audited = sub.lines is not None
                            check.langs = check.langs or sub.langs
                            if check.lines == sub.lines:
                                if check.cut is None:
                                    check.cut = sub.cut
                                if not check.title:
                                    check.title, check.caption = sub.title, sub.caption
                                check.emphasis = check.emphasis or sub.emphasis
                            sub = check
                except Exception:
                    logger.warning("Speech audit unavailable for window %d", k + 1, exc_info=True)
            if single:
                return sub
            audited = audited and sub.audited
            if sub.lines is None:
                continue
            heard_any = True
            for j, i in enumerate(win):
                lines[i] = sub.lines[j]
                if sub.langs:
                    langs[i] = sub.langs[j]
        if not heard_any:
            return EditPlan()
        plan = EditPlan(lines=lines, langs=langs, heard=True, audited=audited)
        if cut or hook:
            real = [i for i in range(len(lines)) if not _is_gap_text(lines[i])]
            if real:
                tp = await edit_transcript(
                    [lines[i] for i in real], language=language, ai=self.ai, cut=cut, fix=False, hook=hook,
                    vocabulary=vocab,
                )
                if tp.cut is not None:
                    plan.cut = {real[j] for j in tp.cut if 0 <= j < len(real)}
                plan.title, plan.caption, plan.emphasis = tp.title, tp.caption, tp.emphasis
        return plan

    async def _smart_plan(
        self, sentences: list[Sentence], language: str | None, *, cut: bool, fix: bool, hook: bool,
        audio_wav: Path | None, job_dir: Path | None,
    ) -> EditPlan:
        """No routine second transcription. At most one gap batch and one semantic text request."""
        texts = [s.text for s in sentences]
        plan = EditPlan(lines=texts.copy(), langs=[None] * len(texts))
        gap_ids = [i for i, s in enumerate(sentences) if s.gap]
        if gap_ids and audio_wav and job_dir and fix:
            packed = job_dir / "gaps.wav"
            times = await asyncio.to_thread(_pack_gaps, audio_wav, packed, [sentences[i] for i in gap_ids])
            audio = await self._listen_audio(packed, job_dir)
            if audio:
                heard = await edit_transcript([GAP_TEXT] * len(times), language=language, ai=self.ai, cut=False,
                                              fix=True, hook=False, times=times, audio=audio,
                                              vocabulary=self.settings.stt_vocabulary)
                if heard.lines:
                    for j, i in enumerate(gap_ids):
                        plan.lines[i] = heard.lines[j]
                        plan.langs[i] = heard.langs[j] if heard.langs else None
        review_cut, review_fix = review_flags(sentences, cut, fix)
        real = [i for i, line in enumerate(plan.lines) if not _is_gap_text(line)]
        hook = hook and sum(len(plan.lines[i].split()) for i in real) >= 4
        if not real or not (hook or review_cut or review_fix):
            return plan
        # Bound context for long clips. Keep both opening and conclusion for a truthful hook.
        limit = 3600 if review_fix or review_cut else 1600
        chosen = []
        for i in dict.fromkeys([real[0], real[-1], *real]):
            if len(plan.lines[i]) <= limit:
                chosen.append(i)
                limit -= len(plan.lines[i])
        chosen.sort()
        if len(chosen) != len(real):
            review_cut = False  # incomplete context cannot justify deleting material
        sub = await edit_transcript([plan.lines[i] for i in chosen], language=language, ai=self.ai,
                                    cut=review_cut, fix=review_fix, hook=hook, vocabulary=self.settings.stt_vocabulary)
        if sub.cut is not None:
            plan.cut = {chosen[j] for j in sub.cut}
        if sub.lines:
            for j, i in enumerate(chosen):
                plan.lines[i] = sub.lines[j]
                plan.langs[i] = sub.langs[j] if sub.langs else None
        plan.title, plan.caption, plan.emphasis = sub.title, sub.caption, sub.emphasis
        return plan

    async def _ai_edit(
        self, sentences: list[Sentence], language: str | None, *, cut: bool, fix: bool, hook: bool,
        audio_wav: Path | None = None, job_dir: Path | None = None, extras: dict | None = None,
        speech: list[tuple[float, float]] | None = None,
        smart: bool = False, raw_wav: Path | None = None,
    ) -> tuple[set[int], list[list[Word]], str | None, str | None]:
        """Review speech and plan cuts and the hook, with local fallbacks.

        With `audio_wav`, a model that hears the recording corrects every word (mixed languages
        included) and writes the speech that recognition missed (`Sentence.gap`); if that
        fails, the same request is made from the transcript text alone (gaps then stay empty).
        Returns (sentence ids to remove, words of every sentence after text correction,
        hook title, post caption). `extras`, when given, receives "emphasis": the key words
        the model chose to colour (None when it chose none).
        """
        texts = [s.text for s in sentences]
        plan: EditPlan | None = None
        if smart:
            plan = await self._smart_plan(sentences, language, cut=cut, fix=fix, hook=hook,
                                          audio_wav=audio_wav, job_dir=job_dir)
        elif audio_wav is not None and job_dir is not None and fix:
            plan = await self._listen_plan(sentences, language, cut=cut, hook=hook,
                                           audio_wav=audio_wav, job_dir=job_dir, raw_wav=raw_wav)
            if plan.lines is None:
                plan = None
        if plan is None:
            real = [i for i, s in enumerate(sentences) if not s.gap]
            sub = await edit_transcript(
                [texts[i] for i in real], language=language, ai=self.ai, cut=cut, fix=fix, hook=hook,
                vocabulary=self.settings.stt_vocabulary,
            ) if real else EditPlan()
            plan = EditPlan(title=sub.title, caption=sub.caption, emphasis=sub.emphasis)
            if sub.cut is not None:
                plan.cut = {real[j] for j in sub.cut if 0 <= j < len(real)}
            if sub.lines is not None:
                plan.lines = list(texts)
                plan.langs = [None] * len(texts)
                for j, i in enumerate(real):
                    plan.lines[i] = sub.lines[j]
                    plan.langs[i] = sub.langs[j] if sub.langs else None
        remove: set[int] = set()
        if cut:
            remove = cap_removals(sentences, protect_cuts(sentences, plan))
        fixed: list[list[Word]] = []
        filled = 0
        for i, sent in enumerate(sentences):
            line = plan.lines[i] if plan.lines is not None else None
            lang = (plan.langs[i] if plan.langs else None) or language
            if sent.gap:
                ws = [] if i in remove or _is_gap_text(line) else spread_words(line or "", sent.start, sent.end)
                filled += bool(ws)
            else:
                ws = list(sent.words)
                if line is not None and i not in remove and line != sent.text:
                    ws = apply_text_corrections(ws, line, speech)
                else:
                    lang = None  # text unchanged: nothing to convert
            if lang == "uz" and line and not looks_russian(line):
                # Audio review writes Uzbek in Latin. Keep Cyrillic code switches in
                # a mixed line intact, including content words with no Russian marker.
                mixed = re.search("[a-zA-Z]{2}", line) and re.search("[а-яА-ЯёЁ]", line)
                if not mixed:
                    ws = [w if looks_russian(w.text) else replace(w, text=uz_cyr_to_lat(w.text)) for w in ws]
            fixed.append(ws)
        if filled:
            logger.info("Speech missed by recognition captioned from the audio check: %d stretch(es).", filled)
        if extras is not None:
            extras["emphasis"] = plan.emphasis
            extras["audited"] = plan.audited
            if plan.heard and plan.langs:
                durations: dict[str, float] = {}
                for i, (code, sent) in enumerate(zip(plan.langs, sentences)):
                    if code and fixed[i] and i not in remove:
                        durations[code] = durations.get(code, 0.) + (sent.end - sent.start)
                if durations:
                    extras["language"] = max(durations, key=durations.get)
        return remove, fixed, plan.title, plan.caption

    async def _process_impl(
        self,
        *,
        job_id: int,
        input_path: Path,
        job_dir: Path,
        options: EditOptions,
        progress: ProgressCallback | None,
        caption_plan: CaptionPlan | None = None,
        video_note: bool = False,
    ) -> EditResult:
        probe = await probe_video(input_path, self.settings.ffprobe_bin)
        if probe.duration_sec <= 0:
            raise RuntimeError("Could not determine video duration.")
        if probe.duration_sec > self.settings.duration_limit_with_grace:
            raise ValueError(
                f"Video duration {probe.duration_sec:.1f}s exceeds limit of {self.settings.max_duration_sec}s."
            )

        crop = await note_crop(input_path, probe, self.settings.ffmpeg_bin, video_note)
        if crop:
            probe = replace(probe, note_crop=crop)
        if caption_plan is not None:
            return await self._finish_edit(
                job_id=job_id, input_path=input_path, job_dir=job_dir, probe=probe, options=options,
                plan=caption_plan, notes=[], progress=progress, correction=True,
            )

        selected_style = None
        if options.auto_style and not probe.has_audio:
            selected_style = choose_style([], probe.duration_sec)
            options = apply_preset(selected_style, options)
        style = options.caption_style
        profile = options.cut_profile
        notes: list[str] = []
        keep: list[tuple[float, float]] = [(0.0, probe.duration_sec)]
        words: list[Word] = []
        language: str | None = None
        transcript: Transcript | None = None
        removed_sentences = 0
        title: str | None = None
        post_caption: str | None = None
        noise_floor_db: float | None = None
        voice_db: float | None = None
        emphasis: set[str] | None = None  # key words the AI chose to colour (None = local rule)

        needs_speech = probe.has_audio and (
            profile.enabled or style.mode != "none" or options.srt or options.hook
        )
        if needs_speech or (probe.has_audio and options.audio_mode == "natural"):
            await self._report(progress, "audio", 0.0)
            audio_wav = job_dir / "audio.wav"
            rc, _out, err = await _run_subprocess(
                [self.settings.ffmpeg_bin, "-y", "-i", str(input_path), "-vn", "-ac", "1",
                 "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le", str(audio_wav)]
            )
            if rc != 0:
                raise RuntimeError(f"Audio extraction failed: {err.strip()[-300:]}")

            # Natural also needs the noise floor for edits with captions and cutting off.
            audio = await asyncio.to_thread(load_wav_mono, audio_wav)
            env = await asyncio.to_thread(energy_envelope_db, audio)
            noise_floor_db = noise_floor_from_envelope(env)
            voice_db = sfx.voice_level(env)
            logger.info("job_id=%d audio=%s noise floor %s dBFS", job_id, options.audio_mode,
                        None if noise_floor_db is None else round(noise_floor_db, 1))

        if needs_speech:
            # Recognition hears an evened-out copy (quiet sentences brought up, rumble cut);
            # the raw track stays for the speech map and the noise measurement.
            voice_wav = await self._recognition_audio(audio_wav, job_dir)

            await self._report(progress, "transcribe", 0.0)
            lang_arg = None if options.language == "auto" else options.language
            lang_arg = lang_arg or self.settings.whisper_language
            try:
                transcript = await self._transcribe(voice_wav, lang_arg, probe.duration_sec, progress)
            except Exception:
                # If a model download failed, the listen provider can still recover
                # spoken segments directly from the VAD timeline.
                if not (self.settings.ai_full_review and (style.mode != "none" or options.srt)
                        and self._can_listen(audio_wav, probe.duration_sec)):
                    raise
                logger.warning("Recognition failed, recovering from audio", exc_info=True)
                transcript = Transcript([], [], lang_arg, backend="listen")
            language = transcript.language
            if options.auto_style:
                selected_style = choose_style([w.text for w in transcript.words], probe.duration_sec)
                options = apply_preset(selected_style, options)
                style, profile = options.caption_style, options.cut_profile
            if not transcript.words:
                notes.append("note.no_speech")  # still reframed and cleaned, just nothing to cut or caption
            await self._report(progress, "analyze", 0.0)

            # Fine speech map (Silero VAD refined by energy) drives both cutting and timing.
            vad = await asyncio.to_thread(detect_speech_vad, audio)
            speech = refine_with_energy(vad, env) if vad is not None else None

            all_words = transcript.words
            if speech:
                all_words = snap_words_to_speech(all_words, speech)
            heard_words = list(all_words)  # every recognised word, before filler/retake removal
            cut_spans: list[tuple[float, float]] = []
            # Review the uncut recording. A model must hear both attempts and any
            # short replies before any local removal is considered.
            want_cut = profile.enabled and options.smart_cut
            want_fix = style.mode != "none" or options.srt
            can_listen = want_fix and self._can_listen(audio_wav, probe.duration_sec)
            gaps: list[tuple[float, float]] = []
            if can_listen and speech:
                if self.settings.ai_full_review:
                    gaps = find_missed_speech(speech, heard_words, min_len=.32, pad=.08,
                                              max_gaps=len(speech) + len(heard_words))
                    # Even if the first recognizer returned no text, keep gaps within
                    # a review window and spread the recovered words over short spans.
                    gaps = [(start, min(end, start + 12)) for a, end in gaps
                            for start in (a + 12 * i for i in range(math.ceil((end - a) / 12)))]
                else:
                    gaps = find_missed_speech(speech, heard_words)
                    # Limit the extra listen pass in economy mode.
                    budget = min(45., self.settings.ai_listen_window_sec)
                    limited = []
                    for a, b in gaps:
                        stop = min(b, a + budget - .16)
                        if stop - a >= 1:
                            limited.append((a, stop))
                            budget -= stop - a + .16
                    gaps = limited
                if gaps:
                    logger.info("job_id=%d speech with no recognised words: %s", job_id,
                                [(round(a, 1), round(b, 1)) for a, b in gaps])
            if (all_words or gaps) and (want_cut or want_fix or options.hook):
                sentences = sorted(split_sentences(all_words, max_gap=.45 if gaps else .7)
                                   + gap_sentences(gaps), key=lambda x: x.start)
                extras: dict = {}
                try:
                    remove, fixed_words, title, post_caption = await self._ai_edit(
                        sentences, lang_arg if can_listen else language, cut=want_cut, fix=want_fix, hook=options.hook,
                        raw_wav=audio_wav if can_listen and self.settings.ai_full_review else None,
                        audio_wav=voice_wav if can_listen else None, job_dir=job_dir, extras=extras, speech=speech,
                        smart=not self.settings.ai_full_review or not want_fix,
                    )
                    emphasis = emphasis_words(extras.get("emphasis"))
                    if not lang_arg:
                        language = extras.get("language", language)
                except Exception:  # noqa: BLE001 - AI polish is optional: keep the video going
                    logger.exception("job_id=%d AI edit step failed; using the transcript as is.", job_id)
                    remove = cap_removals(sentences, find_retakes_local(sentences)) if want_cut else set()
                    fixed_words = [[] if s.gap else list(s.words) for s in sentences]
                    title = post_caption = None
                if want_fix and self.settings.ai_full_review:
                    if extras.get("audited"):
                        notes.append("note.audited")
                    elif self.ai.enabled("listen"):
                        notes.append("note.partial_review")
                    else:
                        notes.append("note.no_review")
                for i in sorted(remove):
                    sent = sentences[i]
                    cut_spans.append((sent.start - 0.02, sent.end + 0.02))
                    logger.info("job_id=%d drops sentence: %r", job_id, sent.text)
                removed_sentences += len(remove)
                all_words = [w for i, ws in enumerate(fixed_words) if i not in remove for w in ws]
                if all_words and "note.no_speech" in notes:
                    notes.remove("note.no_speech")  # recognition heard nothing, the audio check did

            if profile.enabled:
                if options.fillers:
                    filler_ids = set(find_verbal_fillers(all_words))
                    filler_ids.update(i for i, word in enumerate(all_words) if is_filler(word.text))
                    if len(filler_ids) < len(all_words):
                        cut_spans.extend((all_words[i].start, all_words[i].end) for i in filler_ids)
                        all_words = [w for i, w in enumerate(all_words) if i not in filler_ids]
                if want_cut:
                    dropped: set[int] = set()
                    for a, b in find_repeated_phrases(all_words):
                        dropped.update(range(a, b))
                        cut_spans.append((all_words[a].start, all_words[b - 1].end))
                        removed_sentences += 1
                    all_words = [w for i, w in enumerate(all_words) if i not in dropped]
                # An unmatched short VAD event may be a real "yes" or "no".
                # Keep it unless the review explicitly identified a false start.
                voiced = list(speech or []) + [(w.start, w.end) for w in all_words]
                if not voiced:
                    voiced = [(s, e) for s, e, _ in transcript.segments]
                # Do not let a padded retake cut clip the consonant of its neighbour.
                cut_spans = subtract_spans(cut_spans, [(w.start, w.end) for w in all_words])
                keep = compute_keep_intervals(voiced, probe.duration_sec, profile, cut_spans, phrasing=all_words)
                if keep != [(0.0, probe.duration_sec)]:
                    keep = snap_to_frames(keep, probe.fps, probe.duration_sec) or [(0.0, probe.duration_sec)]
            if style.key in PRO_STYLES and all_words:
                all_words = await asyncio.to_thread(speech_accents, all_words, env)
            source_words = all_words
            words = separate_word_times(remap_words(all_words, keep))
            if want_fix and any(w.estimated for w in words):
                words = await asyncio.to_thread(align_edited_words, words, audio, keep, self.settings, language)
        else:
            source_words = []

        edited_duration = sum(e - s for s, e in keep)

        camera = CAMERAS.get(options.captions)
        pieces = plan_pieces(keep, source_words, zoom=options.zoom and not crop and bool(camera and camera.tight), fps=probe.fps, emphasis=emphasis,
                             min_shot_sec={"viral": 1.7, "premium": 3.6, "vlog": 2.1}.get(style.key, 2.4))
        if not crop and self._framing_matters(probe, options):
            lights: list[tuple[float, float]] = []
            track = await detect_face_track(input_path, probe, self.settings.ffmpeg_bin, lights)
            if probe.width and probe.height:
                pieces = frame_pieces(pieces, track, lights, probe, *options.frame_size)
            # A detector failure is different from a successful scan without faces: keep the
            # full frame and the usual text place, just without the punch-in that could hide a face.
            if not lights and not track and (title or (words and style.mode != "none")):
                logger.warning("job_id=%d face detection unavailable; captions use the default place", job_id)
                pieces = [replace(piece, zoom=False) for piece in pieces]
        if options.zoom and not crop:
            pieces = plan_camera(pieces, camera)

        plan = CaptionPlan(
            selected_style=selected_style,
            words=words, pieces=pieces, duration=edited_duration, cut_count=max(0, len(keep) - 1),
            removed_sentences=removed_sentences, language=language, title=title,
            emphasis=sorted(emphasis) if emphasis is not None else None, noise_floor_db=noise_floor_db,
            voice_db=voice_db,
        )
        return await self._finish_edit(
            job_id=job_id, input_path=input_path, job_dir=job_dir, probe=probe, options=options,
            plan=plan, notes=notes, progress=progress, post_caption=post_caption,
        )

    async def _finish_edit(
        self, *, job_id: int, input_path: Path, job_dir: Path, probe: VideoProbe,
        options: EditOptions, plan: CaptionPlan, notes: list[str], progress: ProgressCallback | None,
        post_caption: str | None = None, correction: bool = False,
    ) -> EditResult:
        if plan.selected_style in PRO_STYLES:
            options = apply_preset(plan.selected_style, options)
            notes.append("pr." + plan.selected_style)
        style = options.caption_style
        edited_duration = plan.duration
        pieces = plan.pieces
        title = plan.title
        emphasis = set(plan.emphasis) if plan.emphasis is not None else None
        w, h = options.frame_size
        cues = build_cues(plan.words, style, edited_duration)
        srt_path: Path | None = None
        if options.srt and plan.words:
            srt_path = job_dir / f"subtitles_{job_id}.srt"
            write_srt(build_cues(plan.words, CaptionStyleForSrt, edited_duration), srt_path)

        async def repair_progress(_stage: str, frac: float) -> None:
            await self._report(progress, "repair", frac)

        # Reuse the source, timed speech and cuts. Never transcribe the upload twice
        # or render on top of the already compressed, captioned first attempt.
        check_faces = True
        for retry in range(2):
            render_progress = repair_progress if retry else progress
            # Captions are written after face tracking, so they can step off the speaker's face.
            ass_name: str | None = None
            if (cues and style.mode != "none") or title:
                ass_name = "captions.ass"
                times = []
                t = 0.
                for piece in pieces:
                    times.append((t, t + piece.end - piece.start))
                    t = times[-1][1]
                # A close face moves the text lower or makes it smaller; it never letterboxes.
                near_face = write_ass_subtitles(
                    cues, style, job_dir / ass_name, width=w, height=h, position=options.position,
                    title=title, title_duration=min(3.2, edited_duration), emphasis=emphasis,
                    avoid=face_zones(pieces, probe, w, h),
                    bright=[span for span, p in zip(times, pieces) if p.bright and not p.matte],
                )
                if near_face:
                    # Placed over the chin or forehead on purpose: don't re-render to "fix" it.
                    check_faces = False
            effects = plan_effects(pieces, cues, options, style, emphasis, title)
            output_path, render_notes = await self._render(
                effects=effects, voice_db=plan.voice_db,
                job_id=job_id, input_path=input_path, job_dir=job_dir, probe=probe, pieces=pieces,
                options=options, ass_name=ass_name, duration=edited_duration,
                noise_floor_db=plan.noise_floor_db, progress=render_progress,
                require_captions=bool(retry) or (correction and style.mode != "none"),
            )
            await self._report(progress, "recheck" if retry else "check", 0.)
            try:
                if "note.no_burned_captions" in render_notes:
                    raise LayoutError("Requested captions missing from render")
                w, h = await self._verify_render(output_path, probe, pieces, options, ass_name, edited_duration,
                                                 check_faces=check_faces)
                break
            except RenderError as exc:
                logger.warning("job_id=%d output check %d failed: %s", job_id, retry + 1, exc)
                if retry:
                    raise
                layout = isinstance(exc, LayoutError)
                # Text near a face: smaller and lower on the full frame, then accept it.
                face = isinstance(exc, FaceOverlapError)
                check_faces = not face
                pieces = [replace(still(p), matte=p.matte or (layout and not face and not probe.note_crop))
                          for p in pieces]
                options = replace(options, zoom=False, color=False)
                if layout:
                    options = replace(options, motion="off", size="small")
                    style = options.caption_style
        plan = replace(plan, pieces=pieces)
        notes += render_notes
        editable = bool(cues) and (
            options.srt or (style.mode != "none" and "note.no_burned_captions" not in notes)
        )
        logger.info(
            "job_id=%d rendered: %.1fs -> %.1fs pieces=%d cuts=%d retakes=%d cues=%d lang=%s correction=%s",
            job_id, probe.duration_sec, edited_duration, len(pieces), plan.cut_count,
            plan.removed_sentences, len(cues), plan.language, correction,
        )
        return EditResult(
            output_path=output_path,
            original_duration_sec=probe.duration_sec,
            edited_duration_sec=edited_duration,
            subtitle_count=len(cues) if style.mode != "none" else 0,
            cut_count=plan.cut_count,
            width=w,
            height=h,
            language=plan.language,
            srt_path=srt_path,
            post_caption=post_caption,
            notes=notes,
            removed_sentences=plan.removed_sentences,
            caption_plan=replace(plan, words=[word for cue in cues for word in cue.words]) if editable else None,
        )

    async def _verify_render(
        self, path: Path, probe: VideoProbe, pieces: list[Piece], options: EditOptions,
        ass_name: str | None, duration: float, check_faces: bool = True,
    ) -> tuple[int, int]:
        if not path.is_file() or not 0 < path.stat().st_size <= self.settings.max_output_mb * 1024 * 1024:
            raise RenderError("Empty, missing or oversized output")
        try:
            info = await _probe_info(path, self.settings.ffprobe_bin)
            size = check_streams(info, options.frame_size, duration, probe.has_audio, probe.fps)
        except RenderError:
            raise
        except (RuntimeError, ValueError, TypeError) as exc:
            raise RenderError("Invalid output metadata") from exc
        w, h = options.frame_size
        subtitles = _ass_filter(ass_name, self._fonts_dir_rel(path.parent)) if ass_name else None
        samples = Samples()
        if probe.note_crop:
            samples.diameter = _note_diameter(w, h, bool(subtitles)) * 360 / w
        elif subtitles and all(p.matte for p in pieces):
            samples.protected_height = _picture_height(w, h, False) * 360 / w
        elif subtitles and check_faces:
            samples.faces = _review_faces
        await inspect_frames(path.resolve(), self.settings.ffmpeg_bin, (w, h), probe.has_audio,
                             subtitles, samples, self.settings.ffmpeg_threads)
        logger.info("Output verified: %dx%d, %d visual samples, %d text checks", *size, samples.count, samples.checked)
        return size

    async def _measure_loudness(
        self, input_path: Path, pieces: list[Piece], options: EditOptions, noise_floor_db: float | None
    ) -> tuple[dict[str, float] | None, bool]:
        """First loudness pass over the edited audio only (no video decoding, a second or two).

        Returns the stats for linear loudnorm (None if unavailable) and whether the audio is silent.
        """
        cmd = [
            self.settings.ffmpeg_bin, "-hide_banner", "-nostats", "-i", str(input_path),
            "-filter_complex", build_audio_measure_graph(pieces, options, noise_floor_db),
            "-map", "[aout]", "-f", "null", "-",
        ]
        try:
            rc, _out, err = await _run_subprocess(cmd)
        except OSError:
            logger.warning("Loudness measurement could not start.", exc_info=True)
            return None, False
        silent = rc == 0 and loudnorm_input_silent(err)
        stats = parse_loudnorm_stats(err) if rc == 0 else None
        if stats is None and not silent:
            logger.info("Loudness measurement unavailable (rc=%d); using one-pass loudnorm.", rc)
        return stats, silent

    def _render_cmd(
        self, input_path: Path, output_path: Path, filter_complex: str, v_label: str, a_label: str,
        vkbps: int, preset: str, *, audio_codec: str = "aac", effects: Path | None = None,
    ) -> list[str]:
        cmd = [
            self.settings.ffmpeg_bin, "-y", "-hide_banner", "-nostats", "-progress", "pipe:1",
            "-i", str(input_path), *(("-i", str(effects)) if effects else ()),
            "-filter_complex", filter_complex,
            "-filter_complex_threads", str(self.settings.ffmpeg_threads),
            "-map", v_label,
        ]
        if a_label and audio_codec == "aac":
            cmd += ["-map", a_label, "-c:a", "aac", "-b:a", "160k", "-ar", "48000"]
        elif a_label:
            cmd += ["-map", a_label, "-c:a", audio_codec]
            if audio_codec == "alac":
                cmd += ["-sample_fmt:a", "s32p"]
        else:
            cmd += ["-an"]
        cmd += [
            "-c:v", "libx264", "-preset", preset,
            "-crf", str(self.settings.video_crf), "-profile:v", "high",
            "-maxrate", f"{vkbps}k", "-bufsize", f"{vkbps * 2}k",
            "-threads", str(self.settings.ffmpeg_threads),
            "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            str(output_path),
        ]
        return cmd

    async def _render(
        self,
        *,
        job_id: int,
        input_path: Path,
        job_dir: Path,
        probe: VideoProbe,
        pieces: list[Piece],
        options: EditOptions,
        ass_name: str | None,
        duration: float,
        noise_floor_db: float | None,
        progress: ProgressCallback | None,
        require_captions: bool = False,
        effects: list[sfx.Effect] | None = None,
        voice_db: float | None = None,
    ) -> tuple[Path, list[str]]:
        """Render the edit, stepping down until FFmpeg succeeds, then fit Telegram's limit.

        1. the full edit; 2. safe mode (no zoom, no colour, no sound effects, faster encoder) for memory trouble or
        an odd input; 3. safe mode with basic audio (high-pass + loudness) when an audio clean-up
        filter fails on this FFmpeg build; 4. untouched audio; 5. without burned-in captions as a
        last resort (the user is told). Returns the file and notes for the user.
        """
        await self._report(progress, "render", 0.0)
        notes: list[str] = []
        loudness: dict[str, float] | None = None
        silent = False
        original = probe.has_audio and options.audio_mode == "original"
        if probe.has_audio and options.audio_mode == "studio":
            loudness, silent = await self._measure_loudness(input_path, pieces, options, noise_floor_db)
        # Nothing to normalise in silence, and loudnorm breaks on short silence (see LOUDNORM_MIN_SEC).
        normalize = not silent and not (loudness is None and duration < LOUDNORM_MIN_SEC)
        if not normalize and options.audio_mode == "studio":
            logger.info("job_id=%d audio is %s; loudness normalisation skipped.", job_id,
                        "silent" if silent else f"short ({duration:.1f}s) and unmeasured")
        output_path = job_dir / f"edited_{job_id}.mp4"
        vkbps = video_bitrate_kbps(duration, self.settings.max_output_mb)
        safe_pieces = [still(p) for p in pieces]
        safe_options = replace(options, zoom=False, color=False, sfx=False)
        # Effects need a voice track that is processed anyway: "Original" stays bit for bit. The track
        # has the recording's own channels, because mixing mono into stereo would make the voice mono.
        sounds: Path | None = None
        if effects and options.sfx and probe.channels in (1, 2) and not original:
            sounds = job_dir / "effects.wav"
            level = sfx.STUDIO_VOICE_DB if options.audio_mode == "studio" else voice_db
            try:
                if not await asyncio.to_thread(sfx.write_track, sounds, effects, duration, level,
                                               probe.channels):
                    sounds = None
            except Exception:  # a video without the extra sounds is still a good video
                logger.exception("job_id=%d sound effects skipped", job_id)
                sounds = None
        candidates = [
            (pieces, options, self.settings.ffmpeg_preset, "full", ass_name),
            (safe_pieces, safe_options, "superfast", "full", ass_name),
        ]
        if probe.has_audio and not original:
            if options.audio_mode == "studio":
                candidates.append((safe_pieces, safe_options, "superfast", "basic", ass_name))
            candidates.append((safe_pieces, safe_options, "superfast", "plain", ass_name))
        if ass_name and not require_captions:
            candidates.append((safe_pieces, safe_options, "superfast", "basic" if probe.has_audio else "full", None))
        attempts: list[tuple[list[Piece], EditOptions, str, str, str | None]] = []
        for c in candidates:
            if c not in attempts:
                attempts.append(c)

        async def on_render(frac: float) -> None:
            await self._report(progress, "render", frac)

        errors: list[str] = []
        copy_supported = True
        for n, (r_pieces, r_options, preset, audio_level, r_ass) in enumerate(attempts, start=1):
            filter_complex, v_label, a_label = build_filtergraph(
                probe=probe, pieces=r_pieces, options=r_options, ass_name=r_ass,
                fonts_dir=self._fonts_dir_rel(job_dir), noise_floor_db=noise_floor_db, loudness=loudness,
                audio_level=audio_level, normalize=normalize, effects=bool(sounds and r_options.sfx),
            )
            codec = "aac"
            if original:
                codec = "copy" if a_label == "0:a:0" and copy_supported else "alac"
            cmd = self._render_cmd(input_path, output_path, filter_complex, v_label, a_label, vkbps, preset,
                                   audio_codec=codec, effects=sounds if r_options.sfx else None)
            rc, err = await _run_ffmpeg_with_progress(cmd, total_sec=duration, cwd=job_dir, on_progress=on_render)
            if rc and codec == "copy" and any(reason in err.lower() for reason in (
                "could not find tag for codec", "codec not currently supported", "not supported in container",
            )):
                # MP4 cannot carry every input codec. Keep the sample rate and channels.
                copy_supported = False
                cmd = self._render_cmd(input_path, output_path, filter_complex, v_label, a_label, vkbps,
                                       preset, audio_codec="alac")
                rc, err = await _run_ffmpeg_with_progress(cmd, total_sec=duration, cwd=job_dir, on_progress=on_render)
            if rc == 0 and output_path.exists() and output_path.stat().st_size > 0:
                if n > 1:
                    logger.warning(
                        "job_id=%d rendered on attempt %d (safe mode, audio=%s, captions=%s) after: %s",
                        job_id, n, audio_level, "yes" if r_ass else "no", errors[0],
                    )
                if ass_name and not r_ass:
                    notes.append("note.no_burned_captions")
                break
            short = _short_ffmpeg_error(err)
            errors.append(f"#{n}: {short}")
            logger.error("job_id=%d render attempt %d (audio=%s) failed (rc=%d): %s",
                         job_id, n, audio_level, rc, err.strip()[-800:])
            output_path.unlink(missing_ok=True)
        else:
            raise RuntimeError("FFmpeg render failed: " + " || ".join(errors)[-700:])

        await self._fit_size(output_path, duration, vkbps, job_id, preserve_audio=original)
        return output_path, notes

    async def _fit_size(
        self, path: Path, duration: float, vkbps: int, job_id: int, *, preserve_audio: bool = False
    ) -> None:
        """Re-encode at a lower bitrate if the render came out over the upload limit.

        A second, harder pass (720p, 128k audio) follows if the first is still too big, so a
        long or very detailed video still reaches Telegram instead of failing at upload."""
        limit = self.settings.max_output_mb * 1024 * 1024
        size = path.stat().st_size
        if size <= limit:
            return
        # Budget from the real length, not the requested bitrate: CRF/VBV can overshoot it.
        total_kbps = limit * 8 / 1000 / max(duration, 1.0)
        audio_kbps = 160
        if preserve_audio:
            # Lossless audio can take a significant share of the upload budget.
            rc, rate, _ = await _run_subprocess([
                self.settings.ffprobe_bin, "-v", "error", "-select_streams", "a:0",
                "-show_entries", "stream=bit_rate", "-of", "csv=p=0", str(path),
            ])
            if rc == 0 and rate.strip().isdigit():
                audio_kbps = math.ceil(int(rate.strip()) / 1000)
        target = max(300, min(vkbps, int(total_kbps * 0.92 - audio_kbps)))
        smaller = path.with_name(path.stem + "_small.mp4")
        for attempt in (1, 2):
            logger.warning("job_id=%d output %.1f MB is over the %d MB limit; re-encoding at %d kbps (pass %d).",
                           job_id, size / 1048576, self.settings.max_output_mb, target, attempt)
            extra = ([] if attempt == 1 else
                     ["-vf", "scale='if(gt(iw,ih),-2,min(720,iw))':'if(gt(iw,ih),min(720,ih),-2)'"])
            audio = ["-c:a", "copy"] if preserve_audio or attempt == 1 else ["-c:a", "aac", "-b:a", "128k"]
            rc, _out, err = await _run_subprocess([
                self.settings.ffmpeg_bin, "-y", "-hide_banner", "-i", str(path), "-map", "0",
                *extra, "-c:v", "libx264", "-preset", self.settings.ffmpeg_preset, "-b:v", f"{target}k",
                "-maxrate", f"{target}k", "-bufsize", f"{target * 2}k", "-pix_fmt", "yuv420p",
                *audio, "-movflags", "+faststart", str(smaller),
            ])
            if rc == 0 and smaller.exists() and smaller.stat().st_size < size:
                smaller.replace(path)
                size = path.stat().st_size
                if size <= limit:
                    return
            else:
                smaller.unlink(missing_ok=True)
                logger.error("job_id=%d size fix failed: %s", job_id, err.strip()[-300:])
            total_kbps = limit * 8 / 1000 / max(duration, 1.0)
            reserve = audio_kbps if preserve_audio else 128
            target = max(200, int(min(target, total_kbps * 0.92 - reserve) * 0.85))

    @staticmethod
    def _framing_matters(probe: VideoProbe, options: EditOptions) -> bool:
        """Text needs face protection even when the source already matches the output."""
        if options.zoom or options.captions != "none" or options.hook:
            return True
        if not (probe.width and probe.height):
            return False
        w, h = options.frame_size
        src_ar, dst_ar = probe.width / probe.height, w / h
        return src_ar <= dst_ar * 1.3 and abs(src_ar - dst_ar) / dst_ar > 0.03

    def _fonts_dir_rel(self, job_dir: Path) -> str | None:
        fonts = self.settings.fonts_dir.resolve()
        if not fonts.is_dir():
            return None
        try:
            return os.path.relpath(fonts, job_dir.resolve())
        except ValueError:  # different drive on Windows
            return str(fonts)
