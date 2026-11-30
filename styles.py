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
    highlight_color: str | None = None
    cut_punch_zoom: float = 1.0
    video_contrast: float = 1.04
    video_saturation: float = 1.06
    video_brightness: float = 0.0


STYLES: dict[str, StylePreset] = {
    "reels_dynamic": StylePreset(
        key="reels_dynamic",
        title="Reels Dynamic",
        description="Tight TikTok-style rhythm — punch-in cuts, word-by-word yellow highlight, bold caps.",
        # Tight silence trimming for energetic pacing without clipping consonants
        min_silence_to_trim_sec=0.30,
        keep_pause_sec=0.12,
        edge_pad_sec=0.08,
        # Professional TikTok subtitle look: bold caps, yellow highlight, thick black outline
        font_name="Arial",
        font_size=66,
        bold=True,
        primary_color="&H00FFFFFF",   # white
        outline_color="&H00000000",   # black outline
        back_color="&H00000000",      # no box (outline only)
        outline_width=5.5,
        shadow_depth=2.0,
        border_style=1,
        margin_v=380,
        max_words_per_caption=3,
        uppercase_captions=True,
        highlight_color="&H0000CCFF",  # golden-yellow highlight
        cut_punch_zoom=1.08,
        video_contrast=1.05,
        video_saturation=1.08,
        video_brightness=0.01,
    ),
    "reels_clean": StylePreset(
        key="reels_clean",
        title="Reels Clean",
        description="Minimal modern subtitles — clean white text on a padded dark pill box with subtle cut zoom.",
        min_silence_to_trim_sec=0.42,
        keep_pause_sec=0.16,
        edge_pad_sec=0.10,
        font_name="Arial",
        font_size=58,
        bold=True,
        primary_color="&H00FFFFFF",   # white text
        outline_color="&H99000000",   # padded semi-transparent black box (BorderStyle=3)
        back_color="&H99000000",      # shadow/box tint
        outline_width=10.0,           # box padding around text in BorderStyle=3
        shadow_depth=0.0,
        border_style=3,               # opaque box mode
        margin_v=340,
        max_words_per_caption=4,
        uppercase_captions=False,
        highlight_color=None,
        cut_punch_zoom=1.04,
        video_contrast=1.03,
        video_saturation=1.05,
        video_brightness=0.0,
    ),
    "stories_natural": StylePreset(
        key="stories_natural",
        title="Stories Natural",
        description="Conversational flow — gentle pause trimming, steady frame, soft readable subtitles.",
        min_silence_to_trim_sec=0.60,
        keep_pause_sec=0.22,
        edge_pad_sec=0.14,
        font_name="Arial",
        font_size=54,
        bold=False,
        primary_color="&H00FFFFFF",   # white
        outline_color="&H00000000",   # black
        back_color="&HAA000000",      # soft shadow tint
        outline_width=3.0,
        shadow_depth=1.5,
        border_style=1,
        margin_v=280,
        max_words_per_caption=5,
        uppercase_captions=False,
        highlight_color=None,
        cut_punch_zoom=1.0,
        video_contrast=1.03,
        video_saturation=1.04,
        video_brightness=0.0,
    ),
}

DEFAULT_STYLE_KEY = "reels_clean"


def get_style(style_key: str) -> StylePreset:
    """Return a style preset by key, falling back to `reels_clean` if unknown."""
    return STYLES.get(style_key, STYLES[DEFAULT_STYLE_KEY])
