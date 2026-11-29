"""Shared-secret auth (Experience service -> LightRAG) and X-Request-Id helpers."""

from __future__ import annotations

import hmac
import re
from typing import Any

from fastapi import Depends, Request
from fastapi.security import APIKeyHeader

from ..core.config import get_settings
from ..core.errors import ServiceError, unauthorized

SECRET_HEADER = "X-Memora-Lightrag-Secret"
REQUEST_ID_HEADER = "X-Request-Id"
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,100}$")

secret_header = APIKeyHeader(
    name=SECRET_HEADER,
    scheme_name="LightragSecret",
    auto_error=False,
    description="Shared secret between Experience and LightRAG (LIGHTRAG_SHARED_SECRET).",
)


def require_secret(provided_secret: str | None = Depends(secret_header)) -> None:
    expected = get_settings().shared_secret.encode("utf-8")
    provided = (provided_secret or "").encode("utf-8")
    if not hmac.compare_digest(provided, expected):
        raise unauthorized()


def check_secret_first(request: Request) -> ServiceError | None:
    """FastAPI parses the body before dependencies; auth must still win on `/v1/`."""
    if not request.url.path.startswith("/v1/"):
        return None
    try:
        require_secret(request.headers.get(SECRET_HEADER))
    except ServiceError as exc:
        return exc
    return None


def request_id(request: Request) -> str | None:
    raw = request.headers.get(REQUEST_ID_HEADER)
    return raw if raw is not None and _REQUEST_ID.fullmatch(raw) else None


def response_headers(request: Request, extra: dict[str, str] | None = None) -> dict[str, str]:
    headers = dict(extra or {})
    rid = request_id(request)
    if rid is not None:
        headers[REQUEST_ID_HEADER] = rid
    return headers


def log_ctx(request: Request, **fields: Any) -> dict[str, Any]:
    ctx: dict[str, Any] = {"path": request.url.path, **fields}
    rid = request_id(request)
    if rid is not None:
        ctx["requestId"] = rid
    return {"ctx": ctx}
