"""AR scannability check and AR target models."""

from __future__ import annotations

import math
import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .common import OutputFile, PngOutputFile, PrefixedRequest, RequestContext, check_key

Verdict = Literal["TOT", "DAT", "YEU", "KHONG_QUET_DUOC"]


def _size_mm(value: list[float] | None) -> list[float] | None:
    if value is not None and (
        len(value) != 2 or not all(math.isfinite(v) and 0 < v <= 50 for v in value)
    ):
        raise ValueError("artworkSizeMm must be [width, height] in millimetres (0 < v <= 50)")
    return value


class ArCheckRequest(PrefixedRequest):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "sourceId": "3f2b6c1e-8a4d-4c55-9a77-0d1e2f3a4b5c",
                    "outputPrefix": "personalization/soundwave/{orderId}/selected/{sourceId}/",
                    "artworkKey": "personalization/soundwave/{orderId}/selected/{sourceId}/"
                    "wavecode-classic_alpha.png",
                    "artworkSizeMm": [8.5, 2.0],
                    "includeSizeSweep": False,
                }
            ]
        }
    )

    artworkKey: str
    artworkSizeMm: list[float] | None = None
    includeSizeSweep: bool = False

    @field_validator("artworkKey")
    @classmethod
    def _key(cls, value: str) -> str:
        return check_key(value)

    @field_validator("artworkSizeMm")
    @classmethod
    def _size(cls, value: list[float] | None) -> list[float] | None:
        return _size_mm(value)

    @model_validator(mode="after")
    def _under_prefix(self) -> ArCheckRequest:
        if not self.artworkKey.startswith(self.outputPrefix):
            raise ValueError("artworkKey must be under outputPrefix")
        return self


class ArCase(BaseModel):
    code: str
    name: str
    matched: bool
    inliers: int
    correlation: float | None = None


class ArSweepRow(BaseModel):
    widthPx: int
    passed: int
    total: int


class ArtworkRef(BaseModel):
    key: str
    sha256: str


class ArCheckOutputs(BaseModel):
    report: OutputFile


class ArCheckResponse(BaseModel):
    status: Literal["READY"] = "READY"
    processorVersion: str
    checkerVersion: str
    verdict: Verdict
    label: str
    passed: int
    total: int
    features: int
    inkRatio: float
    cases: list[ArCase]
    sizeSweep: list[ArSweepRow] | None = None
    minWidthPx: int | None = None
    minPxPerMm: float | None = None
    artwork: ArtworkRef
    outputs: ArCheckOutputs
    reused: bool = False


class ArCheckSummary(BaseModel):
    verdict: Verdict
    label: str
    passed: int
    total: int
    features: int


class ArTargetRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "orderId": "7d0a9c52-1b3e-4f6a-8c21-5e9d4b7a1f30",
                    "ringItemId": "c1d2e3f4-a5b6-4c7d-8e9f-0a1b2c3d4e5f",
                    "kind": "FINGERPRINT",
                    "templateCode": "SIGNET_001_FP",
                    "artworkKey": "personalization/fingerprint/{orderId}/selected/{sourceId}/"
                    "placements/{placementId}/engraved_alpha.png",
                    "artworkSizeMm": [6.0, 6.0],
                    "sourceId": "3f2b6c1e-8a4d-4c55-9a77-0d1e2f3a4b5c",
                }
            ]
        }
    )

    orderId: str
    ringItemId: str
    kind: Literal["FINGERPRINT", "SOUNDWAVE"]
    templateCode: str = Field(pattern=r"^[A-Z0-9_]{1,40}$")
    artworkKey: str
    artworkSizeMm: list[float]
    sourceId: str | None = None
    context: RequestContext | None = None

    @field_validator("orderId", "ringItemId", "sourceId")
    @classmethod
    def _uuid(cls, value: str | None) -> str | None:
        if value is not None:
            uuid.UUID(value)
        return value

    @field_validator("artworkKey")
    @classmethod
    def _key(cls, value: str) -> str:
        return check_key(value)

    @field_validator("artworkSizeMm")
    @classmethod
    def _size(cls, value: list[float]) -> list[float]:
        return _size_mm(value)  # type: ignore[return-value]


class ArTargetOutputs(BaseModel):
    targetPng: PngOutputFile
    targetJson: OutputFile


class ArTargetResponse(BaseModel):
    status: Literal["READY"] = "READY"
    processorVersion: str
    checkerVersion: str
    targetPrefix: str
    referenceSizeMm: list[float]
    arCheck: ArCheckSummary
    outputs: ArTargetOutputs


SCAN_MAX_TARGETS = 200
SCAN_FRAME_MAX_BASE64 = 4 * 1024 * 1024  # ~3 MB of JPEG/PNG bytes


class ArScanTarget(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    key: str

    @field_validator("key")
    @classmethod
    def _key(cls, value: str) -> str:
        return check_key(value)


class ArScanRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "frameBase64": "/9j/4AAQSkZJRgABAQ...",
                    "targets": [
                        {
                            "id": "5c1f0e7a-3b2d-4e8f-9a6b-1c2d3e4f5a6b",
                            "key": "personalization/ar/{orderId}/{ringItemId}/target.png",
                        }
                    ],
                }
            ]
        }
    )

    frameBase64: str = Field(min_length=16, max_length=SCAN_FRAME_MAX_BASE64)
    targets: list[ArScanTarget] = Field(min_length=1, max_length=SCAN_MAX_TARGETS)


class ArScanResponse(BaseModel):
    status: Literal["READY"] = "READY"
    checkerVersion: str
    matched: bool
    targetId: str | None = None
    confidence: float | None = None
    inliers: int | None = None
    correlation: float | None = None
    quad: list[list[float]] | None = None  # 4 corners [x, y] in the frame's own pixels
    frameWidth: int
    frameHeight: int
    skipped: list[str] = []
