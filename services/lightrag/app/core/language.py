"""Language of a customer's message, decided in code from the message itself (models followed the
caller's hint instead). Used by the ring chat and the consultation (`/v1/analyze`, `/v1/query`).

Same idea as `guessLanguage` of the Experience consultation: a Vietnamese letter means Vietnamese;
otherwise common words of each language are counted; no clear winner keeps the language the caller
sends (the one of the turn before). A turn without text (picked answers, pictures) keeps it too.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Literal

Language = Literal["vi", "en"]

# Letters only Vietnamese uses among vi/en: tone marks and â ê ô ơ ư ă đ.
_VIETNAMESE_LETTER = re.compile(
    "[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]", re.IGNORECASE
)
# Vietnamese typed without diacritics, after the plain form below.
_VIETNAMESE_WORDS = frozenset(
    "nhan hinh con toi minh muon cho mat ban kieu giong lam them khong duoc nhu thi la va co "
    "mot hai ca hoa rong chim la cay tren quanh ngon nho hon chut nua dep oi nhe voi "
    "gia bao nhieu hanh nao gi san pham mua cap cuoi qua tang sinh nhat thanh toan giao hang "
    "xin chao vang bac quy tu van shop em anh chi".split()
)
_ENGLISH_WORDS = frozenset(
    "ring rings want like shaped shape with the a an of and please make i my on around band "
    "style fish flower dragon bird leaf more bigger smaller is it in to for top face wide "
    "thin thick open closed hello hi price how much what which do does can could buy couple "
    "wedding gift warranty delivery gold silver thanks thank you your have are".split()
)


def _plain_words(text: str) -> list[str]:
    decomposed = unicodedata.normalize("NFD", text.lower().replace("đ", "d"))
    stripped = "".join(c for c in decomposed if unicodedata.category(c) != "Mn")
    return re.findall(r"[a-z]+", stripped)


def detect_language(text: str | None, fallback: Language | None) -> Language | None:
    """`vi` or `en` for the customer's message; `fallback` (maybe None) when it does not tell."""
    if not text or not text.strip():
        return fallback
    if _VIETNAMESE_LETTER.search(text):
        return "vi"
    words = _plain_words(text)
    vietnamese = sum(word in _VIETNAMESE_WORDS for word in words)
    english = sum(word in _ENGLISH_WORDS for word in words)
    if vietnamese > english:
        return "vi"
    if english > vietnamese:
        return "en"
    return fallback
