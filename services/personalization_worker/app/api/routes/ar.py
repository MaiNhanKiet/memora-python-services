"""POST /v1/ar/check (AR scannability of an engraving) and /v1/ar/target (ring item target)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from ...processing import ar_service
from ...schemas import ArCheckRequest, ArCheckResponse, ArTargetRequest, ArTargetResponse, Envelope
from ..dependencies import require_secret
from ..responses import error_responses, run_and_respond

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
