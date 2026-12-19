"""Explicit, uncached live speech diagnostic. Never runs during an ordinary update or startup."""

from __future__ import annotations

import asyncio
import logging
import re
import sys
import tempfile
import wave
from dataclasses import replace
from pathlib import Path

from ai_router import AiRouter, Transport
from ai_tasks import transcribe_via_api
from config import Settings, load_settings
from editor import (
    VideoEditor,
    _run_subprocess,
    gap_sentences,
    split_sentences,
    stt_prompt,
    transcript_from_api,
)
from net_tls import setup_tls

SAMPLES = Path(__file__).resolve().parent / "tests" / "speech"
LANGUAGES = ("uz", "ru", "kk", "en")


def word_errors(reference: str, actual: str) -> tuple[int, int]:
    """Levenshtein word edits, with the same punctuation handling as SPEECH_QA.md."""

    def tokens(text: str) -> list[str]:
        return re.findall(r"\w+", re.sub("[‘’'ʻʼ]", "", text.casefold()))

    expected, received = tokens(reference), tokens(actual)
    costs = list(range(len(expected) + 1))
    for i, word in enumerate(received, 1):
        row = [i]
        for j, target in enumerate(expected, 1):
            row.append(min(row[-1] + 1, costs[j] + 1, costs[j - 1] + (word != target)))
        costs = row
    return costs[-1], len(expected)


async def check_sample(editor: VideoEditor, folder: Path, code: str) -> tuple[bool, str]:
    cfg, ai = editor.settings, editor.ai
    source = folder / "input.wav"
    rc, _, _ = await _run_subprocess(
        [
            cfg.ffmpeg_bin,
            "-v",
            "error",
            "-y",
            "-i",
            str(SAMPLES / f"{code}.flac"),
            "-t",
            "20",
            "-ar",
            "16000",
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
            str(source),
        ]
    )
    if rc:
        return False, "FFmpeg audio tayyorlay olmadi"
    with wave.open(str(source)) as wav:
        duration = wav.getnframes() / wav.getframerate()
    voice = await editor._recognition_audio(source, folder)
    stt = ai.enabled("transcribe") and cfg.transcribe_backend != "local"
    sentences = []
    if stt:
        payload = await transcribe_via_api(voice, language=None, prompt=stt_prompt(None), ai=ai)
        if payload:
            transcript = transcript_from_api(payload, None)
            sentences = split_sentences(transcript.words)
    timed = bool(sentences)
    if not cfg.ai_full_review or not editor._can_listen(source, duration):
        if not timed:
            return False, "Bulutli transkripsiya va audio tekshiruvi ishlamadi"
        reference = (SAMPLES / f"{code}.txt").read_text(encoding="utf-8")
        edits, count = word_errors(reference, " ".join(s.text for s in sentences))
        return False, f"Transkripsiya {edits}/{count} farq · audio tekshiruvi ulanmagan"
    if not timed:
        # A listen-only installation can still be checked without downloading Whisper.
        # Never seed the request with the expected text or accept a local fallback.
        sentences = gap_sentences([(0.0, duration)])
    plan = await editor._listen_plan(
        sentences,
        None,
        cut=False,
        hook=False,
        audio_wav=voice,
        raw_wav=source,
        job_dir=folder,
    )
    if not plan.audited or not plan.lines:
        return False, "Ikki audio tekshiruvi to‘liq o‘tmadi"
    actual = " ".join(plan.lines)
    reference = (SAMPLES / f"{code}.txt").read_text(encoding="utf-8")
    edits, count = word_errors(reference, actual)
    languages = [lang for lang in plan.langs or [] if lang]
    detected = max(languages, key=languages.count) if languages else None
    detail = f"til {detected or '?'} · {edits} farq / {count} so‘z"
    if stt and not timed:
        return False, detail + " · API so‘z vaqtlarini qaytarmadi"
    # A transport success alone cannot certify speech quality. Show every discrepancy.
    return detected == code and edits == 0, detail


async def run_check(settings: Settings, *, transport: Transport | None = None) -> tuple[bool, str]:
    # Independent stats, cooldowns, cache and notifier. No access to production uploads.
    cfg = replace(settings, ai=replace(settings.ai, cache_path=None, cache_days=0), stt_vocabulary=())
    ai = AiRouter(cfg.ai, transport=transport)
    if not ai.enabled("listen") and not ai.enabled("transcribe"):
        return False, "To‘liq tekshiruv uchun AI_FULL_REVIEW=1 va AI_LISTEN provayderi kaliti kerak."
    configured_stt = ai.enabled("transcribe") and cfg.transcribe_backend != "local"
    if cfg.ai.check_models:
        await ai.verify_models()
    if not ai.enabled("listen") and not ai.enabled("transcribe"):
        return False, "API uchun ishlaydigan nutq modeli topilmadi."
    editor = VideoEditor(cfg, ai)
    messages = ["Audio sinovi · keshsiz"]
    if cfg.transcribe_backend == "local" or not ai.enabled("transcribe"):
        messages.append("Faqat audio tekshiruvi. Bulutli transkripsiya ulanmagan.")
    passed = not configured_stt or ai.enabled("transcribe")
    if not passed:
        messages.append("Sozlangan transkripsiya modeli serverda topilmadi.")
    for code in LANGUAGES:
        try:
            with tempfile.TemporaryDirectory(prefix="speech-check-") as tmp:
                ok, detail = await asyncio.wait_for(check_sample(editor, Path(tmp), code), 300)
        except Exception as exc:
            # Raw provider messages may include credentials, request IDs or URLs.
            ok, detail = False, f"Sinov bajarilmadi ({type(exc).__name__})"
        messages.append(f"{'✅' if ok else '⚠️'} {code.upper()} · {detail}")
        passed &= ok
    for label, stat in ai.stats.items():
        messages.append(f"{label} · {stat.ok}/{stat.calls} javob")
    return passed, "\n".join(messages)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    logging.disable(logging.CRITICAL)
    try:
        settings = load_settings(require_token=False)
        setup_tls(write_bundle=False)
        ok, result = asyncio.run(run_check(settings))
    except Exception as exc:
        print(f"Speech check failed ({type(exc).__name__})")
        return 2
    print(result)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
