"""Fingerprint endpoints. `clean` and `draw` are the V3 ones: they store nothing."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from ...processing import fingerprint_design as design
from ...processing import fingerprint_print, placement
from ...schemas import (
    CleanPrintRequest,
    CleanPrintResponse,
    DrawPrintRequest,
    DrawPrintResponse,
    Envelope,
    FingerprintPresetsResponse,
    FingerprintRequest,
    FingerprintResponse,
    RenderCropRequest,
    RenderCropResponse,
    RenderPlacementRequest,
    RenderPlacementResponse,
    SelectVersionRequest,
    SelectVersionResponse,
)
from ..dependencies import require_secret
from ..responses import error_responses, ok_response, run_and_respond

router = APIRouter(tags=["Fingerprint"], dependencies=[Depends(require_secret)])

_BASE_KEY = "personalization/fingerprint/{orderId}/selected/{sourceId}/"


@router.get(
    "/v1/fingerprint/presets",
    summary="Danh sách khung vân tay",
    description="Các khung `shape` (NATURAL, CIRCLE, HEART, SQUARE) kèm tên, mô tả và SVG mẫu "
    "(biểu tượng đường viền, không chứa dữ liệu sinh trắc).",
    responses={
        200: {"model": Envelope[FingerprintPresetsResponse], "description": "Danh sách khung."},
        **{
            k: v
            for k, v in error_responses(
                "/v1/fingerprint/presets", "", ("INTERNAL_ERROR", "Internal worker error.")
            ).items()
            if k in (401, 500)
        },
    },
)
async def fingerprint_presets(request: Request) -> JSONResponse:
    result = await run_in_threadpool(design.presets)
    return ok_response(request, "Fingerprint presets", result.model_dump(mode="json"))


@router.post(
    "/v1/fingerprint/process",
    summary="Xử lý ảnh vân tay",
    description="Đọc `rawKey` (BMP AS608) từ storage, làm sạch (bỏ đốm đặc, mảng dính viền), "
    "ghi `base.png` (~2048 px), phiên bản mặc định `v0` (khung NATURAL) tại "
    "`versions/v0/fingerprint.svg` và `fingerprint_alpha.png`, cùng `manifest.json` dưới "
    "`outputPrefix`.",
    responses={
        200: {"model": Envelope[FingerprintResponse], "description": "Xử lý xong (READY)."},
        **error_responses(
            "/v1/fingerprint/process",
            "Object not found: personalization/fingerprint/raw/s1/a1",
            ("IMAGE_UNREADABLE", "The raw object is not a readable image."),
        ),
    },
)
async def fingerprint_process(request: Request, body: FingerprintRequest) -> JSONResponse:
    return await run_and_respond(request, body, design.process, "Fingerprint processed")


@router.post(
    "/v1/fingerprint/render-crop",
    summary="Cắt khung và tạo phiên bản vân tay",
    description="Đọc `base.png`, xóa các nét tẩy `eraseStrokes` (tối đa 15 % ngấn vân), đặt khung "
    "`shape` lệch `offsetX/offsetY` với `zoom`, vector hóa và ghi "
    "`versions/{versionId}/fingerprint.svg` + `fingerprint_alpha.png`. Cùng `versionId` thì chỉ "
    "ghi đè phiên bản đó.",
    responses={
        200: {"model": Envelope[RenderCropResponse], "description": "Đã tạo phiên bản (READY)."},
        **error_responses(
            "/v1/fingerprint/render-crop",
            f"Object not found: {_BASE_KEY}base.png",
            (
                "FRAME_COVERAGE_TOO_LOW",
                "The frame contains 52% ridges; at least 70% is required.",
            ),
        ),
    },
)
async def fingerprint_render_crop(request: Request, body: RenderCropRequest) -> JSONResponse:
    return await run_and_respond(request, body, design.render_crop, "Fingerprint crop rendered")


@router.post(
    "/v1/fingerprint/select-version",
    summary="Chấp nhận một phiên bản vân tay",
    description="Giữ phiên bản `versionId`, xóa các phiên bản khác và `base.png` (bản vector "
    "được chấp nhận là bản cuối), ghi lại `manifest.json` với `accepted: true`. Gọi lại là "
    "no-op. Phiên bản không có thì `422 VERSION_NOT_FOUND`.",
    responses={
        200: {"model": Envelope[SelectVersionResponse], "description": "Đã chấp nhận (READY)."},
        **error_responses(
            "/v1/fingerprint/select-version",
            f"Object not found: {_BASE_KEY}manifest.json",
            ("VERSION_NOT_FOUND", "Artwork version v3 does not exist."),
        ),
    },
)
async def fingerprint_select_version(request: Request, body: SelectVersionRequest) -> JSONResponse:
    return await run_and_respond(
        request, body, design.select_version, "Fingerprint version selected"
    )


@router.post(
    "/v1/fingerprint/render-placement",
    summary="Hình vân tay đúng như sẽ khắc (cắt theo vùng khắc)",
    description="Đặt phiên bản `versionId` lên mặt khắc theo `placement` (mm, tự do cỡ và góc "
    "xoay), bỏ phần nằm ngoài `engraveArea.boundary` hoặc đè `forbiddenZones` (ổ đá), rồi vector "
    "hoá lại: `placements/{placementId}/engraved.svg` (file khắc) + `engraved_alpha.png` (mẫu cho "
    "AR). Trả `visibleInkRatio` (tỉ lệ vân còn lại). Cỡ dưới `max(minEngraveSizeMm, scaleMinMm)` "
    "→ `PLACEMENT_TOO_SMALL`; còn dưới 10% vân → `PLACEMENT_MOSTLY_OUTSIDE`.",
    responses={
        200: {
            "model": Envelope[RenderPlacementResponse],
            "description": "Đã tạo hình khắc (READY).",
        },
        **error_responses(
            "/v1/fingerprint/render-placement",
            f"Object not found: {_BASE_KEY}manifest.json",
            ("PLACEMENT_MOSTLY_OUTSIDE", "Only 4% of the ridges fall inside the engraving area."),
        ),
    },
)
async def fingerprint_render_placement(
    request: Request, body: RenderPlacementRequest
) -> JSONResponse:
    return await run_and_respond(
        request, body, placement.render_placement, "Fingerprint placement rendered"
    )


@router.post(
    "/v1/fingerprint/clean",
    summary="Làm sạch một ảnh vân tay (V3)",
    description="Nhận ảnh BMP của máy lấy vân tay, trả PNG 2048 x 2048 vân đen nền trắng. "
    "Không lưu gì.",
    responses={
        200: {"model": Envelope[CleanPrintResponse], "description": "Vân tay đã làm sạch."},
        **error_responses(
            "/v1/fingerprint/clean",
            "",
            (
                "FINGERPRINT_REGION_NOT_FOUND",
                "No fingerprint ridge region was found in the image.",
            ),
        ),
    },
)
async def fingerprint_clean(request: Request, body: CleanPrintRequest) -> JSONResponse:
    result = await run_in_threadpool(fingerprint_print.clean, body)
    return ok_response(request, "Fingerprint cleaned", result.model_dump(mode="json"))


@router.post(
    "/v1/fingerprint/draw",
    summary="Vẽ vân tay đã làm sạch trong khung (V3)",
    description="Khung `shape` và cỡ `sizeMm` đã chốt khi đặt nhẫn, nên worker tự phóng vân tay từ "
    "tâm (1 đến 3 lần) đến khi vân phủ ít nhất 70 % khung và nét vân đủ dày để khắc. Cùng vân tay, "
    "cùng khung, cùng cỡ thì luôn ra cùng một SVG. Không lưu gì.",
    responses={
        200: {"model": Envelope[DrawPrintResponse], "description": "Bản vẽ."},
        **error_responses(
            "/v1/fingerprint/draw",
            "",
            (
                "FRAME_COVERAGE_TOO_LOW",
                "The frame contains 52% ridges; at least 70% is required.",
            ),
        ),
    },
)
async def fingerprint_draw(request: Request, body: DrawPrintRequest) -> JSONResponse:
    result = await run_in_threadpool(fingerprint_print.draw, body)
    return ok_response(request, "Fingerprint drawn", result.model_dump(mode="json"))
