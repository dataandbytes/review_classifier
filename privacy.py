"""Remove personal data that has a recognisable format.

Names and other free-form personal details are NOT detected.
"""

import re
from collections import Counter


def _luhn(match: re.Match) -> bool:
    digits = [int(d) for d in re.sub(r"\D", "", match.group())][::-1]
    return sum(d if i % 2 == 0 else sum(divmod(d * 2, 10)) for i, d in enumerate(digits)) % 10 == 0


# Order matters: specific formats come before the general long number.
_RULES = [
    ("EMAIL", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), None),
    ("ORDER_ID", re.compile(r"(?<![\w-])\d{3}-\d{7}-\d{7}(?![\w-])"), None),
    ("CARD", re.compile(r"(?<![\w-])\d(?:[ -]?\d){12,18}(?![\w-])"), _luhn),
    ("SSN", re.compile(r"(?<![\w-])\d{3}-\d{2}-\d{4}(?![\w-])"), None),
    ("PHONE", re.compile(r"(?<![\w$-])(?:\+?\d{1,3}[ .-]?)?(?:\(\d{3}\) ?|\d{3}[ .-])\d{3}[ .-]\d{4}(?![\w-])"
                         r"|(?<!\w)\+\d(?:[ .()-]{0,2}\d){7,14}(?!\w)"), None),
    ("ADDRESS", re.compile(r"\b\d{1,6} (?:[A-Z][\w']* ){1,3}(?:Street|St|Avenue|Ave|Road|Rd|Drive|Dr|Lane|Ln|"
                           r"Court|Ct|Boulevard|Blvd|Way|Place|Pl)\b"), None),
    ("HANDLE", re.compile(r"(?<!\w)@\w{3,}"), None),
    ("NUMBER", re.compile(r"(?<![\w$])\d{9,}(?!\w)"), None),
]


def redact(text: str) -> tuple[str, Counter]:
    """Replace each match with a tag such as [EMAIL]. Return the text and counts by type."""
    counts = Counter()
    for name, pattern, check in _RULES:
        def replace(match, name=name, check=check):
            if check and not check(match):
                return match.group()
            counts[name] += 1
            return f"[{name}]"
        text = pattern.sub(replace, text)
    return text, counts
