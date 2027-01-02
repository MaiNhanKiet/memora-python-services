"""JSON Schema of the model output (Claude structured outputs).

Structured outputs accept only a subset of JSON Schema: no numeric ranges or item counts (the
Pydantic `ModelOutput` checks them afterwards), and at most 16 nullable (union) properties; this
schema has 15.
"""

from __future__ import annotations

from typing import Any, get_args

from .models import ENUM_FIELDS, RestrictedTopic, SpecField, Status, UnusableReason


def _nullable(kind: str) -> dict[str, Any]:
    return {"type": [kind, "null"]}


def _nullable_enum(values: tuple[str, ...]) -> dict[str, Any]:
    # A nullable enum must be an anyOf (Claude rejects `type: [string, null]` with `enum`).
    return {"anyOf": [{"type": "string", "enum": list(values)}, {"type": "null"}]}


def _object(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(properties),
        "properties": properties,
    }


_SPEC = _object(
    {
        "subject": _nullable("string"),
        "subjectDetail": _nullable("string"),
        "placement": _nullable_enum(ENUM_FIELDS["placement"]),
        "style": _nullable_enum(ENUM_FIELDS["style"]),
        "pose": _nullable("string"),
        "count": _nullable("integer"),
        "detailLevel": _nullable_enum(ENUM_FIELDS["detailLevel"]),
        "bandProfile": _nullable_enum(ENUM_FIELDS["bandProfile"]),
        "openwork": _nullable("boolean"),
        "surface": _nullable_enum(ENUM_FIELDS["surface"]),
        "bandClosure": _nullable_enum(ENUM_FIELDS["bandClosure"]),
        "detailAdjustments": {
            "type": "array",
            "items": _object(
                {
                    "part": {"type": "string"},
                    "change": {"type": "string"},
                    "valueMm": _nullable("number"),
                }
            ),
        },
        "extraDetails": {"type": "array", "items": {"type": "string"}},
    }
)

_FIELDS = list(get_args(SpecField))

OUTPUT_SCHEMA: dict[str, Any] = _object(
    {
        "status": {"type": "string", "enum": list(get_args(Status))},
        "restrictedTopics": {
            "type": "array",
            "items": {"type": "string", "enum": list(get_args(RestrictedTopic))},
        },
        "multiMaterial": {"type": "boolean"},
        "spec": _SPEC,
        "missingFields": {"type": "array", "items": {"type": "string", "enum": _FIELDS}},
        "questions": {
            "type": "array",
            "items": _object(
                {
                    "field": {"type": "string", "enum": _FIELDS},
                    "text": {"type": "string"},
                    "options": {
                        "type": "array",
                        "items": _object(
                            {"label": {"type": "string"}, "value": {"type": "string"}}
                        ),
                    },
                }
            ),
        },
        "summary": _nullable("string"),
        "meshyPrompt": _nullable("string"),
        "unusablePictures": {
            "type": "array",
            "items": _object(
                {
                    "picture": {"type": "integer"},
                    "reason": {"type": "string", "enum": list(get_args(UnusableReason))},
                }
            ),
        },
        "copyRequested": {"type": "boolean"},
        "copyChanges": _nullable("string"),
        "copyPictures": {"type": "array", "items": {"type": "integer"}},
        "flags": _object({"promptInjection": {"type": "boolean"}}),
        "language": {"type": "string", "enum": ["vi", "en"]},
    }
)
