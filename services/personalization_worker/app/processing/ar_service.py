"""`/v1/ar/check` and `/v1/ar/target`: storage around the AR scannability checker (ar_check.py).

- check: reads an artwork under `outputPrefix`, runs the checker, stores the report at
  `{outputPrefix}ar-check/{sha256[:16]}-{checkerVersion}[-sweep-{width}mm].json`; the same artwork
  with the same options is answered from that report (`reused: true`).
- target: the AR target of one ring item under `personalization/ar/{orderId}/{ringItemId}/`:
  `target.png` (the exact reference image the scanner matches: grayscale, dark ink on white,
  cropped to the ink) and `target.json` (what it is, its physical size, and its AR check).
- scan: one camera frame against a list of reference images (AR targets or design artworks);
  answers which one it shows. The frame is only held in memory: never stored nor logged.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import threading
import time
from collections import OrderedDict
from datetime import UTC, datetime
from typing import Any

import cv2
import numpy as np

from ..core.errors import (
    WorkerError,
    artwork_empty,
    frame_too_large,
    image_unreadable,
    invalid_request,
)
from ..core.version import PROCESSOR_VERSION
from ..schemas import (
    ArCheckOutputs,
    ArCheckRequest,
    ArCheckResponse,
    ArCheckSummary,
    ArScanRequest,
    ArScanResponse,
    ArTargetOutputs,
    ArTargetRequest,
    ArTargetResponse,
    ArtworkRef,
    OutputFile,
    PngOutputFile,
)
from ..storage import s3 as storage
from . import ar_check

logger = logging.getLogger("personalization.ar")

TARGET_SCHEME = "MEMORA_AR_TARGET_v1"


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _file(obj: storage.StoredObject) -> dict[str, Any]:
    return {
        "key": obj.key,
        "sha256": obj.sha256,
        "sizeBytes": obj.sizeBytes,
        "contentType": obj.contentType,
    }


def report_key(prefix: str, artwork_sha: str, sweep: bool, width_mm: float | None) -> str:
    suffix = f"-sweep-{width_mm:g}mm" if sweep and width_mm else ("-sweep" if sweep else "")
    return f"{prefix}ar-check/{artwork_sha[:16]}-{ar_check.CHECKER_VERSION}{suffix}.json"


def check(req: ArCheckRequest) -> ArCheckResponse:
    data = storage.get_object(req.artworkKey)
    sha = hashlib.sha256(data).hexdigest()
    width_mm = req.artworkSizeMm[0] if req.artworkSizeMm else None
    key = report_key(req.outputPrefix, sha, req.includeSizeSweep, width_mm)
    previous = storage.get_object_optional(key)
    if previous:
        try:
            doc = json.loads(previous)
            if (
                doc.get("checkerVersion") == ar_check.CHECKER_VERSION
                and doc.get("artwork", {}).get("sha256") == sha
            ):
                return ArCheckResponse(
                    **{
                        k: v
                        for k, v in doc.items()
                        if k in ArCheckResponse.model_fields and k != "outputs"
                    },
                    outputs=ArCheckOutputs(
                        report=OutputFile(
                            key=key,
                            sha256=hashlib.sha256(previous).hexdigest(),
                            sizeBytes=len(previous),
                            contentType="application/json",
                        )
                    ),
                    reused=True,
                )
        except (ValueError, TypeError):
            pass  # unreadable report: compute it again
    gray = ar_check.artwork_gray(data)
    if gray is None:
        raise image_unreadable()
    result = ar_check.evaluate(gray, size_sweep=req.includeSizeSweep, artwork_width_mm=width_mm)
    doc = {
        **result,
        "status": "READY",
        "processorVersion": PROCESSOR_VERSION,
        "artwork": {"key": req.artworkKey, "sha256": sha},
        "artworkSizeMm": req.artworkSizeMm,
        "createdAt": _now(),
    }
    if req.context is not None:
        doc["context"] = req.context.model_dump(exclude_none=True)
    report = storage.put_object(
        key, json.dumps(doc, indent=2, ensure_ascii=False).encode("utf-8"), "application/json"
    )
    logger.info(
        "ar check",
        extra={
            "ctx": {
                "sourceId": req.sourceId,
                "verdict": result["verdict"],
                "passed": result["passed"],
            }
        },
    )
    return ArCheckResponse(
        processorVersion=PROCESSOR_VERSION,
        artwork=ArtworkRef(key=req.artworkKey, sha256=sha),
        outputs=ArCheckOutputs(report=OutputFile(**_file(report))),
        reused=False,
        **{k: result[k] for k in result if k in ArCheckResponse.model_fields},
    )


def target_prefix(order_id: str, ring_item_id: str) -> str:
    return f"personalization/ar/{order_id}/{ring_item_id}/"


def build_target(req: ArTargetRequest) -> ArTargetResponse:
    data = storage.get_object(req.artworkKey)
    gray = ar_check.artwork_gray(data)
    if gray is None:
        raise image_unreadable()
    reference = ar_check.prepare_reference(gray, ar_check.Matcher())
    if reference is None:
        raise artwork_empty()
    result = ar_check.evaluate(gray)
    ok, buf = cv2.imencode(".png", reference.image)
    if not ok:
        raise RuntimeError("PNG encoding failed")
    prefix = target_prefix(req.orderId, req.ringItemId)
    png = storage.put_object(prefix + "target.png", buf.tobytes(), "image/png")
    # Physical size of the cropped reference (the scanner sees the crop, not the whole canvas).
    scale_w = req.artworkSizeMm[0] / gray.shape[1]
    scale_h = req.artworkSizeMm[1] / gray.shape[0]
    ref_mm = [round(reference.width * scale_w, 3), round(reference.height * scale_h, 3)]
    summary = {k: result[k] for k in ("verdict", "label", "passed", "total", "features")}
    doc = {
        "scheme": TARGET_SCHEME,
        "kind": req.kind,
        "templateCode": req.templateCode,
        "orderId": req.orderId,
        "ringItemId": req.ringItemId,
        "sourceId": req.sourceId,
        "artwork": {"key": req.artworkKey, "sha256": hashlib.sha256(data).hexdigest()},
        "artworkSizeMm": req.artworkSizeMm,
        "reference": {
            "key": png.key,
            "sha256": png.sha256,
            "widthPx": reference.width,
            "heightPx": reference.height,
            "sizeMm": ref_mm,
            "ink": "dark-on-white",
        },
        "checkerVersion": ar_check.CHECKER_VERSION,
        "arCheck": summary,
        "processorVersion": PROCESSOR_VERSION,
        "createdAt": _now(),
    }
    if req.context is not None:
        doc["context"] = req.context.model_dump(exclude_none=True)
    target = storage.put_object(
        prefix + "target.json",
        json.dumps(doc, indent=2, ensure_ascii=False).encode("utf-8"),
        "application/json",
    )
    logger.info(
        "ar target", extra={"ctx": {"ringItemId": req.ringItemId, "verdict": result["verdict"]}}
    )
    return ArTargetResponse(
        processorVersion=PROCESSOR_VERSION,
        checkerVersion=ar_check.CHECKER_VERSION,
        targetPrefix=prefix,
        referenceSizeMm=ref_mm,
        arCheck=ArCheckSummary(**summary),
        outputs=ArTargetOutputs(
            targetPng=PngOutputFile(
                **_file(png), widthPx=reference.width, heightPx=reference.height
            ),
            targetJson=OutputFile(**_file(target)),
        ),
    )


# ---------------------------------------------------------------- scan
SCAN_FRAME_MAX_BYTES = 3 * 1024 * 1024
SCAN_FRAME_MAX_SIDE = 4096
REFERENCE_CACHE_SIZE = 256
REFERENCE_CACHE_TTL_S = 600.0

_cache_lock = threading.Lock()
_reference_cache: OrderedDict[str, tuple[float, ar_check.Reference | None]] = OrderedDict()


def _cached_reference(key: str, m: ar_check.Matcher) -> ar_check.Reference | None:
    """The prepared reference of one stored image (None: unreadable or no ink); LRU with a TTL so
    a re-planned target is picked up. Missing objects raise and are not cached."""
    now = time.monotonic()
    with _cache_lock:
        hit = _reference_cache.get(key)
        if hit is not None and now - hit[0] < REFERENCE_CACHE_TTL_S:
            _reference_cache.move_to_end(key)
            return hit[1]
    gray = ar_check.artwork_gray(storage.get_object(key))
    reference = ar_check.prepare_reference(gray, m) if gray is not None else None
    if reference is not None and not reference.variants:
        reference = None
    with _cache_lock:
        _reference_cache[key] = (now, reference)
        _reference_cache.move_to_end(key)
        while len(_reference_cache) > REFERENCE_CACHE_SIZE:
            _reference_cache.popitem(last=False)
    return reference


def clear_reference_cache() -> None:
    with _cache_lock:
        _reference_cache.clear()


def _frame_gray(frame_base64: str) -> tuple[np.ndarray, int, int]:
    try:
        data = base64.b64decode(frame_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise invalid_request("frameBase64 is not valid base64") from exc
    if len(data) > SCAN_FRAME_MAX_BYTES:
        raise frame_too_large("The frame is larger than 3 MB.")
    gray = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    if gray is None or gray.size == 0:
        raise image_unreadable()
    h, w = gray.shape
    if max(h, w) > SCAN_FRAME_MAX_SIDE:
        raise frame_too_large(f"The frame is larger than {SCAN_FRAME_MAX_SIDE} px on a side.")
    return gray, w, h


def scan(req: ArScanRequest) -> ArScanResponse:
    gray, width, height = _frame_gray(req.frameBase64)
    scale = min(1.0, ar_check.FRAME_MAX / max(width, height))
    if scale < 1.0:
        gray = cv2.resize(
            gray, (round(width * scale), round(height * scale)), interpolation=cv2.INTER_AREA
        )
    m = ar_check.Matcher()
    skipped: list[str] = []
    references: list[tuple[str, ar_check.Reference]] = []
    for target in req.targets:
        try:
            reference = _cached_reference(target.key, m)
        except WorkerError as exc:
            if exc.failure_code != "OBJECT_NOT_FOUND":
                raise
            reference = None
        if reference is None:
            skipped.append(target.id)
        else:
            references.append((target.id, reference))
    best: tuple[str, dict[str, Any]] | None = None
    features = ar_check.frame_features(gray, m)
    if features is not None:
        for target_id, reference in references:
            hit = ar_check.locate(gray, reference, m, features)
            if hit is not None and (best is None or hit["confidence"] > best[1]["confidence"]):
                best = (target_id, hit)
    if best is None:
        return ArScanResponse(
            checkerVersion=ar_check.CHECKER_VERSION,
            matched=False,
            frameWidth=width,
            frameHeight=height,
            skipped=skipped,
        )
    target_id, hit = best
    quad = [[round(float(x) / scale, 1), round(float(y) / scale, 1)] for x, y in hit["quad"]]
    return ArScanResponse(
        checkerVersion=ar_check.CHECKER_VERSION,
        matched=True,
        targetId=target_id,
        confidence=hit["confidence"],
        inliers=hit["inliers"],
        correlation=hit["correlation"],
        quad=quad,
        frameWidth=width,
        frameHeight=height,
        skipped=skipped,
    )
