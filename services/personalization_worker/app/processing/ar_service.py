"""`/v1/ar/check` and `/v1/ar/target`: storage around the AR scannability checker (ar_check.py).

- check: reads an artwork under `outputPrefix`, runs the checker, stores the report at
  `{outputPrefix}ar-check/{sha256[:16]}-{checkerVersion}[-sweep-{width}mm].json`; the same artwork
  with the same options is answered from that report (`reused: true`).
- target: the AR target of one ring item under `personalization/ar/{orderId}/{ringItemId}/`:
  `target.png` (the exact reference image the scanner matches: grayscale, dark ink on white,
  cropped to the ink) and `target.json` (what it is, its physical size, and its AR check).
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, datetime
from typing import Any

import cv2

from ..core.errors import artwork_empty, image_unreadable
from ..core.version import PROCESSOR_VERSION
from ..schemas import (
    ArCheckOutputs,
    ArCheckRequest,
    ArCheckResponse,
    ArCheckSummary,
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
