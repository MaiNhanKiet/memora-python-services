"""FastAPI entrypoint (`uvicorn app.main:app`) for the MEMORA LightRAG consultation service."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from .analysis.analyzers import Analyzer, build_analyzer
from .api.exception_handlers import register_exception_handlers
from .api.routes import health_router, v1
from .core.config import ConfigError, get_settings
from .core.logging import configure_logging
from .core.version import SERVICE_VERSION
from .rag.engine import KnowledgeEngine, LightRagEngine
from .ring_design.designer import RingDesigner, build_ring_designer

logger = logging.getLogger("memora.lightrag.main")

DESCRIPTION = (
    "Dịch vụ tư vấn trang sức MEMORA dùng LightRAG (F-11). Chỉ Experience service gọi. "
    "Thành công `{statusCode, message, data}`, lỗi `{statusCode, code, message, path, timestamp}`. "
    "Endpoint `/v1` cần header `X-Memora-Lightrag-Secret` (nút Authorize)."
)
TAGS = [
    {"name": "Health", "description": "Kiểm tra sống (không cần secret)."},
    {"name": "Documents", "description": "Index / gỡ tài liệu kiến thức đã duyệt."},
    {"name": "Consultation", "description": "Hỏi đáp tư vấn dựa trên kiến thức ACTIVE."},
    {"name": "Ring design", "description": "Phân tích prompt hình dáng phôi nhẫn (Meshy)."},
]


async def _close(built: Any) -> None:
    if built is not None:
        try:
            await built.aclose()
        except Exception as exc:  # noqa: BLE001 - shutdown must not fail
            logger.warning("analyzer close failed", extra={"ctx": {"error": type(exc).__name__}})


def create_app(
    engine: KnowledgeEngine | None = None,
    analyzer: Analyzer | None = None,
    ring_designer: RingDesigner | None = None,
) -> FastAPI:
    """`engine` / `analyzer` / `ring_designer` let tests inject fakes; production builds the real
    ones on startup."""

    def start_ring_designer(application: FastAPI) -> Any:
        """Never takes the service down: without a designer the route answers 503."""
        application.state.ring_designer = ring_designer
        if ring_designer is not None:
            return None
        try:
            built = build_ring_designer(get_settings())
        except Exception as exc:  # noqa: BLE001 - keep /health up
            logger.error("ring designer init failed", extra={"ctx": {"error": type(exc).__name__}})
            return None
        application.state.ring_designer = built
        return built

    def start_analyzer(application: FastAPI) -> Any:
        """Never takes the service down: without an analyzer `/v1/analyze` answers 503."""
        application.state.analyzer = analyzer
        if analyzer is not None:
            return None
        try:
            built = build_analyzer(get_settings())
        except Exception as exc:  # noqa: BLE001 - keep /health up
            logger.error("analyzer init failed", extra={"ctx": {"error": type(exc).__name__}})
            return None
        application.state.analyzer = built
        return built

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        configure_logging()
        if engine is not None:
            application.state.engine = engine
            built_analyzer = start_analyzer(application)
            built_designer = start_ring_designer(application)
            yield
            await _close(built_analyzer)
            await _close(built_designer)
            return
        real = LightRagEngine(get_settings())  # fails fast on invalid configuration
        application.state.engine = real
        built_analyzer = start_analyzer(application)
        built_designer = start_ring_designer(application)
        try:
            await real.start()
        except Exception as exc:  # noqa: BLE001 - keep /health up and report index=false
            logger.error("index start failed", extra={"ctx": {"error": type(exc).__name__}})
        yield
        await real.stop()
        await _close(built_analyzer)
        await _close(built_designer)

    application = FastAPI(
        title="MEMORA LightRAG",
        version=SERVICE_VERSION,
        description=DESCRIPTION,
        openapi_tags=TAGS,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    register_exception_handlers(application)

    def docs_enabled() -> bool:
        try:
            return get_settings().docs_enabled
        except ConfigError:
            return False

    @application.get("/openapi.json", include_in_schema=False)
    async def openapi_schema() -> JSONResponse:
        if not docs_enabled():
            raise StarletteHTTPException(404, "Not Found")
        return JSONResponse(application.openapi())

    @application.get("/docs", include_in_schema=False)
    async def swagger_ui() -> Any:
        if not docs_enabled():
            raise StarletteHTTPException(404, "Not Found")
        return get_swagger_ui_html(
            openapi_url="/openapi.json",
            title=f"{application.title} - Swagger UI",
            swagger_ui_parameters={"persistAuthorization": True},
        )

    application.include_router(health_router)
    application.include_router(v1)
    return application


app = create_app()
