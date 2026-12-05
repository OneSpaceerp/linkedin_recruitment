"""Apply-page branding: validated colours, readable text colours and Google Fonts. No frappe.

A brand colour picked by an admin is used three ways: as a button fill (text on it must stay
readable), as text and links on the page surface (adjusted until it reaches WCAG AA 4.5:1), and
in a deeper shade for gradients and hover states.
"""

import re
from urllib.parse import quote_plus

HEX = re.compile(r"^#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
FONT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ]{1,39}$")

DEFAULT_BRAND = "#0a66c2"
STYLES = {
    # surface tokens per page style: background, card, input, ink, muted text, hairline
    "Light": {"bg": "#f4f3f0", "surface": "#ffffff", "field": "#ffffff", "ink": "#151515", "muted": "#595959", "line": "#d9d6d1"},
    "Dark": {"bg": "#0d0d0d", "surface": "#1a1a1a", "field": "#111111", "ink": "#f5f5f5", "muted": "#a6a6a6", "line": "#3a3a3a"},
}


def normalise_hex(value, default=None):
    """'#C11' / 'cc1111' -> '#cc1111'; anything else -> default."""
    match = HEX.match((value or "").strip())
    if not match:
        return default
    digits = match.group(1).lower()
    if len(digits) == 3:
        digits = "".join(c * 2 for c in digits)
    return f"#{digits}"


def _rgb(hex_color):
    h = normalise_hex(hex_color, "#000000")[1:]
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _hex(rgb):
    return "#" + "".join(f"{max(0, min(255, round(c))):02x}" for c in rgb)


def luminance(hex_color):
    def channel(c):
        c /= 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(c) for c in _rgb(hex_color))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def mix(a, b, amount):
    """``amount`` of b blended into a (0 = a, 1 = b)."""
    ra, rb = _rgb(a), _rgb(b)
    return _hex(tuple(x + (y - x) * amount for x, y in zip(ra, rb, strict=True)))


def text_on(fill):
    """White or near-black, whichever reads better on ``fill``."""
    return "#ffffff" if contrast(fill, "#ffffff") >= contrast(fill, "#111111") else "#111111"


def readable(color, surface, minimum=4.5):
    """``color`` moved toward white or black in small steps until it reaches ``minimum``
    contrast on ``surface``. Keeps the hue; returns the original when it already passes."""
    target = "#ffffff" if luminance(surface) < 0.5 else "#000000"
    for step in range(21):
        candidate = mix(color, target, step * 0.05)
        if contrast(candidate, surface) >= minimum:
            return candidate
    return target


def deeper(color, amount=0.28):
    return mix(color, "#000000", amount)


def font_name(value):
    value = re.sub(r"\s+", " ", (value or "").strip())
    return value if FONT.match(value) else ""


def google_fonts_url(*fonts):
    """One stylesheet URL for the given family names (invalid names are skipped)."""
    families = []
    for font in fonts:
        name = font_name(font)
        if name and name not in families:
            families.append(name)
    if not families:
        return ""
    query = "&".join(f"family={quote_plus(f)}:wght@300;400;500;600;700;800" for f in families)
    return f"https://fonts.googleapis.com/css2?{query}&display=swap"


def theme(style="Light", brand=None, brand_deep=None, heading_font=None, body_font=None, uppercase=False):
    """Everything the template needs, already checked: CSS values and the fonts URL."""
    style = style if style in STYLES else "Light"
    tokens = dict(STYLES[style])
    brand = normalise_hex(brand, DEFAULT_BRAND)
    deep = normalise_hex(brand_deep) or deeper(brand)
    heading, body = font_name(heading_font), font_name(body_font)
    tokens.update({
        "style": style.lower(),
        "brand": brand,
        "brand_deep": deep,
        "on_brand": text_on(brand),
        "brand_text": readable(brand, tokens["surface"]),
        "brand_glow": mix(brand, tokens["bg"], 0.82),
        "heading_font": heading,
        "body_font": body,
        "uppercase": bool(uppercase),
        "fonts_url": google_fonts_url(heading, body),
    })
    return tokens
