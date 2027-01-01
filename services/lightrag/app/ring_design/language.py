"""Language of a ring-chat message, decided in code (the model followed the caller's hint instead).

Same idea as `guessLanguage` of the Experience consultation: a Vietnamese letter means Vietnamese;
otherwise common words of each language are counted; no clear winner keeps the language the caller
sends (the one of the turn before). A turn with only picked answers or pictures has no text, so it
keeps it too.
"""

from __future__ import annotations

import re
import unicodedata

from .models import Language

# Letters only Vietnamese uses among vi/en: tone marks and â ê ô ơ ư ă đ.
_VIETNAMESE_LETTER = re.compile(
    "[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]", re.IGNORECASE
)
# Vietnamese typed without diacritics, after the plain form below.
_VIETNAMESE_WORDS = frozenset(
    "nhan hinh con toi minh muon cho mat ban kieu giong lam them khong duoc nhu thi la va co "
    "mot hai ca hoa rong chim la cay tren quanh ngon nho hon chut nua dep oi nhe voi".split()
)
_ENGLISH_WORDS = frozenset(
    "ring rings want like shaped shape with the a an of and please make i my on around band "
    "style fish flower dragon bird leaf more bigger smaller is it in to for top face wide "
    "thin thick open closed hello hi".split()
)


def _plain_words(text: str) -> list[str]:
    decomposed = unicodedata.normalize("NFD", text.lower().replace("đ", "d"))
    stripped = "".join(c for c in decomposed if unicodedata.category(c) != "Mn")
    return re.findall(r"[a-z]+", stripped)


def detect_language(text: str | None, fallback: Language) -> Language:
    """`vi` or `en` for the customer's message; `fallback` when it does not tell."""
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
