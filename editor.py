"""Local video editor powered by FFmpeg and faster-whisper."""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from config import Settings
from key_manager import KeyManager, polish_subtitle_lines
from styles import StylePreset, get_style

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class VideoProbe:
    """Basic media metadata extracted via ffprobe."""

    duration_sec: float
    width: int
    height: int
    has_audio: bool


@dataclass(frozen=True)
class SubtitleCue:
    """A single timed subtitle caption."""

    start: float
    end: float
    text: str


@dataclass(frozen=True)
class EditResult:
    """Outcome of editing a single video job."""

    output_path: Path
    original_duration_sec: float
    edited_duration_sec: float
    subtitle_count: int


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
) -> list[tuple[float, float]]:
    """Compute timeline intervals to keep, trimming only overly long silences.

    Short natural pauses (< `style.min_silence_to_trim_sec`) are preserved intact.
    Longer silences are shortened to `style.keep_pause_sec` instead of hard-cut to 0s,
    preventing robotic/over-edited speech.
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

    merged: list[tuple[float, float]] = [sorted_speech[0]]
    for start, end in sorted_speech[1:]:
        prev_start, prev_end = merged[-1]
        gap = start - prev_end
        if gap <= style.min_silence_to_trim_sec:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))

    half_pause = style.keep_pause_sec / 2.0
    padded: list[tuple[float, float]] = []
    for idx, (start, end) in enumerate(merged):
        pad_left = style.edge_pad_sec if idx == 0 else half_pause
        pad_right = style.edge_pad_sec if idx == len(merged) - 1 else half_pause
        new_start = max(0.0, start - pad_left)
        new_end = min(total_duration, end + pad_right)
        if padded and new_start <= padded[-1][1]:
            padded[-1] = (padded[-1][0], max(padded[-1][1], new_end))
        else:
            padded.append((new_start, new_end))

    return padded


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


def remap_cues(
    cues: list[SubtitleCue],
    keep_intervals: list[tuple[float, float]],
) -> list[SubtitleCue]:
    """Remap subtitle cues onto the trimmed timeline, dropping empty cues."""
    remapped: list[SubtitleCue] = []
    for cue in cues:
        new_start = remap_timestamp(cue.start, keep_intervals)
        new_end = remap_timestamp(cue.end, keep_intervals)
        if new_end - new_start >= 0.12 and cue.text.strip():
            remapped.append(SubtitleCue(start=new_start, end=new_end, text=cue.text.strip()))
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
    return text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}").replace("\n", "\\N")


def write_ass_subtitles(cues: list[SubtitleCue], style: StylePreset, path: Path) -> None:
    """Write an ASS subtitle file tuned for 1080x1920 vertical video."""
    bold_flag = -1 if style.bold else 0
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        "PlayResX: 1080\n"
        "PlayResY: 1920\n"
        "WrapStyle: 1\n"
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
        text = cue.text.upper() if style.uppercase_captions else cue.text
        lines.append(
            f"Dialogue: 0,{_format_ass_time(cue.start)},{_format_ass_time(cue.end)},"
            f"Default,,0,0,0,,{_escape_ass_text(text)}\n"
        )
    path.write_text("".join(lines), encoding="utf-8")


def _build_subtitle_cues_from_words(
    words: list[tuple[float, float, str]],
    max_words: int,
) -> list[SubtitleCue]:
    """Group word timestamps into readable multi-word subtitle cues."""
    cues: list[SubtitleCue] = []
    bucket: list[tuple[float, float, str]] = []

    def flush() -> None:
        if not bucket:
            return
        text = " ".join(w[2].strip() for w in bucket if w[2].strip()).strip()
        if text:
            cues.append(SubtitleCue(start=bucket[0][0], end=bucket[-1][1], text=text))
        bucket.clear()

    for start, end, word in words:
        if bucket:
            gap = start - bucket[-1][1]
            prev_word = bucket[-1][2].strip()
            ends_sentence = prev_word.endswith((".", "!", "?"))
            if len(bucket) >= max_words or gap > 0.65 or ends_sentence:
                flush()
        bucket.append((start, end, word))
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

    return VideoProbe(duration_sec=duration, width=width, height=height, has_audio=has_audio)


def _transcribe_sync(
    audio_path: Path,
    settings: Settings,
    style: StylePreset,
) -> tuple[list[tuple[float, float]], list[SubtitleCue]]:
    """Run faster-whisper transcription synchronously (called via `asyncio.to_thread`)."""
    model = _get_whisper_model(settings)
    segments, _info = model.transcribe(
        str(audio_path),
        language=settings.whisper_language,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 400},
        word_timestamps=True,
    )

    speech_intervals: list[tuple[float, float]] = []
    words: list[tuple[float, float, str]] = []
    fallback_cues: list[SubtitleCue] = []

    for seg in segments:
        seg_start = float(seg.start)
        seg_end = float(seg.end)
        if seg_end > seg_start:
            speech_intervals.append((seg_start, seg_end))

        seg_words = getattr(seg, "words", None)
        if seg_words:
            for w in seg_words:
                w_text = str(w.word).strip()
                if w_text:
                    words.append((float(w.start), float(w.end), w_text))
        else:
            text = str(seg.text).strip()
            if text:
                fallback_cues.append(SubtitleCue(start=seg_start, end=seg_end, text=text))

    cues = (
        _build_subtitle_cues_from_words(words, style.max_words_per_caption)
        if words
        else fallback_cues
    )
    return speech_intervals, cues


def _build_ffmpeg_filtergraph(
    *,
    probe: VideoProbe,
    keep_intervals: list[tuple[float, float]],
    ass_path: Path | None,
) -> tuple[str, str, str]:
    """Build FFmpeg `-filter_complex` and return `(filter_complex, v_label, a_label)`."""
    parts: list[str] = []

    # 1. Trim & concat only if we actually have multiple segments or a meaningful cut
    needs_trim = len(keep_intervals) > 1 or (
        len(keep_intervals) == 1
        and (keep_intervals[0][0] > 0.05 or keep_intervals[0][1] < probe.duration_sec - 0.05)
    )

    if needs_trim and keep_intervals:
        concat_inputs: list[str] = []
        for idx, (start, end) in enumerate(keep_intervals):
            parts.append(f"[0:v]trim=start={start:.3f}:end={end:.3f},setpts=PTS-STARTPTS[v{idx}]")
            concat_inputs.append(f"[v{idx}]")
            if probe.has_audio:
                parts.append(f"[0:a]atrim=start={start:.3f}:end={end:.3f},asetpts=PTS-STARTPTS[a{idx}]")
                concat_inputs.append(f"[a{idx}]")

        if probe.has_audio:
            parts.append(f"{''.join(concat_inputs)}concat=n={len(keep_intervals)}:v=1:a=1[vcat][acat]")
            v_cur = "[vcat]"
            a_cur = "[acat]"
        else:
            parts.append(f"{''.join(concat_inputs)}concat=n={len(keep_intervals)}:v=1:a=0[vcat]")
            v_cur = "[vcat]"
            a_cur = ""
    else:
        v_cur = "[0:v]"
        a_cur = "[0:a]" if probe.has_audio else ""

    # 2. Format to 9:16 vertical (1080x1920)
    if probe.width > probe.height and probe.width > 0 and probe.height > 0:
        # Landscape input: blurred background + centered foreground to avoid cropping subjects
        parts.append(
            f"{v_cur}split=2[vbg_in][vfg_in];"
            "[vbg_in]scale=1080:1920:force_original_aspect_ratio=increase,"
            "crop=1080:1920,boxblur=20:5[vbg];"
            "[vfg_in]scale=1080:1920:force_original_aspect_ratio=decrease[vfg];"
            "[vbg][vfg]overlay=(W-w)/2:(H-h)/2,setsar=1[v916]"
        )
    else:
        # Portrait or square input: clean full-bleed 9:16
        parts.append(
            f"{v_cur}scale=1080:1920:force_original_aspect_ratio=increase,"
            "crop=1080:1920,setsar=1[v916]"
        )
    v_cur = "[v916]"

    # 3. Burn in ASS subtitles if present
    if ass_path is not None:
        escaped_ass = str(ass_path).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
        parts.append(f"{v_cur}ass='{escaped_ass}'[vout]")
        v_out = "[vout]"
    else:
        v_out = v_cur

    # 4. Gentle audio loudness normalization
    if probe.has_audio and a_cur:
        parts.append(f"{a_cur}loudnorm=I=-14:TP=-1.5:LRA=11[aout]")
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

            speech_intervals, raw_cues = await asyncio.to_thread(
                _transcribe_sync,
                audio_wav,
                self.settings,
                style,
            )
            keep_intervals = compute_keep_intervals(speech_intervals, probe.duration_sec, style)
            remapped_cues = remap_cues(raw_cues, keep_intervals)

            if remapped_cues:
                polished_texts = await polish_subtitle_lines(
                    [c.text for c in remapped_cues],
                    key_manager=self.key_manager,
                    api_base_url=self.settings.llm_api_base_url,
                    model=self.settings.llm_model,
                    timeout_sec=self.settings.llm_timeout_sec,
                )
                remapped_cues = [
                    SubtitleCue(start=c.start, end=c.end, text=t)
                    for c, t in zip(remapped_cues, polished_texts)
                ]

        ass_path: Path | None = None
        if remapped_cues:
            ass_path = job_dir / "subtitles.ass"
            write_ass_subtitles(remapped_cues, style, ass_path)

        filter_complex, v_label, a_label = _build_ffmpeg_filtergraph(
            probe=probe,
            keep_intervals=keep_intervals,
            ass_path=ass_path,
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
                "23",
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
        )
