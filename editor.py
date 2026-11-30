"""Local video editor powered by FFmpeg and faster-whisper."""

from __future__ import annotations

import asyncio
import difflib
import json
import logging
import re
import shutil
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from config import Settings
from key_manager import (
    KeyManager,
    is_filler_text,
    smart_edit_transcript,
    transcribe_audio_via_api,
)
from styles import StylePreset, get_style

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class VideoProbe:
    """Basic media metadata extracted via ffprobe."""

    duration_sec: float
    width: int
    height: int
    has_audio: bool
    fps: float = 30.0


@dataclass(frozen=True)
class SubtitleCue:
    """A single timed subtitle caption with optional per-word timings."""

    start: float
    end: float
    text: str
    word_timings: tuple[tuple[float, float, str], ...] = ()


@dataclass(frozen=True)
class EditResult:
    """Outcome of editing a single video job."""

    output_path: Path
    original_duration_sec: float
    edited_duration_sec: float
    subtitle_count: int
    ai_caption: str | None = None
    ai_cuts: int = 0


@dataclass(frozen=True)
class SpeechChunk:
    """A contiguous phrase chunk with word timestamps for AI smart-cut analysis."""

    start: float
    end: float
    words: list[tuple[float, float, str]]
    text: str


_whisper_model_cache: dict[tuple[str, str, int], Any] = {}


def _get_whisper_model(settings: Settings) -> Any:
    """Lazily load and cache the faster-whisper model in memory."""
    cache_key = (settings.whisper_model, settings.whisper_compute_type, settings.whisper_threads)
    if cache_key not in _whisper_model_cache:
        from faster_whisper import WhisperModel

        logger.info(
            "Loading faster-whisper model=%s compute_type=%s cpu_threads=%d",
            settings.whisper_model,
            settings.whisper_compute_type,
            settings.whisper_threads,
        )
        _whisper_model_cache[cache_key] = WhisperModel(
            settings.whisper_model,
            device="cpu",
            compute_type=settings.whisper_compute_type,
            cpu_threads=settings.whisper_threads,
        )
    return _whisper_model_cache[cache_key]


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


def compute_keep_intervals(
    speech_intervals: list[tuple[float, float]],
    total_duration: float,
    style: StylePreset,
    forbidden_intervals: list[tuple[float, float]] | None = None,
) -> list[tuple[float, float]]:
    """Compute timeline intervals to keep, trimming only overly long silences.

    Short natural pauses (< `style.min_silence_to_trim_sec`) are preserved intact unless
    an AI-dropped segment (`forbidden_intervals`) falls inside the gap. Longer silences
    are shortened to `style.keep_pause_sec` instead of hard-cut to 0s, preventing
    robotic/over-edited speech while ensuring zero bleed from dropped segments.
    """
    if total_duration <= 0:
        return []
    if not speech_intervals:
        return [(0.0, total_duration)]

    # Sort and merge overlapping speech intervals
    sorted_speech = sorted(
        (max(0.0, s), min(total_duration, e))
        for s, e in speech_intervals
        if e > s
    )
    if not sorted_speech:
        return [(0.0, total_duration)]

    sorted_forbidden = sorted(
        (max(0.0, fs), min(total_duration, fe))
        for fs, fe in (forbidden_intervals or ())
        if fe > fs
    )

    def _has_forbidden_in_gap(gap_start: float, gap_end: float) -> bool:
        if not sorted_forbidden or gap_end <= gap_start:
            return False
        for fs, fe in sorted_forbidden:
            if fe <= gap_start + 0.01:
                continue
            if fs >= gap_end - 0.01:
                break
            return True
        return False

    merged: list[tuple[float, float]] = [sorted_speech[0]]
    for start, end in sorted_speech[1:]:
        prev_start, prev_end = merged[-1]
        gap = start - prev_end
        if gap <= style.min_silence_to_trim_sec and not _has_forbidden_in_gap(prev_end, start):
            # Merge: preserve the natural pause within the interval
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))

    # Pad each merged interval — edge_pad only on first/last, half_pause between others.
    # Clamp padding against forbidden_intervals so dropped speech never leaks back in.
    half_pause = style.keep_pause_sec / 2.0
    padded: list[tuple[float, float]] = []
    n = len(merged)
    for idx, (start, end) in enumerate(merged):
        pad_left = style.edge_pad_sec if idx == 0 else half_pause
        pad_right = style.edge_pad_sec if idx == n - 1 else half_pause
        new_start = max(0.0, start - pad_left)
        new_end = min(total_duration, end + pad_right)

        for fs, fe in sorted_forbidden:
            # Stop left padding before any preceding dropped segment
            if fe <= start + 0.03 and fe > new_start:
                safe_start = 0.5 * (fe + start) if fe < start else start
                new_start = max(new_start, min(start, safe_start))
            # Stop right padding before any following dropped segment
            if fs >= end - 0.03 and fs < new_end:
                safe_end = 0.5 * (end + fs) if fs > end else end
                new_end = min(new_end, max(end, safe_end))

        # Clamp: ensure non-zero length
        if new_end <= new_start:
            new_end = min(total_duration, new_start + 0.05)
        if (
            padded
            and new_start < padded[-1][1]
            and not _has_forbidden_in_gap(padded[-1][1] - 0.02, new_start + 0.02)
        ):
            # Overlapping padded segments — merge them, don't leave duplicate coverage
            padded[-1] = (padded[-1][0], max(padded[-1][1], new_end))
        else:
            if padded and new_start < padded[-1][1]:
                new_start = padded[-1][1]
            if new_end > new_start:
                padded.append((new_start, new_end))

    # Drop degenerate intervals (< 80 ms) that could cause FFmpeg trim errors
    return [(s, e) for s, e in padded if e - s >= 0.08]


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


def _normalize_cue_word_timings(
    word_timings: tuple[tuple[float, float, str], ...],
    cue_start: float,
    cue_end: float,
) -> tuple[tuple[float, float, str], ...]:
    """Clamp and monotonically order word timings inside `[cue_start, cue_end]`."""
    if not word_timings or cue_end <= cue_start:
        return ()

    n = len(word_timings)
    span = cue_end - cue_start
    min_step = min(0.04, span / max(1, n * 2))
    normalized: list[tuple[float, float, str]] = []
    cursor = cue_start

    for idx, (ws, we, wt) in enumerate(word_timings):
        remaining_slots = n - idx - 1
        max_start = max(cue_start, cue_end - (remaining_slots + 1) * min_step)
        nws = max(cursor, min(max_start, ws))
        # Ensure we don't exceed cue_end and leave room for remaining words
        max_end = cue_end - remaining_slots * min_step
        nwe = max(nws + min_step, min(max_end, we))
        normalized.append((nws, nwe, wt))
        cursor = nws + min_step

    return tuple(normalized)


def remap_cues(
    cues: list[SubtitleCue],
    keep_intervals: list[tuple[float, float]],
) -> list[SubtitleCue]:
    """Remap subtitle cues and word timings onto the trimmed timeline, dropping empty cues."""
    remapped: list[SubtitleCue] = []
    for cue in cues:
        text = cue.text.strip()
        if not text:
            continue
        new_start = remap_timestamp(cue.start, keep_intervals)
        new_end = remap_timestamp(cue.end, keep_intervals)
        # Drop cues that fell completely inside a cut segment
        if new_end - new_start <= 0.02:
            continue

        # Minimum visible subtitle duration: 250 ms so subtitles are readable
        if new_end - new_start < 0.25:
            new_end = new_start + 0.25

        remapped_words: list[tuple[float, float, str]] = []
        for ws, we, wt in cue.word_timings:
            if not wt.strip():
                continue
            nws = remap_timestamp(ws, keep_intervals)
            nwe = remap_timestamp(we, keep_intervals)
            if nwe - nws < 0.04:
                nwe = nws + 0.04
            remapped_words.append((nws, nwe, wt))

        remapped.append(
            SubtitleCue(
                start=new_start,
                end=new_end,
                text=text,
                word_timings=_normalize_cue_word_timings(
                    tuple(remapped_words), new_start, new_end
                ),
            )
        )

    # Second pass: prevent overlapping cues and keep word timings strictly inside [start, end]
    for i in range(len(remapped) - 1):
        cur = remapped[i]
        nxt = remapped[i + 1]
        if cur.end > nxt.start:
            new_end = max(cur.start + 0.12, nxt.start)
            if new_end > nxt.start:
                # Push next cue start if current cue needed minimum width
                nxt_start = new_end
                nxt_end = max(nxt_start + 0.12, nxt.end)
                remapped[i + 1] = SubtitleCue(
                    start=nxt_start,
                    end=nxt_end,
                    text=nxt.text,
                    word_timings=_normalize_cue_word_timings(
                        nxt.word_timings, nxt_start, nxt_end
                    ),
                )
            remapped[i] = SubtitleCue(
                start=cur.start,
                end=new_end,
                text=cur.text,
                word_timings=_normalize_cue_word_timings(
                    cur.word_timings, cur.start, new_end
                ),
            )

    return remapped


def _format_ass_time(seconds: float) -> str:
    seconds = max(0.0, seconds)
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = seconds % 60
    centis = int(round((secs - int(secs)) * 100))
    whole_secs = int(secs)
    if centis == 100:
        centis = 0
        whole_secs += 1
    return f"{hours}:{minutes:02d}:{whole_secs:02d}.{centis:02d}"


def _escape_ass_text(text: str) -> str:
    # Order matters: backslash first, then braces, then newline
    return (
        text.replace("\\", "\\\\")
            .replace("{", "\\{")
            .replace("}", "\\}")
            .replace("\n", "\\N")
    )


def _escape_ass_path(path: Path) -> str:
    """Escape a file path for use inside an ASS filter argument on Windows & Linux."""
    # Convert to forward slashes
    p = str(path).replace("\\", "/")
    # Escape the colon after the drive letter on Windows (e.g. C:/ -> C\:/)
    p = re.sub(r"^([A-Za-z]):/", r"\1\\:/", p)
    # Escape single quotes
    p = p.replace("'", "\\'")
    return p


def write_ass_subtitles(cues: list[SubtitleCue], style: StylePreset, path: Path) -> None:
    """Write an ASS subtitle file tuned for 1080x1920 vertical video."""
    bold_flag = -1 if style.bold else 0
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        "PlayResX: 1080\n"
        "PlayResY: 1920\n"
        "WrapStyle: 0\n"
        "ScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,{style.font_name},{style.font_size},{style.primary_color},&H000000FF,"
        f"{style.outline_color},{style.back_color},{bold_flag},0,0,0,100,100,0,0,"
        f"{style.border_style},{style.outline_width},{style.shadow_depth},2,70,70,{style.margin_v},1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    lines = [header]
    for cue in cues:
        if style.highlight_color and cue.word_timings:
            hi = style.highlight_color
            base = style.primary_color
            words = cue.word_timings
            n_words = len(words)

            # Build strictly non-decreasing, non-overlapping segment boundaries in [cue.start, cue.end]
            cue_start = max(0.0, cue.start)
            cue_end = max(cue_start + 0.04, cue.end)
            bounds: list[float] = [cue_start]
            for idx in range(1, n_words):
                min_b = bounds[-1] + 0.04
                max_b = cue_end - 0.04 * (n_words - idx)
                raw_b = words[idx][0]
                bounds.append(max(min_b, min(max_b, raw_b)) if max_b >= min_b else min_b)
            bounds.append(max(bounds[-1] + 0.04, cue_end))

            for active_idx in range(n_words):
                t_start = _format_ass_time(bounds[active_idx])
                t_end = _format_ass_time(bounds[active_idx + 1])
                if t_end <= t_start:
                    continue

                rendered_tokens: list[str] = []
                for idx, (_, _, raw_word) in enumerate(words):
                    word_text = _escape_ass_text(
                        raw_word.upper() if style.uppercase_captions else raw_word
                    )
                    if idx == active_idx:
                        rendered_tokens.append(f"{{\\c{hi}&}}{word_text}{{\\c{base}&}}")
                    else:
                        rendered_tokens.append(word_text)

                pop_tag = (
                    r"{\fscx93\fscy93\t(0,65,\fscx100\fscy100)}"
                    if active_idx == 0
                    else ""
                )
                lines.append(
                    f"Dialogue: 0,{t_start},{t_end},"
                    f"Default,,0,0,0,,{pop_tag}{' '.join(rendered_tokens)}\n"
                )
        else:
            text = cue.text.upper() if style.uppercase_captions else cue.text
            t_start = _format_ass_time(cue.start)
            t_end = _format_ass_time(max(cue.start + 0.04, cue.end))
            if t_end > t_start:
                lines.append(
                    f"Dialogue: 0,{t_start},{t_end},"
                    f"Default,,0,0,0,,{_escape_ass_text(text)}\n"
                )
    path.write_text("".join(lines), encoding="utf-8")


def _build_subtitle_cues_from_words(
    words: list[tuple[float, float, str]],
    max_words: int,
) -> list[SubtitleCue]:
    """Group word timestamps into readable multi-word subtitle cues.

    Splits on:
     - max_words reached
     - max character length reached (keeps lines compact and prevents awkward wrapping)
     - natural pause > 0.35s between words
     - sentence-ending punctuation
    Ensures minimum 250 ms display time per cue.
    """
    max_chars = 26 if max_words <= 3 else 34
    cues: list[SubtitleCue] = []
    bucket: list[tuple[float, float, str]] = []

    def flush() -> None:
        if not bucket:
            return
        text = " ".join(w[2].strip() for w in bucket if w[2].strip()).strip()
        if text:
            start = bucket[0][0]
            end = bucket[-1][1]
            if end - start < 0.25:
                end = start + 0.25
            cues.append(
                SubtitleCue(
                    start=start,
                    end=end,
                    text=text,
                    word_timings=tuple(bucket),
                )
            )
        bucket.clear()

    for start, end, word in words:
        w_clean = word.strip()
        if not w_clean:
            continue
        if bucket:
            gap = start - bucket[-1][1]
            prev_word = bucket[-1][2].strip()
            ends_sentence = prev_word.endswith((".", "!", "?", "…"))
            cur_chars = sum(len(w[2].strip()) for w in bucket) + len(bucket)
            would_exceed_chars = (cur_chars + len(w_clean)) > max_chars
            if (
                len(bucket) >= max_words
                or would_exceed_chars
                or gap > 0.35
                or ends_sentence
            ):
                flush()
        bucket.append((start, end, w_clean))
    flush()
    return cues


async def _run_subprocess(cmd: list[str]) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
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


async def probe_video(input_path: Path) -> VideoProbe:
    """Inspect video duration, resolution, and audio presence with ffprobe."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(input_path),
    ]
    rc, stdout, stderr = await _run_subprocess(cmd)
    if rc != 0:
        raise RuntimeError(f"ffprobe failed (rc={rc}): {stderr.strip()}")

    data = json.loads(stdout)
    streams = data.get("streams", [])
    fmt = data.get("format", {})

    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video_stream is None:
        raise RuntimeError("No video stream found in uploaded file.")

    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    duration = float(fmt.get("duration") or video_stream.get("duration") or 0.0)
    width = int(video_stream.get("width") or 0)
    height = int(video_stream.get("height") or 0)

    # Account for display rotation metadata (FFmpeg auto-rotates before filter_complex)
    rotation = 0.0
    for side_data in video_stream.get("side_data_list") or []:
        if "rotation" in side_data:
            try:
                rotation = float(side_data["rotation"])
                break
            except (TypeError, ValueError):
                pass
    if rotation == 0.0:
        tag_rotate = (video_stream.get("tags") or {}).get("rotate")
        if tag_rotate is not None:
            try:
                rotation = float(tag_rotate)
            except (TypeError, ValueError):
                pass
    if abs(int(round(rotation))) % 180 == 90:
        width, height = height, width

    # Normalize effective display width if sample aspect ratio (SAR) is non-square
    sar_str = str(video_stream.get("sample_aspect_ratio") or "")
    if ":" in sar_str:
        try:
            sar_num_s, sar_den_s = sar_str.split(":", 1)
            sar_num, sar_den = float(sar_num_s), float(sar_den_s)
            if sar_num > 0 and sar_den > 0 and abs(sar_num - sar_den) > 1e-3:
                width = max(2, int(round(width * (sar_num / sar_den) / 2.0)) * 2)
        except ValueError:
            pass

    # Parse display FPS (cap >32fps to 30fps for fast CPU encoding, floor <23.5fps to 24fps)
    fps = 30.0
    for rate_key in ("avg_frame_rate", "r_frame_rate"):
        raw_rate = str(video_stream.get(rate_key) or "")
        if "/" in raw_rate:
            try:
                num_s, den_s = raw_rate.split("/", 1)
                num, den = float(num_s), float(den_s)
                if num > 0 and den > 0:
                    parsed_fps = num / den
                    if 10.0 <= parsed_fps <= 120.0:
                        fps = 30.0 if parsed_fps > 32.0 else max(24.0, parsed_fps)
                        break
            except ValueError:
                pass

    return VideoProbe(duration_sec=duration, width=width, height=height, has_audio=has_audio, fps=fps)


def _extract_api_raw(
    payload: dict[str, Any],
) -> tuple[list[tuple[float, float, str]], list[tuple[float, float, str]]]:
    """Extract `(words, fallback_segments)` from OpenAI/Groq `verbose_json` payload."""
    words: list[tuple[float, float, str]] = []
    fallback_segments: list[tuple[float, float, str]] = []

    for w in payload.get("words") or []:
        if not isinstance(w, dict):
            continue
        w_text = str(w.get("word") or "").strip()
        if not w_text:
            continue
        w_start = float(w.get("start") or 0.0)
        w_end = float(w.get("end") or w_start)
        if w_end <= w_start:
            w_end = w_start + 0.08
        words.append((w_start, w_end, w_text))

    if not words:
        for seg in payload.get("segments") or []:
            if not isinstance(seg, dict):
                continue
            s_start = float(seg.get("start") or 0.0)
            s_end = float(seg.get("end") or s_start)
            text = str(seg.get("text") or "").strip()
            if s_end > s_start or text:
                fallback_segments.append((s_start, max(s_end, s_start + 0.08), text))

    return words, fallback_segments


def _extract_local_raw(
    audio_path: Path,
    settings: Settings,
) -> tuple[list[tuple[float, float, str]], list[tuple[float, float, str]]]:
    """Run local faster-whisper and extract `(words, fallback_segments)`."""
    model = _get_whisper_model(settings)
    segments, _info = model.transcribe(
        str(audio_path),
        language=settings.whisper_language,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 250},
        word_timestamps=True,
    )

    words: list[tuple[float, float, str]] = []
    fallback_segments: list[tuple[float, float, str]] = []

    for seg in segments:
        seg_start = float(seg.start)
        seg_end = float(seg.end)
        seg_words = getattr(seg, "words", None)
        if seg_words:
            seg_has_words = False
            for w in seg_words:
                w_text = str(w.word).strip()
                if not w_text:
                    continue
                w_start = float(w.start)
                w_end = float(w.end)
                if w_end <= w_start and seg_end > w_start:
                    w_end = min(seg_end, w_start + 0.08)
                words.append((w_start, w_end, w_text))
                seg_has_words = True
            if not seg_has_words and seg_end > seg_start:
                fallback_segments.append((seg_start, seg_end, str(seg.text).strip()))
        else:
            text = str(seg.text).strip()
            if seg_end > seg_start or text:
                fallback_segments.append((seg_start, max(seg_end, seg_start + 0.08), text))

    return words, fallback_segments


def _cues_and_intervals_from_raw(
    words: list[tuple[float, float, str]],
    fallback_segments: list[tuple[float, float, str]],
    style: StylePreset,
) -> tuple[list[tuple[float, float]], list[SubtitleCue]]:
    if words:
        speech_intervals = [(s, e) for s, e, _ in words if e > s]
        cues = _build_subtitle_cues_from_words(words, style.max_words_per_caption)
        return speech_intervals, cues

    speech_intervals = [(s, e) for s, e, _ in fallback_segments if e > s]
    cues = [SubtitleCue(start=s, end=e, text=t) for s, e, t in fallback_segments if t]
    return speech_intervals, cues


def _parse_api_transcription(
    payload: dict[str, Any],
    style: StylePreset,
) -> tuple[list[tuple[float, float]], list[SubtitleCue]]:
    """Parse OpenAI/Groq `verbose_json` response into speech intervals and subtitle cues."""
    words, fallback_segments = _extract_api_raw(payload)
    return _cues_and_intervals_from_raw(words, fallback_segments, style)


def _transcribe_sync(
    audio_path: Path,
    settings: Settings,
    style: StylePreset,
) -> tuple[list[tuple[float, float]], list[SubtitleCue]]:
    """Run faster-whisper transcription synchronously (called via `asyncio.to_thread`)."""
    words, fallback_segments = _extract_local_raw(audio_path, settings)
    return _cues_and_intervals_from_raw(words, fallback_segments, style)


def _group_words_into_chunks(
    words: list[tuple[float, float, str]],
    fallback_segments: list[tuple[float, float, str]],
    *,
    max_words_per_chunk: int = 8,
    pause_split_sec: float = 0.18,
) -> list[SpeechChunk]:
    """Group word timestamps into phrase chunks, isolating fillers, stutters, and pauses."""
    chunks: list[SpeechChunk] = []
    if words:
        bucket: list[tuple[float, float, str]] = []

        def flush() -> None:
            if not bucket:
                return
            text = " ".join(w[2].strip() for w in bucket if w[2].strip()).strip()
            if text:
                chunks.append(
                    SpeechChunk(
                        start=bucket[0][0],
                        end=max(bucket[-1][1], bucket[0][0] + 0.08),
                        words=list(bucket),
                        text=text,
                    )
                )
            bucket.clear()

        def _norm_tok(token: str) -> str:
            return re.sub(r"[^\w']+", "", token).lower()

        for start, end, word in words:
            w_clean = word.strip()
            if not w_clean:
                continue
            cur_is_filler = is_filler_text(w_clean)

            if bucket:
                gap = start - bucket[-1][1]
                prev_word = bucket[-1][2].strip()
                prev_is_filler = is_filler_text(prev_word) and len(bucket) == 1
                ends_sentence = prev_word.endswith((".", "!", "?", "…"))
                ends_clause = prev_word.endswith((",", ";", ":", "—")) and len(bucket) >= 3
                immediate_stutter = (
                    len(bucket) <= 2
                    and _norm_tok(prev_word)
                    and _norm_tok(prev_word) == _norm_tok(w_clean)
                )
                # Isolate standalone fillers surrounded by even a tiny micro-pause (>= 0.06s)
                isolate_filler = prev_is_filler or (cur_is_filler and gap >= 0.06)

                if (
                    gap >= pause_split_sec
                    or ends_sentence
                    or ends_clause
                    or immediate_stutter
                    or isolate_filler
                    or len(bucket) >= max_words_per_chunk
                ):
                    flush()
            bucket.append((start, end, w_clean))
            # If the word itself is a pure hesitation filler at chunk start, keep it isolated
            if len(bucket) == 1 and cur_is_filler:
                flush()
        flush()
        return chunks

    for s_start, s_end, text in fallback_segments:
        if text.strip():
            chunks.append(
                SpeechChunk(
                    start=s_start,
                    end=max(s_end, s_start + 0.08),
                    words=[],
                    text=text.strip(),
                )
            )
    return chunks


def _filter_kept_chunk_words(
    chunk: SpeechChunk,
    polished_text: str,
) -> tuple[list[tuple[float, float, str]], list[tuple[float, float]]]:
    """Exclude inline filler/stutter words that AI deleted from a kept chunk.

    Returns `(kept_words, dropped_word_intervals)`. Only excludes a deleted word if it
    is a hesitation filler or duplicate stutter (`>= 0.10s`) so normal spelling/grammar
    rewrites never accidentally chop speech.
    """
    if not chunk.words:
        return [], []
    p_words = polished_text.strip().split()
    if not p_words or len(p_words) == len(chunk.words):
        return list(chunk.words), []

    src_norm = [re.sub(r"[^\w']+", "", w[2]).lower() for w in chunk.words]
    dst_norm = [re.sub(r"[^\w']+", "", pw).lower() for pw in p_words]
    matcher = difflib.SequenceMatcher(None, src_norm, dst_norm, autojunk=False)

    drop_word_indices: set[int] = set()
    for tag, i1, i2, _j1, _j2 in matcher.get_opcodes():
        if tag != "delete":
            continue
        for wi in range(i1, i2):
            ws, we, raw_w = chunk.words[wi]
            tok = src_norm[wi]
            is_dup = wi + 1 < len(src_norm) and tok and src_norm[wi + 1] == tok
            if (we - ws) >= 0.10 and (is_filler_text(raw_w) or is_dup):
                drop_word_indices.add(wi)

    if not drop_word_indices or len(drop_word_indices) >= len(chunk.words):
        return list(chunk.words), []

    kept = [w for wi, w in enumerate(chunk.words) if wi not in drop_word_indices]
    dropped = [(w[0], w[1]) for wi, w in enumerate(chunk.words) if wi in drop_word_indices]
    return kept, dropped


def _build_cues_for_chunk(
    chunk: SpeechChunk,
    polished_text: str,
    max_words_per_caption: int,
) -> list[SubtitleCue]:
    """Map AI-polished text back onto a kept chunk's real word timestamps."""
    clean = polished_text.strip()
    if not clean:
        return []
    p_words = clean.split()
    if chunk.words and len(p_words) == len(chunk.words):
        mapped = [(w[0], w[1], pw) for w, pw in zip(chunk.words, p_words)]
        return _build_subtitle_cues_from_words(mapped, max_words_per_caption)

    if chunk.words:
        # Align polished words against original Whisper words so matched words keep exact timestamps
        src_norm = [re.sub(r"[^\w]+", "", w[2]).lower() for w in chunk.words]
        dst_norm = [re.sub(r"[^\w]+", "", pw).lower() for pw in p_words]
        matcher = difflib.SequenceMatcher(None, src_norm, dst_norm, autojunk=False)
        mapped_slots: list[tuple[float, float, str] | None] = [None] * len(p_words)

        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                for k in range(i2 - i1):
                    ws, we, _ = chunk.words[i1 + k]
                    mapped_slots[j1 + k] = (ws, max(ws + 0.05, we), p_words[j1 + k])
            elif j2 > j1:
                # Replace / insert: distribute across the corresponding source span
                if i2 > i1:
                    span_s = chunk.words[i1][0]
                    span_e = max(span_s + 0.08, chunk.words[i2 - 1][1])
                else:
                    span_s = chunk.words[min(i1, len(chunk.words) - 1)][0]
                    span_e = span_s + 0.08
                count = j2 - j1
                step = max(0.04, (span_e - span_s) / count)
                for k in range(count):
                    ws = span_s + k * step
                    we = ws + step
                    mapped_slots[j1 + k] = (ws, we, p_words[j1 + k])

        mapped = [slot for slot in mapped_slots if slot is not None]
        if mapped:
            return _build_subtitle_cues_from_words(mapped, max_words_per_caption)

    span = max(0.15, chunk.end - chunk.start)
    step = span / max(1, len(p_words))
    mapped = [
        (chunk.start + i * step, chunk.start + (i + 1) * step, pw)
        for i, pw in enumerate(p_words)
    ]
    return _build_subtitle_cues_from_words(mapped, max_words_per_caption)


def _read_wav_mono_float32(audio_wav: Path) -> tuple[Any, int] | None:
    """Read a PCM WAV file into a normalized mono float32 numpy array `(samples, sample_rate)`."""
    try:
        import numpy as np
    except ImportError:
        return None

    try:
        with wave.open(str(audio_wav), "rb") as wf:
            sr = wf.getframerate()
            n_channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            n_frames = wf.getnframes()
            if sr <= 0 or n_frames <= 0 or sampwidth != 2:
                return None
            raw_bytes = wf.readframes(n_frames)
    except (OSError, wave.Error):
        return None

    samples = np.frombuffer(raw_bytes, dtype=np.int16).astype(np.float32) / 32768.0
    if n_channels > 1:
        samples = samples.reshape(-1, n_channels).mean(axis=1)
    return samples, sr


def _snap_boundary_to_rms_trough(
    samples: Any,
    sr: int,
    target_sec: float,
    search_left_sec: float,
    search_right_sec: float,
) -> float:
    """Find the lowest-RMS 10ms window center near `target_sec` to avoid mid-phoneme cuts."""
    import numpy as np

    total_len = len(samples)
    if total_len == 0 or sr <= 0:
        return target_sec

    win = max(1, int(round(0.010 * sr)))
    step = max(1, int(round(0.005 * sr)))
    lo = max(0, int(round((target_sec - search_left_sec) * sr)))
    hi = min(total_len - win, int(round((target_sec + search_right_sec) * sr)))
    if hi <= lo:
        return max(0.0, min(total_len / sr, target_sec))

    best_pos = max(0, min(total_len - win, int(round(target_sec * sr))))
    best_rms = float("inf")
    for pos in range(lo, hi + 1, step):
        seg = samples[pos : pos + win]
        rms = float(np.sqrt(np.mean(seg * seg)))
        if rms < best_rms:
            best_rms = rms
            best_pos = pos
    return (best_pos + win * 0.5) / sr


def _detect_silero_speech_intervals_sync(
    audio_wav: Path,
    total_duration: float,
) -> list[tuple[float, float]] | None:
    """Detect speech islands via Silero VAD + RMS energy trough boundary snapping."""
    try:
        from faster_whisper.vad import VadOptions, get_speech_timestamps
    except ImportError:
        return None

    loaded = _read_wav_mono_float32(audio_wav)
    if loaded is None:
        return None
    samples, sr = loaded
    if len(samples) == 0:
        return []

    if sr != 16000:
        return None

    try:
        timestamps = get_speech_timestamps(
            samples,
            vad_options=VadOptions(
                threshold=0.45,
                min_speech_duration_ms=80,
                min_silence_duration_ms=150,
                speech_pad_ms=55,
            ),
            sampling_rate=16000,
        )
    except Exception:
        logger.debug("Silero VAD failed; falling back to FFmpeg silencedetect.", exc_info=True)
        return None

    if not timestamps:
        return []

    intervals: list[tuple[float, float]] = []
    for ts in timestamps:
        raw_s = max(0.0, float(ts["start"]) / 16000.0)
        raw_e = min(total_duration, float(ts["end"]) / 16000.0)
        if raw_e <= raw_s + 0.04:
            continue
        snapped_s = _snap_boundary_to_rms_trough(samples, sr, raw_s, 0.030, 0.015)
        snapped_e = _snap_boundary_to_rms_trough(samples, sr, raw_e, 0.015, 0.035)
        snapped_s = max(0.0, min(raw_e - 0.04, snapped_s))
        snapped_e = min(total_duration, max(snapped_s + 0.05, snapped_e))
        if intervals and snapped_s <= intervals[-1][1]:
            intervals[-1] = (intervals[-1][0], max(intervals[-1][1], snapped_e))
        else:
            intervals.append((snapped_s, snapped_e))
    return intervals


async def _detect_ffmpeg_speech_intervals(
    audio_wav: Path,
    total_duration: float,
) -> list[tuple[float, float]]:
    """Fallback acoustic speech detector using conservative FFmpeg silencedetect."""
    noise_db = -36.0
    rc_vol, _out_v, err_vol = await _run_subprocess(
        ["ffmpeg", "-hide_banner", "-i", str(audio_wav), "-af", "volumedetect", "-f", "null", "-"]
    )
    if rc_vol == 0:
        m = re.search(r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", err_vol)
        if m:
            mean_db = float(m.group(1))
            noise_db = max(-44.0, min(-30.0, mean_db - 16.0))

    rc_sil, _out_s, err_sil = await _run_subprocess(
        [
            "ffmpeg",
            "-hide_banner",
            "-i",
            str(audio_wav),
            "-af",
            f"silencedetect=noise={noise_db:.1f}dB:d=0.20",
            "-f",
            "null",
            "-",
        ]
    )
    if rc_sil != 0:
        return []

    silences: list[tuple[float, float]] = []
    cur_start: float | None = None
    for line in err_sil.splitlines():
        ms = re.search(r"silence_start:\s*(-?\d+(?:\.\d+)?)", line)
        if ms:
            cur_start = max(0.0, float(ms.group(1)))
            continue
        me = re.search(r"silence_end:\s*(-?\d+(?:\.\d+)?)", line)
        if me:
            s_end = min(total_duration, float(me.group(1)))
            s_start = 0.0 if cur_start is None else cur_start
            if s_end > s_start:
                silences.append((s_start, s_end))
            cur_start = None
    if cur_start is not None and total_duration > cur_start:
        silences.append((cur_start, total_duration))

    if not silences:
        return [(0.0, total_duration)]

    speech: list[tuple[float, float]] = []
    cursor = 0.0
    for s_start, s_end in sorted(silences):
        if s_start > cursor + 0.08:
            speech.append((cursor, s_start))
        cursor = max(cursor, s_end)
    if total_duration > cursor + 0.08:
        speech.append((cursor, total_duration))
    return speech


async def _detect_acoustic_speech_intervals(
    audio_wav: Path,
    total_duration: float,
) -> list[tuple[float, float]]:
    """Detect real acoustic speech segments (Silero VAD + RMS snapping, with FFmpeg fallback)."""
    if total_duration <= 0 or not audio_wav.exists():
        return []

    silero_res = await asyncio.to_thread(
        _detect_silero_speech_intervals_sync,
        audio_wav,
        total_duration,
    )
    if silero_res:
        return silero_res
    return await _detect_ffmpeg_speech_intervals(audio_wav, total_duration)


def _tighten_words_with_acoustic(
    words: list[tuple[float, float, str]],
    acoustic_speech: list[tuple[float, float]],
) -> list[tuple[float, float, str]]:
    """Clip stretched Whisper word tails against real acoustic speech segments."""
    if not words or not acoustic_speech:
        return words

    tightened: list[tuple[float, float, str]] = []
    for ws, we, text in words:
        best_s, best_e = ws, we
        overlaps: list[tuple[float, float]] = []
        for ac_s, ac_e in acoustic_speech:
            if ac_e <= ws:
                continue
            if ac_s >= we:
                break
            ov_s = max(ws, ac_s)
            ov_e = min(we, ac_e)
            if ov_e > ov_s + 0.03:
                overlaps.append((ov_s, ov_e))
        if overlaps:
            best_s, best_e = max(overlaps, key=lambda iv: iv[1] - iv[0])
        tightened.append((best_s, max(best_s + 0.05, best_e), text))
    return tightened


def _build_ffmpeg_filtergraph(
    *,
    probe: VideoProbe,
    keep_intervals: list[tuple[float, float]],
    ass_path: Path | None,
    style: StylePreset | None = None,
) -> tuple[str, str, str]:
    """Build FFmpeg `-filter_complex` and return `(filter_complex, v_label, a_label)`."""
    parts: list[str] = []
    is_landscape = probe.width > probe.height and probe.width > 0 and probe.height > 0
    punch_zoom = style.cut_punch_zoom if style is not None else 1.0
    contrast = style.video_contrast if style is not None else 1.04
    saturation = style.video_saturation if style is not None else 1.06
    brightness = style.video_brightness if style is not None else 0.0
    eq_filter = (
        f"eq=contrast={contrast:.2f}:brightness={brightness:.2f}:saturation={saturation:.2f},"
        "unsharp=3:3:0.35:3:3:0.0"
    )

    # 1. Trim & concat only if we actually have multiple segments or a meaningful cut
    needs_trim = len(keep_intervals) > 1 or (
        len(keep_intervals) == 1
        and (keep_intervals[0][0] > 0.05 or keep_intervals[0][1] < probe.duration_sec - 0.05)
    )
    per_seg_portrait_zoom = (
        (not is_landscape)
        and needs_trim
        and len(keep_intervals) > 1
        and punch_zoom > 1.01
    )

    if needs_trim and keep_intervals:
        n_seg = len(keep_intervals)
        target_fps = min(30.0, max(24.0, probe.fps))
        fps_str = f"{target_fps:.3f}".rstrip("0").rstrip(".")

        if n_seg > 1:
            v_splits = "".join(f"[vin{i}]" for i in range(n_seg))
            parts.append(f"[0:v]fps={fps_str},settb=AVTB,split={n_seg}{v_splits}")
            if probe.has_audio:
                a_splits = "".join(f"[ain{i}]" for i in range(n_seg))
                parts.append(f"[0:a]aresample=async=1:first_pts=0,asplit={n_seg}{a_splits}")

        concat_inputs: list[str] = []
        for idx, (start, end) in enumerate(keep_intervals):
            v_in = f"[vin{idx}]" if n_seg > 1 else "[0:v]"
            v_pre = "" if n_seg > 1 else f"fps={fps_str},settb=AVTB,"
            if per_seg_portrait_zoom:
                if idx % 2 == 1:
                    zw = int(round(1080 * punch_zoom / 2.0)) * 2
                    zh = int(round(1920 * punch_zoom / 2.0)) * 2
                    seg_scale = (
                        f",scale=trunc(iw*sar/2)*2:ih,setsar=1,"
                        f"scale={zw}:{zh}:force_original_aspect_ratio=increase,"
                        "crop=1080:1920:(iw-1080)/2:(ih-1920)*0.38,setsar=1"
                    )
                else:
                    seg_scale = (
                        ",scale=trunc(iw*sar/2)*2:ih,setsar=1,"
                        "scale=1080:1920:force_original_aspect_ratio=increase,"
                        "crop=1080:1920,setsar=1"
                    )
            else:
                seg_scale = ""

            parts.append(
                f"{v_in}{v_pre}trim=start={start:.3f}:end={end:.3f},"
                f"setpts=PTS-STARTPTS{seg_scale}[v{idx}]"
            )
            concat_inputs.append(f"[v{idx}]")

            if probe.has_audio:
                seg_dur = max(0.0, end - start)
                # 10 ms micro-fade eliminates clicks/pops at cut boundaries without audible volume dips.
                fade_dur = 0.010
                if seg_dur > fade_dur * 6:
                    fade_out_st = max(0.0, seg_dur - fade_dur)
                    fade = (
                        f",afade=t=in:st=0:d={fade_dur:.3f}"
                        f",afade=t=out:st={fade_out_st:.3f}:d={fade_dur:.3f}"
                    )
                else:
                    fade = ""
                a_in = f"[ain{idx}]" if n_seg > 1 else "[0:a]"
                a_pre = "" if n_seg > 1 else "aresample=async=1:first_pts=0,"
                parts.append(
                    f"{a_in}{a_pre}atrim=start={start:.3f}:end={end:.3f},"
                    f"asetpts=PTS-STARTPTS{fade}[a{idx}]"
                )
                concat_inputs.append(f"[a{idx}]")

        if probe.has_audio:
            parts.append(f"{''.join(concat_inputs)}concat=n={n_seg}:v=1:a=1[vcat][acat]")
            v_cur = "[vcat]"
            a_cur = "[acat]"
        else:
            parts.append(f"{''.join(concat_inputs)}concat=n={n_seg}:v=1:a=0[vcat]")
            v_cur = "[vcat]"
            a_cur = ""
    else:
        v_cur = "[0:v]"
        a_cur = "[0:a]" if probe.has_audio else ""

    # 2. Format to 9:16 vertical (1080x1920), normalizing non-square SAR first
    if per_seg_portrait_zoom:
        parts.append(f"{v_cur}{eq_filter}[v916]")
    else:
        parts.append(f"{v_cur}scale=trunc(iw*sar/2)*2:ih,setsar=1[vnorm]")
        v_cur = "[vnorm]"

        if is_landscape:
            # Landscape input: blurred background + centered foreground with subtle visual polish
            parts.append(
                f"{v_cur}split=2[vbg_in][vfg_in];"
                "[vbg_in]scale=1080:1920:force_original_aspect_ratio=increase,"
                "crop=1080:1920,boxblur=20:5[vbg];"
                "[vfg_in]scale=1080:1920:force_original_aspect_ratio=decrease[vfg];"
                "[vbg][vfg]overlay=(W-w)/2:(H-h)/2,setsar=1,"
                f"{eq_filter}[v916]"
            )
        else:
            # Portrait or square input: clean full-bleed 9:16 with subtle visual polish
            parts.append(
                f"{v_cur}scale=1080:1920:force_original_aspect_ratio=increase,"
                "crop=1080:1920,setsar=1,"
                f"{eq_filter}[v916]"
            )
    v_cur = "[v916]"

    # 3. Burn in ASS subtitles if present
    if ass_path is not None:
        escaped_ass = _escape_ass_path(ass_path)
        parts.append(f"{v_cur}ass='{escaped_ass}'[vout]")
        v_out = "[vout]"
    else:
        v_out = v_cur

    # 4. Studio voice audio chain: de-rumble + gentle presence + compression + -14 LUFS loudness norm
    if probe.has_audio and a_cur:
        parts.append(
            f"{a_cur}highpass=f=85,"
            "equalizer=f=3200:t=q:w=1.4:g=1.5,"
            "acompressor=threshold=-18dB:ratio=2.5:attack=8:release=100:makeup=2,"
            "loudnorm=I=-14:TP=-1.5:LRA=11[aout]"
        )
        a_out = "[aout]"
    else:
        a_out = ""

    return ";".join(parts), v_out, a_out


class VideoEditor:
    """Coordinates local video analysis, transcription, subtitle polish, and rendering."""

    def __init__(self, settings: Settings, key_manager: KeyManager) -> None:
        self.settings = settings
        self.key_manager = key_manager

    async def process_video(
        self,
        *,
        job_id: int,
        input_path: Path,
        job_dir: Path,
        style_key: str,
    ) -> EditResult:
        """Process a video end-to-end inside `job_dir` with `JOB_TIMEOUT_SEC` protection."""
        return await asyncio.wait_for(
            self._process_impl(
                job_id=job_id,
                input_path=input_path,
                job_dir=job_dir,
                style_key=style_key,
            ),
            timeout=self.settings.job_timeout_sec,
        )

    async def _process_impl(
        self,
        *,
        job_id: int,
        input_path: Path,
        job_dir: Path,
        style_key: str,
    ) -> EditResult:
        style = get_style(style_key)
        probe = await probe_video(input_path)

        if probe.duration_sec <= 0:
            raise RuntimeError("Could not determine video duration.")
        if probe.duration_sec > self.settings.max_duration_sec:
            raise ValueError(
                f"Video duration {probe.duration_sec:.1f}s exceeds limit of "
                f"{self.settings.max_duration_sec}s."
            )

        keep_intervals: list[tuple[float, float]] = [(0.0, probe.duration_sec)]
        remapped_cues: list[SubtitleCue] = []
        ai_caption: str | None = None
        ai_cuts = 0

        if probe.has_audio:
            audio_wav = job_dir / "audio.wav"
            rc, _out, err = await _run_subprocess(
                [
                    "ffmpeg",
                    "-y",
                    "-i",
                    str(input_path),
                    "-vn",
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    "-c:a",
                    "pcm_s16le",
                    str(audio_wav),
                ]
            )
            if rc != 0:
                raise RuntimeError(f"Audio extraction failed: {err.strip()}")

            api_payload: dict[str, Any] | None = None
            if self.settings.use_api_transcription and self.key_manager.has_keys:
                api_payload = await transcribe_audio_via_api(
                    audio_wav,
                    key_manager=self.key_manager,
                    api_base_url=self.settings.llm_api_base_url,
                    model=self.settings.whisper_api_model,
                    language=self.settings.whisper_language,
                    timeout_sec=max(self.settings.llm_timeout_sec, 30.0),
                )

            if api_payload is not None:
                raw_words, fallback_segments = _extract_api_raw(api_payload)
            else:
                raw_words, fallback_segments = await asyncio.to_thread(
                    _extract_local_raw,
                    audio_wav,
                    self.settings,
                )

            acoustic_speech = await _detect_acoustic_speech_intervals(audio_wav, probe.duration_sec)
            if raw_words and acoustic_speech:
                raw_words = _tighten_words_with_acoustic(raw_words, acoustic_speech)

            chunks = _group_words_into_chunks(raw_words, fallback_segments)
            if chunks:
                smart_res = await smart_edit_transcript(
                    [c.text for c in chunks],
                    key_manager=self.key_manager,
                    api_base_url=self.settings.llm_api_base_url,
                    model=self.settings.llm_model,
                    timeout_sec=self.settings.llm_timeout_sec,
                    durations_sec=[max(0.1, c.end - c.start) for c in chunks],
                )
                ai_caption = smart_res.caption

                kept_pairs = [
                    (idx, chunk)
                    for idx, chunk in enumerate(chunks)
                    if idx not in smart_res.drop_indices
                ]
                if not kept_pairs:
                    kept_pairs = list(enumerate(chunks))
                ai_cuts = len(chunks) - len(kept_pairs)
                if ai_cuts > 0:
                    logger.info(
                        "Job #%d AI smart-cut removed %d/%d chunk(s): %s",
                        job_id,
                        ai_cuts,
                        len(chunks),
                        sorted(smart_res.drop_indices),
                    )

                kept_speech_intervals: list[tuple[float, float]] = []
                dropped_intervals: list[tuple[float, float]] = [
                    (chunks[idx].start, chunks[idx].end)
                    for idx in smart_res.drop_indices
                    if 0 <= idx < len(chunks) and chunks[idx].end > chunks[idx].start
                ]
                raw_cues: list[SubtitleCue] = []
                for idx, chunk in kept_pairs:
                    polished_text = smart_res.polished_by_index.get(idx, chunk.text)
                    if chunk.words:
                        kept_chunk_words, inline_drops = _filter_kept_chunk_words(chunk, polished_text)
                        dropped_intervals.extend(inline_drops)
                        for w_start, w_end, _ in kept_chunk_words:
                            if w_end <= w_start:
                                continue
                            if acoustic_speech:
                                matched = [
                                    (max(w_start, ac_s), min(w_end, ac_e))
                                    for ac_s, ac_e in acoustic_speech
                                    if min(w_end, ac_e) > max(w_start, ac_s) + 0.03
                                ]
                                if matched:
                                    kept_speech_intervals.extend(matched)
                                    continue
                            kept_speech_intervals.append((w_start, w_end))
                    elif chunk.end > chunk.start:
                        kept_speech_intervals.append((chunk.start, chunk.end))

                    raw_cues.extend(
                        _build_cues_for_chunk(chunk, polished_text, style.max_words_per_caption)
                    )

                keep_intervals = compute_keep_intervals(
                    kept_speech_intervals,
                    probe.duration_sec,
                    style,
                    forbidden_intervals=dropped_intervals,
                )
                remapped_cues = remap_cues(raw_cues, keep_intervals)

        ass_path: Path | None = None
        if remapped_cues:
            ass_path = job_dir / "subtitles.ass"
            write_ass_subtitles(remapped_cues, style, ass_path)

        filter_complex, v_label, a_label = _build_ffmpeg_filtergraph(
            probe=probe,
            keep_intervals=keep_intervals,
            ass_path=ass_path,
            style=style,
        )

        output_path = job_dir / f"edited_{job_id}.mp4"
        ffmpeg_cmd = [
            "ffmpeg",
            "-y",
            "-threads",
            str(self.settings.ffmpeg_threads),
            "-i",
            str(input_path),
            "-filter_complex",
            filter_complex,
            "-map",
            v_label,
        ]
        if a_label:
            ffmpeg_cmd.extend(["-map", a_label, "-c:a", "aac", "-b:a", "128k"])
        else:
            ffmpeg_cmd.append("-an")

        ffmpeg_cmd.extend(
            [
                "-c:v",
                "libx264",
                "-preset",
                self.settings.ffmpeg_preset,
                "-crf",
                "18",
                "-maxrate",
                "6M",
                "-bufsize",
                "12M",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                str(output_path),
            ]
        )

        rc, _out, err = await _run_subprocess(ffmpeg_cmd)
        if rc != 0 or not output_path.exists():
            raise RuntimeError(f"FFmpeg render failed (rc={rc}): {err.strip()[-500:]}")

        edited_duration = sum(end - start for start, end in keep_intervals)
        return EditResult(
            output_path=output_path,
            original_duration_sec=probe.duration_sec,
            edited_duration_sec=edited_duration,
            subtitle_count=len(remapped_cues),
            ai_caption=ai_caption,
            ai_cuts=ai_cuts,
        )
