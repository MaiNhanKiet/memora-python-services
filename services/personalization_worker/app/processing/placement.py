"""Engraved fingerprint: an accepted artwork version placed on the plate, cut to the engraving area.

Placement is free (size, position, rotation); whatever falls outside the template boundary or on a
forbidden zone (stone seats) is removed, so the files below are exactly what gets engraved and what
the AR scanner should look for. Layout under `outputPrefix`:
`placements/{placementId}/engraved.svg` + `engraved_alpha.png`, recorded in `manifest.json`
under `placements`.

Ported from the AR lab (MEMORA-AR-Test/ar-prototype/order_lab.py: engrave_region, engrave_artwork).
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from ..core.config import get_settings
from ..core.errors import (
    image_unreadable,
    placement_mostly_outside,
    placement_too_small,
    version_not_found,
)
from ..core.version import PROCESSOR_VERSION
from ..schemas import (
    Artwork,
    EngraveArea,
    FingerprintOutputs,
    OutputFile,
    PngOutputFile,
    RenderPlacementRequest,
    RenderPlacementResponse,
)
from ..storage import s3 as storage
from . import fingerprint as fp
from .fingerprint_design import MIN_ENGRAVE_SIZE_MM

logger = logging.getLogger("personalization.placement")

MM_PER_PX = 0.01  # raster of the engraving area
MIN_VISIBLE_INK = 0.10
CORNER_STEPS = 10


def _rounded_rect(
    center: list[float], size: list[float], radius: float
) -> list[tuple[float, float]]:
    cx, cy = center
    hw, hh = size[0] / 2, size[1] / 2
    r = min(radius, hw, hh)
    pts: list[tuple[float, float]] = []
    for sx, sy, a0 in ((1, 1, 0), (-1, 1, 90), (-1, -1, 180), (1, -1, 270)):
        ox, oy = cx + sx * (hw - r), cy + sy * (hh - r)
        for k in range(CORNER_STEPS + 1):
            ang = math.radians(a0 + 90 * k / CORNER_STEPS)
            pts.append((ox + r * math.cos(ang), oy + r * math.sin(ang)))
    return pts


def area_mask(area: EngraveArea) -> tuple[np.ndarray, float, float]:
    """Raster (255 = may engrave) of the boundary minus the stones, with its top-left in mm."""
    b = area.boundary
    holes = list(area.forbiddenZones)
    if b.polygon_mm is not None:
        poly = [(p[0], p[1]) for p in b.polygon_mm]
    elif b.type == "rounded_rect":
        poly = _rounded_rect(b.center or [0, 0], b.size or [0, 0], b.corner_radius)
    else:  # rounded_rect_minus_disk
        assert b.rect is not None and b.minus_disk is not None
        poly = _rounded_rect(b.rect.center, b.rect.size, b.rect.corner_radius)
        holes.append(b.minus_disk)
    xs, ys = [p[0] for p in poly], [p[1] for p in poly]
    x0, y1 = min(xs), max(ys)
    w = math.ceil((max(xs) - x0) / MM_PER_PX) + 2
    h = math.ceil((y1 - min(ys)) / MM_PER_PX) + 2
    mask = np.zeros((h, w), dtype=np.uint8)

    def px(x: float, y: float) -> tuple[float, float]:
        return (x - x0) / MM_PER_PX, (y1 - y) / MM_PER_PX

    cv2.fillPoly(mask, [np.int32(np.round([px(x, y) for x, y in poly]))], 255)
    for z in holes:
        cx, cy = px(z.center[0], z.center[1])
        cv2.circle(mask, (round(cx), round(cy)), round(z.radius / MM_PER_PX), 0, -1)
    return mask, x0, y1


def inside_mask(
    n: int, center: list[float], size: float, rotation_deg: float, area: EngraveArea
) -> np.ndarray:
    """For an n x n artwork placed on the plate: True where its pixel lands in the engraving area.

    Artwork pixel (u, v) in 0..1 (origin top-left) sits at dx = (u - .5) * size,
    dy = (.5 - v) * size,
    rotated counter-clockwise by rotation_deg, then moved to center (template mm, y up).
    """
    mask, x0, y1 = area_mask(area)
    coords = (np.arange(n, dtype=np.float32) + 0.5) / n
    u, v = np.meshgrid(coords, coords)
    r = math.radians(rotation_deg)
    dx, dy = (u - 0.5) * size, (0.5 - v) * size
    x = center[0] + dx * math.cos(r) - dy * math.sin(r)
    y = center[1] + dx * math.sin(r) + dy * math.cos(r)
    inside = cv2.remap(
        mask,
        ((x - x0) / MM_PER_PX).astype(np.float32),
        ((y1 - y) / MM_PER_PX).astype(np.float32),
        cv2.INTER_NEAREST,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=0,
    )
    return inside > 0


def _file(obj: storage.StoredObject) -> dict[str, Any]:
    return {
        "key": obj.key,
        "sha256": obj.sha256,
        "sizeBytes": obj.sizeBytes,
        "contentType": obj.contentType,
    }


def placement_keys(prefix: str, placement_id: str) -> tuple[str, str]:
    base = f"{prefix}placements/{placement_id}/"
    return base + "engraved.svg", base + "engraved_alpha.png"


def _load_manifest(key: str) -> dict[str, Any]:
    raw = storage.get_object(key)
    try:
        doc = json.loads(raw)
    except ValueError:
        return {}
    return doc if isinstance(doc, dict) else {}


def render_placement(req: RenderPlacementRequest) -> RenderPlacementResponse:
    logger.info("fingerprint render-placement", extra={"ctx": {"sourceId": req.sourceId}})
    manifest_key = req.outputPrefix + "manifest.json"
    doc = _load_manifest(manifest_key)
    versions = doc.get("versions") if isinstance(doc.get("versions"), dict) else {}
    entry = versions.get(req.versionId)
    png_key = ((entry or {}).get("alphaPng") or {}).get("key") if isinstance(entry, dict) else None
    if not png_key or not storage.object_exists(png_key):
        raise version_not_found(req.versionId)

    pl = req.placement
    floor = max(
        req.minEngraveSizeMm
        if req.minEngraveSizeMm is not None
        else float(entry.get("minEngraveSizeMm") or MIN_ENGRAVE_SIZE_MM),
        req.scaleMinMm or 0.0,
    )
    if pl.sizeMm < floor - 1e-9:
        raise placement_too_small(pl.sizeMm, floor)

    art = cv2.imdecode(
        np.frombuffer(storage.get_object(png_key), dtype=np.uint8), cv2.IMREAD_UNCHANGED
    )
    if art is None or art.ndim != 3 or art.shape[2] != 4 or art.shape[0] != art.shape[1]:
        raise image_unreadable()
    ink = art[:, :, 3] >= 128
    inside = inside_mask(art.shape[0], pl.centerMm, pl.sizeMm, pl.rotationDeg, req.engraveArea)
    total = int(ink.sum())
    kept = ink & inside
    ratio = float(kept.sum()) / total if total else 0.0
    if ratio < MIN_VISIBLE_INK:
        raise placement_mostly_outside(ratio)
    engraved = np.where(kept, 0, 255).astype(np.uint8)  # ridges 0, background 255 (like versions)

    with tempfile.TemporaryDirectory(prefix="fp-place-") as tmp:
        svg = fp.vectorize(engraved, get_settings().potrace_binary, Path(tmp))
    svg_key, out_png_key = placement_keys(req.outputPrefix, req.placementId)
    svg_obj = storage.put_object(svg_key, svg.encode("utf-8"), "image/svg+xml")
    png_obj = storage.put_object(out_png_key, fp.alpha_png(engraved), "image/png")
    hull = fp.compute_hull(engraved)
    area_json = json.dumps(req.engraveArea.model_dump(mode="json"), sort_keys=True).encode()
    record = {
        "versionId": req.versionId,
        "placement": pl.model_dump(mode="json"),
        "engraveAreaSha256": hashlib.sha256(area_json).hexdigest(),
        "visibleInkRatio": round(ratio, 4),
        "clipped": ratio < 0.9995,
        "hull": hull,
        "vectorSvg": _file(svg_obj),
        "alphaPng": {**_file(png_obj), "widthPx": engraved.shape[1], "heightPx": engraved.shape[0]},
        "createdAt": datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
    }
    placements = doc.get("placements") if isinstance(doc.get("placements"), dict) else {}
    placements[req.placementId] = record
    doc["placements"] = placements
    if req.context is not None:
        doc["context"] = req.context.model_dump(exclude_none=True)
    manifest = storage.put_object(
        manifest_key, json.dumps(doc, indent=2).encode("utf-8"), "application/json"
    )
    return RenderPlacementResponse(
        processorVersion=PROCESSOR_VERSION,
        placementId=req.placementId,
        versionId=req.versionId,
        visibleInkRatio=record["visibleInkRatio"],
        clipped=record["clipped"],
        artwork=Artwork(aspectRatio=1.0, hull=hull),
        outputs=FingerprintOutputs(
            vectorSvg=OutputFile(**_file(svg_obj)),
            alphaPng=PngOutputFile(**record["alphaPng"]),
            manifest=OutputFile(**_file(manifest)),
        ),
    )
