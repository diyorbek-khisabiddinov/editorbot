"""The bot's AI jobs, written against `AiRouter` (any provider, any model).

Token budget: chat models only ever see the transcript text (about 350-450 tokens per
minute of speech), never video frames or audio. All text jobs for one video are done in
ONE request (`edit_transcript`): the transcript is sent once instead of three times.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ai_router import AiRouter

logger = logging.getLogger(__name__)

_LANG_NAMES = {
    "uz": "Uzbek (Latin script, o' g' with apostrophe)",
    "ru": "Russian",
    "en": "English",
    "kk": "Kazakh",
}
_LANG_CODES = {"uzbek": "uz", "russian": "ru", "english": "en", "kazakh": "kk"}


def _lang_name(code: str | None) -> str:
    return _LANG_NAMES.get(code or "", "the same language as the transcript")


# ---------------------------------------------------------------------------
# Transcription
# ---------------------------------------------------------------------------


async def transcribe_via_api(
    audio_path: Path, *, language: str | None, prompt: str | None, ai: AiRouter
) -> dict[str, Any] | None:
    """Return a verbose_json transcript (segments + words) or None to use local Whisper."""
    if not ai.enabled("transcribe"):
        return None
    payload = await ai.transcribe(audio_path.read_bytes(), audio_path.name, language=language, prompt=prompt)
    if payload is None:
        return None
    lang = str(payload.get("language") or "").strip().lower()
    payload["language"] = _LANG_CODES.get(lang, lang[:2] if len(lang) == 2 else lang or None)
    return payload


# ---------------------------------------------------------------------------
# One-call edit: cuts + subtitle fixes + hook
# ---------------------------------------------------------------------------

_SYSTEM = (
    "You are a senior short-form video editor (Reels/TikTok/Shorts) and a meticulous "
    "subtitle editor. You work on the numbered sentences of a talking-head recording "
    "produced by speech recognition. Return strict JSON only."
)

_CUT_RULES = """"cut": ids of sentences to CUT. Cut a sentence ONLY if it is:
1. RETAKE: the same idea said again. Keep the LAST complete, fluent version; cut earlier attempts.
2. FALSE START: an abandoned or broken sentence that is restarted or never finished.
3. OFF-SCRIPT: talk not meant for the audience ("is it recording?", "let me start again", "kechirasiz, qaytadan", "давай заново").
4. EMPTY: only filler sounds ("eee", "mmm", "uh", "nu").
Never cut a sentence with unique meaning. When unsure, KEEP. Empty list if nothing to cut."""

_FIX_RULES = """"lines": the same sentences, corrected, exactly {n} items in the same order (one per id, cut ones too).
Fix misrecognised words, spelling, wrong script (Uzbek must be Latin), capitalisation and punctuation.
Do NOT paraphrase, translate, shorten or merge; keep the words in order and about the same count. Numbers as digits."""

_HOOK_RULES = """"title": an honest on-screen hook from the kept sentences, max 6 words, no emoji, quotes or hashtags.
"caption": a post caption, 1-3 short sentences + 4-6 relevant hashtags."""


@dataclass
class EditPlan:
    cut: set[int] | None = None  # None = AI gave no cut decision
    lines: list[str] | None = None  # None = keep the original text
    title: str | None = None
    caption: str | None = None


def _budget(sentences: list[str], *, fix: bool, hook: bool) -> int:
    """Output token cap: low reasoning + a copy of the text when fixing it (~1 token / 3 chars)."""
    chars = sum(len(s) for s in sentences)
    return min(8000, 700 + (chars // 2 if fix else 60) + (250 if hook else 0))


def _clean_lines(orig: list[str], out: Any) -> list[str] | None:
    if not isinstance(out, list) or len(out) != len(orig):
        logger.info("Subtitle correction returned wrong line count; keeping original text.")
        return None
    result: list[str] = []
    for o, new in zip(orig, out):
        new_s = str(new).strip()
        # Guard against hallucinated rewrites: a corrected line must stay close in length.
        if not new_s or len(new_s) > len(o) * 1.6 + 8 or len(new_s) < len(o) * 0.5 - 4:
            result.append(o)
        else:
            result.append(new_s)
    return result


async def edit_transcript(
    sentences: list[str],
    *,
    language: str | None,
    ai: AiRouter,
    cut: bool,
    fix: bool,
    hook: bool,
) -> EditPlan:
    """Ask for every needed text job in one request. Never raises; empty plan on failure."""
    cut = cut and len(sentences) >= 2
    if not sentences or not (cut or fix or hook):
        return EditPlan()
    job = "edit" if (cut or fix) else "light"
    if not ai.enabled(job):
        return EditPlan()
    parts = [_CUT_RULES] if cut else []
    if fix:
        parts.append(_FIX_RULES.format(n=len(sentences)))
    if hook:
        parts.append(_HOOK_RULES)
    keys = [k for k, on in (("cut", cut), ("lines", fix), ("title", hook), ("caption", hook)) if on]
    numbered = "\n".join(f"[{i + 1}] {s}" for i, s in enumerate(sentences))
    user = (
        f"Language: {_lang_name(language)}.\nReturn one JSON object with keys: {', '.join(keys)}.\n\n"
        + "\n\n".join(parts)
        + f"\n\nSentences:\n{numbered}"
    )
    data = await ai.chat_json(
        job, _SYSTEM, user, max_tokens=_budget(sentences, fix=fix, hook=hook), task_name="edit:" + "+".join(keys)
    )
    plan = EditPlan()
    if not data:
        return plan
    if cut and isinstance(data.get("cut"), list):
        plan.cut = set()
        for item in data["cut"]:
            try:
                idx = int(item) - 1
            except (TypeError, ValueError):
                continue
            if 0 <= idx < len(sentences):
                plan.cut.add(idx)
    if fix:
        plan.lines = _clean_lines(sentences, data.get("lines"))
    if hook:
        title = str(data.get("title") or "").strip().strip('"«»').strip()
        if title and len(title) <= 60:
            plan.title = title
            plan.caption = str(data.get("caption") or "").strip() or None
    return plan
