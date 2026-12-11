"""POST /v1/ar/check (scannability), /v1/ar/target (ring item target), /v1/ar/scan (a frame)."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from ...processing import ar_service
from ...schemas import (
    ArCheckRequest,
    ArCheckResponse,
    ArScanRequest,
    ArScanResponse,
    ArTargetRequest,
    ArTargetResponse,
    Envelope,
)
from ..dependencies import require_secret
from ..middleware import log_ctx
from ..responses import error_responses, ok_response, run_and_respond

logger = logging.getLogger("personalization.api")

router = APIRouter(tags=["AR"], dependencies=[Depends(require_secret)])


@router.post(
    "/v1/ar/check",
    summary="Kiểm tra hình khắc có quét AR được không",
    description="Chạy đúng bộ so khớp của AR scanner (SIFT + RANSAC + kiểm tra tứ giác và tương "
    "quan) trên 8 ảnh chụp giả lập của `artworkKey` (thẳng, xoay 15°, nhỏ 45%, mờ + nhiễu, nghiêng "
    "ngang/dọc 25%, khắc sáng, tương phản thấp). Kết luận `TOT` (≥ 7/8), `DAT` (≥ 5/8), `YEU`, "
    "`KHONG_QUET_DUOC` (ảnh chụp thẳng cũng không nhận). `includeSizeSweep` đo thêm bề ngang tối "
    "thiểu trong khung 960 px. Báo cáo ghi ở `ar-check/…json` dưới `outputPrefix`; cùng artwork và "
    "tuỳ chọn thì trả lại báo cáo cũ (`reused`).",
    responses={
        200: {"model": Envelope[ArCheckResponse], "description": "Đã chấm (READY)."},
        **error_responses(
            "/v1/ar/check",
            "Object not found: personalization/soundwave/{orderId}/selected/{sourceId}/x.png",
            ("IMAGE_UNREADABLE", "The raw object is not a readable image."),
        ),
    },
)
async def ar_check(request: Request, body: ArCheckRequest) -> JSONResponse:
    return await run_and_respond(request, body, ar_service.check, "AR check done")


@router.post(
    "/v1/ar/target",
    summary="Dựng mẫu quét AR cho một nhẫn",
    description="Ghi `target.png` (ảnh tham chiếu đúng như bộ quét dùng: xám, mực tối trên nền "
    "trắng, cắt sát mực) và `target.json` (loại, mẫu nhẫn, kích thước thật, kết quả kiểm tra quét) "
    "dưới `personalization/ar/{orderId}/{ringItemId}/`. Backend lưu key `target.json` vào "
    "`memory_cards.ar_target_asset_key`.",
    responses={
        200: {"model": Envelope[ArTargetResponse], "description": "Đã dựng mẫu (READY)."},
        **error_responses(
            "/v1/ar/target",
            "Object not found: personalization/fingerprint/{orderId}/selected/{sourceId}/x.png",
            ("ARTWORK_EMPTY", "The artwork has no ink to engrave or to scan."),
        ),
    },
)
async def ar_target(request: Request, body: ArTargetRequest) -> JSONResponse:
    return await run_and_respond(request, body, ar_service.build_target, "AR target built")


@router.post(
    "/v1/ar/scan",
    summary="Quét thử một khung hình camera",
    description="So một khung hình (JPEG/PNG base64, tối đa 3 MB, cạnh ≤ 4096 px; thu về cạnh dài "
    "960 px như bộ quét) với danh sách ảnh tham chiếu `targets` (target.png của nhẫn, hoặc artwork "
    "của bản thiết kế; tối đa 200). Trả `targetId` khớp tốt nhất cùng `confidence` và `quad` (4 "
    "góc trong toạ độ khung gốc). Target không đọc được/không có mực/không tồn tại nằm trong "
    "`skipped`. Khung hình chỉ xử lý trong bộ nhớ: không lưu, không ghi log.",
    responses={
        200: {"model": Envelope[ArScanResponse], "description": "Đã so (READY)."},
        **error_responses(
            "/v1/ar/scan",
            "Object not found: personalization/ar/{orderId}/{ringItemId}/target.png",
            ("IMAGE_UNREADABLE", "The raw object is not a readable image."),
        ),
    },
)
async def ar_scan(request: Request, body: ArScanRequest) -> JSONResponse:
    result = await run_in_threadpool(ar_service.scan, body)
    logger.info(
        "request processed",
        extra=log_ctx(request, targets=len(body.targets), matched=result.matched),
    )
    return ok_response(request, "AR scan done", result.model_dump(mode="json"))
