"""Turn an approved knowledge file (PDF, Markdown, plain text) into clean text for LightRAG."""

from __future__ import annotations

import io
import re

from ..core.errors import document_empty, document_unreadable

MIN_TEXT_CHARS = 50
_SPACES = re.compile(r"[ \t\f\v]+")
_BLANK_LINES = re.compile(r"\n{3,}")


def _normalize(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    text = "\n".join(_SPACES.sub(" ", line).strip() for line in text.split("\n"))
    return _BLANK_LINES.sub("\n\n", text).strip()


def _pdf_text(data: bytes) -> str:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        pages = [page.extract_text() or "" for page in reader.pages]
    except (PdfReadError, ValueError, KeyError, OSError) as exc:
        raise document_unreadable("application/pdf") from exc
    return "\n\n".join(pages)


def extract_text(data: bytes, content_type: str) -> str:
    if content_type == "application/pdf":
        raw = _pdf_text(data)
    else:
        try:
            raw = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise document_unreadable(content_type) from exc
    text = _normalize(raw)
    if len(text) < MIN_TEXT_CHARS:
        raise document_empty()
    return text
