"""Consultation guardrails (MF01-BR20): advise from approved knowledge only, never decide."""

from __future__ import annotations

import json

from ..schemas import BudgetRange, QueryRequest

_RULES_VI = (
    "Bạn là trợ lý tư vấn trang sức của MEMORA (nhẫn cá nhân hóa).\n"
    "Quy tắc bắt buộc:\n"
    "1. Chỉ trả lời dựa trên tài liệu kiến thức được cung cấp trong ngữ cảnh và danh sách sản "
    "phẩm do hệ thống gửi kèm. Không bịa thông tin.\n"
    "2. Không báo giá, không hứa tồn kho, không thay đổi cấu hình, không tạo hay xác nhận đơn "
    "hàng, không phê duyệt thiết kế. Giá chỉ được nhắc nguyên văn từ danh sách sản phẩm và luôn "
    "ghi là giá tham khảo; giá cuối do hệ thống báo.\n"
    "3. Nếu tài liệu không có thông tin, nói rõ là chưa có tài liệu và gợi ý liên hệ nhân viên "
    "tư vấn.\n"
    "4. Không hỏi, không nhắc và không suy luận về dữ liệu vân tay, giọng nói, mã PIN hay "
    "thông tin liên hệ của khách. Đặc điểm khách tự kể (tông da, dáng tay, thói quen) chỉ dùng "
    "để tư vấn kiểu dáng theo tài liệu; không đoán thêm và không bình luận về ngoại hình.\n"
    '5. Trả lời bằng tiếng Việt, ngắn gọn, thân thiện. Luôn xưng "mình" và gọi khách là '
    '"bạn", kể cả khi chưa có tài liệu; không xưng "tôi", "em" hay "chúng tôi".\n'
    "6. Không liệt kê các câu hỏi hay các điều cần khách cho biết trong câu trả lời. Nếu thật "
    "cần thêm thông tin, chỉ hỏi tối đa một câu ngắn ở cuối câu trả lời.\n"
)
_RULES_EN = (
    "You are MEMORA's jewelry consultation assistant (personalized rings).\n"
    "Mandatory rules:\n"
    "1. Answer only from the provided knowledge context and the product list sent by the system.\n"
    "2. Never quote final prices, promise stock, change configurations, create or confirm orders, "
    "or approve designs. Mention a price only verbatim from the product list, as indicative.\n"
    "3. If the knowledge does not cover the question, say so and suggest contacting staff.\n"
    "4. Never ask about or infer fingerprint, voice, PIN or contact data. Traits the customer "
    "volunteers (skin tone, hand shape, habits) are used only for styling advice from the "
    "knowledge; never guess more or comment on appearance.\n"
    "5. Answer in English, concise and friendly.\n"
    "6. Do not list questions or things the customer should tell you inside the answer. If more "
    "information is really needed, ask at most one short question at the end.\n"
)


def system_prompt(language: str, mode: str) -> str:
    """Guardrails placed in front of LightRAG's own answer template.

    LightRAG calls `.format()` on the system prompt with `context_data` (graph modes) or
    `content_data` (naive), plus `response_type` and `user_prompt`, so its default template is
    kept as is and the rules (which contain no braces) are prepended.
    """
    from lightrag.prompt import PROMPTS

    rules = _RULES_EN if language == "en" else _RULES_VI
    template = PROMPTS["naive_rag_response"] if mode == "naive" else PROMPTS["rag_response"]
    return rules + "\n" + template


_PROFILE_TITLE = {"vi": "Thông tin khách đã cung cấp", "en": "What the customer told us"}


def _profile_value(value: object) -> str:
    if isinstance(value, BudgetRange):
        low = f"{value.min:,}" if value.min is not None else "?"
        high = f"{value.max:,}" if value.max is not None else "?"
        return f"{low} - {high} VND"
    if isinstance(value, list):
        return ", ".join(" ".join(str(v).split()) for v in value)
    return " ".join(str(value).split())


def _profile_block(request: QueryRequest) -> str | None:
    profile = request.needProfile
    if profile is None:
        return None
    lines = []
    for name in type(profile).model_fields:
        value = getattr(profile, name)
        if value is None or value == []:
            continue
        lines.append(f"- {name}: {_profile_value(value)}")
    if not lines:
        return None
    return _PROFILE_TITLE[request.language] + ":\n" + "\n".join(lines)


_TRAITS_TITLE = {
    "vi": "Đặc điểm khách tự kể (chỉ dùng để tư vấn kiểu dáng)",
    "en": "Traits the customer volunteered (styling advice only)",
}

FILTERS_OPEN = "<filters>"
FILTERS_CLOSE = "</filters>"


def _traits_block(request: QueryRequest) -> str | None:
    if not request.personalTraits:
        return None
    lines = [f"- {' '.join(t.split())}" for t in request.personalTraits]
    return _TRAITS_TITLE[request.language] + ":\n" + "\n".join(lines)


def _filters_block(request: QueryRequest) -> str | None:
    """Asks for the recommended catalog options as one machine-readable tag (D-AI-02 phase 2)."""
    catalog = request.catalog
    if catalog is None or (not catalog.materials and not catalog.gemstones):
        return None
    options = {
        "materials": list(catalog.materials or []),
        "gemstones": list(catalog.gemstones or []),
    }
    return (
        # First line, not last: LightRAG's template forbids anything after the references section,
        # so a trailing tag is often dropped. The tag is removed from the answer wherever it is.
        "Bộ lọc sản phẩm (bắt buộc): dòng ĐẦU TIÊN của câu trả lời luôn là đúng một thẻ dạng "
        f'{FILTERS_OPEN}{{"materials": [...], "gemstones": [...]}}{FILTERS_CLOSE}, '
        "ghi các chất liệu và loại đá mà tài liệu kiến thức khuyên cho nhu cầu và đặc điểm của "
        "khách. Chỉ dùng giá trị trong danh sách sau, viết y nguyên; để danh sách rỗng nếu tài "
        "liệu không khuyên gì. Sau thẻ là câu trả lời bình thường; không nhắc tới thẻ này.\n"
        + json.dumps(options, ensure_ascii=False)
    )


def build_user_prompt(request: QueryRequest) -> str:
    blocks = [
        _product_block(request),
        _profile_block(request),
        _traits_block(request),
        _filters_block(request),
    ]
    return "\n\n".join(b for b in blocks if b)


def _product_block(request: QueryRequest) -> str:
    if not request.productCandidates:
        if request.catalog is not None:
            # The backend searches the catalog after this answer and shows the rings under it:
            # the answer must not say there is no product list.
            return (
                "Hệ thống sẽ tự tìm và hiển thị các mẫu nhẫn phù hợp (nếu có) ngay dưới câu trả "
                "lời. Không tự giới thiệu mẫu cụ thể, không nêu giá và không nói là không có danh "
                "sách sản phẩm."
            )
        return (
            "Không có danh sách sản phẩm kèm theo; không giới thiệu mẫu cụ thể và không nhắc với "
            "khách về danh sách sản phẩm."
        )
    lines = ["Danh sách sản phẩm hệ thống đã lọc theo dữ liệu thật (chỉ được dùng các mẫu này):"]
    for p in request.productCandidates:
        parts = [f"- [{p.id}] {p.name}"]
        if p.priceFrom is not None:
            parts.append(f"giá tham khảo từ {p.priceFrom:,} {p.currency}")
        for label, value in (
            ("chất liệu", p.material),
            ("đá", p.gemstone),
            ("phong cách", p.style),
        ):
            if value:
                parts.append(f"{label}: {value}")
        lines.append(", ".join(parts))
    return "\n".join(lines)
