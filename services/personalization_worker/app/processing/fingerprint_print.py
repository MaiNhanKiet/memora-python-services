"""V3: device image -> cleaned print, and cleaned print -> SVG in its frame. No storage."""

from __future__ import annotations

import base64
import binascii
import tempfile
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import cv2
import numpy as np

from ..core.config import get_settings
from ..core.errors import (
    frame_coverage_too_low,
    image_unreadable,
    invalid_request,
    placement_too_small,
)
from ..core.version import PROCESSOR_VERSION
from ..schemas import CleanPrintRequest, CleanPrintResponse, DrawPrintRequest, DrawPrintResponse
from . import fingerprint as fp
from .fingerprint_design import MIN_COVERAGE, MIN_RIDGE_MM, FramedPrint, frame_print

# 1.0, 1.1 ... 3.0: from the whole print to its middle.
ZOOMS = tuple(round(1 + step / 10, 1) for step in range(21))
# About two ridges of a 500 dpi sensor, which has one every 7 to 12 px.
CONTRAST_WINDOW_PX = 17
# Of the clearest part of the print. A dry side of a finger is weaker.
MIN_CONTRAST_SHARE = 0.3
# In grey levels. Below it there are no ridges, only the noise of the sensor.
MIN_CONTRAST = 10.0


def _decode_base64(value: str) -> bytes:
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise invalid_request("Invalid request body: imageBase64") from exc


def _read_image(data: bytes, flags: int) -> np.ndarray | None:
    if not data:
        return None
    image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), flags)
    return image if image is not None and image.size > 0 else None


def _read_cleaned(data: bytes) -> np.ndarray:
    image = _read_image(data, cv2.IMREAD_GRAYSCALE)
    if (
        image is None
        or image.shape != (fp.BASE_SIZE, fp.BASE_SIZE)
        or np.any((image != 0) & (image != 255))
    ):
        raise invalid_request("imageBase64 is not a cleaned print")
    return image


def keep_finger(binary: np.ndarray, image: np.ndarray) -> np.ndarray:
    """What the finger has printed, without the noise and the dirt around it.

    Where a finger lies the grey values change from ridge to ridge. The older jobs look at the black
    and white image instead (`fp.keep_fingerprint_main_region`) and join what is at most 4 px apart:
    on the image of the sensor ridges can be missing then, or the noise around them can stay.
    """
    grey = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.float32)
    if grey.shape != binary.shape:
        grey = cv2.resize(grey, binary.shape[::-1], interpolation=cv2.INTER_AREA)
    window = (CONTRAST_WINDOW_PX, CONTRAST_WINDOW_PX)
    mean = cv2.boxFilter(grey, -1, window)
    contrast = np.sqrt(np.maximum(cv2.boxFilter(grey * grey, -1, window) - mean * mean, 0))
    limit = max(MIN_CONTRAST, MIN_CONTRAST_SHARE * float(np.percentile(contrast, 95)))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, window)
    areas = cv2.morphologyEx((contrast >= limit).astype(np.uint8), cv2.MORPH_OPEN, kernel)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(areas, connectivity=8)
    if count <= 1:
        return np.full_like(binary, 255)
    finger = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    return np.where(labels == finger, binary, 255).astype(np.uint8)


def clean(req: CleanPrintRequest) -> CleanPrintResponse:
    image = _read_image(_decode_base64(req.imageBase64), cv2.IMREAD_COLOR)
    if image is None:
        raise image_unreadable()
    base, _ = fp.build_base(image, main_region=lambda binary: keep_finger(binary, image))
    ok, png = cv2.imencode(".png", base)
    if not ok:
        raise RuntimeError("PNG encoding failed")
    return CleanPrintResponse(
        imageBase64=base64.b64encode(png.tobytes()).decode("ascii"),
        processorVersion=PROCESSOR_VERSION,
    )


def turn_print(base: np.ndarray, turn_deg: float) -> np.ndarray:
    """Clockwise around the middle, in the same size. Still only ridges and background."""
    if turn_deg % 360 == 0:
        return base
    middle = (fp.BASE_SIZE - 1) / 2
    matrix = cv2.getRotationMatrix2D((middle, middle), -turn_deg, 1)
    turned = cv2.warpAffine(base, matrix, base.shape[::-1], flags=cv2.INTER_LINEAR, borderValue=255)
    return np.where(turned < 128, 0, 255).astype(np.uint8)


@dataclass(frozen=True)
class FittedPrint:
    framed: FramedPrint
    zoom: float
    min_zoom: float
    max_zoom: float


def fit_frame(
    base: np.ndarray, shape: str, size_mm: float | None, zoom: float | None = None
) -> FittedPrint:
    """As much of the print as fills the frame with ridges the laser can still engrave.

    The frame and the size are fixed when the ring is ordered, before there is a print. So the print
    is enlarged from its middle until both hold. A `zoom` that is asked for moves to the nearest one
    that fits, so a turn never makes it fail.
    """
    best_coverage = 0.0
    widest = 0.0

    @cache
    def fitting(step: float) -> FramedPrint | None:
        nonlocal best_coverage, widest
        framed = frame_print(base, shape, 0.0, 0.0, step)
        if framed is None:
            return None
        best_coverage = max(best_coverage, framed.coverage)
        if framed.coverage < MIN_COVERAGE:
            return None
        widest = max(widest, framed.ridge_width_ratio)
        fits = size_mm is None or framed.ridge_width_ratio * size_mm >= MIN_RIDGE_MM
        return framed if fits else None

    # A step takes a tenth of a second: only those that are needed are drawn.
    smallest = next((step for step in ZOOMS if fitting(step)), None)
    if smallest is None:
        if size_mm is None or widest == 0:
            raise frame_coverage_too_low(best_coverage)
        raise placement_too_small(size_mm, round(MIN_RIDGE_MM / widest, 2))
    largest = next(step for step in reversed(ZOOMS) if fitting(step))
    wanted = smallest if zoom is None else min(max(zoom, smallest), largest)
    chosen = next(
        step for step in sorted(ZOOMS, key=lambda step: abs(step - wanted)) if fitting(step)
    )
    framed = fitting(chosen)
    assert framed is not None
    return FittedPrint(framed, chosen, smallest, largest)


def draw(req: DrawPrintRequest) -> DrawPrintResponse:
    base = turn_print(_read_cleaned(_decode_base64(req.imageBase64)), req.turnDeg)
    fitted = fit_frame(base, req.shape, req.sizeMm, req.zoom)
    with tempfile.TemporaryDirectory(prefix="fp-draw-") as tmp:
        svg = fp.vectorize(fitted.framed.canvas, get_settings().potrace_binary, Path(tmp))
    if req.sizeMm is not None:
        # The drawing carries its own size, as the text and the sound wave do.
        size = f'width="{req.sizeMm:g}mm" height="{req.sizeMm:g}mm"'
        svg = svg.replace("<svg ", f"<svg {size} ", 1)
    return DrawPrintResponse(
        svg=svg,
        turnDeg=req.turnDeg,
        zoom=fitted.zoom,
        minZoom=fitted.min_zoom,
        maxZoom=fitted.max_zoom,
        processorVersion=PROCESSOR_VERSION,
    )
