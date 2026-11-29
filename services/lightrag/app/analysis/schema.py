"""Response JSON Schema sent to the model, built per request.

Structured outputs support only a subset of JSON Schema, so numeric ranges and item counts are
left out here and enforced afterwards by the Pydantic models (`AnalysisResult`).
"""

from __future__ import annotations

from typing import Any, get_args

from ..schemas import (
    AnalysisResult,
    Catalog,
    IntentName,
    IssueType,
    Occasion,
    Personalization,
    Recipient,
    SlotName,
    Topic,
)

NONE_GEMSTONE = "none"


def _nullable_enum(values: tuple[Any, ...]) -> dict[str, Any]:
    # Claude structured outputs reject `type: [<kind>, "null"]` combined with `enum`
    # ("Enum value ... does not match declared type"); a nullable enum must be an anyOf.
    kind = "integer" if all(isinstance(v, int) for v in values) else "string"
    return {"anyOf": [{"type": kind, "enum": list(values)}, {"type": "null"}]}


def _list_of(options: list[str] | None) -> dict[str, Any]:
    """Free lowercase strings without a catalog; a closed enum with one.

    Never nullable on the wire (`[]` = unknown): Claude allows at most 16 union-typed (nullable)
    parameters per schema. `normalize_wire` turns `[]` back into null.
    """
    if not options:
        # No catalog: free strings. Empty catalog list: anything returned moves to `unmatched`.
        return {"type": "array", "items": {"type": "string"}}
    return {"type": "array", "items": {"type": "string", "enum": options}}


# Wire budget: always an object, 0 = unknown bound (keeps the union count under Claude's limit).
_BUDGET_WIRE: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["min", "max"],
    "properties": {"min": {"type": "integer"}, "max": {"type": "integer"}},
}


def normalize_wire(data: Any) -> Any:
    """Model output -> API shape: `[]` lists and 0 budget bounds become null."""
    if not isinstance(data, dict) or not isinstance(data.get("slots"), dict):
        return data
    slots = dict(data["slots"])
    for name in ("material", "gemstone", "style"):
        if slots.get(name) == []:
            slots[name] = None
    budget = slots.get("budget_vnd")
    if isinstance(budget, dict):
        low = budget.get("min") or None
        high = budget.get("max") or None
        slots["budget_vnd"] = None if low is None and high is None else {"min": low, "max": high}
    return {**data, "slots": slots}


def build_schema(catalog: Catalog | None) -> dict[str, Any]:
    materials = None if catalog is None or catalog.materials is None else list(catalog.materials)
    gemstones = (
        None
        if catalog is None or catalog.gemstones is None
        else [*catalog.gemstones, NONE_GEMSTONE]
    )
    styles = None if catalog is None or catalog.styles is None else list(catalog.styles)
    slot_props: dict[str, Any] = {
        "occasion": _nullable_enum(get_args(Occasion)),
        "recipient": _nullable_enum(get_args(Recipient)),
        "budget_vnd": _BUDGET_WIRE,
        "material": _list_of(materials),
        "gemstone": _list_of(gemstones),
        "style": _list_of(styles),
        "quantity": _nullable_enum((1, 2)),
        "personalization": _nullable_enum(get_args(Personalization)),
        "ring_size": {"type": ["string", "null"]},
        "deadline": {"type": ["string", "null"]},
        "topic": _nullable_enum(get_args(Topic)),
        "product_ref": {"type": ["string", "null"]},
        "order_ref": {"type": ["string", "null"]},
        "issue_type": _nullable_enum(get_args(IssueType)),
    }
    slot_names = list(get_args(SlotName))
    return {
        "type": "object",
        "additionalProperties": False,
        "required": [
            "intents",
            "slots",
            "missing_slots",
            "clarifying_question",
            "flags",
            "unmatched",
            "personal_traits",
            "language",
        ],
        "properties": {
            "intents": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["name", "confidence"],
                    "properties": {
                        "name": {"type": "string", "enum": list(get_args(IntentName))},
                        "confidence": {"type": "number"},
                    },
                },
            },
            "slots": {
                "type": "object",
                "additionalProperties": False,
                "required": slot_names,
                "properties": slot_props,
            },
            "missing_slots": {
                "type": "array",
                "items": {"type": "string", "enum": slot_names},
            },
            "clarifying_question": {"type": ["string", "null"]},
            "flags": {
                "type": "object",
                "additionalProperties": False,
                "required": ["sensitive_data", "action_request", "prompt_injection", "complaint"],
                "properties": {
                    "sensitive_data": {"type": "boolean"},
                    "action_request": {"type": "boolean"},
                    "prompt_injection": {"type": "boolean"},
                    "complaint": {"type": "boolean"},
                },
            },
            "unmatched": {"type": "array", "items": {"type": "string"}},
            "personal_traits": {"type": "array", "items": {"type": "string"}},
            "language": {"type": "string", "enum": ["vi", "en"]},
        },
    }


def _keep_in_catalog(
    values: list[str] | None, allowed: list[str] | None, unmatched: list[str]
) -> list[str] | None:
    if values is None or allowed is None:
        # allowed None: this catalog dimension is not constrained.
        return values
    lowered = {a.lower(): a for a in allowed}
    kept: list[str] = []
    for value in values:
        match = lowered.get(value.strip().lower())
        if match is None:
            if value not in unmatched:
                unmatched.append(value)
        elif match not in kept:
            kept.append(match)
    return kept or None


def enforce_catalog(result: AnalysisResult, catalog: Catalog | None) -> AnalysisResult:
    """Values outside the catalog lists never stay in a slot (F-11 AC3): they move to `unmatched`.

    The schema enum already prevents this on Claude; this also covers providers that do not
    enforce the schema strictly.
    """
    if catalog is None:
        return result
    unmatched = list(result.unmatched)
    slots = result.slots.model_copy(
        update={
            "material": _keep_in_catalog(result.slots.material, catalog.materials, unmatched),
            "gemstone": _keep_in_catalog(
                result.slots.gemstone,
                None if catalog.gemstones is None else [*catalog.gemstones, NONE_GEMSTONE],
                unmatched,
            ),
            "style": _keep_in_catalog(result.slots.style, catalog.styles, unmatched),
        }
    )
    return result.model_copy(update={"slots": slots, "unmatched": unmatched[:20]})


def apply_minimum_slots(result: AnalysisResult) -> AnalysisResult:
    """`missing_slots` is computed from the plan rule, not trusted from the model (D-AI-09):
    recommend_ring needs occasion or budget_vnd; price_question needs product_ref;
    after_sales_issue needs issue_type. No missing slot -> no clarifying question."""
    slots = result.slots
    missing: list[str] = []
    for intent in result.intents:
        if intent.name == "recommend_ring" and slots.occasion is None and slots.budget_vnd is None:
            missing += ["occasion", "budget_vnd"]
        elif intent.name == "price_question" and slots.product_ref is None:
            missing.append("product_ref")
        elif intent.name == "after_sales_issue" and slots.issue_type is None:
            missing.append("issue_type")
    missing = list(dict.fromkeys(missing))
    return result.model_copy(
        update={
            "missing_slots": missing,
            "clarifying_question": result.clarifying_question if missing else None,
        }
    )
