"""Gateway-style envelopes and per-endpoint OpenAPI error docs."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse

from ..schemas import ErrorEnvelope
from .security import response_headers

_EXAMPLE_TS = "2026-11-24T08:15:30.123Z"


def error_response(
    request: Request,
    status: int,
    code: str,
    message: str,
    extra_headers: dict[str, str] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={
            "statusCode": status,
            "code": code,
            "message": message,
            "path": request.url.path,
            "timestamp": datetime.now(UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
        },
        headers=response_headers(request, extra_headers),
    )


def ok_response(request: Request, message: str, data: Any) -> JSONResponse:
    return JSONResponse(
        content={"statusCode": 200, "message": message, "data": data},
        headers=response_headers(request),
    )


def err_doc(status: int, code: str, message: str, description: str) -> dict[str, Any]:
    return {
        "model": ErrorEnvelope,
        "description": description,
        "content": {
            "application/json": {
                "example": {
                    "statusCode": status,
                    "code": code,
                    "message": message,
                    "path": "/v1/...",
                    "timestamp": _EXAMPLE_TS,
                }
            }
        },
    }


COMMON_ERRORS: dict[int | str, dict[str, Any]] = {
    400: err_doc(400, "INVALID_REQUEST", "Invalid request body: docId", "Body không hợp lệ."),
    401: err_doc(401, "UNAUTHORIZED", "Invalid or missing service secret.", "Sai secret."),
    500: err_doc(500, "INTERNAL_ERROR", "Internal service error.", "Lỗi nội bộ."),
    503: err_doc(
        503,
        "INDEX_UNAVAILABLE",
        "The knowledge index is not ready.",
        "INDEX_UNAVAILABLE / STORAGE_UNAVAILABLE / LLM_UNAVAILABLE.",
    ),
}
