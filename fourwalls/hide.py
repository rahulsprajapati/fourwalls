"""Hides amounts on a finished page, so that a page cannot forget to. Rupees become a percentage and other long numbers become dots."""
import re

from .parse import to_paise

DOTS = "•••"
# A number written into Fourwalls itself, such as a limit in the law, has an invisible joiner (U+2060) after its ₹ and stays.
# As a percentage it would give away what 100% is.
_NUMBER = re.compile(r"""(?P<keep>(?:&\#8288;|\u2060)[\d,.]+ | &\#?\w+; | \d[\d,]*+(?:\.\d+)?+\s?% | (?<![\d,.])(?:19|20)\d\d(?![\d,]|\.\d))
    | (?:₹|\b(?:Rs\.?|INR))\s?(?P<rupees>-?\d(?:[\d,]*\d)?(?:\.\d+)?)
    | (?P<cur>\b[A-Z]{3}\s)-?\d(?:,?\d)*+(?:\.\d+)?+(?!\s?%)
    | \d[\d,]*\.\d\d(?!\d) | \d{1,3}(?:,\d{2,3})+ | \d{4,}""", re.X)
_SEEN = re.compile(r'(\s(?:data-tip|data-confirm|aria-label|placeholder|alt)=")([^"]*)')


def percent(paise, whole):
    if whole <= 0:
        return DOTS
    x = 100 * abs(paise) / whole
    return ("-" if paise < 0 else "") + ("0%" if not paise else "&lt;0.1%" if x < .1 else f"{x:.1f}%" if x < 10 else f"{x:,.0f}%")


def hide(html, whole):
    """`whole` is the amount shown as 100%, or 0 to show dots only. What forms send back is left alone: changing it would save a wrong amount."""
    def one(m):
        if m["keep"]:
            return m[0]
        return percent(to_paise(m["rupees"])[0] or 0, whole) if m["rupees"] else (m["cur"] or "") + DOTS

    def text(s):
        return _NUMBER.sub(one, s)
    parts = re.split(r"(<[^>]*>)", html)
    return "".join(_SEEN.sub(lambda m: m[1] + text(m[2]), p) if i % 2 else text(p) for i, p in enumerate(parts))
