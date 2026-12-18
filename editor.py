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
from typing import Any

from config import Settings
from ai_router import AiRouter, cache_key, fit_language
from ai_tasks import GAP_TEXT, EditPlan, edit_transcript, listen_windows, transcribe_via_api
from styles import CaptionStyle, CutProfile, EditOptions
from textfit import cap_height_px, fit_font_size, text_width_px

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[str, float], Awaitable[None]]

SAMPLE_RATE = 16000
ENERGY_HOP_SEC = 0.01
CUT_FADE_SEC = 0.015
ZOOM_FACTOR = 1.10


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


@dataclass(frozen=True)
class Word:
    start: float
    end: float
    text: str
    estimated: bool = False  # text added or split by AI, without a word timestamp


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
    face_h: float | None = None  # speaker's face height, share of the source frame height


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
    cover_path: Path | None = None  # full-size cover picture (sent as a photo when asked)
    thumb_path: Path | None = None  # small preview Telegram shows before the video plays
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


async def _run_subprocess(cmd: list[str], cwd: Path | None = None) -> tuple[int, str, str]:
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
    return (
        proc.returncode or 0,
        stdout_b.decode("utf-8", errors="replace"),
        stderr_b.decode("utf-8", errors="replace"),
    )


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

    has_audio = any(s.get("codec_type") == "audio" for s in streams)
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
    return VideoProbe(duration_sec=duration, width=width, height=height, has_audio=has_audio, fps=fps)


async def probe_video(input_path: Path, ffprobe_bin: str = "ffprobe") -> VideoProbe:
    """Inspect video duration, resolution, fps and audio presence with ffprobe."""
    cmd = [
        ffprobe_bin, "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(input_path),
    ]
    rc, stdout, stderr = await _run_subprocess(cmd)
    if rc != 0:
        raise RuntimeError(f"ffprobe failed (rc={rc}): {stderr.strip()}")
    return parse_probe_json(json.loads(stdout))


# ---------------------------------------------------------------------------
# Subject tracking: where is the speaker's face? (YuNet face detector on onnxruntime)
# ---------------------------------------------------------------------------

FACE_MODEL_PATH = Path(__file__).resolve().parent / "models" / "face_detection_yunet_2023mar.onnx"
# RNNoise voice denoiser ("somnolent-hogwash" model: speech against recording noise), run by
# FFmpeg's arnndn filter. Without the file the bot falls back to the FFT denoiser.
DENOISE_MODEL_PATH = Path(__file__).resolve().parent / "models" / "rnnoise_speech.rnnn"
FACE_INPUT = 640  # the bundled YuNet model takes a fixed 640x640 BGR image
# (time, cx, cy[, face height]): centre and height normalised to the display frame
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


def _detect_faces_in_frames(raw: bytes, fw: int, fh: int, rate: float) -> list[FaceSample]:
    """Frames are fw x fh content padded (right/bottom) to FACE_INPUT x FACE_INPUT, bgr24."""
    import numpy as np

    session = _get_face_session()
    names = [o.name for o in session.get_outputs()]
    input_name = session.get_inputs()[0].name
    frame_bytes = FACE_INPUT * FACE_INPUT * 3
    samples: list[FaceSample] = []
    for k in range(len(raw) // frame_bytes):
        img = np.frombuffer(raw, dtype=np.uint8, count=frame_bytes, offset=k * frame_bytes)
        blob = img.reshape(1, FACE_INPUT, FACE_INPUT, 3).transpose(0, 3, 1, 2).astype(np.float32)
        outputs = dict(zip(names, session.run(None, {input_name: blob})))
        boxes = [b for b in decode_yunet(outputs) if b[2] * b[3] >= fw * fh * 0.004]
        if not boxes:
            continue
        # The speaker is the biggest confident face (overlapping boxes of one face agree anyway).
        best = max(b[4] for b in boxes)
        x, y, bw, bh, _s = max((b for b in boxes if b[4] >= best * 0.8), key=lambda b: b[2] * b[3])
        cx = min(1.0, max(0.0, (x + bw / 2) / fw))
        cy = min(1.0, max(0.0, (y + bh / 2) / fh))
        samples.append(((k + 0.5) / rate, cx, cy, min(1.0, bh / fh)))
    return samples


async def detect_face_track(input_path: Path, probe: VideoProbe, ffmpeg_bin: str) -> list[FaceSample]:
    """Sample frames and return the speaker's face centre over time (empty if no face)."""
    if not FACE_MODEL_PATH.is_file() or probe.width <= 0 or probe.height <= 0:
        return []
    fit = FACE_INPUT / max(probe.width, probe.height)
    fw = max(2, int(probe.width * fit) // 2 * 2)
    fh = max(2, int(probe.height * fit) // 2 * 2)
    rate = 2.0 if probe.duration_sec <= 30 else max(0.5, 60.0 / probe.duration_sec)
    cmd = [
        ffmpeg_bin, "-v", "error", "-i", str(input_path), "-an",
        "-vf", f"fps={rate:.4f},scale={fw}:{fh},pad={FACE_INPUT}:{FACE_INPUT}:0:0",
        "-f", "rawvideo", "-pix_fmt", "bgr24", "-",
    ]
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    raw, err = await proc.communicate()
    if proc.returncode != 0:
        logger.warning("face sampling failed: %s", err.decode("utf-8", "replace").strip()[-200:])
        return []
    try:
        samples = await asyncio.to_thread(_detect_faces_in_frames, raw, fw, fh, rate)
    except Exception:  # noqa: BLE001 - framing is a nicety, never fail the job for it
        logger.exception("face detection failed")
        return []
    n_frames = max(1, len(raw) // (FACE_INPUT * FACE_INPUT * 3))
    # A face in only a few frames is probably a poster or a passer-by, not the speaker.
    return samples if len(samples) >= max(2, n_frames * 0.3) else []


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
    "ну", "короче", "типа",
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
    if not re.search(r"[\u0400-\u04FF]", text) or _UZ_CYR_ONLY.search(text):
        return False
    if _RU_ONLY.search(text) or _KK_ONLY.search(text):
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
            if (sentence_end and boundary - last >= min_shot_sec) or (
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


def _split_lines(tokens: list[str], max_chars: int, max_lines: int) -> list[list[int]]:
    """Split word indices into up to `max_lines` lines with the most balanced lengths."""
    n = len(tokens)
    if max_lines <= 1 or n <= 1:
        return [list(range(n))]
    total = len(" ".join(tokens))
    if total <= max_chars:
        return [list(range(n))]
    best: tuple[float, int] | None = None
    for cut in range(1, n):
        a = len(" ".join(tokens[:cut]))
        b = len(" ".join(tokens[cut:]))
        # Prefer a slightly shorter top line (pyramid shape reads better).
        score = max(a, b) + (0.3 if a > b else 0.0)
        if best is None or score < best[0]:
            best = (score, cut)
    assert best is not None
    cut = best[1]
    return [list(range(cut)), list(range(cut, n))]


CAPTION_LEAD_SEC = 0.05


def build_cues(words: list[Word], style: CaptionStyle, total_duration: float) -> list[SubtitleCue]:
    """Group timed words into readable caption cues."""
    if not words:
        return []
    # Keep the next onset authoritative even if a recognizer overran a word ending.
    words = separate_word_times(sorted((w for w in words if w.start < total_duration and w.end > w.start),
                                       key=lambda w: w.start))
    words = [Word(max(0.0, w.start), min(w.end, stop), w.text)
             for w, stop in zip(words, [x.start for x in words[1:]] + [total_duration])
             if min(w.end, stop) > max(0.0, w.start)]
    max_total_chars = style.max_chars_per_line * style.max_lines
    groups: list[list[Word]] = []
    cur: list[Word] = []
    for w in words:
        if cur:
            prev = cur[-1]
            text_len = len(" ".join(x.text for x in cur)) + 1 + len(w.text)
            gap = w.start - prev.end
            prev_txt = prev.text.rstrip()
            if (
                len(cur) >= style.max_words
                or text_len > max_total_chars
                or gap > 0.6
                or prev_txt.endswith((".", "!", "?", "…"))
                or (prev_txt.endswith((",", ";", ":")) and len(cur) >= 2 and style.mode != "phrase")
            ):
                groups.append(cur)
                cur = []
        cur.append(w)
    if cur:
        groups.append(cur)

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
               color: str, *, layer: int, extra: str = "") -> str:
    """A filled rounded box centred on (cx, cy)."""
    alpha = color[2:4] if len(color) == 10 else "00"
    tags = f"{{\\an5\\pos({cx:.0f},{cy:.0f})\\bord0\\shad0\\1c{_ass_color_tag(color)}\\1a&H{alpha}&{extra}\\p1}}"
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
            elif style.active == "color":
                parts.append(f"{{\\1c{hi}}}{tok}{{\\1c{base}}}")
            else:
                parts.append(tok)
        else:
            parts.append(tok)
    return " ".join(parts)


def _word_box(tokens: list[str], line: list[int], idx: int, size: float, font: str, cx: float) -> tuple[float, float]:
    """(centre x, width) of word `idx` on a centred line."""
    words = [tokens[i] for i in line]
    k = line.index(idx)
    line_w = text_width_px(" ".join(words), size, font=font)
    before = text_width_px(" ".join(words[:k]) + " ", size, font=font) if k else 0.0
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
) -> None:
    """Write an ASS file: karaoke word highlight (colour or pill), single-word pop, or phrases.

    `avoid`: where the speaker's face is (see `face_zones`); captions move off it.
    Highlighting is controlled by speech timing, independently of cover emphasis.

    Every caption line is its own event placed at an exact point (``\\an5\\pos``): lines get
    tight, even spacing, and boxes drawn behind a word or a line land exactly under it.
    Layers: 0 boxes, 1 captions, 2 title boxes, 3 title text.
    """
    out = [_ass_header(style, width, height, position)]
    lay = caption_layout(position, width, height)
    cx = width / 2
    room = width - 2 * lay.side
    fade = f"\\fad({style.fade_ms},{style.fade_ms})" if style.fade_ms > 0 else ""
    blur = f"\\blur{style.blur:g}" if style.blur > 0 else ""
    tall = height >= width * 1.6
    safe_lo = height * (0.15 if tall else 0.06)
    safe_hi = height * (0.80 if tall else 0.94)
    title_end = min(title_duration, 3.2) if title and title_duration > 0 else (3.2 if title else 0.0)

    def fmt_token(t: str) -> str:
        return t.upper() if style.uppercase else t

    def place(y: float, rise_ms: int) -> str:
        if style.rise and rise_ms:
            return f"\\an5\\move({cx:.0f},{y + 14:.0f},{cx:.0f},{y:.0f},0,{rise_ms})"
        return f"\\an5\\pos({cx:.0f},{y:.0f})"

    if style.mode != "none":
        for cue in cues:
            words = list(cue.words) or [Word(cue.start, cue.end, cue.text)]
            tokens = [fmt_token(w.text.strip()) for w in words]
            lines = _split_lines(tokens, style.max_chars_per_line, style.max_lines)
            line_texts = [" ".join(tokens[i] for i in line) for line in lines]
            # libass never wraps here (WrapStyle 2): shrink a line that would run off the frame.
            pad_x = style.font_size * 0.2 if (style.line_box or style.active == "pill") else 0.0
            base = round(style.font_size * _length_scale(line_texts, style))
            size = fit_font_size(line_texts, base, room - 2 * pad_x,
                                 outline=style.outline_width, font=style.font_name)
            fs = f"\\fs{size}" if size != style.font_size else ""
            reset = fs + blur
            ys = _line_centres(len(lines), size, style, lay)
            cap = cap_height_px(size, style.font_name)
            if avoid:
                margin = size * 0.4  # pill / box / outline around the letters
                lo = safe_lo
                if title and cue.start < title_end:
                    lo = max(lo, lay.title_top + 2.4 * TITLE_FONT_SIZE)
                shift = _dodge_face(ys[0] - cap / 2 - margin, ys[-1] + cap / 2 + margin,
                                    cue.start, cue.end, avoid, lo, safe_hi)
                ys = [y + shift for y in ys]

            spans = _highlight_spans(cue, words)
            for n, (start, end, active) in enumerate(spans):
                # Animate the phrase once. Redrawing the active word must not restart it.
                ms = round((end - start) * 1000)
                entrance = min(180, ms) if n == 0 else 0
                fade_in = min(style.fade_ms, ms) if n == 0 else 0
                fade_out = min(style.fade_ms, ms) if n == len(spans) - 1 else 0
                transition = f"\\fad({fade_in},{fade_out})" if fade_in or fade_out else ""
                if entrance and style.pop_animation:
                    transition += f"\\fscx80\\fscy80\\t(0,{min(110, ms)},\\fscx100\\fscy100)"
                for li, line in enumerate(lines):
                    tags = "{" + place(ys[li], entrance) + fs + blur + transition + "}"
                    body = _render_line(tokens, line, active, style, reset)
                    out.append(_dialogue(start, end, tags + body, layer=1))
                    if style.active == "pill" and active is not None and active in line:
                        px, ww = _word_box(tokens, line, active, size, style.font_name, cx)
                        out.append(_box_event(
                            start, end, px, ys[li] - size * 0.02, ww + 2 * size * 0.2,
                            cap + 2 * size * 0.19, size * 0.18, style.highlight_color, layer=0,
                            extra="\\fscx86\\fscy86\\t(0,90,\\fscx100\\fscy100)",
                        ))
            if style.line_box:
                for li, y in enumerate(ys):
                    lw = text_width_px(line_texts[li], size, font=style.font_name)
                    step = _line_step(style.font_name, size, style.uppercase, style.leading)
                    out.append(_box_event(cue.start, cue.end, cx, y + size * 0.04, lw + 2 * pad_x,
                                          step * 0.98, size * 0.22, style.back_color, layer=0, extra=fade))

    if title:
        out += _title_events(title, width, lay, min(title_duration, 3.2) if title_duration > 0 else 3.2)
    path.write_text("".join(out), encoding="utf-8")


def _title_events(title: str, width: int, lay: CaptionLayout, duration: float) -> list[str]:
    """The hook: dark text on white rounded boxes, one per line, in the top safe area."""
    tokens = title.split()
    wrapped = _split_lines(tokens, 18, 2)
    texts = [" ".join(tokens[i] for i in line) for line in wrapped]
    pad_x = TITLE_FONT_SIZE * 0.32
    size = fit_font_size(texts, TITLE_FONT_SIZE, width - 2 * lay.side - 2 * pad_x, font=TITLE_FONT)
    fs = f"\\fs{size}" if size < TITLE_FONT_SIZE else ""
    cap = cap_height_px(size, TITLE_FONT)
    box_h = cap + size * 0.52
    step = box_h + size * 0.06  # boxes almost touching, like the apps' own text tool
    cx = width / 2
    anim = "\\fad(0,200)\\fscx70\\fscy70\\t(0,140,\\fscx100\\fscy100)"
    events: list[str] = []
    for i, text in enumerate(texts):
        cy = lay.title_top + box_h / 2 + i * step
        w = text_width_px(text, size, font=TITLE_FONT) + 2 * pad_x
        events.append(_box_event(0.0, duration, cx, cy, w, box_h, size * 0.24, TITLE_BOX_COLOR, layer=2,
                                 extra=anim))
        events.append(_dialogue(0.0, duration, f"{{\\an5\\pos({cx:.0f},{cy - size * 0.02:.0f}){fs}{anim}}}"
                                + _escape_ass_text(text), style="Title", layer=3))
    return events


# ---------------------------------------------------------------------------
# Cover (oblojka): one good frame + the hook in big letters
# ---------------------------------------------------------------------------
# Instagram shows a Reel on the profile grid cut to 3:4 from the middle, so the text stays
# inside the middle 3:4 of the 9:16 frame, below the face (which sits ~40% from the top).

COVER_FONT = "Montserrat Black"
COVER_FONT_SIZE = 140
COVER_MAX_LINES = 3
THUMB_SIZE = (180, 320)  # Telegram's video thumbnail: at most 320 px a side, under 200 kB


def pick_cover_time(pieces: list[Piece], duration: float) -> tuple[float, tuple[float, float] | None]:
    """Source time to take the cover frame from, and the face there.

    The longest kept piece is where the speaker talks steadily (no cut, no retake), and a
    third of the way into it the face is settled. Very early frames often have the hand still
    on the phone, so the first second is avoided when the video allows it.
    """
    if not pieces:
        return min(1.0, max(duration * 0.3, 0.0)), None
    early = [p for p in pieces if p.start < max(duration, 1.0) * 0.7] or pieces
    best = max(early, key=lambda p: p.end - p.start)
    length = best.end - best.start
    t = best.start + length * 0.35
    if t < 1.0 and best.end > 1.6:
        t = 1.0
    return min(t, max(best.end - 0.05, best.start)), best.center


def cover_title_lines(title: str) -> list[str]:
    tokens = title.upper().split()
    if not tokens:
        return []
    wrapped = _split_lines(tokens, 12, COVER_MAX_LINES)
    return [" ".join(tokens[i] for i in line) for line in wrapped]


def _cover_accent_word(lines: list[str], emphasis: set[str] | None = None) -> tuple[int, int] | None:
    """(line, word) of the word painted in the accent colour: a key word the AI chose, else the longest."""
    if emphasis:
        for li, line in enumerate(lines):
            for wi, word in enumerate(line.split()):
                if _clean_token(word).lower() in emphasis:
                    return li, wi
    best: tuple[int, int] | None = None
    best_len = 0
    for li, line in enumerate(lines):
        for wi, word in enumerate(line.split()):
            n = len(_clean_token(word))
            if n > best_len:
                best, best_len = (li, wi), n
    return best if best_len >= 3 else None


def write_cover_ass(
    title: str | None, path: Path, *, width: int, height: int, accent: str, emphasis: set[str] | None = None
) -> bool:
    """Subtitle file for the cover picture. Returns False when there is no text to draw."""
    lines = cover_title_lines(title or "")
    if not lines:
        return False
    side = width * 0.085
    size = fit_font_size(lines, COVER_FONT_SIZE, width - 2 * side, outline=9, min_scale=0.45, font=COVER_FONT)
    cap = cap_height_px(size, COVER_FONT)
    step = cap * 1.75
    centre_y = height * 0.665
    top_y = centre_y - step * (len(lines) - 1) / 2
    accent_at = _cover_accent_word(lines, emphasis)
    header = (
        "[Script Info]\nScriptType: v4.00+\n"
        f"PlayResX: {width}\nPlayResY: {height}\nWrapStyle: 2\nScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Cover,{COVER_FONT},{size},&H00FFFFFF,&H000000FF,&H00000000,&H80000000,"
        "0,0,0,0,100,100,0,0,1,9,7,5,0,0,0,1\n"
        "Style: Box,Arial,20,&H00000000,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    events: list[str] = []
    # Darken the lower part softly so white letters read on any background.
    shade_top = top_y - step * 1.3
    events.append(_dialogue(
        0.0, 60.0,
        f"{{\\an7\\pos(0,0)\\bord0\\shad0\\1c&H000000&\\1a&H60&\\blur90\\p1}}"
        f"m -200 {shade_top:.0f} l {width + 200} {shade_top:.0f} l {width + 200} {height + 200} "
        f"l -200 {height + 200}{{\\p0}}",
        style="Box", layer=0,
    ))
    for li, line in enumerate(lines):
        words = line.split()
        parts = []
        for wi, word in enumerate(words):
            text = _escape_ass_text(word)
            if accent_at == (li, wi):
                text = f"{{\\1c{_ass_color_tag(accent)}}}{text}{{\\1c&HFFFFFF&}}"
            parts.append(text)
        y = top_y + li * step
        events.append(_dialogue(0.0, 60.0, f"{{\\an5\\pos({width / 2:.0f},{y:.0f})}}" + " ".join(parts),
                                style="Cover", layer=1))
    path.write_text(header + "".join(events), encoding="utf-8")
    return True


def build_cover_command(
    ffmpeg_bin: str,
    input_path: Path,
    probe: VideoProbe,
    *,
    at: float,
    center: tuple[float, float] | None,
    width: int,
    height: int,
    color: bool,
    ass_name: str | None,
    fonts_dir: str | None,
    cover_name: str,
    thumb_name: str,
) -> list[str]:
    """One FFmpeg run: the sharpest of ~8 frames near `at`, framed like the video, plus text.

    Writes the full-size cover (JPEG) and Telegram's small thumbnail in the same pass.
    Only two seconds of the source are decoded.
    """
    window = 2.0
    start = max(0.0, min(at - window / 2, probe.duration_sec - window))
    fit, _ = _fit_chain(probe, width, height, "[p0]", "[f0]", "c", center)
    chain = ["eq=contrast=1.06:saturation=1.18:brightness=0.01:gamma=0.98", "unsharp=5:5:0.4:5:5:0.0"] if color else []
    if ass_name:
        opt = f"ass=filename='{_filter_path(ass_name)}'"
        if fonts_dir:
            opt += f":fontsdir='{_filter_path(fonts_dir)}'"
        chain.append(opt)
    chain.append("split=2[cv][sm]")
    graph = (
        f"[0:v]fps=4,thumbnail=8[p0];{fit};[f0]{','.join(chain)};"
        f"[sm]scale={THUMB_SIZE[0]}:{THUMB_SIZE[1]}:flags=lanczos[th]"
    )
    return [
        ffmpeg_bin, "-y", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{window:.3f}", "-i", str(input_path),
        "-filter_complex", graph,
        "-map", "[cv]", "-frames:v", "1", "-q:v", "3", cover_name,
        "-map", "[th]", "-frames:v", "1", "-q:v", "5", thumb_name,
    ]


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


def _transcribe_sync(
    audio_path: Path,
    settings: Settings,
    language: str | None,
    duration: float,
    report: Callable[[float], None] | None = None,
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
        initial_prompt=stt_prompt(language, settings.stt_vocabulary),
        temperature=(0.0, 0.2, 0.4),
        # No language chosen: detect it per segment, so a speaker who switches between
        # Russian and Uzbek is not forced into the language of the first 30 seconds.
        multilingual=language is None,
    )
    heard = getattr(info, "language", None)
    detected = language or fit_language(heard, settings.ai.auto_languages) or heard
    words: list[Word] = []
    segs: list[tuple[float, float, str]] = []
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
        segs.append((float(seg.start), float(seg.end), text))
        for w in getattr(seg, "words", None) or []:
            w_text = str(w.word).strip()
            if w_text and float(w.end) > float(w.start):
                words.append(Word(float(w.start), float(w.end), w_text))
    return _finalize_transcript(words, segs, detected, "local")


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
    """Heuristic retake / false-start detector used when no AI key is available.

    Sentence *i* is dropped when a following sentence (within two) restarts the same
    thought: it begins with the same 3 words, contains *i* as its prefix, or is a
    near-duplicate of it. The later take is kept because speakers retake to improve.
    """
    remove: set[int] = set()
    norms = [_norm_tokens(s.text) for s in sentences]
    for i, a in enumerate(norms):
        if len(a) < 2:
            continue
        for j in range(i + 1, min(len(norms), i + 3)):
            b = norms[j]
            if len(b) < 2:
                continue
            same_start = len(a) >= 3 and len(b) >= 3 and a[:3] == b[:3]
            prefix = len(a) < len(b) and b[: len(a)] == a
            similar = difflib.SequenceMatcher(None, a, b).ratio() >= 0.75
            if same_start or prefix or similar:
                remove.add(i)
                break
    return remove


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
        model = _get_whisper_model(settings, local_only=True)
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


def _fit_chain(
    probe: VideoProbe,
    w: int,
    h: int,
    label_in: str,
    label_out: str,
    tag: str,
    center: tuple[float, float] | None = None,
) -> tuple[str, tuple[float, float]]:
    """Fill a WxH frame: crop when the shapes are close, blurred backdrop when far apart.

    The crop window follows ``center`` (the speaker's face) instead of the frame centre.
    Returns the filter chain and where the face lands in the output frame (normalised).
    """
    src_ar = probe.width / probe.height if probe.width and probe.height else w / h
    dst_ar = w / h
    if src_ar <= dst_ar * 1.3:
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
    fg_h = w / src_ar
    return chain, (center[0], ((h - fg_h) / 2 + center[1] * fg_h) / h)


FaceZone = tuple[float, float, float, float]  # (output start, output end, top px, bottom px)


def face_zones(pieces: list[Piece], probe: VideoProbe, w: int, h: int) -> list[FaceZone]:
    """Where the speaker's face is in the edited video, piece by piece (output time, pixels).

    Uses the face the framing step already found (no extra detection, no AI): the same
    geometry as `_fit_chain`, plus the punch-in growth on zoomed pieces. The zone runs from
    the forehead to just under the chin, where a caption would cover the mouth.
    """
    zones: list[FaceZone] = []
    t = 0.0
    if not (probe.width and probe.height):
        return zones
    src_ar, dst_ar = probe.width / probe.height, w / h
    for p in pieces:
        dur = p.end - p.start
        if p.center is not None and p.face_h:
            _chain, (_ox, oy) = _fit_chain(probe, w, h, "[i]", "[o]", "f", p.center)
            if src_ar <= dst_ar * 1.3:
                scale = max(w / probe.width, h / probe.height)
            else:
                scale = min(w / probe.width, h / probe.height)
            face_px = p.face_h * probe.height * scale * (ZOOM_FACTOR if p.zoom else 1.0)
            cy = oy * h
            zones.append((t, t + dur, cy - face_px * 0.6, cy + face_px * 0.7))
        t += dur
    return zones


def _dodge_face(top: float, bottom: float, start: float, end: float, zones: list[FaceZone],
                lo: float, hi: float) -> float:
    """Vertical shift that keeps a caption block [top, bottom] off the face during [start, end].

    Tries just below the face first (the usual lower-middle spot), then just above it, staying
    inside [lo, hi] (the safe area). 0 when there is no face or it is already clear.
    """
    best: FaceZone | None = None
    best_t = 0.0
    for z in zones:
        overlap_t = min(end, z[1]) - max(start, z[0])
        if overlap_t > best_t:
            best, best_t = z, overlap_t
    if best is None or bottom <= best[2] or top >= best[3]:
        return 0.0
    gap = 12.0
    height = bottom - top
    below = best[3] + gap
    if below + height <= hi:
        return below - top
    above = best[2] - gap - height
    if above >= lo:
        return above - top
    # Face fills the frame: the lowest safe spot covers the chin rather than the mouth.
    return max(lo, hi - height) - top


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
) -> tuple[str, str, str]:
    """Return `(filter_complex, video_label, audio_label)` for a single render pass."""
    w, h = options.frame_size
    parts: list[str] = []
    concat_inputs: list[str] = []
    zw, zh = _even(w * ZOOM_FACTOR), _even(h * ZOOM_FACTOR)
    process_audio = probe.has_audio and options.audio_mode != "original"
    audio_parts, audio_labels = _audio_piece_parts(pieces) if process_audio else ([], [])

    for i, p in enumerate(pieces):
        parts.append(f"[0:v]trim=start={p.start:.9f}:end={p.end:.9f},setpts=PTS-STARTPTS[t{i}]")
        fit_out = f"[z{i}]" if p.zoom else f"[v{i}]"
        fit, (ox, oy) = _fit_chain(probe, w, h, f"[t{i}]", fit_out, str(i), p.center)
        parts.append(fit)
        if p.zoom:
            # Punch in anchored on the face: it stays where it was while the frame grows around it.
            ox, oy = min(max(ox, 0.0), 1.0), min(max(oy, 0.0), 1.0)
            x0, y0 = int(round(ox * (zw - w))), int(round(oy * (zh - h)))
            parts.append(f"[z{i}]scale={zw}:{zh},crop={w}:{h}:{x0}:{y0},setsar=1[v{i}]")
        concat_inputs.append(f"[v{i}]")

    n = len(pieces)
    # A joint concat pads each short audio segment to the last video frame.
    # Keep the audio clock tied to the same cut intervals as remap_words.
    parts.append(f"{''.join(concat_inputs)}concat=n={n}:v=1:a=0[vc]")
    if process_audio:
        parts.extend(audio_parts)
        parts.append(f"{''.join(audio_labels)}concat=n={n}:v=0:a=1[ac]")

    video_chain: list[str] = []
    if options.color:
        video_chain.append("eq=contrast=1.06:saturation=1.18:brightness=0.01:gamma=0.98")
        video_chain.append("unsharp=5:5:0.35:5:5:0.0")
    if ass_name:
        # concat emits microsecond PTS. Give libass rounded millisecond timestamps
        # so 399.999... ms cannot defer a 400 ms color change by an entire frame.
        video_chain.append("settb=1/1000")
        ass_opt = f"ass=filename='{_filter_path(ass_name)}'"
        if fonts_dir:
            ass_opt += f":fontsdir='{_filter_path(fonts_dir)}'"
        video_chain.append(ass_opt)
    video_chain.append("format=yuv420p")
    parts.append("[vc]" + ",".join(video_chain) + "[vout]")

    a_out = ""
    if process_audio:
        chain = audio_post_chain(
            options, noise_floor_db=noise_floor_db, loudness=loudness, level=audio_level, normalize=normalize
        )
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

    async def process_video(
        self,
        *,
        job_id: int,
        input_path: Path,
        job_dir: Path,
        options: EditOptions,
        progress: ProgressCallback | None = None,
        caption_plan: CaptionPlan | None = None,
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
        ckey = cache_key(
            "transcript-v2", audio_sha, language or "auto", stt,
            "" if use_api else f"{self.settings.whisper_model}/{self.settings.whisper_beam_size}",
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
                "transcript-v2", audio_sha, language or "auto", "local",
                f"{self.settings.whisper_model}/{self.settings.whisper_beam_size}",
                "|".join(self.settings.stt_vocabulary),
            )

        loop = asyncio.get_running_loop()
        last_sent = [0.0]

        def report_sync(frac: float) -> None:
            if progress and frac - last_sent[0] >= 0.1:
                last_sent[0] = frac
                asyncio.run_coroutine_threadsafe(self._report(progress, "transcribe", frac), loop)

        t = await asyncio.to_thread(_transcribe_sync, audio_wav, self.settings, language, duration, report_sync)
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
        audio_wav: Path, job_dir: Path,
    ) -> EditPlan:
        """Every subtitle line checked by a model that hears the recording.

        Short videos: one request for everything. Longer ones: the audio is checked in windows
        of about AI_LISTEN_WINDOW_SEC (fewer misheard words, no answer cut at the output
        limit), then one cheap text request decides cuts and the hook from the corrected lines.
        """
        texts = [s.text for s in sentences]
        times = [(s.start, s.end) for s in sentences]
        vocab = self.settings.stt_vocabulary
        windows = listen_windows(times, self.settings.ai_listen_window_sec)
        if len(windows) <= 1:
            audio = await self._listen_audio(audio_wav, job_dir)
            if audio is None:
                return EditPlan()
            return await edit_transcript(
                texts, language=language, ai=self.ai, cut=cut, fix=True, hook=hook,
                times=times, audio=audio, vocabulary=vocab,
            )
        lines = list(texts)
        langs: list[str | None] = [None] * len(texts)
        heard_any = False
        for k, win in enumerate(windows):
            ws = max(0.0, times[win[0]][0] - 0.4)
            we = times[win[-1]][1] + 0.4
            audio = await self._listen_audio(audio_wav, job_dir, ws, we, name=f"listen{k}.mp3")
            if audio is None:
                continue
            sub = await edit_transcript(
                [texts[i] for i in win], language=language, ai=self.ai, cut=False, fix=True, hook=False,
                times=[(times[i][0] - ws, times[i][1] - ws) for i in win], audio=audio, vocabulary=vocab,
            )
            if sub.lines is None:
                logger.info("Audio check of part %d/%d failed; its lines keep the recognised text.",
                            k + 1, len(windows))
                continue
            heard_any = True
            for j, i in enumerate(win):
                lines[i] = sub.lines[j]
                if sub.langs:
                    langs[i] = sub.langs[j]
        if not heard_any:
            return EditPlan()
        plan = EditPlan(lines=lines, langs=langs, heard=True)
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

    async def _ai_edit(
        self, sentences: list[Sentence], language: str | None, *, cut: bool, fix: bool, hook: bool,
        audio_wav: Path | None = None, job_dir: Path | None = None, extras: dict | None = None,
        speech: list[tuple[float, float]] | None = None,
    ) -> tuple[set[int], list[list[Word]], str | None, str | None]:
        """One AI request for cuts + subtitle fixes + hook, with local fallbacks.

        With `audio_wav`, a model that hears the recording corrects every word (mixed languages
        included) and writes the speech that recognition missed (`Sentence.gap`); if that
        fails, the same request is made from the transcript text alone (gaps then stay empty).
        Returns (sentence ids to remove, words of every sentence after text correction,
        hook title, post caption). `extras`, when given, receives "emphasis": the key words
        the model chose to colour (None when it chose none).
        """
        texts = [s.text for s in sentences]
        plan: EditPlan | None = None
        if audio_wav is not None and job_dir is not None and fix:
            plan = await self._listen_plan(sentences, language, cut=cut, hook=hook,
                                           audio_wav=audio_wav, job_dir=job_dir)
            if plan.empty:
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
            remove = cap_removals(sentences, plan.cut if plan.cut is not None else find_retakes_local(sentences))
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
            if lang == "uz":  # Uzbek in Latin; Russian/Kazakh sentences keep Cyrillic
                ws = [w if looks_russian(w.text) else replace(w, text=uz_cyr_to_lat(w.text)) for w in ws]
            fixed.append(ws)
        if filled:
            logger.info("Speech missed by recognition captioned from the audio check: %d stretch(es).", filled)
        if extras is not None:
            extras["emphasis"] = plan.emphasis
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
    ) -> EditResult:
        probe = await probe_video(input_path, self.settings.ffprobe_bin)
        if probe.duration_sec <= 0:
            raise RuntimeError("Could not determine video duration.")
        if probe.duration_sec > self.settings.duration_limit_with_grace:
            raise ValueError(
                f"Video duration {probe.duration_sec:.1f}s exceeds limit of {self.settings.max_duration_sec}s."
            )

        if caption_plan is not None:
            return await self._finish_edit(
                job_id=job_id, input_path=input_path, job_dir=job_dir, probe=probe, options=options,
                plan=caption_plan, notes=[], progress=progress, correction=True,
            )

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
            logger.info("job_id=%d audio=%s noise floor %s dBFS", job_id, options.audio_mode,
                        None if noise_floor_db is None else round(noise_floor_db, 1))

        if needs_speech:
            # Recognition hears an evened-out copy (quiet sentences brought up, rumble cut);
            # the raw track stays for the speech map and the noise measurement.
            voice_wav = await self._recognition_audio(audio_wav, job_dir)

            await self._report(progress, "transcribe", 0.0)
            lang_arg = None if options.language == "auto" else options.language
            lang_arg = lang_arg or self.settings.whisper_language
            transcript = await self._transcribe(voice_wav, lang_arg, probe.duration_sec, progress)
            language = transcript.language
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
            if options.fillers:
                cut_spans += [(w.start - 0.03, w.end + 0.03) for w in all_words if is_filler(w.text)]
                all_words = [w for w in all_words if not is_filler(w.text)]
                verbal = set(find_verbal_fillers(all_words))
                if verbal:
                    logger.info("job_id=%d drops %d verbal filler(s): %s", job_id, len(verbal),
                                [all_words[i].text for i in sorted(verbal)])
                    cut_spans += [(all_words[i].start - 0.02, all_words[i].end + 0.02) for i in verbal]
                    all_words = [w for i, w in enumerate(all_words) if i not in verbal]

            if profile.enabled and options.smart_cut and all_words:
                # 1) phrase repeated right away -> earlier copy is the abandoned take
                for i1, i2 in find_repeated_phrases(all_words):
                    span = all_words[i1:i2]
                    cut_spans.append((span[0].start - 0.02, span[-1].end + 0.02))
                    removed_sentences += 1
                    logger.info("job_id=%d drops repeated phrase: %r", job_id, " ".join(w.text for w in span))
                    all_words = all_words[:i1] + [None] * (i2 - i1) + all_words[i2:]  # type: ignore[list-item]
                all_words = [w for w in all_words if w is not None]

            # 2) ONE AI request for every text job: whole-sentence cuts (retakes, false starts,
            #    off-script talk), subtitle spelling/punctuation fixes and the hook. The model
            #    reads only the transcript text (never frames), sent once.
            want_cut = profile.enabled and options.smart_cut
            want_fix = style.mode != "none" or options.srt
            can_listen = want_fix and self._can_listen(audio_wav, probe.duration_sec)
            gaps: list[tuple[float, float]] = []
            if can_listen and speech:
                gaps = find_missed_speech(speech, heard_words)
                if gaps:
                    logger.info("job_id=%d speech with no recognised words: %s", job_id,
                                [(round(a, 1), round(b, 1)) for a, b in gaps])
            if (all_words or gaps) and (want_cut or want_fix or options.hook):
                sentences = sorted(split_sentences(all_words) + gap_sentences(gaps), key=lambda x: x.start)
                extras: dict = {}
                try:
                    remove, fixed_words, title, post_caption = await self._ai_edit(
                        sentences, language, cut=want_cut, fix=want_fix, hook=options.hook,
                        audio_wav=voice_wav if can_listen else None, job_dir=job_dir, extras=extras, speech=speech,
                    )
                    emphasis = emphasis_words(extras.get("emphasis"))
                except Exception:  # noqa: BLE001 - AI polish is optional: keep the video going
                    logger.exception("job_id=%d AI edit step failed; using the transcript as is.", job_id)
                    remove = cap_removals(sentences, find_retakes_local(sentences)) if want_cut else set()
                    fixed_words = [[] if s.gap else list(s.words) for s in sentences]
                    title = post_caption = None
                for i in sorted(remove):
                    sent = sentences[i]
                    cut_spans.append((sent.start - 0.02, sent.end + 0.02))
                    logger.info("job_id=%d drops sentence: %r", job_id, sent.text)
                removed_sentences += len(remove)
                all_words = [w for i, ws in enumerate(fixed_words) if i not in remove for w in ws]
                if all_words and "note.no_speech" in notes:
                    notes.remove("note.no_speech")  # recognition heard nothing, the audio check did

            if profile.enabled:
                if speech is None:
                    speech = [(w.start, w.end) for w in transcript.words] or [
                        (s, e) for s, e, _t in transcript.segments
                    ]
                elif options.fillers and transcript.words:
                    # Whisper usually skips "eee"/"mmm": short VAD blobs with no word are fillers.
                    for s, e in speech:
                        if e - s < 1.0 and not any(w.start < e and w.end > s for w in transcript.words):
                            cut_spans.append((s, e))
                keep = compute_keep_intervals(speech, probe.duration_sec, profile, cut_spans)
                if keep != [(0.0, probe.duration_sec)]:
                    keep = snap_to_frames(keep, probe.fps, probe.duration_sec) or [(0.0, probe.duration_sec)]
            source_words = all_words
            words = separate_word_times(remap_words(all_words, keep))
            if want_fix and any(w.estimated for w in words):
                words = await asyncio.to_thread(align_edited_words, words, audio, keep, self.settings, language)
        else:
            source_words = []

        edited_duration = sum(e - s for s, e in keep)

        pieces = plan_pieces(keep, source_words, zoom=options.zoom, fps=probe.fps)
        if self._framing_matters(probe, options):
            track = await detect_face_track(input_path, probe, self.settings.ffmpeg_bin)
            if track:
                pieces = [replace(p, center=subject_center(track, p.start, p.end),
                                  face_h=subject_size(track, p.start, p.end)) for p in pieces]
                logger.info("job_id=%d face tracked: %d samples, centre=%s", job_id, len(track),
                            tuple(round(v, 2) for v in subject_center(track) or ()))

        plan = CaptionPlan(
            words=words, pieces=pieces, duration=edited_duration, cut_count=max(0, len(keep) - 1),
            removed_sentences=removed_sentences, language=language, title=title,
            emphasis=sorted(emphasis) if emphasis is not None else None, noise_floor_db=noise_floor_db,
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
        style = options.caption_style
        edited_duration = plan.duration
        pieces = plan.pieces
        title = plan.title
        emphasis = set(plan.emphasis) if plan.emphasis is not None else None
        w, h = options.frame_size
        avoid = face_zones(pieces, probe, w, h)
        cues = build_cues(plan.words, style, edited_duration)
        srt_path: Path | None = None
        if options.srt and plan.words:
            srt_path = job_dir / f"subtitles_{job_id}.srt"
            write_srt(build_cues(plan.words, CaptionStyleForSrt, edited_duration), srt_path)

        # Captions are written after face tracking, so they can step off the speaker's face.
        ass_name: str | None = None
        if (cues and style.mode != "none") or title:
            ass_name = "captions.ass"
            write_ass_subtitles(
                cues if style.mode != "none" else [],
                style,
                job_dir / ass_name,
                width=w,
                height=h,
                position=options.position,
                title=title,
                title_duration=min(3.2, edited_duration),
                avoid=avoid or None,
                emphasis=emphasis,
            )
        output_path, render_notes = await self._render(
            job_id=job_id, input_path=input_path, job_dir=job_dir, probe=probe, pieces=pieces,
            options=options, ass_name=ass_name, duration=edited_duration,
            noise_floor_db=plan.noise_floor_db, progress=progress,
            require_captions=correction and style.mode != "none",
        )
        notes += render_notes
        editable = bool(cues) and (
            options.srt or (style.mode != "none" and "note.no_burned_captions" not in notes)
        )
        cover_path, thumb_path = await self._make_cover(
            job_id=job_id, input_path=input_path, job_dir=job_dir, probe=probe, pieces=pieces,
            options=options, title=title, duration=probe.duration_sec, emphasis=emphasis,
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
            cover_path=cover_path if options.cover else None,
            thumb_path=thumb_path,
        )

    async def _make_cover(
        self,
        *,
        job_id: int,
        input_path: Path,
        job_dir: Path,
        probe: VideoProbe,
        pieces: list[Piece],
        options: EditOptions,
        title: str | None,
        duration: float,
        emphasis: set[str] | None = None,
    ) -> tuple[Path | None, Path | None]:
        """Cover picture + Telegram thumbnail. Never fails the job: no cover is fine."""
        try:
            w, h = options.frame_size
            at, center = pick_cover_time(pieces, duration)
            ass_name = "cover.ass" if write_cover_ass(
                title, job_dir / "cover.ass", width=w, height=h, accent=options.caption_style.highlight_color,
                emphasis=emphasis,
            ) else None
            cmd = build_cover_command(
                self.settings.ffmpeg_bin, input_path.resolve(), probe, at=at, center=center, width=w, height=h,
                color=options.color, ass_name=ass_name, fonts_dir=self._fonts_dir_rel(job_dir),
                cover_name="cover.jpg", thumb_name="thumb.jpg",
            )
            rc, _out, err = await asyncio.wait_for(_run_subprocess(cmd, cwd=job_dir), timeout=90)
            cover, thumb = job_dir / "cover.jpg", job_dir / "thumb.jpg"
            if rc != 0 or not cover.exists():
                logger.warning("job_id=%d cover failed: %s", job_id, err.strip()[-300:])
                return None, None
            if not thumb.exists() or thumb.stat().st_size >= 200_000:
                thumb = None
            return cover, thumb
        except Exception:  # noqa: BLE001 - a missing cover must never cost the user the video
            logger.exception("job_id=%d cover step failed", job_id)
            return None, None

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
        vkbps: int, preset: str, *, audio_codec: str = "aac",
    ) -> list[str]:
        cmd = [
            self.settings.ffmpeg_bin, "-y", "-hide_banner", "-nostats", "-progress", "pipe:1",
            "-i", str(input_path),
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
    ) -> tuple[Path, list[str]]:
        """Render the edit, stepping down until FFmpeg succeeds, then fit Telegram's limit.

        1. the full edit; 2. safe mode (no zoom, no colour, faster encoder) for memory trouble or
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
        safe_pieces = [replace(p, zoom=False) for p in pieces]
        safe_options = replace(options, zoom=False, color=False)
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
                audio_level=audio_level, normalize=normalize,
            )
            codec = "aac"
            if original:
                codec = "copy" if a_label == "0:a:0" and copy_supported else "alac"
            cmd = self._render_cmd(input_path, output_path, filter_complex, v_label, a_label, vkbps, preset,
                                   audio_codec=codec)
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
        """Face tracking only pays off when we zoom or the crop throws away part of the frame."""
        if options.zoom:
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
            return os.path.relpath(fonts, job_dir)
        except ValueError:  # different drive on Windows
            return str(fonts)
