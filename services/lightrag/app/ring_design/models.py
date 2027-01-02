"""Request, response and spec models of the ring-blank shape analysis.

The customer may only describe the SHAPE of the ring blank. Ring size, material or colour (one
material per ring), gemstones and engraved text are chosen in later steps; the analysis only
reports them as `restrictedTopics` so the caller shows a fixed notice.
"""

from __future__ import annotations

import base64
import binascii
from typing import Annotated, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..schemas import ChatTurn

Status = Literal["NEED_INFO", "READY", "OUT_OF_SCOPE"]
RestrictedTopic = Literal["RING_SIZE", "MATERIAL_COLOR", "GEMSTONE", "ENGRAVING_TEXT"]
Placement = Literal["TOP", "WRAP", "REPEAT", "OPEN_ENDS"]
Style = Literal["REALISTIC", "STYLIZED", "MINIMAL", "GEOMETRIC", "VINTAGE"]
DetailLevel = Literal["HIGH_RELIEF", "LOW_RELIEF", "OUTLINE"]
BandProfile = Literal["ROUND", "FLAT", "TAPERED", "TWISTED"]
Surface = Literal["POLISHED", "MATTE", "HAMMERED", "TEXTURED"]
BandClosure = Literal["CLOSED", "OPEN"]
SpecField = Literal[
    "subject",
    "subjectDetail",
    "placement",
    "style",
    "pose",
    "count",
    "detailLevel",
    "bandProfile",
    "openwork",
    "surface",
    "bandClosure",
    "detailAdjustments",
]
Language = Literal["vi", "en"]

# Level A: without these the prompt is never sent to Meshy.
REQUIRED_FIELDS: tuple[SpecField, ...] = ("subject", "placement", "style")
ENUM_FIELDS: dict[str, tuple[str, ...]] = {
    "placement": get_args(Placement),
    "style": get_args(Style),
    "detailLevel": get_args(DetailLevel),
    "bandProfile": get_args(BandProfile),
    "surface": get_args(Surface),
    "bandClosure": get_args(BandClosure),
}
TEXT_FIELDS = ("subject", "subjectDetail", "pose")
MAX_COUNT = 12

ShortText = Annotated[str, Field(min_length=1, max_length=120)]


class DetailAdjustment(BaseModel):
    """A size change of one PART of the blank ("mặt nhẫn rộng thêm 1.5mm"), never the ring size."""

    model_config = ConfigDict(extra="forbid")

    part: ShortText
    change: ShortText
    valueMm: float | None = Field(default=None, ge=0, le=30)


class RingSpec(BaseModel):
    """Shape of the ring blank collected so far. Every field is optional."""

    model_config = ConfigDict(extra="forbid")

    subject: ShortText | None = None
    subjectDetail: ShortText | None = None
    placement: Placement | None = None
    style: Style | None = None
    pose: ShortText | None = None
    count: int | None = Field(default=None, ge=1, le=MAX_COUNT)
    detailLevel: DetailLevel | None = None
    bandProfile: BandProfile | None = None
    openwork: bool | None = None
    surface: Surface | None = None
    bandClosure: BandClosure | None = None
    detailAdjustments: list[DetailAdjustment] = Field(default_factory=list, max_length=10)
    extraDetails: list[ShortText] = Field(default_factory=list, max_length=10)


class Answer(BaseModel):
    """One option the customer picked from a suggested question."""

    model_config = ConfigDict(extra="forbid")

    field: SpecField
    value: str = Field(min_length=1, max_length=120)
    label: str | None = Field(default=None, max_length=120)

    @model_validator(mode="after")
    def _value_fits_field(self) -> Answer:
        allowed = ENUM_FIELDS.get(self.field)
        if allowed is not None and self.value not in allowed:
            raise ValueError(f"value for {self.field} must be one of " + ", ".join(allowed))
        if self.field == "count" and not (
            self.value.isdigit() and 1 <= int(self.value) <= MAX_COUNT
        ):
            raise ValueError(f"value for count must be an integer 1..{MAX_COUNT}")
        if self.field == "openwork" and self.value not in ("true", "false"):
            raise ValueError("value for openwork must be true or false")
        return self


ImageMediaType = Literal["image/jpeg", "image/png"]
# MOTIF: the thing in it becomes the motif of the ring (and the generation's reference);
# REFERENCE: ideas for the design only. The customer picks it (decision 2027-01-01).
PictureRole = Literal["MOTIF", "REFERENCE"]
# Why a picture gives nothing for the shape; the caller keeps it and marks it (decision 2027-01-01).
UnusableReason = Literal["TEXT_OR_DOCUMENT", "UNCLEAR", "NO_SHAPE"]
MAX_IMAGES = 3
# 5 MB of file per picture is about 6.7 MB of base64 (Claude takes up to 10 MB per image).
MAX_IMAGE_BASE64 = 7 * 1024 * 1024
_IMAGE_SIGNATURES: dict[str, bytes] = {
    "image/jpeg": b"\xff\xd8\xff",
    "image/png": b"\x89PNG\r\n\x1a\n",
}


class RingImage(BaseModel):
    """A picture of the customer, sent again on every turn while the talk has it."""

    model_config = ConfigDict(extra="forbid")

    role: PictureRole = "REFERENCE"
    mediaType: ImageMediaType
    data: str = Field(min_length=16, max_length=MAX_IMAGE_BASE64, description="Base64, no prefix.")

    @model_validator(mode="after")
    def _is_that_picture(self) -> RingImage:
        # All of it: Claude answers a broken picture with a 400 that would look like an outage.
        try:
            decoded = base64.b64decode(self.data, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("image.data must be base64") from exc
        if not decoded.startswith(_IMAGE_SIGNATURES[self.mediaType]):
            raise ValueError(f"image.data is not a {self.mediaType} file")
        return self


class RingDesignRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {"message": "Tôi muốn nhẫn hình con cá màu cam", "language": "vi"},
                {
                    "answers": [{"field": "subjectDetail", "value": "cá koi", "label": "Cá koi"}],
                    "history": [
                        {"role": "user", "content": "Tôi muốn nhẫn hình con cá"},
                        {"role": "assistant", "content": "Bạn muốn nhẫn là loài cá nào?"},
                    ],
                    "spec": {"subject": "con cá"},
                    "language": "vi",
                },
            ]
        },
    )

    message: str | None = Field(default=None, min_length=1, max_length=1000)
    answers: list[Answer] = Field(default_factory=list, max_length=4)
    history: list[ChatTurn] = Field(default_factory=list, max_length=12)
    spec: RingSpec | None = None
    # The language of the turn before (or the app's default): kept when the message does not tell.
    language: Language = "vi"
    images: list[RingImage] = Field(default_factory=list, max_length=MAX_IMAGES)

    @model_validator(mode="after")
    def _has_input(self) -> RingDesignRequest:
        if self.message is None and not self.answers and not self.images:
            raise ValueError("message, answers or images is required")
        return self


class QuestionOption(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1, max_length=80)
    value: str = Field(min_length=1, max_length=120)


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: SpecField
    text: str = Field(min_length=1, max_length=300)
    options: list[QuestionOption] = Field(default_factory=list, max_length=5)
    allowCustom: bool = True


class UnusablePicture(BaseModel):
    model_config = ConfigDict(extra="forbid")

    picture: int = Field(ge=1, le=10, description="1-based, in the order of `images`.")
    reason: UnusableReason


class RingDesignFlags(BaseModel):
    model_config = ConfigDict(extra="forbid")

    promptInjection: bool


class ModelOutput(BaseModel):
    """What the model returns (validated again: structured outputs skip ranges and counts)."""

    model_config = ConfigDict(extra="forbid")

    status: Status
    restrictedTopics: list[RestrictedTopic] = Field(max_length=4)
    multiMaterial: bool
    spec: RingSpec
    missingFields: list[SpecField] = Field(max_length=12)
    questions: list[Question] = Field(max_length=4)
    summary: str | None = Field(max_length=800)
    # A longer description is still usable: compose.meshy_prompt cuts it on a word.
    meshyPrompt: str | None = Field(max_length=2000)
    unusablePictures: list[UnusablePicture] = Field(max_length=10)
    copyRequested: bool
    copyChanges: str | None = Field(max_length=600)
    copyPictures: list[int] = Field(max_length=10)
    flags: RingDesignFlags
    language: Language


class RingDesignData(BaseModel):
    status: Status
    restrictedTopics: list[RestrictedTopic]
    multiMaterial: bool
    notice: str | None
    questions: list[Question]
    reply: str
    spec: RingSpec
    missingFields: list[SpecField]
    summary: str | None
    meshyPrompt: str | None
    # The shape description alone (meshyPrompt without the fixed constraints), for callers that
    # build their own prompt tail (material, proportions), such as the 3D design studio.
    shapePrompt: str | None
    # Pictures that give nothing for the shape; `reply` already says so.
    unusablePictures: list[UnusablePicture]
    # The customer wants the ring made like the pictures ("làm giống ảnh"); only with pictures.
    # The caller puts its "copy the picture" action first.
    copyRequested: bool
    # With copyRequested: what the customer wants changed on the pictured ring, in English shape
    # words ("add a stylized dragon head on the top of the band"); the caller adds it to its
    # "recreate the pictured ring" prompt. Null when nothing changes.
    copyChanges: str | None
    # With copyRequested: the numbers (1-based, in `images`) of the REFERENCE pictures to copy,
    # e.g. only 2 after the customer picked "Giống ảnh 2"; [] means all of them.
    copyPictures: list[int]
    flags: RingDesignFlags
    language: Language
    latencyMs: int
    model: str
