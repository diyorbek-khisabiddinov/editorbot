"""Editing options: cut profiles, caption looks, output formats and ready-made presets.

A job is fully described by an :class:`EditOptions` instance, which is stored as JSON in
the queue so the worker renders exactly what the user picked in the Telegram menu.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, fields, replace

# ---------------------------------------------------------------------------
# Cut profiles (how aggressively silences are removed)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CutProfile:
    key: str
    title: str
    enabled: bool
    # Silences longer than this are shortened ...
    min_silence_to_trim_sec: float
    # ... down to this natural-sounding pause.
    keep_pause_sec: float
    # Breathing room kept before the very first and after the very last word.
    lead_in_sec: float
    tail_out_sec: float
    # Kept pieces shorter than this are merged with neighbours (avoids flashy micro-cuts).
    min_segment_sec: float


CUT_PROFILES: dict[str, CutProfile] = {
    "off": CutProfile("off", "Kesmaslik", False, 99.0, 99.0, 0.0, 0.0, 0.0),
    "soft": CutProfile("soft", "Yumshoq", True, 1.00, 0.45, 0.20, 0.35, 0.50),
    "normal": CutProfile("normal", "O'rtacha", True, 0.60, 0.30, 0.15, 0.30, 0.40),
    "tight": CutProfile("tight", "Tez (jump-cut)", True, 0.35, 0.16, 0.10, 0.25, 0.30),
}

# ---------------------------------------------------------------------------
# Caption looks
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CaptionStyle:
    key: str
    title: str
    mode: str  # "karaoke" | "word" | "phrase" | "none"
    font_name: str
    font_size: int  # in a 1080px-wide ASS coordinate space
    bold: bool
    uppercase: bool
    primary_color: str  # ASS &HAABBGGRR
    highlight_color: str
    outline_color: str
    back_color: str
    outline_width: float
    shadow_depth: float
    border_style: int  # 1 = outline + shadow, 3 = box per line, 4 = one box around all lines (libass >= 0.17)
    max_chars_per_line: int
    max_lines: int
    max_words: int
    pop_animation: bool
    fade_ms: int
    # How the word being said stands out: "color" (its letters light up), "pill" (a rounded
    # box in the highlight colour behind it) or "none".
    active: str = "color"
    pill_text_color: str = "&H00111111"  # letters on the pill
    line_box: bool = False  # rounded box behind every line (Stories / TikTok text look)
    blur: float = 0.0  # softens the outline and shadow edges
    rise: bool = False  # each caption slides up a few pixels as it appears
    leading: float = 0.0  # line step as a share of the font size; 0 = by case


CAPTION_STYLES: dict[str, CaptionStyle] = {
    # Active word lights up (the popular "Hormozi / CapCut" look).
    "karaoke": CaptionStyle(
        key="karaoke",
        title="Karaoke (so'z yonadi)",
        mode="karaoke",
        font_name="Montserrat Black",
        font_size=76,
        bold=False,
        uppercase=True,
        primary_color="&H00FFFFFF",
        highlight_color="&H0000E5FF",  # warm yellow
        outline_color="&H00000000",
        back_color="&H78000000",
        outline_width=6.0,
        shadow_depth=4.0,
        border_style=1,
        max_chars_per_line=16,
        max_lines=2,
        max_words=4,
        pop_animation=True,
        fade_ms=0,
        blur=0.8,
    ),
    # The word being said sits on a rounded colour box (the Submagic / CapCut "highlight" look).
    "pill": CaptionStyle(
        key="pill",
        title="Rangli quti",
        mode="karaoke",
        font_name="Montserrat Black",
        font_size=74,
        bold=False,
        uppercase=True,
        primary_color="&H00FFFFFF",
        highlight_color="&H0000E5FF",
        outline_color="&H00000000",
        back_color="&H78000000",
        outline_width=5.5,
        shadow_depth=3.5,
        border_style=1,
        max_chars_per_line=15,
        max_lines=2,
        max_words=3,
        pop_animation=True,
        fade_ms=0,
        active="pill",
        blur=0.8,
    ),
    # One big word at a time, popping in.
    "word": CaptionStyle(
        key="word",
        title="Bitta so'z (katta)",
        mode="word",
        font_name="Montserrat Black",
        font_size=106,
        bold=False,
        uppercase=True,
        primary_color="&H00FFFFFF",
        highlight_color="&H0000E5FF",
        outline_color="&H00000000",
        back_color="&H78000000",
        outline_width=7.0,
        shadow_depth=5.0,
        border_style=1,
        max_chars_per_line=14,
        max_lines=1,
        max_words=1,
        pop_animation=True,
        fade_ms=0,
        blur=0.8,
    ),
    # Calm phrases with a soft fade, sentence case.
    "clean": CaptionStyle(
        key="clean",
        title="Toza (ibora)",
        mode="phrase",
        font_name="Montserrat Bold",
        font_size=68,
        bold=False,
        uppercase=False,
        primary_color="&H00FFFFFF",
        highlight_color="&H00FFFFFF",
        outline_color="&H00141414",
        back_color="&H80000000",
        outline_width=3.5,
        shadow_depth=1.5,
        border_style=1,
        max_chars_per_line=22,
        max_lines=2,
        max_words=7,
        pop_animation=False,
        fade_ms=90,
        blur=0.6,
    ),
    # Calm, premium look: sentence case, no thick outline, a soft shadow, gentle rise.
    "minimal": CaptionStyle(
        key="minimal",
        title="Minimal",
        mode="phrase",
        font_name="Inter Display",
        font_size=62,
        bold=True,
        uppercase=False,
        primary_color="&H00FFFFFF",
        highlight_color="&H00FFFFFF",
        outline_color="&HB4000000",
        back_color="&H50000000",
        outline_width=1.5,
        shadow_depth=3.0,
        border_style=1,
        max_chars_per_line=22,
        max_lines=2,
        max_words=6,
        pop_animation=False,
        fade_ms=120,
        blur=2.5,
        rise=True,
    ),
    # Stories-like text on a dark box.
    "box": CaptionStyle(
        key="box",
        title="Fonli quti",
        mode="phrase",
        font_name="Montserrat Bold",
        font_size=64,
        bold=False,
        uppercase=False,
        primary_color="&H00FFFFFF",
        highlight_color="&H00FFFFFF",
        outline_color="&H40000000",
        back_color="&H38000000",
        outline_width=0.0,
        shadow_depth=0.0,
        border_style=1,
        max_chars_per_line=22,
        max_lines=2,
        max_words=7,
        pop_animation=False,
        fade_ms=80,
        line_box=True,
    ),
    "none": CaptionStyle(
        key="none",
        title="Subtitrsiz",
        mode="none",
        font_name="Montserrat Bold",
        font_size=60,
        bold=False,
        uppercase=False,
        primary_color="&H00FFFFFF",
        highlight_color="&H00FFFFFF",
        outline_color="&H00000000",
        back_color="&H00000000",
        outline_width=0.0,
        shadow_depth=0.0,
        border_style=1,
        max_chars_per_line=30,
        max_lines=2,
        max_words=8,
        pop_animation=False,
        fade_ms=0,
    ),
}

# Highlight colour choices for karaoke / word modes (ASS &HAABBGGRR).
HIGHLIGHT_COLORS: dict[str, tuple[str, str]] = {
    "yellow": ("Sariq", "&H0000E5FF"),
    "green": ("Yashil", "&H0066FF33"),
    "orange": ("To'q sariq", "&H00008CFF"),
    "cyan": ("Moviy", "&H00FFD500"),
    "pink": ("Pushti", "&H00B469FF"),
}

# ---------------------------------------------------------------------------
# Output frame formats
# ---------------------------------------------------------------------------

FORMATS: dict[str, tuple[str, int, int]] = {
    "9:16": ("9:16 Reels/Stories", 1080, 1920),
    "4:5": ("4:5 Post", 1080, 1350),
    "1:1": ("1:1 Kvadrat", 1080, 1080),
}

POSITIONS: dict[str, str] = {
    "bottom": "Pastda",
    "middle": "O'rtada",
    "top": "Tepada",
}

LANGUAGES: dict[str, str] = {
    "auto": "Avto",
    "uz": "O'zbek",
    "ru": "Rus",
    "kk": "Qozoq",
    "en": "Ingliz",
}

# ---------------------------------------------------------------------------
# Job options
# ---------------------------------------------------------------------------


AUDIO_MODES = ("natural", "original", "studio")


@dataclass(frozen=True)
class EditOptions:
    """Everything that controls how a single video is edited."""

    captions: str = "karaoke"
    highlight: str = "yellow"
    cut: str = "normal"
    aspect: str = "9:16"
    position: str = "bottom"
    language: str = "auto"
    smart_cut: bool = True  # AI/heuristic removal of retakes & false starts
    zoom: bool = True  # punch-in zoom on cuts / sentence starts
    fillers: bool = True  # remove "eee", "mmm", "uh" ...
    audio_mode: str = "natural"
    color: bool = False  # mild contrast / saturation boost
    srt: bool = False  # also send an .srt file
    hook: bool = True  # LLM title on top + ready post caption (needs API_KEYS)
    cover: bool = True  # cover image (best frame + title) sent with the video

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, sort_keys=True)

    @classmethod
    def from_json(cls, raw: str | None) -> EditOptions:
        if not raw:
            return cls()
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            return cls()
        if not isinstance(data, dict):
            return cls()
        # Old preferences and queued jobs used a checkbox. Respect an explicit opt-out.
        if "audio_mode" not in data and data.get("audio_fix") is False:
            data["audio_mode"] = "original"
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known}).normalized()

    def normalized(self) -> EditOptions:
        """Replace unknown values with defaults so stale DB rows never crash the worker."""
        d = EditOptions()
        return replace(
            self,
            captions=self.captions if self.captions in CAPTION_STYLES else d.captions,
            highlight=self.highlight if self.highlight in HIGHLIGHT_COLORS else d.highlight,
            cut=self.cut if self.cut in CUT_PROFILES else d.cut,
            aspect=self.aspect if self.aspect in FORMATS else d.aspect,
            position=self.position if self.position in POSITIONS else d.position,
            language=self.language if self.language in LANGUAGES else d.language,
            smart_cut=bool(self.smart_cut),
            zoom=bool(self.zoom),
            fillers=bool(self.fillers),
            audio_mode=self.audio_mode if self.audio_mode in AUDIO_MODES else d.audio_mode,
            color=bool(self.color),
            srt=bool(self.srt),
            hook=bool(self.hook),
            cover=bool(self.cover),
        )

    @property
    def cut_profile(self) -> CutProfile:
        return CUT_PROFILES[self.cut]

    @property
    def caption_style(self) -> CaptionStyle:
        base = CAPTION_STYLES[self.captions]
        return replace(base, highlight_color=HIGHLIGHT_COLORS[self.highlight][1])

    @property
    def frame_size(self) -> tuple[int, int]:
        _title, w, h = FORMATS[self.aspect]
        return w, h


# ---------------------------------------------------------------------------
# Ready-made presets (one tap)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Preset:
    key: str
    title: str
    description: str
    options: EditOptions


PRESETS: dict[str, Preset] = {
    "reels_dynamic": Preset(
        "reels_dynamic",
        "🔥 Reels Dinamik",
        "Tez ritm, jump-cut + zoom, karaoke subtitr",
        EditOptions(captions="karaoke", cut="tight", zoom=True, fillers=True, color=True),
    ),
    "pro": Preset(
        "pro",
        "💎 Pro",
        "Aytilayotgan so'z rangli qutida, zoom, yorqin rang",
        EditOptions(captions="pill", cut="normal", zoom=True, fillers=True, color=True),
    ),
    "minimal": Preset(
        "minimal",
        "🤍 Minimal",
        "Nafis, kichik matn, yumshoq soya, tinch montaj",
        EditOptions(captions="minimal", cut="normal", zoom=False, fillers=True, color=True),
    ),
    "reels_clean": Preset(
        "reels_clean",
        "✨ Reels Toza",
        "Muvozanatli kesish, toza ibora subtitrlari",
        EditOptions(captions="clean", cut="normal", zoom=False, fillers=True),
    ),
    "stories_natural": Preset(
        "stories_natural",
        "💬 Stories Tabiiy",
        "Yumshoq pauzalar, fonli qutida subtitr",
        EditOptions(captions="box", cut="soft", zoom=False, fillers=False, smart_cut=False),
    ),
    "talking_head": Preset(
        "talking_head",
        "🎤 Bitta so'z",
        "Har bir so'z katta bo'lib chiqadi, tez kesish",
        EditOptions(captions="word", cut="tight", zoom=True, fillers=True, position="middle"),
    ),
}

DEFAULT_PRESET_KEY = "reels_dynamic"


def get_preset(key: str) -> Preset:
    return PRESETS.get(key, PRESETS[DEFAULT_PRESET_KEY])
