"""HTTP routes. `/health` is public; `/v1/*` needs the Experience shared secret."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from ..analysis.analyzers import Analyzer
from ..core.config import ConfigError, get_settings
from ..core.errors import (
    ServiceError,
    analyze_timeout,
    document_not_found,
    llm_unavailable,
)
from ..rag.engine import KnowledgeEngine
from ..rag.extract import extract_text
from ..schemas import (
    DOC_ID,
    AnalyzeData,
    AnalyzeRequest,
    DeleteDocumentData,
    DocumentStatus,
    Envelope,
    HealthData,
    IndexDocumentData,
    IndexDocumentRequest,
    QueryData,
    QueryRequest,
)
from ..storage import s3 as storage
from .responses import COMMON_ERRORS, err_doc, ok_response
from .security import log_ctx, require_secret

logger = logging.getLogger("memora.lightrag.api")
DocId = Annotated[
    str, Path(pattern=DOC_ID.pattern, description="LightRAG document id (`lightrag_doc_id`).")
]


def get_engine(request: Request) -> KnowledgeEngine:
    return request.app.state.engine


Engine = Annotated[KnowledgeEngine, Depends(get_engine)]


def get_analyzer(request: Request) -> Analyzer:
    analyzer: Analyzer | None = getattr(request.app.state, "analyzer", None)
    if analyzer is None:
        raise llm_unavailable()
    return analyzer


Analysis = Annotated[Analyzer, Depends(get_analyzer)]


health_router = APIRouter(tags=["Health"])
v1 = APIRouter(prefix="/v1", dependencies=[Depends(require_secret)])


@health_router.get(
    "/health",
    summary="Kiểm tra sống",
    description="`data.index` = LightRAG đã khởi tạo xong storage. Không cần secret.",
    response_model=Envelope[HealthData],
)
def health(request: Request) -> JSONResponse:
    engine = getattr(request.app.state, "engine", None)
    try:
        s = get_settings()
        vector, graph = s.vector_storage, s.graph_storage
        storage_ok = storage.check()
    except ConfigError:
        vector = graph = "UNCONFIGURED"
        storage_ok = False
    data = HealthData(
        index=bool(engine and engine.ready),
        storage=storage_ok,
        vectorStorage=vector,
        graphStorage=graph,
    )
    return ok_response(request, "OK", data.model_dump())


@v1.post(
    "/documents/index",
    tags=["Documents"],
    summary="Index một tài liệu kiến thức đã duyệt",
    description=(
        "Experience gọi khi Manager kích hoạt (ACTIVE) một tài liệu. Đọc file từ Garage, trích văn "
        "bản và đưa vào LightRAG với `docId` cố định. Gọi lại với `docId` đã INDEXED trả "
        "`reused: true` (idempotent). Có thể mất vài phút vì LLM trích thực thể "
        "và quan hệ."
    ),
    response_model=Envelope[IndexDocumentData],
    responses={
        **COMMON_ERRORS,
        404: err_doc(
            404, "OBJECT_NOT_FOUND", "Object not found: knowledge/...", "Không thấy file."
        ),
        413: err_doc(413, "DOCUMENT_TOO_LARGE", "Document is larger than ...", "File quá lớn."),
        422: err_doc(
            422,
            "DOCUMENT_EMPTY",
            "The document has no extractable text.",
            "DOCUMENT_UNREADABLE / DOCUMENT_EMPTY.",
        ),
        502: err_doc(502, "INDEXING_FAILED", "Indexing failed: ...", "LightRAG index lỗi."),
    },
)
async def index_document(
    request: Request, body: IndexDocumentRequest, engine: Engine
) -> JSONResponse:
    existing = await engine.status(body.docId)
    if existing is not None and existing.status == "INDEXED":
        data = IndexDocumentData(**existing.model_dump(), reused=True, workspace=engine.workspace)
        return ok_response(request, "Document already indexed", data.model_dump())
    if existing is not None and existing.status == "FAILED":
        await engine.delete(body.docId)  # clear the failed attempt before retrying
    raw = await run_in_threadpool(storage.get_object, body.sourceKey)
    text = await run_in_threadpool(extract_text, raw, body.contentType)
    file_path = f"{body.documentType}/{body.title}"
    result = await engine.index(body.docId, text, file_path)
    logger.info(
        "document indexed", extra=log_ctx(request, docId=body.docId, chunks=result.chunksCount)
    )
    data = IndexDocumentData(**result.model_dump(), workspace=engine.workspace)
    return ok_response(request, "Document indexed", data.model_dump())


@v1.get(
    "/documents/{docId}",
    tags=["Documents"],
    summary="Trạng thái index của tài liệu",
    response_model=Envelope[DocumentStatus],
    responses={
        **COMMON_ERRORS,
        404: err_doc(404, "DOCUMENT_NOT_FOUND", "Document ... is not in the index.", "Chưa index."),
    },
)
async def document_status(request: Request, docId: DocId, engine: Engine) -> JSONResponse:
    result = await engine.status(docId)
    if result is None:
        raise document_not_found(docId)
    return ok_response(request, "OK", result.model_dump())


@v1.delete(
    "/documents/{docId}",
    tags=["Documents"],
    summary="Gỡ tài liệu khỏi index",
    description="Experience gọi khi tài liệu bị ngừng (INACTIVE) hoặc bị thay bản mới. "
    "Không có trong index thì `deleted: false` (idempotent).",
    response_model=Envelope[DeleteDocumentData],
    responses=COMMON_ERRORS,
)
async def delete_document(request: Request, docId: DocId, engine: Engine) -> JSONResponse:
    deleted = await engine.delete(docId)
    logger.info("document removed", extra=log_ctx(request, docId=docId, deleted=deleted))
    return ok_response(request, "OK", DeleteDocumentData(docId=docId, deleted=deleted).model_dump())


@v1.post(
    "/query",
    tags=["Consultation"],
    summary="Hỏi đáp tư vấn",
    description=(
        "Trả lời dựa trên kiến thức ACTIVE trong index và danh sách sản phẩm backend đã lọc theo "
        "DB (MF01-BR20). Không báo giá cuối, không đổi cấu hình hay đơn hàng. Câu hỏi và câu "
        "trả lời không được ghi log. Quá `QUERY_TIMEOUT_SECONDS` trả 504."
    ),
    response_model=Envelope[QueryData],
    responses={
        **COMMON_ERRORS,
        504: err_doc(
            504,
            "QUERY_TIMEOUT",
            "The answer took longer than 18 s.",
            "Quá thời gian (NFR-P-01 < 20 s).",
        ),
    },
)
async def query(request: Request, body: QueryRequest, engine: Engine) -> JSONResponse:
    result = await engine.query(body)
    logger.info(
        "query answered",
        extra=log_ctx(
            request,
            mode=body.mode,
            answered=result.answered,
            latencyMs=result.latencyMs,
            references=len(result.references),
        ),
    )
    return ok_response(request, "OK", result.model_dump())


@v1.post(
    "/analyze",
    tags=["Consultation"],
    summary="Phân tích ý định và nhu cầu",
    description=(
        "Experience gọi trước `/v1/query` (D-AI-09). Model chỉ đọc tin nhắn và trả JSON có cấu "
        "trúc: ý định (tối đa 2), 14 slot, slot còn thiếu, câu hỏi làm rõ, 4 cờ (sensitive_data, "
        "action_request, prompt_injection, complaint). Không trả lời câu hỏi, không dùng LightRAG. "
        "`catalog` (nếu có) là danh sách đóng cho material / gemstone / style; giá trị ngoài danh "
        "sách vào `unmatched`. Nội dung tin nhắn không được ghi log. Quá `ANALYZE_TIMEOUT_SECONDS` "
        "trả 504."
    ),
    response_model=Envelope[AnalyzeData],
    responses={
        **COMMON_ERRORS,
        502: err_doc(
            502,
            "ANALYZE_INVALID_OUTPUT",
            "The model returned an invalid analysis result.",
            "Output của model không qua kiểm tra Pydantic.",
        ),
        504: err_doc(
            504,
            "ANALYZE_TIMEOUT",
            "The analysis took longer than 3 s.",
            "Quá ANALYZE_TIMEOUT_SECONDS; Experience dùng keyword fallback.",
        ),
    },
)
async def analyze(request: Request, body: AnalyzeRequest, analyzer: Analysis) -> JSONResponse:
    timeout = get_settings().analyze_timeout_seconds
    started = time.monotonic()
    try:
        result = await asyncio.wait_for(analyzer.analyze(body), timeout=timeout)
    except TimeoutError as exc:
        logger.warning("analysis timed out", extra=log_ctx(request, timeoutSeconds=timeout))
        raise analyze_timeout(timeout) from exc
    latency = int((time.monotonic() - started) * 1000)
    data = AnalyzeData(**result.model_dump(), latencyMs=latency, model=analyzer.model)
    logger.info(
        "message analyzed",
        extra=log_ctx(
            request,
            intents=[i.name for i in data.intents],
            flags=[name for name, on in data.flags.model_dump().items() if on],
            missing=len(data.missing_slots),
            unmatched=len(data.unmatched),
            latencyMs=latency,
        ),
    )
    return ok_response(request, "OK", data.model_dump())


__all__ = ["health_router", "v1", "get_engine", "get_analyzer", "ServiceError"]
