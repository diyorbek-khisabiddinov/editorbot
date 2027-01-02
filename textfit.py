"""Caption width estimate, so no caption line ever runs off the frame.

The ASS files use ``WrapStyle: 2`` (libass never wraps lines on its own), so a long word such
as "ДОСТОПРИМЕЧАТЕЛЬНОСТИ" or a long Uzbek compound in the big one-word style is wider than a
1080 px frame and gets cut at both edges. The renderer shrinks such lines with an inline
``\\fs`` tag, and it places highlight boxes behind single words, so it needs to know how wide
text will be drawn. This module only estimates that, with no font library at run time.

Advance widths below were read from the bundled fonts, in em units. ``em`` is how many pixels
libass draws one em at ASS font size 1 (checked by rendering text with libass 0.17 and
measuring the pixels); ``cap`` is the height of a capital letter at font size 1.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from font_widths import WIDTHS


@dataclass(frozen=True)
class FontMetrics:
    em: float  # drawn pixels per em at ASS font size 1
    cap: float  # capital letter height at ASS font size 1
    groups: dict[float, str] = field(repr=False)
    default_upper: float = 0.80
    default_other: float = 0.66
    _width: dict[str, float] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_width", {ch: w for w, chars in self.groups.items() for ch in chars})

    def char_em(self, ch: str) -> float:
        w = self._width.get(ch)
        if w is not None:
            return w
        return self.default_upper if ch.isupper() else self.default_other


FONTS: dict[str, FontMetrics] = {
    "Montserrat ExtraBold": FontMetrics(0.636, 0.44, {
        0.24: "'", 0.28: ',.:;’ʻ', 0.29: ' ', 0.30: '!', 0.31: 'il', 0.32: 'jі', 0.34: 'IІ', 0.37: '()',
        0.39: '-', 0.41: '1f', 0.44: 'r', 0.45: 't', 0.46: '"', 0.53: 'г', 0.55: 's', 0.56: 'Jzт',
        0.57: 'зғ', 0.60: '?«»23cГсэ', 0.61: '5Lа', 0.62: 'vxyхьҳ', 0.63: '7aв', 0.64: 'FTeуяәұүў',
        0.65: '69SеёчҒ', 0.66: 'ЗТоө', 0.67: '8Eoкқ', 0.68: 'ZkЕЁбл', 0.69: '0Ybpquпһ', 0.70: '4dghnнръ',
        0.71: 'ц', 0.72: 'Эдий', 0.73: 'CРСЬң', 0.74: 'PRXБВУЧЯҰҮЎ', 0.75: 'KК', 0.76: 'ХҺ', 0.77: 'BGV',
        0.78: 'ҚҲ', 0.79: 'AU', 0.80: 'Л', 0.81: 'HNП', 0.82: 'АИЙНмӘ', 0.83: 'D', 0.84: 'ОӨ',
        0.85: 'OQДЦЪ', 0.86: '…Ң', 0.87: 'ф', 0.89: 'ы', 0.90: '%', 0.92: 'ю', 0.95: 'Mж', 0.96: 'wМФ',
        0.99: 'шщ', 1.00: '—', 1.04: 'm', 1.05: 'Ы', 1.10: 'Ш', 1.11: 'Ж', 1.12: 'Ю', 1.14: 'Щ', 1.18: 'W',
    }),
    "Montserrat Black": FontMetrics(0.638, 0.44, {
        0.25: "'", 0.30: ' ,.:;’ʻ', 0.31: '!', 0.33: 'ijlі', 0.35: 'I', 0.36: 'І', 0.38: '()', 0.39: '-',
        0.42: '1', 0.43: 'f', 0.46: 'rt', 0.49: '"', 0.54: 'г', 0.56: 's', 0.57: 'Jz', 0.58: 'зт',
        0.59: 'ғ', 0.61: '?23cГэ', 0.62: '5Lас', 0.63: 'в', 0.64: '«»Favyь', 0.65: '7Texяә',
        0.66: '69Sеёхчҳ', 0.67: 'EЗТоуҒөұүў', 0.68: '8oЕЁ', 0.69: '0Zбкпқ', 0.70: 'bdhknpquлрһ',
        0.71: '4Ygн', 0.72: 'Эц', 0.73: 'Ьийъ', 0.74: 'CPRБВРСЧЯң', 0.75: 'д', 0.76: 'XУЎ',
        0.77: 'BGKКҰҮҺ', 0.78: 'U', 0.79: 'VХҚ', 0.80: 'HNП', 0.81: 'AЛНҲ', 0.82: 'ИЙӘ', 0.83: 'Dм',
        0.84: 'ОӨ', 0.85: 'OQА', 0.86: 'ДЦЪҢ', 0.90: 'ф', 0.92: '…%ы', 0.93: 'ю', 0.95: 'M', 0.96: 'М',
        0.98: 'wФ', 0.99: 'ж', 1.00: '—шщ', 1.04: 'm', 1.07: 'Ы', 1.10: 'Ш', 1.13: 'Ю', 1.14: 'ЖЩ',
        1.21: 'W',
    }),
    "Montserrat Bold": FontMetrics(0.636, 0.44, {
        0.23: "'", 0.26: ',.:;’ʻ', 0.28: ' ', 0.29: '!', 0.30: 'ilі', 0.31: 'j', 0.33: 'I', 0.34: 'І',
        0.36: '()', 0.39: '-1f', 0.43: 'rt', 0.44: '"', 0.51: 'г', 0.53: 's', 0.54: 'Jzт', 0.55: 'ғ',
        0.56: 'з', 0.57: '«»', 0.59: '?235cxГсхэҳ', 0.60: 'Lvyаь', 0.61: 'уў', 0.62: '7Taвұү',
        0.63: 'eчяә', 0.64: '69FSТеёкҒқ', 0.65: 'Зоө', 0.66: '8ko', 0.67: 'EZЕЁбл', 0.68: '0Yъ',
        0.69: '4bdhnpquнпрһ', 0.70: 'gдц', 0.71: 'XЭийҰҮ', 0.72: 'CРУХЬңЎ', 0.73: 'PRКСЧЯ', 0.74: 'KБВ',
        0.75: 'VҺҲ', 0.77: 'ABGҚ', 0.79: 'U', 0.80: '…АЛ', 0.81: 'HNПм', 0.82: 'ИЙНӘ', 0.83: 'DД',
        0.84: 'OQОЦЪӨ', 0.85: 'фҢ', 0.86: 'ы', 0.88: '%', 0.90: 'ю', 0.91: 'ж', 0.94: 'w', 0.95: 'MФ',
        0.96: 'М', 0.97: 'шщ', 1.00: '—', 1.03: 'Ы', 1.05: 'm', 1.08: 'Ж', 1.10: 'Ш', 1.11: 'Ю', 1.13: 'Щ',
        1.16: 'W',
    }),
    "Inter Display": FontMetrics(0.826, 0.59, {
        0.21: ' ', 0.23: '’', 0.24: ',.:', 0.25: '!;ijlі', 0.26: 'IІ', 0.27: "'ʻ", 0.33: '()', 0.37: 'frt',
        0.39: '1', 0.44: '-гғ', 0.47: '"', 0.49: 'з', 0.51: 'т', 0.52: 'sz', 0.54: 'xвхь',
        0.55: '7akvyГауҒұүў', 0.56: 'JLceеёксэяә', 0.57: '?', 0.58: 'Foочөҳ', 0.59: 'hnuблпһ',
        0.60: '25bdgpqийнрқ', 0.61: '8EЕЁ', 0.62: '«»369БЗң', 0.63: 'PZР', 0.64: 'BTВТЬдцъ',
        0.65: '0RSУЯЎ', 0.66: '4', 0.68: 'ЧҺ', 0.69: 'KYКҰҮ', 0.70: 'DUXХ', 0.71: 'AVА', 0.72: 'HЛНП',
        0.73: '…CNИЙСЭӘҚҲ', 0.74: 'GыҢ', 0.75: 'OQОЦӨ', 0.76: 'ф', 0.78: 'м', 0.80: 'Ъ', 0.81: 'Д',
        0.82: 'wФ', 0.83: 'жшю', 0.86: 'щ', 0.87: 'Ы', 0.88: 'm', 0.89: 'MМ', 0.94: '%', 0.96: 'Ш',
        0.99: 'Щ', 1.00: '—WЖ', 1.02: 'Ю',
    }, 0.72, 0.58),
}
# The Windows ascender + descender is the nominal size libass uses.
for _family, _units, _height, _caps in (
    ("Manrope ExtraBold", 2000, 2732, 1440), ("Onest", 1000, 1546, 708),
    ("Oswald", 1000, 1702, 810), ("Editor Serif", 1000, 1410, 708),
    ("Editor Italic", 1000, 1320, 714),
):
    FONTS[_family] = FontMetrics(_units / _height, _caps / _height, {
        w / _units: chars for w, chars in WIDTHS[_family].items()
    })


def supported_font(font: str, text: str) -> str:
    """Use a single known family for mixed scripts so measurement and rendering agree."""
    if font in ("Manrope ExtraBold", "Editor Serif"):
        if any(c not in FONTS[font]._width for c in text if c.isalpha() or c in "ʻʼ"):
            return "Onest"
    return font


DEFAULT_FONT = "Montserrat ExtraBold"

# Kept for callers that used the single-font module.
LIBASS_EM_PER_FONT_SIZE = FONTS[DEFAULT_FONT].em


def metrics(font: str | None) -> FontMetrics:
    return FONTS.get(font or DEFAULT_FONT, FONTS[DEFAULT_FONT])


def char_em(ch: str, font: str | None = None) -> float:
    return metrics(font).char_em(ch)


def text_width_px(text: str, font_size: float, outline: float = 0.0, font: str | None = None) -> float:
    """Estimated drawn width of one line in ASS pixels (PlayRes coordinates)."""
    if not text:
        return 0.0
    m = metrics(font)
    em = sum(m.char_em(c) for c in text)
    return em * font_size * m.em + 2.0 * outline


def cap_height_px(font_size: float, font: str | None = None) -> float:
    return font_size * metrics(font).cap


def fit_font_size(
    lines: list[str],
    font_size: int,
    max_width: float,
    *,
    outline: float = 0.0,
    min_scale: float = 0.5,
    font: str | None = None,
) -> int:
    """Largest font size (<= `font_size`) at which every line fits into `max_width`."""
    widest = max((text_width_px(line, font_size, outline, font) for line in lines), default=0.0)
    if widest <= max_width or widest <= 0:
        return font_size
    # Outline does not scale with \\fs, so solve for the glyph part only.
    glyphs = widest - 2.0 * outline
    room = max(1.0, max_width - 2.0 * outline)
    scale = max(min_scale, room / glyphs * 0.97)  # 3% safety for kerning/rounding
    return max(1, int(font_size * scale))
