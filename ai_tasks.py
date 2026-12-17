"""The bot's AI jobs, written against `AiRouter` (any provider, any model).

All text jobs for one video (cuts, subtitle word fixes, hook) are done in ONE request
(`edit_transcript`). Two ways to run it:

* **listen** (best): a model that hears audio (Gemini) gets the compressed audio plus the
  timed sentences and writes what was really said, sentence by sentence, in the language
  actually spoken. This is what fixes mixed Russian/Uzbek/Kazakh speech, where speech-to-text
  locks onto one language. ~32 audio tokens per second: about $0.002 per minute, free tier.
* **edit**: the same from the transcript text only (about 350-450 tokens per minute).

Never video frames.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ai_router import AiRouter, fit_language, normalize_lang

logger = logging.getLogger(__name__)

_LANG_NAMES = {
    "uz": "Uzbek (Latin script, o' g' with apostrophe)",
    "ru": "Russian",
    "en": "English",
    "kk": "Kazakh",
}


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
    payload["language"] = normalize_lang(payload.get("language"))
    return payload


# ---------------------------------------------------------------------------
# One-call edit: cuts + subtitle fixes + per-sentence language + hook
# ---------------------------------------------------------------------------

_SYSTEM = (
    "You are a senior short-form video editor (Reels/TikTok/Shorts) and a meticulous "
    "subtitle editor. You work on the numbered sentences of a talking-head recording "
    "produced by speech recognition. Return strict JSON only."
)

_MIXED = """Speakers often switch language mid-video (Uzbek, Russian, Kazakh, English), even inside one sentence.
Keep every word in the language it was actually spoken. NEVER translate. Spelling: Uzbek in Latin script
(o' g' sh ch, e.g. "bo'ladi"), Russian in Cyrillic, English in Latin. Kazakh in Kazakh Cyrillic with its own
letters ә ғ қ ң ө ұ ү һ і where they are said (e.g. "сәлем", "қазақ", "бүгін", "үшін"): never replace them with
Russian look-alikes, never write Kazakh as Uzbek or Russian. Names and loanwords as the speaker says them."""

_CUT_RULES = """"cut": ids of sentences to CUT. Cut a sentence ONLY if it is:
1. RETAKE: the same idea said again. Keep the LAST complete, fluent version; cut earlier attempts.
2. FALSE START: an abandoned or broken sentence that is restarted or never finished.
3. OFF-SCRIPT: talk not meant for the audience ("is it recording?", "let me start again", "kechirasiz, qaytadan", "давай заново").
4. EMPTY: only filler sounds ("eee", "mmm", "uh", "nu").
Never cut a sentence with unique meaning. When unsure, KEEP. Empty list if nothing to cut."""

_FIX_TEXT = """"lines": the same sentences, corrected, exactly {n} items in the same order (one per id, cut ones too).
Fix misrecognised words, spelling, wrong script, capitalisation and punctuation.
Do NOT paraphrase, shorten or merge; keep the words in order and about the same count. Numbers as digits.
"langs": exactly {n} language codes (uz, ru, kk, en, ...), the language each sentence is spoken in."""

_FIX_AUDIO = """LISTEN to the attached audio. Each sentence below has its time range in seconds; the text came from
speech recognition and is often WRONG, above all where the speaker changes language (it may be written in the
wrong language or wrong alphabet, or be a garbled guess).
"lines": exactly {n} items in the same order (one per id, cut ones too): the exact words spoken in that time
range, verbatim (keep repetitions, no paraphrase, no summary), with correct spelling, capitalisation and
punctuation. Numbers as digits. If nothing intelligible is said there, return the original text.
A sentence written only as "…" is speech that recognition MISSED: write what is said in that time range
(or "…" if it is only noise, music or a filler sound).
"langs": exactly {n} language codes (uz, ru, kk, en, ...), the main language spoken in each sentence."""

_VOCAB = """Names and terms this speaker uses. When one of them is said (or speech recognition wrote something that
sounds like it), write it exactly like this: {terms}. Do not insert them where they were not said."""

_HOOK_RULES = """"title": an honest on-screen hook from the kept sentences, 2-6 words, in the video's main language and
script, that makes a viewer stay (a promise, a question or a surprising fact); no emoji, quotes or hashtags.
"caption": a ready post for Instagram/TikTok in the video's main language and script: a first line that hooks,
1-2 short sentences on what the viewer gets, one short call to action (save, share or comment), then an empty
line and 5-8 relevant hashtags on one line. Up to 2 fitting emoji in total. Plain text, no markdown.
"emphasis": a list of the key words to colour in the subtitles: at most one per sentence and 12 in total, each
copied exactly as it is written in the sentences (one word, no spaces): a number, a result, a strong or surprising
word. Skip filler and names of the speaker."""


@dataclass
class EditPlan:
    cut: set[int] | None = None  # None = AI gave no cut decision
    lines: list[str] | None = None  # None = keep the original text
    langs: list[str | None] | None = None  # language of each sentence, when the AI gave them
    title: str | None = None
    caption: str | None = None
    emphasis: list[str] | None = None  # key words to colour in the subtitles (taken from the text)
    heard: bool = False  # True when the text was checked against the audio

    @property
    def empty(self) -> bool:
        return self.cut is None and self.lines is None and self.title is None


# Text of a sentence that speech recognition missed (speech with no words): the model that
# hears the audio writes it. Never shown: dropped when nothing better comes back.
GAP_TEXT = "…"

# Fastest real speech is ~20 characters per second; more than this in a time range is invented.
_MAX_CHARS_PER_SEC = 24.0


def _budget(sentences: list[str], *, fix: bool, hook: bool, heard: bool = False,
            seconds: float = 0.0) -> int:
    """Output token cap: low reasoning + a copy of the text when fixing it.

    Uzbek and Cyrillic text costs about one token per 2 characters, and JSON adds quoting.
    A model that hears the audio may write much more than the recognizer did (a garbled or
    missed line), so its cap follows the speech duration, plus room for its reasoning.
    """
    chars = sum(len(s) for s in sentences)
    if fix and heard:
        chars = max(chars, int(seconds * 16))
    extra = 1500 if heard else 0
    return min(16000, 900 + extra + (int(chars * 0.7) + 4 * len(sentences) if fix else 60) + (320 if hook else 0))


def _clean_lines(
    orig: list[str], out: Any, *, heard: bool, times: list[tuple[float, float]] | None = None
) -> list[str] | None:
    if not isinstance(out, list) or len(out) != len(orig):
        logger.info("Subtitle correction returned wrong line count; keeping original text.")
        return None
    result: list[str] = []
    for i, (o, new) in enumerate(zip(orig, out)):
        new_s = " ".join(str(new).split())
        # Guard against hallucinated rewrites. A text-only fix must stay close in length. A fix
        # made while hearing the audio may legitimately replace a garbled or missed line (other
        # language), so its limit is how much can be said in that time.
        if heard:
            dur = (times[i][1] - times[i][0]) if times and i < len(times) else 0.0
            hi_len = max(len(o) * 3.0 + 12, dur * _MAX_CHARS_PER_SEC + 8)
            lo_len = 0 if o == GAP_TEXT else len(o) * 0.3 - 4
        else:
            hi_len, lo_len = len(o) * 1.6 + 12, len(o) * 0.5 - 4
        if not new_s or len(new_s) > hi_len or len(new_s) < lo_len:
            result.append(o)
        else:
            result.append(new_s)
    return result


def listen_windows(times: list[tuple[float, float]], max_sec: float = 150.0) -> list[list[int]]:
    """Group consecutive sentences into windows of at most `max_sec` of audio.

    One window per request keeps the model's attention on a short stretch (fewer wrong words)
    and its answer well under the output limit, whatever the video length.
    """
    windows: list[list[int]] = []
    cur: list[int] = []
    for i, (s, e) in enumerate(times):
        if cur and e - times[cur[0]][0] > max_sec:
            windows.append(cur)
            cur = []
        cur.append(i)
    if cur:
        windows.append(cur)
    return windows


def _clean_langs(n: int, out: Any, allowed: tuple[str, ...] | list[str] = ()) -> list[str | None] | None:
    """Per-sentence languages; with `allowed` (auto mode) a look-alike (Turkish for Uzbek) is
    mapped back to the speaker's language, and anything else is left unknown."""
    if not isinstance(out, list) or len(out) != n:
        return None
    if not allowed:
        return [normalize_lang(x) for x in out]
    return [fit_language(x, allowed) for x in out]


def _auto_hint(allowed: tuple[str, ...] | list[str]) -> str:
    names = ", ".join(_LANG_NAMES.get(c, c).split(" (")[0] for c in allowed)
    return (
        "Language: not given. Detect it for EACH sentence from the audio itself, not from the draft "
        "text (speech recognition often writes Uzbek as Turkish or Russian words and Kazakh as Russian). "
        f"The speaker only speaks: {names}. Every \"langs\" code must be one of: {', '.join(allowed)}. "
        "A sentence that mixes languages gets the language of most of its words; each word stays in "
        "the language it was said in."
    ) if allowed else "Language: detect it per sentence."


async def edit_transcript(
    sentences: list[str],
    *,
    language: str | None,
    ai: AiRouter,
    cut: bool,
    fix: bool,
    hook: bool,
    times: list[tuple[float, float]] | None = None,
    audio: tuple[bytes, str] | None = None,
    vocabulary: tuple[str, ...] | list[str] = (),
) -> EditPlan:
    """Ask for every needed text job in one request. Never raises; empty plan on failure.

    With `audio` (and `times`), the "listen" chain is used and the model checks every word
    against the recording.
    """
    cut = cut and len(sentences) >= 2
    if not sentences or not (cut or fix or hook):
        return EditPlan()
    heard = audio is not None and fix and times is not None and len(times) == len(sentences)
    job = "listen" if heard else ("edit" if (cut or fix) else "light")
    if not ai.enabled(job):
        return EditPlan()
    parts = [_MIXED] if fix else []
    if cut:
        parts.append(_CUT_RULES)
    if fix:
        parts.append((_FIX_AUDIO if heard else _FIX_TEXT).format(n=len(sentences)))
    if hook:
        parts.append(_HOOK_RULES)
    keys = [k for k, on in (("cut", cut), ("lines", fix), ("langs", fix), ("title", hook), ("caption", hook),
                                     ("emphasis", hook)) if on]
    if heard:
        assert times is not None
        numbered = "\n".join(f"[{i + 1}] ({s:.1f}-{e:.1f}s) {t}" for i, ((s, e), t) in enumerate(zip(times, sentences)))
    else:
        numbered = "\n".join(f"[{i + 1}] {t}" for i, t in enumerate(sentences))
    allowed = tuple(getattr(ai.cfg, "auto_languages", ()) or ())
    hint = f"Main language (may be mixed with others): {_lang_name(language)}." if language else _auto_hint(allowed)
    if fix and vocabulary:
        hint += "\n" + _VOCAB.format(terms=", ".join(str(v) for v in list(vocabulary)[:60]))
    user = (
        f"{hint}\nReturn one JSON object with keys: {', '.join(keys)}.\n\n"
        + "\n\n".join(parts)
        + f"\n\nSentences:\n{numbered}"
    )
    data = await ai.chat_json(
        job, _SYSTEM, user,
        max_tokens=_budget(sentences, fix=fix, hook=hook, heard=heard,
                           seconds=sum(e - s for s, e in times) if heard and times else 0.0),
        task_name=("listen:" if heard else "edit:") + "+".join(keys), audio=audio if heard else None,
    )
    plan = EditPlan(heard=heard)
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
        plan.lines = _clean_lines(sentences, data.get("lines"), heard=heard, times=times if heard else None)
        plan.langs = _clean_langs(len(sentences), data.get("langs"), () if language else allowed)
    if hook:
        title = str(data.get("title") or "").strip().strip('"«»').strip()
        if title and len(title) <= 60:
            plan.title = title
            plan.caption = clean_caption(data.get("caption"))
        plan.emphasis = clean_emphasis(data.get("emphasis"), plan.lines or sentences)
    return plan


def clean_emphasis(raw: object, sentences: list[str], limit: int = 12) -> list[str] | None:
    """Key words the model chose, kept only when they really appear in the text (no invented words)."""
    if not isinstance(raw, list):
        return None
    words = {w.strip(".,!?;:\"'«»()[]…").lower() for s in sentences for w in s.split()}
    words.discard("")
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        word = item.strip().strip(".,!?;:\"'«»()[]…")
        if not word or " " in word or word.lower() not in words or word.lower() in (o.lower() for o in out):
            continue
        out.append(word)
        if len(out) >= limit:
            break
    return out


def clean_caption(raw: object) -> str | None:
    """Post text as the user will paste it: real line breaks, no markdown stars, no blank runs."""
    if not raw:
        return None
    text = str(raw).replace("\\n", "\n").replace("\r", "")
    text = text.replace("**", "")
    lines = [ln.rstrip() for ln in text.split("\n")]
    out: list[str] = []
    for ln in lines:
        if not ln.strip() and (not out or not out[-1].strip()):
            continue  # at most one empty line in a row, none at the start
        out.append(ln.strip())
    text = "\n".join(out).strip()
    return text or None
