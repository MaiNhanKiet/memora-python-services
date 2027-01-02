"""Deterministic post-processing: the model reports, code decides.

- The notice is a fixed text shown only when `restrictedTopics` is not empty (decision 2026-12-22),
  plus a fixed sentence when the customer wants several materials (one material per ring).
- The final status follows the required fields, not the model's word.
- Answers the customer picked always win over the model's spec.
- The Meshy prompt always ends with the fixed single-material and wearability constraints.
"""

from __future__ import annotations

import unicodedata
from typing import Any

from .models import (
    ENUM_FIELDS,
    MAX_COUNT,
    REQUIRED_FIELDS,
    TEXT_FIELDS,
    Answer,
    Language,
    ModelOutput,
    Question,
    QuestionOption,
    RestrictedTopic,
    RingSpec,
    SpecField,
    Status,
    UnusablePicture,
    UnusableReason,
)
from .prompts import MAX_QUESTION_ROUNDS
from .topic_words import mentioned_topics


class MissingDescription(Exception):
    """Every required field is known and no question is left, but the model wrote no `summary` or
    `meshyPrompt` (seen live, mostly on a picture turn where it only asked an optional question).
    The designer asks once more."""


MAX_QUESTIONS = 2
MAX_OPTIONS = 5
MAX_MESHY_DESCRIPTION = 450

NOTICE: dict[Language, str] = {
    "vi": (
        "Lưu ý rằng ta chỉ đang tạo hình dáng của nhẫn, về phần size, màu nhẫn dựa trên vật liệu, "
        "đá được đính ở đâu, text là gì và được khắc ở đâu thì bạn sẽ có thể hoàn thành ở các bước "
        "sau sau khi đã tạo được phôi nhẫn custom mới."
    ),
    "en": (
        "Please note that we are only creating the shape of the ring. The size, the colour (which "
        "comes from the material), where stones are set and what text is engraved where can all be "
        "completed in the next steps, once your new custom ring blank has been created."
    ),
}
MULTI_MATERIAL_NOTICE: dict[Language, str] = {
    "vi": "Mỗi nhẫn chỉ làm từ một vật liệu, nên không phối nhiều màu hoặc nhiều chất liệu trên "
    "cùng một nhẫn được.",
    "en": "Each ring is made of a single material, so several colours or materials cannot be "
    "combined on one ring.",
}
READY_TEXT: dict[Language, str] = {
    "vi": "Mình đã đủ thông tin để tạo phôi nhẫn. Bạn xem lại mô tả bên dưới, cần chỉnh gì cứ "
    "nhắn thêm nhé.",
    "en": "I have everything needed to create the ring blank. Please check the description below "
    "and tell me if you want to change anything.",
}
OUT_OF_SCOPE_TEXT: dict[Language, str] = {
    "vi": "Mình chỉ hỗ trợ mô tả hình dáng phôi nhẫn. Bạn muốn chiếc nhẫn của mình có hình gì?",
    "en": "I can only help describe the shape of the ring blank. What shape would you like?",
}
MESHY_CONSTRAINTS = (
    "Single-material monochrome metal ring, no color, no gemstones, no enamel, no text. "
    # Stones are placed later anywhere in the studio: the blank must not carry fake settings.
    "No stone settings, no prongs, no empty bezels or holes. "
    "Wearable, smooth edges, no floating parts."
)

ENUM_LABELS: dict[Language, dict[str, dict[str, str]]] = {
    "vi": {
        "placement": {
            "TOP": "Nổi trên mặt nhẫn",
            "WRAP": "Uốn quanh ngón, làm thành bản nhẫn",
            "REPEAT": "Hình nhỏ lặp lại dọc bản nhẫn",
            "OPEN_ENDS": "Nhẫn hở, hai đầu ôm nhau",
        },
        "style": {
            "REALISTIC": "Tả thực",
            "STYLIZED": "Cách điệu mềm mại",
            "MINIMAL": "Tối giản nét mảnh",
            "GEOMETRIC": "Hình học",
            "VINTAGE": "Cổ điển",
        },
    },
    "en": {
        "placement": {
            "TOP": "On the ring face",
            "WRAP": "Wrapping around the finger as the band",
            "REPEAT": "Small motif repeated along the band",
            "OPEN_ENDS": "Open ring, the two ends meeting",
        },
        "style": {
            "REALISTIC": "Realistic",
            "STYLIZED": "Softly stylized",
            "MINIMAL": "Minimal thin line",
            "GEOMETRIC": "Geometric",
            "VINTAGE": "Vintage",
        },
    },
}
FALLBACK_QUESTION: dict[Language, dict[str, str]] = {
    "vi": {
        "subject": "Bạn muốn chiếc nhẫn của mình có hình gì?",
        "subjectDetail": "Bạn muốn {subject} cụ thể là loại nào?",
        "placement": "Bạn muốn hình nằm ở đâu trên nhẫn?",
        "style": "Bạn thích phong cách tạo hình nào?",
    },
    "en": {
        "subject": "What shape would you like your ring to have?",
        "subjectDetail": "Which kind of {subject} would you like?",
        "placement": "Where should the motif sit on the ring?",
        "style": "Which style do you prefer?",
    },
}


# Generic subjects always need a specific kind (decision 2026-12-22): matched in code after
# removing diacritics and filler words, so the question never depends on the model remembering it.
GENERIC_SUBJECTS: dict[str, str] = {
    "ca": "fish",
    "fish": "fish",
    "hoa": "flower",
    "flower": "flower",
    "rong": "dragon",
    "dragon": "dragon",
    "chim": "bird",
    "bird": "bird",
    "la": "leaf",
    "la cay": "leaf",
    "leaf": "leaf",
}
_FILLER_WORDS = {"hinh", "con", "bong", "chiec", "cai", "mot", "a", "an", "the"}
# A picture that gives nothing for the shape is kept by the caller and marked; the reply says why.
UNUSABLE_WHY: dict[Language, dict[UnusableReason, str]] = {
    "vi": {
        "TEXT_OR_DOCUMENT": "ảnh chủ yếu là chữ hoặc giấy tờ",
        "UNCLEAR": "ảnh mờ hoặc quá tối, không nhìn rõ hình",
        "NO_SHAPE": "ảnh không có vật hay hình dáng nào dùng được cho nhẫn",
    },
    "en": {
        "TEXT_OR_DOCUMENT": "it is mostly text or a document",
        "UNCLEAR": "it is too blurred or dark to see a shape",
        "NO_SHAPE": "it shows no object or form usable for a ring",
    },
}
UNUSABLE_TEXT: dict[Language, str] = {
    "vi": "Ảnh {n} không dùng được để tạo hình dáng nhẫn ({why}), mình bỏ qua ảnh này.",
    "en": "Picture {n} cannot be used for the ring shape ({why}), so I left it out.",
}


def unusable_pictures(reported: list[UnusablePicture], picture_count: int) -> list[UnusablePicture]:
    """Only pictures that were sent, each once, in order."""
    seen: dict[int, UnusablePicture] = {}
    for item in reported:
        if 1 <= item.picture <= picture_count and item.picture not in seen:
            seen[item.picture] = item
    return [seen[n] for n in sorted(seen)]


# With a picture the customer may keep the motif as drawn (decision 2027-01-01).
AS_IN_PICTURE: dict[Language, QuestionOption] = {
    "vi": QuestionOption(label="Giống trong ảnh", value="giống trong ảnh"),
    "en": QuestionOption(label="As in the picture", value="as in the picture"),
}
KIND_OPTIONS: dict[str, dict[Language, list[str]]] = {
    "fish": {
        "vi": ["Cá koi", "Cá chép", "Cá betta", "Cá ngựa"],
        "en": ["Koi", "Carp", "Betta fish", "Seahorse"],
    },
    "flower": {
        "vi": ["Hoa hồng", "Hoa sen", "Hoa mai", "Hoa cúc", "Hoa anh đào"],
        "en": ["Rose", "Lotus", "Apricot blossom", "Daisy", "Cherry blossom"],
    },
    "dragon": {
        "vi": ["Rồng Á Đông (thân dài, không cánh)", "Rồng phương Tây (có cánh)"],
        "en": ["Eastern dragon (long body, no wings)", "Western dragon (winged)"],
    },
    "bird": {
        "vi": ["Chim hạc", "Chim én", "Phượng hoàng", "Cú mèo", "Chim bồ câu"],
        "en": ["Crane", "Swallow", "Phoenix", "Owl", "Dove"],
    },
    "leaf": {
        "vi": ["Lá phong", "Lá nguyệt quế", "Lá bạch quả", "Lá monstera", "Lá ô liu"],
        "en": ["Maple leaf", "Laurel leaf", "Ginkgo leaf", "Monstera leaf", "Olive leaf"],
    },
}


def _plain(text: str) -> str:
    """Lowercase, no diacritics (đ -> d), single spaces."""
    decomposed = unicodedata.normalize("NFD", text.lower().replace("đ", "d"))
    stripped = "".join(c for c in decomposed if unicodedata.category(c) != "Mn")
    return " ".join(stripped.split())


def generic_kind(subject: str | None) -> str | None:
    """`"con cá"`, `"bông hoa"`, `"hinh con rong"` -> a kind key; `"cá koi"` -> None."""
    if not subject:
        return None
    words = _plain(subject).split()
    while words and words[0] in _FILLER_WORDS:
        words = words[1:]
    return GENERIC_SUBJECTS.get(" ".join(words))


def apply_answers(spec: RingSpec, answers: list[Answer]) -> RingSpec:
    """Picked options go straight into the spec; detailAdjustments answers are left to the model."""
    update: dict[str, Any] = {}
    for answer in answers:
        if answer.field in ENUM_FIELDS or answer.field in TEXT_FIELDS:
            update[answer.field] = answer.value
        elif answer.field == "count":
            update["count"] = int(answer.value)
        elif answer.field == "openwork":
            update["openwork"] = answer.value == "true"
    if not update:
        return spec
    return RingSpec.model_validate({**spec.model_dump(), **update})


def _subject_words(subject: str | None) -> str:
    words = _plain(subject or "").split()
    while words and words[0] in _FILLER_WORDS:
        words = words[1:]
    return " ".join(words)


def same_subject(before: str | None, after: str | None) -> bool:
    """ "con cá" and "cá koi" are the same subject; "con cá" and "bông hoa" are not."""
    a, b = _subject_words(before), _subject_words(after)
    if not a or not b:
        return True
    return f" {a} " in f" {b} " or f" {b} " in f" {a} "


# What belongs to one subject: dropped when the customer changes the subject ("cá" -> "hoa"),
# otherwise the kind "cá koi" would stay and the question "hoa loại nào?" would be skipped.
_SUBJECT_FIELDS = ("subjectDetail", "pose", "count")


def merge_spec(previous: RingSpec, model_spec: RingSpec) -> RingSpec:
    """The model updates the spec; a value it leaves empty keeps the previous one (a dropped field
    is far more likely an omission than the customer removing it), except the fields of the old
    subject when the subject changed."""
    merged = previous.model_dump()
    if not same_subject(previous.subject, model_spec.subject):
        for name in _SUBJECT_FIELDS:
            merged[name] = None
    for name, value in model_spec.model_dump().items():
        if value is not None and value != []:
            merged[name] = value
    return RingSpec.model_validate(merged)


def _option_ok(field: SpecField, value: str) -> bool:
    allowed = ENUM_FIELDS.get(field)
    if allowed is not None:
        return value in allowed
    if field == "count":
        return value.isdigit() and 1 <= int(value) <= MAX_COUNT
    if field == "openwork":
        return value in ("true", "false")
    return True


def clean_questions(questions: list[Question]) -> list[Question]:
    """At most 2 questions, one per field; options valid for their field, unique, at most 5."""
    cleaned: list[Question] = []
    for question in questions:
        if any(q.field == question.field for q in cleaned):
            continue
        options: list[QuestionOption] = []
        for option in question.options:
            value = option.value.strip()
            if _option_ok(question.field, value) and all(o.value != value for o in options):
                options.append(QuestionOption(label=option.label.strip(), value=value))
        cleaned.append(
            Question(
                field=question.field,
                text=question.text.strip(),
                options=options[:MAX_OPTIONS],
                allowCustom=True,
            )
        )
        if len(cleaned) == MAX_QUESTIONS:
            break
    return cleaned


def fallback_question(
    field: SpecField, spec: RingSpec, language: Language, has_picture: bool = False
) -> Question:
    text = FALLBACK_QUESTION[language].get(field, FALLBACK_QUESTION[language]["subject"])
    if field == "subjectDetail":
        kind = generic_kind(spec.subject)
        labels = KIND_OPTIONS[kind][language] if kind else []
        options = [QuestionOption(label=label, value=label) for label in labels]
        if has_picture:
            options = [AS_IN_PICTURE[language], *options][:MAX_OPTIONS]
    else:
        enum_labels = ENUM_LABELS[language].get(field, {})
        options = [QuestionOption(label=label, value=code) for code, label in enum_labels.items()]
    return Question(
        field=field if field in FALLBACK_QUESTION[language] else "subject",
        text=text.format(subject=spec.subject or ""),
        options=options,
        allowCustom=True,
    )


def drop_optional_questions(questions: list[Question], spec: RingSpec) -> list[Question]:
    """Once the required fields are known, only two questions remain allowed (decision
    2026-12-22): the layout of two or more motifs (`pose`) and an ambiguous size wish
    (`detailAdjustments`). Everything else uses defaults named in the summary."""
    allowed: set[str] = {"detailAdjustments"}
    if (spec.count or 0) >= 2 and spec.pose is None:
        allowed.add("pose")
    return [q for q in questions if q.field in allowed]


def ensure_detail_question(
    questions: list[Question],
    missing: list[SpecField],
    spec: RingSpec,
    language: Language,
    has_picture: bool = False,
) -> list[Question]:
    """While the kind of a subject is missing, the kind question always comes first."""
    if "subjectDetail" not in missing:
        return questions
    if any(q.field == "subjectDetail" for q in questions):
        return sorted(questions, key=lambda q: q.field != "subjectDetail")
    first = fallback_question("subjectDetail", spec, language, has_picture)
    return [first, *questions][:MAX_QUESTIONS]


def missing_fields(spec: RingSpec, model_missing: list[SpecField]) -> list[SpecField]:
    """Required fields come from the spec. `subjectDetail` is missing while it is empty and either
    the subject is in GENERIC_SUBJECTS (code rule) or the model judges the subject generic."""
    detail_needed = (
        spec.subjectDetail is None
        and bool(spec.subject)
        and ("subjectDetail" in model_missing or generic_kind(spec.subject) is not None)
    )
    order: tuple[SpecField, ...] = ("subject", "subjectDetail", *REQUIRED_FIELDS[1:])
    return [
        name
        for name in order
        if (name == "subjectDetail" and detail_needed)
        or (name in REQUIRED_FIELDS and getattr(spec, name) is None)
    ]


def shape_prompt(description: str) -> str:
    """The model's English shape description, cut to 450 characters on a word."""
    text = " ".join(description.split())
    if len(text) > MAX_MESHY_DESCRIPTION:
        text = text[:MAX_MESHY_DESCRIPTION].rsplit(" ", 1)[0].rstrip(",;")
    if not text.endswith("."):
        text += "."
    return text


MAX_COPY_CHANGES = 250


def copy_changes(text: str | None) -> str | None:
    """The changes to a copied picture, on one line, cut to 250 characters on a word."""
    plain = " ".join((text or "").split()).rstrip(".")
    if not plain:
        return None
    if len(plain) > MAX_COPY_CHANGES:
        plain = plain[:MAX_COPY_CHANGES].rsplit(" ", 1)[0].rstrip(",;")
    return plain


def copy_pictures(
    chosen: list[int], references: list[int], unusable: list[UnusablePicture]
) -> list[int]:
    """The REFERENCE pictures to copy, usable ones only, each once; [] for all of them."""
    bad = {u.picture for u in unusable}
    return sorted({n for n in chosen if n in references and n not in bad})


def meshy_prompt(description: str) -> str:
    return f"{shape_prompt(description)} {MESHY_CONSTRAINTS}"


def compose(
    output: ModelOutput,
    previous: RingSpec,
    answers: list[Answer],
    language: Language,
    has_message: bool = True,
    picture_count: int = 0,
    copy_requested: bool | None = None,
    message: str | None = None,
    reference_numbers: list[int] | None = None,
    rounds_used: int = 0,
) -> dict[str, Any]:
    """Model output -> response fields (without latencyMs / model). `previous` is the request spec
    with the answers already applied. A turn with only picked answers (`has_message` false) never
    has restricted topics: the options come from us, so a topic could only be repeated from the
    history (seen live: the notice came back on every answer turn after "màu cam")."""
    # Decided in code (detect_language); the model's own guess followed the caller's hint.
    lang: Language = language
    has_picture = picture_count > 0
    unusable = unusable_pictures(output.unusablePictures, picture_count)
    spec = apply_answers(merge_spec(previous, output.spec), answers)
    # After MAX_QUESTION_ROUNDS the defaults fill placement and style (code, not only the prompt).
    filled: list[str] = []
    if rounds_used >= MAX_QUESTION_ROUNDS:
        defaults = {"placement": "TOP", "style": "STYLIZED"}
        filled = [name for name in defaults if getattr(spec, name) is None]
        if filled:
            spec = spec.model_copy(update={name: defaults[name] for name in filled})
    if spec.placement == "OPEN_ENDS" and spec.bandClosure != "OPEN":
        spec = spec.model_copy(update={"bandClosure": "OPEN"})

    # Only from the message, and only topics it has a word for (topic_words): the model sometimes
    # repeats one from the history.
    reported = list(dict.fromkeys(output.restrictedTopics)) if has_message else []
    topics: list[RestrictedTopic] = mentioned_topics(message, reported) if message else reported
    multi = (
        output.multiMaterial
        and has_message
        and (not message or bool(mentioned_topics(message, ["MATERIAL_COLOR"])))
    )
    if multi and "MATERIAL_COLOR" not in topics:
        topics.append("MATERIAL_COLOR")

    missing = missing_fields(spec, output.missingFields)
    questions = [q for q in clean_questions(output.questions) if q.field not in filled]
    if not missing:
        questions = drop_optional_questions(questions, spec)
    description = (output.meshyPrompt or "").strip()
    summary = (output.summary or "").strip()

    status: Status
    if output.status == "OUT_OF_SCOPE" and not topics:
        status, questions = "OUT_OF_SCOPE", []
    elif missing or questions:
        status = "NEED_INFO"
        questions = ensure_detail_question(questions, missing, spec, lang, has_picture)
        if not questions:
            questions = [fallback_question(missing[0], spec, lang, has_picture)]
    elif description and summary:
        # Required fields known, no allowed question left: READY whatever the model said.
        status = "READY"
    else:
        raise MissingDescription()

    notice = NOTICE[lang] if topics else None
    parts = [p for p in (notice, MULTI_MATERIAL_NOTICE[lang] if multi else None) if p]
    parts += [
        UNUSABLE_TEXT[lang].format(n=u.picture, why=UNUSABLE_WHY[lang][u.reason]) for u in unusable
    ]
    if status == "READY":
        parts.append(READY_TEXT[lang])
    elif status == "OUT_OF_SCOPE":
        parts.append(OUT_OF_SCOPE_TEXT[lang])
    else:
        parts.append("\n".join(q.text for q in questions))

    ready = status == "READY"
    # `copy_requested` is decided in code (copy_wish); the model's word is only the fallback.
    copy = (output.copyRequested if copy_requested is None else copy_requested) and (
        picture_count > len(unusable)
    )
    return {
        "status": status,
        "restrictedTopics": topics,
        "multiMaterial": multi,
        "notice": notice,
        "questions": [q.model_dump() for q in questions],
        "reply": "\n\n".join(parts),
        "spec": spec.model_dump(),
        "missingFields": missing,
        "summary": summary if ready else None,
        "meshyPrompt": meshy_prompt(description) if ready else None,
        "shapePrompt": shape_prompt(description) if ready else None,
        "unusablePictures": [u.model_dump() for u in unusable],
        "copyRequested": copy,
        "copyChanges": copy_changes(output.copyChanges) if copy else None,
        "copyPictures": copy_pictures(output.copyPictures, reference_numbers or [], unusable)
        if copy
        else [],
        "flags": output.flags.model_dump(),
        "language": lang,
    }
