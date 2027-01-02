"""A restricted topic is kept only when the message itself has a word about it.

Seen with the trace: the model sometimes repeats a topic from the history ("màu cam" two turns
earlier) on a message that says nothing about it ("thôi làm nhẫn giống ảnh"). The lists are wide on
purpose: they only stop a topic the message has no word for, they never add one.
"""

from __future__ import annotations

import re
import unicodedata

from .models import RestrictedTopic

_WORDS: dict[RestrictedTopic, str] = {
    "RING_SIZE": (
        r"size|ni|co|kich co|kich thuoc|vua|ngon|duong kinh|chu vi|rong long|long nhan|"
        r"finger|fit|diameter|circumference"
    ),
    "MATERIAL_COLOR": (
        r"mau|vang|bac|bach kim|platinum|gold|silver|rose|hong|den|trang|xanh|do|tim|cam|nau|"
        r"men|ma|xi|kim loai|titan|inox|thep|dong|chat lieu|vat lieu|phoi|tong|tone|\d+k|"
        r"colou?r|metal|material|black|white|red|blue|green|orange|purple|pink|yellow|brown|enamel"
    ),
    "GEMSTONE": (
        r"da|kim cuong|ruby|sapphire|saphia|ngoc|ngoc trai|emerald|luc bao|moissanite|cz|"
        r"zircon|thach anh|topaz|opal|hot|nam|dinh|gan|diamond|stone|gem|pearl|crystal"
    ),
    "ENGRAVING_TEXT": (
        r"khac|chu|ten|viet|in|ngay|ky tu|text|engrave|engraving|letter|letters|initial|"
        r"initials|name|word|words|date"
    ),
}
_PATTERNS = {topic: re.compile(rf"\b({words})\b") for topic, words in _WORDS.items()}


def _plain(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text.lower().replace("đ", "d"))
    return "".join(c for c in decomposed if unicodedata.category(c) != "Mn")


def mentioned_topics(message: str | None, topics: list[RestrictedTopic]) -> list[RestrictedTopic]:
    """The topics the message has a word for, in the same order."""
    text = _plain(message or "")
    return [topic for topic in topics if _PATTERNS[topic].search(text)]
