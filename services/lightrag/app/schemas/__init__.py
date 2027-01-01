"""Request/response models. Every success body is `Envelope[T]`, every error `ErrorEnvelope`."""

from __future__ import annotations

import re
from typing import Annotated, Any, Generic, Literal, TypeVar, get_args

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

T = TypeVar("T")

DOC_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,160}$")
CONTENT_TYPES = frozenset({"application/pdf", "text/markdown", "text/plain"})
DOCUMENT_TYPES = frozenset(
    {
        "ring_guide",
        "gemstone_guide",
        "material_guide",
        "care_guide",
        "size_guide",
        "policy",
        "general",
    }
)


class Envelope(BaseModel, Generic[T]):  # noqa: UP046 - pydantic generic model
    statusCode: int = 200
    message: str
    data: T


class ErrorEnvelope(BaseModel):
    statusCode: int
    code: str
    message: str
    path: str
    timestamp: str


def check_doc_id(value: str) -> str:
    if not DOC_ID.fullmatch(value):
        raise ValueError("docId must match [A-Za-z0-9_.:-]{1,160}")
    return value


def check_key(value: str) -> str:
    if not value or value.startswith("/") or ".." in value.split("/") or len(value) > 512:
        raise ValueError("invalid object key")
    return value


# ---------------------------------------------------------------- health
class HealthData(BaseModel):
    status: Literal["UP"] = "UP"
    index: bool
    storage: bool
    vectorStorage: str
    graphStorage: str


# ---------------------------------------------------------------- documents
class IndexDocumentRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "docId": "kd-3f2b6c1e-8a4d-4c55-9a77-0d1e2f3a4b5c-v1",
                    "sourceKey": "knowledge/documents/3f2b6c1e/v1/source.pdf",
                    "contentType": "application/pdf",
                    "title": "Hướng dẫn chọn đá quý",
                    "documentType": "gemstone_guide",
                }
            ]
        }
    )

    docId: str
    sourceKey: str
    contentType: str
    title: str = Field(min_length=1, max_length=250)
    documentType: str = "general"

    @field_validator("docId")
    @classmethod
    def _doc(cls, value: str) -> str:
        return check_doc_id(value)

    @field_validator("sourceKey")
    @classmethod
    def _key(cls, value: str) -> str:
        return check_key(value)

    @field_validator("contentType")
    @classmethod
    def _ct(cls, value: str) -> str:
        if value not in CONTENT_TYPES:
            raise ValueError("unsupported contentType")
        return value

    @field_validator("documentType")
    @classmethod
    def _dt(cls, value: str) -> str:
        if value not in DOCUMENT_TYPES:
            raise ValueError("unsupported documentType")
        return value


class DocumentStatus(BaseModel):
    docId: str
    status: Literal["PENDING", "PROCESSING", "INDEXED", "FAILED"]
    chunksCount: int | None = None
    contentLength: int | None = None
    error: str | None = None


class IndexDocumentData(DocumentStatus):
    reused: bool = False
    workspace: str


class DeleteDocumentData(BaseModel):
    docId: str
    deleted: bool


# ---------------------------------------------------------------- query
class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


# ---- need profile / analyze
IntentName = Literal[
    "recommend_ring",
    "knowledge_question",
    "price_question",
    "after_sales_issue",
    "order_status",
    "claim_status",
    "availability_check",
    "human_handoff",
    "greeting",
    "out_of_scope",
]
Topic = Literal[
    "materials",
    "gemstones",
    "ring_styles",
    "couple_rings",
    "size",
    "personalization",
    "privacy_consent",
    "digital_memory",
    "order_process",
    "payment",
    "cancellation",
    "production_time",
    "fulfillment",
    "warranty",
    "maintenance_plan",
    "returns",
    "care",
    "account",
    "store_info",
    "other",
]
Occasion = Literal["proposal", "wedding", "anniversary", "couple", "gift", "self", "other"]
Recipient = Literal["partner", "spouse", "self", "family", "friend", "other"]
Personalization = Literal["NONE", "FINGERPRINT", "SOUNDWAVE", "undecided"]
IssueType = Literal[
    "loose_stone",
    "scratch_dent",
    "tarnish",
    "wrong_size",
    "resize_wanted",
    "engraving_issue",
    "other",
]
SlotName = Literal[
    "occasion",
    "recipient",
    "budget_vnd",
    "material",
    "gemstone",
    "style",
    "quantity",
    "personalization",
    "ring_size",
    "deadline",
    "topic",
    "product_ref",
    "order_ref",
    "issue_type",
]
OptionText = Annotated[str, Field(min_length=1, max_length=80)]
TraitText = Annotated[str, Field(min_length=1, max_length=80)]


class BudgetRange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min: int | None = Field(default=None, ge=0)
    max: int | None = Field(default=None, ge=0)


class NeedProfile(BaseModel):
    """The 14 consultation slots (D-AI-09). Every key is optional; unknown keys are rejected."""

    model_config = ConfigDict(extra="forbid")

    occasion: Occasion | None = None
    recipient: Recipient | None = None
    budget_vnd: BudgetRange | None = None
    material: list[OptionText] | None = Field(default=None, max_length=50)
    gemstone: list[OptionText] | None = Field(default=None, max_length=50)
    style: list[OptionText] | None = Field(default=None, max_length=50)
    quantity: Literal[1, 2] | None = None
    personalization: Personalization | None = None
    ring_size: str | None = Field(default=None, min_length=1, max_length=40)
    deadline: str | None = Field(default=None, min_length=1, max_length=80)
    topic: Topic | None = None
    product_ref: str | None = Field(default=None, min_length=1, max_length=120)
    order_ref: str | None = Field(default=None, min_length=1, max_length=80)
    issue_type: IssueType | None = None


class AnalyzedSlots(NeedProfile):
    """Model output: all 14 keys must be present (null when not applicable)."""

    @model_validator(mode="before")
    @classmethod
    def _all_keys(cls, value: Any) -> Any:
        if isinstance(value, dict):
            missing = [name for name in get_args(SlotName) if name not in value]
            if missing:
                raise ValueError("missing slot keys: " + ", ".join(missing))
        return value


class Catalog(BaseModel):
    """ACTIVE catalog options from Commerce; they become the enums of the response schema.

    A list that is omitted (null) does not constrain that slot (the catalog has no data for it,
    for example no style tags); an empty list means nothing is offered.
    """

    model_config = ConfigDict(extra="forbid")

    materials: list[OptionText] | None = Field(default=None, max_length=50)
    gemstones: list[OptionText] | None = Field(default=None, max_length=50)
    styles: list[OptionText] | None = Field(default=None, max_length=50)


class AnalyzeRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "message": "mình muốn mua nhẫn cầu hôn tầm 10 củ",
                    "history": [],
                    "profile": {"occasion": "proposal"},
                    "catalog": {
                        "materials": ["silver_925", "gold_18k"],
                        "gemstones": ["cz", "ruby"],
                        "styles": ["minimal", "vintage"],
                    },
                    "language": "vi",
                }
            ]
        }
    )

    message: str = Field(min_length=1, max_length=2000)
    history: list[ChatTurn] = Field(default_factory=list, max_length=5)
    profile: NeedProfile | None = None
    catalog: Catalog | None = None
    language: Literal["vi", "en"] | None = None


class IntentScore(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: IntentName
    confidence: float = Field(ge=0, le=1)


class AnalysisFlags(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sensitive_data: bool
    action_request: bool
    prompt_injection: bool
    complaint: bool


class AnalysisResult(BaseModel):
    """What the model returns. Validated again here because structured outputs support only a
    subset of JSON Schema (no numeric ranges or item counts)."""

    model_config = ConfigDict(extra="forbid")

    intents: list[IntentScore] = Field(min_length=1, max_length=2)
    slots: AnalyzedSlots
    missing_slots: list[SlotName]
    clarifying_question: str | None = Field(max_length=600)
    flags: AnalysisFlags
    unmatched: list[Annotated[str, Field(max_length=200)]] = Field(max_length=20)
    # Appearance or lifestyle the customer volunteers for styling advice ("da ngăm", "ngón tay
    # ngắn", "hay làm việc tay chân"). Per turn only: the caller does not store them in the profile.
    personal_traits: list[TraitText] = Field(default_factory=list, max_length=5)
    language: Literal["vi", "en"]


class AnalyzeData(AnalysisResult):
    latencyMs: int
    model: str


class ProductCandidate(BaseModel):
    """Catalog facts chosen by the backend from the database (MF01-BR20). The model only explains
    them; it never invents prices, stock or configurations."""

    id: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=200)
    priceFrom: int | None = Field(default=None, ge=0)
    currency: str = Field(default="VND", max_length=3)
    material: str | None = Field(default=None, max_length=80)
    gemstone: str | None = Field(default=None, max_length=80)
    style: str | None = Field(default=None, max_length=80)
    url: str | None = Field(default=None, max_length=300)


class QueryRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "question": "Nhẫn bạc có bị xỉn màu không, bảo quản thế nào?",
                    "history": [{"role": "user", "content": "Tôi muốn mua nhẫn cặp"}],
                    "productCandidates": [],
                    "language": "vi",
                    "mode": "mix",
                }
            ]
        }
    )

    question: str = Field(min_length=1, max_length=2000)
    history: list[ChatTurn] = Field(default_factory=list, max_length=10)
    productCandidates: list[ProductCandidate] = Field(default_factory=list, max_length=10)
    language: Literal["vi", "en"] = "vi"
    mode: Literal["mix", "hybrid", "local", "global", "naive"] = "mix"
    needProfile: NeedProfile | None = None
    personalTraits: list[TraitText] = Field(default_factory=list, max_length=5)
    # With a catalog the answer also returns `suggestedFilters` chosen from these options, so the
    # caller can search products that match the advice (D-AI-02 phase 2).
    catalog: Catalog | None = None


class Reference(BaseModel):
    referenceId: str
    filePath: str


class SuggestedFilters(BaseModel):
    """Catalog options the knowledge recommends for this customer; always a subset of the
    request catalog (values outside it are dropped)."""

    materials: list[str] = Field(default_factory=list)
    gemstones: list[str] = Field(default_factory=list)


class QueryData(BaseModel):
    answer: str
    # The language of the answer: decided from the question, else the request's (app/core/language).
    language: Literal["vi", "en"] = "vi"
    answered: bool
    mode: str
    references: list[Reference]
    latencyMs: int
    model: str
    suggestedFilters: SuggestedFilters | None = None
