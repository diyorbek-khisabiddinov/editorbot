"""Editing presets for Reels and Stories."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class StylePreset:
    """Configuration for a video editing style preset."""

    key: str
    title: str
    description: str

    # Natural silence-trimming parameters
    min_silence_to_trim_sec: float
    keep_pause_sec: float
    edge_pad_sec: float

    # Subtitle layout & typography (1080x1920 ASS coordinate space)
    font_name: str
    font_size: int
    bold: bool
    primary_color: str  # ASS &HAABBGGRR format
    outline_color: str
    back_color: str
    outline_width: float
    shadow_depth: float
    border_style: int  # 1 = outline + shadow, 3 = opaque box
    margin_v: int
    max_words_per_caption: int
    uppercase_captions: bool


STYLES: dict[str, StylePreset] = {
    "reels_dynamic": StylePreset(
        key="reels_dynamic",
        title="Reels Dynamic",
        description="Tighter rhythm, punchy readable subtitles, 9:16 vertical.",
        min_silence_to_trim_sec=0.70,
        keep_pause_sec=0.28,
        edge_pad_sec=0.14,
        font_name="Arial",
        font_size=62,
        bold=True,
        primary_color="&H00FFFFFF",
        outline_color="&H00000000",
        back_color="&H80000000",
        outline_width=4.0,
        shadow_depth=1.5,
        border_style=1,
        margin_v=320,
        max_words_per_caption=4,
        uppercase_captions=False,
    ),
    "reels_clean": StylePreset(
        key="reels_clean",
        title="Reels Clean",
        description="Minimal, balanced pacing with clean modern subtitles.",
        min_silence_to_trim_sec=0.90,
        keep_pause_sec=0.35,
        edge_pad_sec=0.16,
        font_name="Arial",
        font_size=54,
        bold=True,
        primary_color="&H00FFFFFF",
        outline_color="&H00101010",
        back_color="&H66000000",
        outline_width=3.0,
        shadow_depth=1.0,
        border_style=1,
        margin_v=290,
        max_words_per_caption=6,
        uppercase_captions=False,
    ),
    "stories_natural": StylePreset(
        key="stories_natural",
        title="Stories Natural",
        description="Conversational flow, gentle pause trimming, compact subtitles.",
        min_silence_to_trim_sec=1.15,
        keep_pause_sec=0.42,
        edge_pad_sec=0.18,
        font_name="Arial",
        font_size=46,
        bold=False,
        primary_color="&H00FFFFFF",
        outline_color="&H00000000",
        back_color="&H88000000",
        outline_width=2.0,
        shadow_depth=0.0,
        border_style=3,
        margin_v=240,
        max_words_per_caption=7,
        uppercase_captions=False,
    ),
}

DEFAULT_STYLE_KEY = "reels_clean"


def get_style(style_key: str) -> StylePreset:
    """Return a style preset by key, falling back to `reels_clean` if unknown."""
    return STYLES.get(style_key, STYLES[DEFAULT_STYLE_KEY])
