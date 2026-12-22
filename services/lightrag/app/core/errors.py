"""Error code / HTTP mapping (code is the envelope `code`)."""

from __future__ import annotations


class ServiceError(Exception):
    def __init__(self, http_status: int, failure_code: str, message: str) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.failure_code = failure_code
        self.message = message


def unauthorized() -> ServiceError:
    return ServiceError(401, "UNAUTHORIZED", "Invalid or missing service secret.")


def object_not_found(key: str) -> ServiceError:
    return ServiceError(404, "OBJECT_NOT_FOUND", f"Object not found: {key}")


def document_not_found(doc_id: str) -> ServiceError:
    return ServiceError(404, "DOCUMENT_NOT_FOUND", f"Document {doc_id} is not in the index.")


def document_too_large(limit: int) -> ServiceError:
    return ServiceError(413, "DOCUMENT_TOO_LARGE", f"Document is larger than {limit} bytes.")


def document_unreadable(content_type: str) -> ServiceError:
    return ServiceError(
        422, "DOCUMENT_UNREADABLE", f"The object could not be read as {content_type}."
    )


def document_empty() -> ServiceError:
    return ServiceError(422, "DOCUMENT_EMPTY", "The document has no extractable text.")


def indexing_failed(reason: str) -> ServiceError:
    return ServiceError(502, "INDEXING_FAILED", f"Indexing failed: {reason}")


def storage_unavailable() -> ServiceError:
    return ServiceError(503, "STORAGE_UNAVAILABLE", "Object storage is unavailable.")


def storage_access_denied() -> ServiceError:
    return ServiceError(
        503, "STORAGE_ACCESS_DENIED", "The storage key cannot read the knowledge bucket."
    )


def index_unavailable() -> ServiceError:
    return ServiceError(503, "INDEX_UNAVAILABLE", "The knowledge index is not ready.")


def llm_unavailable() -> ServiceError:
    return ServiceError(503, "LLM_UNAVAILABLE", "The language model provider is unavailable.")


def query_timeout(seconds: float) -> ServiceError:
    return ServiceError(504, "QUERY_TIMEOUT", f"The answer took longer than {seconds:g} s.")


def analyze_timeout(seconds: float) -> ServiceError:
    return ServiceError(504, "ANALYZE_TIMEOUT", f"The analysis took longer than {seconds:g} s.")


def ring_design_timeout(seconds: float) -> ServiceError:
    return ServiceError(
        504, "RING_DESIGN_TIMEOUT", f"The ring design analysis took longer than {seconds:g} s."
    )


def ring_design_invalid_output() -> ServiceError:
    return ServiceError(
        502, "RING_DESIGN_INVALID_OUTPUT", "The model returned an invalid ring design result."
    )


def ring_design_refused() -> ServiceError:
    return ServiceError(
        422, "RING_DESIGN_REFUSED", "The model declined this description; ask for another one."
    )


def analyze_invalid_output() -> ServiceError:
    return ServiceError(
        502, "ANALYZE_INVALID_OUTPUT", "The model returned an invalid analysis result."
    )
