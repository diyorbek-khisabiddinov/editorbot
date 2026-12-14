"""Caption width estimate, so no caption line ever runs off the frame.

The ASS files use ``WrapStyle: 2`` (libass never wraps lines on its own), so a long word such
as "ДОСТОПРИМЕЧАТЕЛЬНОСТИ" or a long Uzbek compound in the big one-word style is wider than a
1080 px frame and gets cut at both edges. The renderer shrinks such lines with an inline
``\\fs`` tag; this module only estimates how wide a line will be.

Advance widths below were read from the bundled Montserrat ExtraBold (the wider of the two
bundled fonts), in em units. libass draws Montserrat with 1 em = 0.636 x the ASS font size
(checked by rendering text with libass 0.17 and measuring the pixels).
"""

from __future__ import annotations

LIBASS_EM_PER_FONT_SIZE = 0.636

# width (em) -> characters with that advance
_GROUPS: dict[float, str] = {
    0.24: "'", 0.28: ".,’ʻ:;", 0.29: " ", 0.30: "!", 0.31: "il", 0.32: "jі", 0.34: "IІ",
    0.37: "()", 0.39: "-", 0.41: "f1", 0.44: "r", 0.45: "t", 0.46: '"', 0.53: "г", 0.55: "s",
    0.56: "Jzт", 0.57: "зғ", 0.60: "c23Гсэ?«»", 0.61: "L5а", 0.62: "vxyхьҳ", 0.63: "a7в",
    0.64: "FTeуяўәұү", 0.65: "S69еёчҒ", 0.66: "ЗТоө", 0.67: "Eo8кқ", 0.68: "ZkЕЁбл",
    0.69: "Ybpqu0пһ", 0.70: "dghn4нръ", 0.71: "ц", 0.72: "Эдий", 0.73: "CРСЬң",
    0.74: "PRXБВУЧЯЎҰҮ", 0.75: "KК", 0.76: "ХҺ", 0.77: "BGV", 0.78: "ҚҲ", 0.79: "AU",
    0.80: "Л", 0.81: "HNП", 0.82: "АИЙНмӘ", 0.83: "D", 0.84: "ОӨ", 0.85: "OQДЦЪ",
    0.86: "Ң…", 0.87: "ф", 0.89: "ы", 0.90: "%", 0.92: "ю", 0.95: "Mж", 0.96: "wМФ",
    0.99: "шщ", 1.00: "—", 1.04: "m", 1.05: "Ы", 1.10: "Ш", 1.11: "Ж", 1.12: "Ю",
    1.14: "Щ", 1.18: "W",
}
_WIDTH: dict[str, float] = {ch: w for w, chars in _GROUPS.items() for ch in chars}
_DEFAULT_UPPER = 0.80
_DEFAULT_OTHER = 0.66


def char_em(ch: str) -> float:
    w = _WIDTH.get(ch)
    if w is not None:
        return w
    return _DEFAULT_UPPER if ch.isupper() else _DEFAULT_OTHER


def text_width_px(text: str, font_size: float, outline: float = 0.0) -> float:
    """Estimated drawn width of one line in ASS pixels (PlayRes coordinates)."""
    if not text:
        return 0.0
    em = sum(char_em(c) for c in text)
    return em * font_size * LIBASS_EM_PER_FONT_SIZE + 2.0 * outline


def fit_font_size(
    lines: list[str],
    font_size: int,
    max_width: float,
    *,
    outline: float = 0.0,
    min_scale: float = 0.5,
) -> int:
    """Largest font size (<= `font_size`) at which every line fits into `max_width`."""
    widest = max((text_width_px(line, font_size, outline) for line in lines), default=0.0)
    if widest <= max_width or widest <= 0:
        return font_size
    # Outline does not scale with \\fs, so solve for the glyph part only.
    glyphs = widest - 2.0 * outline
    room = max(1.0, max_width - 2.0 * outline)
    scale = max(min_scale, room / glyphs * 0.97)  # 3% safety for kerning/rounding
    return max(1, int(font_size * scale))
