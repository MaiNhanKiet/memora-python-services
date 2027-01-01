"""Whether the customer wants the ring made like the pictures ("làm giống ảnh"), decided in code.

The model alone was unreliable on the server (a picture with no text was called a copy wish 3 times
out of 4). So: a copy phrase in the message means yes; a copy phrase only in an earlier message lets
the model say whether it was taken back since ("đổi sang hình con cá"); no copy phrase at all, a
picture alone included, means no.
"""

from __future__ import annotations

import re
import unicodedata

from ..schemas import ChatTurn

# Matched on plain lowercase text without diacritics, on word boundaries.
_COPY_PHRASES = re.compile(
    r"\b(giong|y chang|y het|nhu anh|nhu mau|nhu hinh|lam lai|copy|same as|like this|exactly|"
    r"identical|replica)\b"
)


def _plain(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text.lower().replace("đ", "d"))
    return "".join(c for c in decomposed if unicodedata.category(c) != "Mn")


def asks_to_copy(text: str | None) -> bool:
    return bool(text) and _COPY_PHRASES.search(_plain(text or "")) is not None


def copy_wish(message: str | None, history: list[ChatTurn], model_says: bool) -> bool:
    if asks_to_copy(message):
        return True
    if any(turn.role == "user" and asks_to_copy(turn.content) for turn in history):
        return model_says
    return False
