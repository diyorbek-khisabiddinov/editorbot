"""Editing options: cut profiles, caption looks, output formats and ready-made presets.

A job is fully described by an :class:`EditOptions` instance, which is stored as JSON in
the queue so the worker renders exactly what the user picked in the Telegram menu.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, fields, replace

from textfit import cap_height_px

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
    active: str = "color"  # keyword = one accent held for the entire phrase
    pill_text_color: str = "&H00111111"  # letters on the pill
    line_box: bool = False  # rounded box behind every line (Stories / TikTok text look)
    blur: float = 0.0  # softens the outline and shadow edges
    rise: bool = False  # each caption slides up a few pixels as it appears
    motion: bool = True
    adaptive: bool = True
    leading: float = 0.0  # line step as a share of the font size; 0 = by case
    # Big-and-small text: the key word gets a row of its own, this many times taller than the rest.
    key_scale: float = 1.0
    key_font: str = ""  # a second family for that row ("" = the same one)
    reveal: bool = False  # words appear as they are said, in places that never shift


@dataclass(frozen=True)
class Camera:
    """How the picture moves in a look. Zooms are shares: 0.06 = 6% closer.

    ``push`` is the slow move inside one shot. ``tight`` is the closer framing that shots
    alternate with (0 = never: one calm camera); ``ramp`` is how long the way there takes
    when the take goes on. At a real cut the framing just changes.
    """

    push: float = 0.045
    tight: float = 0.13
    ramp: float = 0.20


@dataclass(frozen=True)
class Sounds:
    """Light effects under the voice. Levels are dB relative to the speaker; None = not used."""

    air: float | None = None  # a soft breath of air into a closer shot
    tap: float | None = None  # a short low tap under a big key word
    title: float | None = None  # a deep soft touch as the title lands
    gap: float = 4.0  # at least this many seconds between two effects


CAPTION_STYLES: dict[str, CaptionStyle] = {
    # The word being said lights up. Sentence case on a soft shadow: capitals in a thick black
    # outline are what dates this look.
    "karaoke": CaptionStyle(
        key="karaoke",
        title="Karaoke (so'z yonadi)",
        mode="karaoke",
        font_name="Montserrat ExtraBold",
        font_size=84,
        bold=False,
        uppercase=False,
        primary_color="&H00FFFFFF",
        highlight_color="&H0000E5FF",  # warm yellow
        outline_color="&H60000000",
        back_color="&H90000000",
        outline_width=5.0,
        shadow_depth=2.0,
        border_style=1,
        max_chars_per_line=17,
        max_lines=2,
        max_words=4,
        pop_animation=True,
        fade_ms=0,
        blur=3.0,
    ),
    # The word being said sits on a rounded colour box (the Submagic / CapCut "highlight" look).
    "pill": CaptionStyle(
        key="pill",
        title="Rangli quti",
        mode="karaoke",
        font_name="Montserrat ExtraBold",
        font_size=82,
        bold=False,
        uppercase=False,
        primary_color="&H00FFFFFF",
        highlight_color="&H0000E5FF",
        outline_color="&H60000000",
        back_color="&H90000000",
        outline_width=5.0,
        shadow_depth=2.0,
        border_style=1,
        max_chars_per_line=16,
        max_lines=2,
        max_words=3,
        pop_animation=True,
        fade_ms=0,
        active="pill",
        blur=3.0,
    ),
    # One big word at a time. White; only the key words take the colour and grow.
    "word": CaptionStyle(
        key="word",
        title="Bitta so'z (katta)",
        mode="word",
        font_name="Inter Display",
        font_size=112,
        bold=True,
        uppercase=False,
        primary_color="&H00FFFFFF",
        highlight_color="&H0000E5FF",
        outline_color="&H78000000",
        back_color="&H90000000",
        outline_width=5.0,
        shadow_depth=0.0,
        border_style=1,
        max_chars_per_line=14,
        max_lines=1,
        max_words=1,
        pop_animation=True,
        fade_ms=0,
        blur=6.0,
        active="keyword",
        key_scale=1.3,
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
        highlight_color="&H0000E5FF",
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
        highlight_color="&H0000E5FF",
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
        active="none",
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
        highlight_color="&H0000E5FF",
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


# These are actual libass sizes. Capitals of the four bundled families differ
# substantially even at the same nominal point size.
def _look(key: str, base: str, font: str, size: int, **changes: object) -> CaptionStyle:
    return replace(CAPTION_STYLES[base], key=key, title=key.title(), font_name=font,
                   font_size=size, bold=font in ("Onest", "Oswald", "Editor Serif", "Inter Display"), **changes)


_SOFT = {"outline_color": "&H70000000", "outline_width": 5.0, "shadow_depth": 0.0, "blur": 5.0}

PRO_STYLES = {
    # Small calm words, the key one large in an italic serif.
    "premium": _look("premium", "minimal", "Manrope ExtraBold", 78, active="keyword", max_words=5,
                     max_chars_per_line=24, rise=True, fade_ms=110, key_scale=1.95, key_font="Editor Italic",
                     reveal=True, **_SOFT),
    # Short hits: small capitals around one huge word.
    "viral": _look("viral", "karaoke", "Inter Display", 74, active="keyword", uppercase=True, max_words=3,
                   max_chars_per_line=18, key_scale=2.1, reveal=True, leading=0.98, **_SOFT),
    "podcast": _look("podcast", "clean", "Inter Display", 74, active="none", max_words=7, fade_ms=110,
                     leading=1.10, **_SOFT),
    "cinematic": _look("cinematic", "clean", "Editor Serif", 86, active="none", primary_color="&H00E9F4FF",
                       max_words=6, fade_ms=200, leading=1.05, reveal=True, **_SOFT),
    # Numbers and terms in the same clean face, twice the size.
    "business": _look("business", "clean", "Onest", 80, active="keyword", max_words=5, max_chars_per_line=24,
                      rise=True, fade_ms=85, leading=0.95, key_scale=2.0, reveal=True, **_SOFT),
    "vlog": _look("vlog", "pill", "Montserrat ExtraBold", 92, uppercase=False, max_words=4,
                  max_chars_per_line=17, leading=1.06),
    "stories": _look("stories", "box", "Onest", 96, active="none", max_words=5,
                     back_color="&H38171312", leading=1.04, fade_ms=120),
    "luxury": _look("luxury", "minimal", "Editor Serif", 76, active="keyword", max_words=4,
                    max_chars_per_line=22, fade_ms=175, leading=1.04, key_scale=2.0, key_font="Editor Italic",
                    reveal=True, **_SOFT),
}
CAPTION_STYLES.update(PRO_STYLES)

# The camera and the sounds of each look, by its caption style. Calm looks have one slow camera
# and no effects at cuts; looks that aren't listed keep a still picture.
CAMERAS: dict[str, Camera] = {
    "premium": Camera(0.045, 0.12, 0.50),
    "viral": Camera(0.055, 0.17, 0.16),
    "vlog": Camera(0.045, 0.13, 0.24),
    "business": Camera(0.045, 0.10, 0.45),
    "karaoke": Camera(0.050, 0.15, 0.18),
    "pill": Camera(0.045, 0.13, 0.20),
    "word": Camera(0.050, 0.15, 0.16),
    "podcast": Camera(0.045, 0.0),
    "cinematic": Camera(0.075, 0.0),
    "luxury": Camera(0.070, 0.0),
    "minimal": Camera(0.045, 0.0),
    "clean": Camera(0.045, 0.0),
    "none": Camera(),
}
SOUNDS: dict[str, Sounds] = {
    "viral": Sounds(air=-15.0, tap=-15.0, title=-12.0, gap=2.6),
    "karaoke": Sounds(air=-16.0, title=-13.0, gap=3.4),
    "word": Sounds(air=-17.0, tap=-17.0, title=-13.0, gap=3.4),
    "pill": Sounds(air=-17.0, title=-13.0, gap=4.0),
    "vlog": Sounds(air=-16.0, title=-13.0, gap=4.0),
    "premium": Sounds(air=-18.0, tap=-18.0, title=-14.0, gap=3.6),
    "business": Sounds(tap=-17.0, title=-14.0, gap=3.6),
    "luxury": Sounds(title=-15.0),
    "cinematic": Sounds(title=-15.0),
}

# Highlight colour choices for karaoke / word modes (ASS &HAABBGGRR).
HIGHLIGHT_COLORS: dict[str, tuple[str, str]] = {
    "gold": ("Oltin", "&H0085D7FF"),
    "yellow": ("Sariq", "&H0000E5FF"),
    "green": ("Yashil", "&H0066FF33"),
    "orange": ("To'q sariq", "&H00008CFF"),
    "cyan": ("Moviy", "&H00FFD500"),
    "pink": ("Pushti", "&H00B469FF"),
    "lime": ("Laym", "&H0048FFC8"),
    "white": ("Oq", "&H00FFFFFF"),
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


FONT_CHOICES = {
    "auto": "", "inter": "Inter Display", "manrope": "Manrope ExtraBold", "onest": "Onest",
    "oswald": "Oswald", "montserrat": "Montserrat ExtraBold", "serif": "Editor Serif",
}
# Looks whose preset had "zoom" off until they got a slow camera.
_GAINED_CAMERA = frozenset({"podcast", "cinematic", "business", "luxury", "minimal", "clean"})
# Accents that came with a look before its colours were renewed.
_OLD_ACCENT = {"viral": "yellow", "vlog": "green"}
TEXT_SIZES = {"small": .88, "normal": 1., "large": 1.16}
MOTION = ("auto", "fade", "rise", "pop", "off")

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
    zoom: bool = True  # the camera: a slow push-in, and closer shots in the lively looks
    fillers: bool = True  # remove "eee", "mmm", "uh" ...
    audio_mode: str = "natural"
    color: bool = False  # mild contrast / saturation boost
    srt: bool = False  # also send an .srt file
    hook: bool = True  # LLM title on top + ready post caption (needs API_KEYS)
    sfx: bool = True  # light sound effects, in the looks that have them

    auto_style: bool = False
    font: str = "auto"
    size: str = "normal"
    motion: str = "auto"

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
        # Saved before the slow camera existed: these looks came with "zoom" off because they
        # had no movement then, so that value was never the user's choice.
        look = data.get("captions")
        if "sfx" not in data and isinstance(look, str):
            if look in _GAINED_CAMERA:
                data["zoom"] = True
            if data.get("highlight") == _OLD_ACCENT.get(look, ""):
                data["highlight"] = _LOOK_DEFAULTS[look][-1]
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
            sfx=bool(self.sfx),
            auto_style=bool(self.auto_style),
            font=self.font if self.font in FONT_CHOICES else d.font,
            size=self.size if self.size in TEXT_SIZES else d.size,
            motion=self.motion if self.motion in MOTION else d.motion,
        )

    @property
    def cut_profile(self) -> CutProfile:
        return CUT_PROFILES[self.cut]

    @property
    def caption_style(self) -> CaptionStyle:
        base = CAPTION_STYLES[self.captions]
        family = FONT_CHOICES[self.font] or base.font_name
        # Match visible capitals across families instead of reusing nominal sizes.
        cap = cap_height_px(base.font_size, base.font_name) * TEXT_SIZES[self.size]
        nominal = round(max(26., cap) / cap_height_px(1., family))
        style = replace(base, highlight_color=HIGHLIGHT_COLORS[self.highlight][1], font_name=family,
                        font_size=nominal, leading=base.leading if family == base.font_name else 0.,
                        bold=family in ("Onest", "Oswald", "Editor Serif", "Inter Display"))
        if self.motion != "auto":
            style = replace(style, adaptive=False, motion=self.motion != "off", pop_animation=self.motion == "pop",
                            rise=self.motion == "rise", fade_ms=120 if self.motion in ("fade", "rise") else 0)
        return style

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
        EditOptions(captions="minimal", cut="normal", zoom=True, fillers=True, color=True),
    ),
    "reels_clean": Preset(
        "reels_clean",
        "✨ Reels Toza",
        "Muvozanatli kesish, toza ibora subtitrlari",
        EditOptions(captions="clean", cut="normal", zoom=True, fillers=True),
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


CLASSIC_PRESETS = tuple(PRESETS)
# cut profile, zoom, fillers, smart cut, colour grade, accent
_LOOK_DEFAULTS = {
    "premium":   ("normal", True,  True,  True,  True,  "gold"),
    "viral":     ("tight",  True,  True,  True,  True,  "lime"),
    "podcast":   ("soft",   True,  True,  True,  False, "yellow"),
    "cinematic": ("soft",   True,  False, False, True,  "gold"),
    "business":  ("normal", True,  True,  True,  True,  "cyan"),
    "vlog":      ("normal", True,  True,  True,  True,  "white"),
    "stories":   ("soft",   False, False, False, False, "yellow"),
    "luxury":    ("soft",   True,  True,  False, True,  "gold"),
}
for _key, (_cut, _zoom, _fill, _smart, _color, _accent) in _LOOK_DEFAULTS.items():
    PRESETS[_key] = Preset(_key, _key.title(), PRO_STYLES[_key].font_name, EditOptions(
        captions=_key, cut=_cut, zoom=_zoom, fillers=_fill, smart_cut=_smart, color=_color, highlight=_accent,
    ))
PRESETS["auto"] = Preset("auto", "Avto", "Nutq va mavzuga mos uslub", replace(
    PRESETS["premium"].options, auto_style=True,
))


def apply_preset(key: str, current: EditOptions) -> EditOptions:
    """Keep delivery preferences. Each pro look has its own initial accent."""
    base = PRESETS[key].options
    return replace(base, language=current.language, aspect=current.aspect, audio_mode=current.audio_mode,
                   srt=current.srt, hook=current.hook, sfx=current.sfx,
                   highlight=current.highlight if key in CLASSIC_PRESETS else base.highlight)


def choose_style(tokens: list[str], duration: float) -> str:
    """Inexpensive, deterministic selection from speech already recognised."""
    words = {w.lower().strip(".,!?;:«»") for w in tokens}
    if not words:
        return "cinematic"
    topics = {
        "podcast": "podcast podkast intervyu suhbat подкаст интервью сұхбат interview",
        "business": "biznes savdo daromad marketing mijoz бизнес продажи табыс business sales",
        "luxury": "luxury hashamat премиум роскошь сәнді",
        "vlog": "vlog sayohat sayohatga влог путешествие саяхат travel",
        "stories": "stories story сторис hikoya",
    }
    for key, terms in topics.items():
        if words.intersection(terms.split()):
            return key
    if len(tokens) / max(1, duration) >= 2.65:
        return "viral"
    if duration >= 65:
        return "podcast"
    return "premium"


DEFAULT_PRESET_KEY = "reels_dynamic"


def get_preset(key: str) -> Preset:
    return PRESETS.get(key, PRESETS[DEFAULT_PRESET_KEY])
