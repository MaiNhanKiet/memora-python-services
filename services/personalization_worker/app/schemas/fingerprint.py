"""Fingerprint request/response models."""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .common import OutputFile, PngOutputFile, PrefixedRequest, check_key


class FingerprintRequest(PrefixedRequest):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "sourceId": "3f2b6c1e-8a4d-4c55-9a77-0d1e2f3a4b5c",
                    "rawKey": "personalization/fingerprint/{orderId}/sessions/{sessionId}/a-1.bmp",
                    "outputPrefix": "personalization/fingerprint/{orderId}/selected/{sourceId}/",
                    "context": {
                        "orderId": "7d0a9c52-1b3e-4f6a-8c21-5e9d4b7a1f30",
                        "sessionId": "b2c4e6a8-0f1d-4a3b-9c5e-7d8f1a2b3c4d",
                        "attemptNo": 1,
                        "ringItemIds": ["c1d2e3f4-a5b6-4c7d-8e9f-0a1b2c3d4e5f"],
                    },
                }
            ]
        }
    )

    rawKey: str

    @field_validator("rawKey")
    @classmethod
    def _raw(cls, value: str) -> str:
        return check_key(value)


class FingerprintOutputs(BaseModel):
    vectorSvg: OutputFile
    alphaPng: PngOutputFile
    manifest: OutputFile


class Artwork(BaseModel):
    aspectRatio: float
    hull: list[list[float]]


class Quality(BaseModel):
    score: float
    message: str


FrameShape = Literal["NATURAL", "CIRCLE", "HEART", "SQUARE"]
VERSION_ID_PATTERN = r"^[a-z0-9-]{1,40}$"
MAX_STROKES = 50
MAX_STROKE_POINTS = 200


class EraseStroke(BaseModel):
    """One eraser stroke in normalized base-image coordinates (0..1, origin top-left)."""

    model_config = ConfigDict(extra="forbid")

    radius: float = Field(ge=0.005, le=0.1)
    points: list[list[float]] = Field(min_length=1, max_length=MAX_STROKE_POINTS)

    @field_validator("points")
    @classmethod
    def _points(cls, value: list[list[float]]) -> list[list[float]]:
        for point in value:
            if len(point) != 2 or not all(0.0 <= v <= 1.0 for v in point):
                raise ValueError("each point must be [x, y] within 0..1")
        return value


class BaseImage(BaseModel):
    key: str
    sha256: str
    sizeBytes: int
    widthPx: int
    heightPx: int


class Version(BaseModel):
    versionId: str
    shape: FrameShape
    offsetX: float
    offsetY: float
    zoom: float
    erasedRatio: float
    ridgeWidthRatio: float
    minEngraveSizeMm: float
    coverage: float


class FingerprintResponse(BaseModel):
    status: Literal["READY"] = "READY"
    processorVersion: str
    outputs: FingerprintOutputs
    artwork: Artwork
    quality: Quality
    version: Version
    base: BaseImage


class RenderCropRequest(PrefixedRequest):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "sourceId": "3f2b6c1e-8a4d-4c55-9a77-0d1e2f3a4b5c",
                    "outputPrefix": "personalization/fingerprint/{orderId}/selected/{sourceId}/",
                    "versionId": "v1",
                    "shape": "CIRCLE",
                    "offsetX": 0.05,
                    "offsetY": -0.1,
                    "zoom": 1.4,
                    "eraseStrokes": [{"radius": 0.02, "points": [[0.12, 0.2], [0.14, 0.22]]}],
                }
            ]
        }
    )

    versionId: str = Field(pattern=VERSION_ID_PATTERN)
    shape: FrameShape
    offsetX: float = Field(ge=-1, le=1)
    offsetY: float = Field(ge=-1, le=1)
    zoom: float = Field(ge=1, le=3)
    eraseStrokes: list[EraseStroke] = Field(default_factory=list, max_length=MAX_STROKES)


class SelectVersionRequest(PrefixedRequest):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "sourceId": "3f2b6c1e-8a4d-4c55-9a77-0d1e2f3a4b5c",
                    "outputPrefix": "personalization/fingerprint/{orderId}/selected/{sourceId}/",
                    "versionId": "v1",
                }
            ]
        }
    )

    versionId: str = Field(pattern=VERSION_ID_PATTERN)


class RenderCropResponse(BaseModel):
    status: Literal["READY"] = "READY"
    processorVersion: str
    outputs: FingerprintOutputs
    artwork: Artwork
    version: Version
    base: BaseImage


class SelectVersionResponse(BaseModel):
    status: Literal["READY"] = "READY"
    processorVersion: str
    outputs: FingerprintOutputs
    artwork: Artwork
    version: Version
    deleted: list[str]


# A device image is at most 180 kB and a cleaned print a few hundred.
MAX_PRINT_BASE64 = 4 * 1024 * 1024


class CleanPrintRequest(BaseModel):
    """V3: bytes in, bytes out."""

    imageBase64: str = Field(min_length=1, max_length=MAX_PRINT_BASE64)


class CleanPrintResponse(BaseModel):
    """`imageBase64`: PNG, 2048 x 2048, ridges black on white."""

    imageBase64: str
    processorVersion: str


class DrawPrintRequest(BaseModel):
    """V3: `imageBase64` is a cleaned print, as `clean` answers it."""

    imageBase64: str = Field(min_length=1, max_length=MAX_PRINT_BASE64)
    shape: FrameShape = "NATURAL"
    # Side of the drawing on the ring. Absent: the ridges are not checked against a size.
    sizeMm: float | None = Field(default=None, gt=0, le=30)
    # The print inside the frame, clockwise around its middle. The frame does not turn.
    turnDeg: float = Field(default=0, ge=-180, le=180)
    # Absent: the smallest one that fits, which shows the most of the print.
    zoom: float | None = Field(default=None, ge=1, le=3)


class DrawPrintResponse(BaseModel):
    """`zoom`: what was drawn. `minZoom`, `maxZoom`: what fits this frame, size and turn."""

    svg: str
    turnDeg: float
    zoom: float
    minZoom: float
    maxZoom: float
    processorVersion: str


class FrameShapePreset(BaseModel):
    code: FrameShape
    name: str
    description: str
    sampleSvg: str


class FingerprintPresetsResponse(BaseModel):
    defaultShape: FrameShape
    shapes: list[FrameShapePreset]


# ---------------------------------------------------------------- engraved placement
PLACEMENT_ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"


def _point(value: list[float], name: str, limit: float = 50.0) -> list[float]:
    if len(value) != 2 or not all(math.isfinite(v) and abs(v) <= limit for v in value):
        raise ValueError(f"{name} must be [x, y] in millimetres within +/-{limit:g}")
    return value


class PlacementInput(BaseModel):
    """Where the artwork sits on the engraving plate: template millimetres, x right, y up."""

    model_config = ConfigDict(extra="forbid")

    centerMm: list[float]
    sizeMm: float = Field(gt=0, le=30)
    rotationDeg: float = Field(default=0, ge=-360, le=360)

    @field_validator("centerMm")
    @classmethod
    def _center(cls, value: list[float]) -> list[float]:
        return _point(value, "centerMm")


class EngraveCircle(BaseModel):
    """A circle in template millimetres (forbidden zone or the disk cut out of a boundary)."""

    model_config = ConfigDict(extra="ignore")  # template entries carry a free-text "reason"

    type: Literal["circle"] = "circle"
    center: list[float]
    radius: float = Field(gt=0, le=50)

    @field_validator("center")
    @classmethod
    def _center(cls, value: list[float]) -> list[float]:
        return _point(value, "center")


class EngraveRect(BaseModel):
    model_config = ConfigDict(extra="ignore")

    center: list[float]
    size: list[float]
    corner_radius: float = Field(default=0, ge=0, le=50)

    @field_validator("center")
    @classmethod
    def _center(cls, value: list[float]) -> list[float]:
        return _point(value, "center")

    @field_validator("size")
    @classmethod
    def _size(cls, value: list[float]) -> list[float]:
        if len(value) != 2 or not all(math.isfinite(v) and 0 < v <= 100 for v in value):
            raise ValueError("size must be [width, height] in millimetres")
        return value


class EngraveBoundary(BaseModel):
    """`engrave_surface.boundary` of a ring template, passed verbatim (snake_case keys).

    `polygon_mm` wins when present (exact outline, e.g. SIGNET_002); otherwise `rounded_rect` uses
    center/size/corner_radius and `rounded_rect_minus_disk` uses rect minus minus_disk.
    """

    model_config = ConfigDict(extra="ignore")

    type: Literal["rounded_rect", "rounded_rect_minus_disk", "polygon"]
    center: list[float] | None = None
    size: list[float] | None = None
    corner_radius: float = Field(default=0, ge=0, le=50)
    rect: EngraveRect | None = None
    minus_disk: EngraveCircle | None = None
    polygon_mm: list[list[float]] | None = Field(default=None, min_length=3, max_length=1024)

    @model_validator(mode="after")
    def _shape(self) -> EngraveBoundary:
        if self.polygon_mm is not None:
            for p in self.polygon_mm:
                _point(p, "polygon_mm point")
            return self
        if self.type == "polygon":
            raise ValueError("polygon boundary needs polygon_mm")
        if self.type == "rounded_rect":
            EngraveRect(
                center=self.center or [], size=self.size or [], corner_radius=self.corner_radius
            )
        elif self.rect is None or self.minus_disk is None:
            raise ValueError("rounded_rect_minus_disk needs rect and minus_disk")
        return self


class EngraveArea(BaseModel):
    model_config = ConfigDict(extra="forbid")

    boundary: EngraveBoundary
    forbiddenZones: list[EngraveCircle] = Field(default_factory=list, max_length=20)


class RenderPlacementRequest(PrefixedRequest):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "sourceId": "3f2b6c1e-8a4d-4c55-9a77-0d1e2f3a4b5c",
                    "outputPrefix": "personalization/fingerprint/{orderId}/selected/{sourceId}/",
                    "versionId": "v1",
                    "placementId": "c1d2e3f4-a5b6-4c7d-8e9f-0a1b2c3d4e5f",
                    "placement": {"centerMm": [0.3, -0.3], "sizeMm": 6.0, "rotationDeg": 15},
                    "engraveArea": {
                        "boundary": {
                            "type": "rounded_rect",
                            "center": [0, 0],
                            "size": [9.0, 8.0],
                            "corner_radius": 0.9,
                        },
                        "forbiddenZones": [
                            {"type": "circle", "center": [-3.55, 2.95], "radius": 1.4}
                        ],
                    },
                }
            ]
        }
    )

    versionId: str = Field(pattern=VERSION_ID_PATTERN)
    placementId: str = Field(pattern=PLACEMENT_ID_PATTERN)
    placement: PlacementInput
    engraveArea: EngraveArea
    minEngraveSizeMm: float | None = Field(default=None, ge=0, le=30)
    scaleMinMm: float | None = Field(default=None, ge=0, le=30)


class RenderPlacementResponse(BaseModel):
    status: Literal["READY"] = "READY"
    processorVersion: str
    placementId: str
    versionId: str
    visibleInkRatio: float
    clipped: bool
    artwork: Artwork
    outputs: FingerprintOutputs
