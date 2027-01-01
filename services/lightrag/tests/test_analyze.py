"""`/v1/analyze`, the analyzers (fake SDK clients, no network), needProfile and config."""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace
from typing import Any, get_args

import pytest
from conftest import BASE_ENV, HEADERS
from fastapi.testclient import TestClient
from test_api import assert_error

from app.analysis.analyzers import ClaudeAnalyzer, OpenAIAnalyzer, build_analyzer, parse_result
from app.analysis.schema import build_schema, normalize_wire
from app.core.config import ConfigError, load_settings
from app.core.errors import analyze_invalid_output, llm_unavailable
from app.main import create_app
from app.rag.prompts import build_user_prompt
from app.schemas import (
    AnalysisResult,
    AnalyzeData,
    AnalyzeRequest,
    Catalog,
    IntentName,
    NeedProfile,
    QueryRequest,
    SlotName,
    Topic,
)

SLOTS = list(get_args(SlotName))
CATALOG = {
    "materials": ["silver_925", "gold_18k"],
    "gemstones": ["cz", "ruby"],
    "styles": ["minimal", "vintage"],
}
ANTHROPIC_ENV = {
    **BASE_ENV,
    "LLM_PROVIDER": "anthropic",
    "LLM_API_KEY": "sk-ant-test",
    "LLM_MODEL": "claude-haiku-5-5",
    "EMBEDDING_BASE_URL": "https://openrouter.ai/api/v1",
    "EMBEDDING_API_KEY": "sk-or-test",
}


def output(**slots: Any) -> dict[str, Any]:
    return {
        "intents": [{"name": "recommend_ring", "confidence": 0.93}],
        "slots": {name: slots.get(name) for name in SLOTS},
        "missing_slots": [],
        "clarifying_question": None,
        "flags": {
            "sensitive_data": False,
            "action_request": False,
            "prompt_injection": False,
            "complaint": False,
        },
        "unmatched": [],
        "language": "vi",
    }


class FakeAnalyzer:
    model = "claude-haiku-5-5"

    def __init__(self, result: dict[str, Any] | None = None) -> None:
        self.result = result or output(occasion="proposal", budget_vnd={"min": None, "max": 10**7})
        self.requests: list[AnalyzeRequest] = []
        self.error: Exception | None = None
        self.delay = 0.0

    async def analyze(self, request: AnalyzeRequest) -> AnalysisResult:
        self.requests.append(request)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return AnalysisResult.model_validate(self.result)


@pytest.fixture
def analyzer() -> FakeAnalyzer:
    return FakeAnalyzer()


@pytest.fixture
def api(engine, analyzer):
    with TestClient(create_app(engine, analyzer)) as c:
        yield c


BODY = {"message": "mình muốn mua nhẫn cầu hôn tầm 10 củ", "language": "vi"}


# ------------------------------------------------------------------ route
def test_analyze_requires_secret_before_validation(api):
    for headers in ({}, {"X-Memora-Lightrag-Secret": "wrong"}):
        r = api.post("/v1/analyze", json={}, headers=headers)
        assert_error(r, 401, "UNAUTHORIZED", "/v1/analyze")


def test_analyze_envelope_and_shape(api, analyzer):
    r = api.post("/v1/analyze", json=BODY, headers={**HEADERS, "X-Request-Id": "a-1"})
    assert r.status_code == 200, r.text
    assert r.headers["X-Request-Id"] == "a-1"
    body = r.json()
    assert set(body) == {"statusCode", "message", "data"} and body["statusCode"] == 200
    data = body["data"]
    assert set(data) == {
        "intents",
        "slots",
        "missing_slots",
        "clarifying_question",
        "flags",
        "unmatched",
        "personal_traits",
        "language",
        "latencyMs",
        "model",
    }
    assert list(data["slots"]) == SLOTS  # all 14 keys, null when not applicable
    assert data["slots"]["occasion"] == "proposal" and data["slots"]["recipient"] is None
    assert data["slots"]["budget_vnd"] == {"min": None, "max": 10**7}
    assert set(data["flags"]) == {
        "sensitive_data",
        "action_request",
        "prompt_injection",
        "complaint",
    }
    assert data["model"] == "claude-haiku-5-5" and isinstance(data["latencyMs"], int)
    AnalyzeData.model_validate(data)
    assert analyzer.requests[0].message == BODY["message"]


@pytest.mark.parametrize(
    "patch",
    [
        {"message": ""},
        {"message": "x" * 2001},
        {"history": [{"role": "user", "content": "hi"}] * 6},
        {"profile": {"unknown_slot": 1}},
        {"profile": {"occasion": "birthday"}},
        {"catalog": {"materials": ["m"] * 51}},
        {"catalog": {"styles": [""]}},
        {"catalog": {"gemstones": ["x" * 81]}},
        {"catalog": {"other": []}},
        {"language": "fr"},
    ],
)
def test_analyze_validation_errors(api, patch):
    r = api.post("/v1/analyze", json={**BODY, **patch}, headers=HEADERS)
    assert_error(r, 400, "INVALID_REQUEST", "/v1/analyze")  # same mapping as the other routes


def test_analyze_accepts_full_request(api, analyzer):
    body = {
        **BODY,
        "history": [{"role": "user", "content": "xin chào"}],
        "profile": {"occasion": "proposal", "material": ["silver_925"], "quantity": 2},
        "catalog": CATALOG,
    }
    assert api.post("/v1/analyze", json=body, headers=HEADERS).status_code == 200
    assert analyzer.requests[0].catalog is not None


def test_analyze_timeout_is_504(engine, analyzer, monkeypatch):
    monkeypatch.setenv("ANALYZE_TIMEOUT_SECONDS", "0.05")
    from app.core import config

    config.get_settings.cache_clear()
    analyzer.delay = 1.0
    with TestClient(create_app(engine, analyzer)) as c:
        r = c.post("/v1/analyze", json=BODY, headers=HEADERS)
    assert_error(r, 504, "ANALYZE_TIMEOUT", "/v1/analyze")


def test_analyze_provider_error_is_503(api, analyzer):
    analyzer.error = llm_unavailable()
    assert_error(
        api.post("/v1/analyze", json=BODY, headers=HEADERS), 503, "LLM_UNAVAILABLE", "/v1/analyze"
    )


def test_analyze_invalid_output_is_502(api, analyzer):
    analyzer.error = analyze_invalid_output()
    assert_error(
        api.post("/v1/analyze", json=BODY, headers=HEADERS),
        502,
        "ANALYZE_INVALID_OUTPUT",
        "/v1/analyze",
    )


def test_analyze_without_analyzer_is_503_and_health_stays_up(engine, monkeypatch):
    def boom(_settings):
        raise RuntimeError("no client")

    monkeypatch.setattr("app.main.build_analyzer", boom)
    with TestClient(create_app(engine)) as c:
        assert c.get("/health").status_code == 200
        r = c.post("/v1/analyze", json=BODY, headers=HEADERS)
    assert_error(r, 503, "LLM_UNAVAILABLE", "/v1/analyze")


def test_analyze_does_not_log_message_content(api, caplog):
    secret_text = "SECRET-MESSAGE-0912345678"
    with caplog.at_level(logging.DEBUG):
        api.post("/v1/analyze", json={**BODY, "message": secret_text}, headers=HEADERS)
    assert secret_text not in caplog.text
    assert "message analyzed" in caplog.text


def test_openapi_documents_analyze_errors():
    app = create_app()
    schema = app.openapi()
    responses = schema["paths"]["/v1/analyze"]["post"]["responses"]
    assert {"200", "401", "502", "503", "504"} <= set(responses)


# ------------------------------------------------------------------ ClaudeAnalyzer
class FakeMessages:
    def __init__(self, text: str | None, error: Exception | None = None) -> None:
        self.text, self.error = text, error
        self.calls: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        blocks = [SimpleNamespace(type="text", text=self.text)] if self.text is not None else []
        return SimpleNamespace(content=blocks)


class FakeAnthropic:
    def __init__(self, text: str | None, error: Exception | None = None) -> None:
        self.messages = FakeMessages(text, error)

    async def close(self) -> None:
        return None


def claude(text: str | None, env: dict[str, str] | None = None, error: Exception | None = None):
    client = FakeAnthropic(text, error)
    return ClaudeAnalyzer(load_settings({**ANTHROPIC_ENV, **(env or {})}), client), client


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def test_claude_request_shape():
    analyzer, client = claude(json.dumps(output(occasion="proposal")))
    result = run(
        analyzer.analyze(AnalyzeRequest(message="nhẫn cầu hôn", catalog=Catalog(**CATALOG)))
    )
    call = client.messages.calls[0]
    assert call["model"] == "claude-haiku-5-5" and call["max_tokens"] == 800
    assert call["thinking"] == {"type": "disabled"}
    assert call["output_config"]["effort"] == "low"
    fmt = call["output_config"]["format"]
    assert fmt["type"] == "json_schema" and fmt["schema"]["additionalProperties"] is False
    props = fmt["schema"]["properties"]["slots"]["properties"]
    assert props["material"]["items"]["enum"] == CATALOG["materials"]
    assert props["gemstone"]["items"]["enum"] == [*CATALOG["gemstones"], "none"]
    assert props["style"]["items"]["enum"] == CATALOG["styles"]
    assert call["messages"][0]["role"] == "user" and "<message>" in call["messages"][0]["content"]
    assert result.slots.occasion == "proposal"
    # no numeric ranges / item counts in the schema
    flat = json.dumps(fmt["schema"])
    for keyword in ("minimum", "maximum", "minItems", "maxItems", "minLength", "maxLength"):
        assert keyword not in flat


def test_claude_thinking_default_and_effort_overrides():
    analyzer, client = claude(
        json.dumps(output()), {"LLM_THINKING": "default", "ANALYZE_EFFORT": "xhigh"}
    )
    run(analyzer.analyze(AnalyzeRequest(message="chào")))
    call = client.messages.calls[0]
    assert "thinking" not in call and call["output_config"]["effort"] == "xhigh"


def test_claude_without_catalog_uses_free_strings():
    analyzer, client = claude(json.dumps(output(material=["silver_925"])))
    result = run(analyzer.analyze(AnalyzeRequest(message="nhẫn bạc")))
    props = client.messages.calls[0]["output_config"]["format"]["schema"]["properties"]
    assert props["slots"]["properties"]["material"]["items"] == {"type": "string"}
    assert result.slots.material == ["silver_925"]


def test_claude_moves_out_of_catalog_values_to_unmatched():
    raw = output(
        material=["silver_925", "platinum"], gemstone=["diamond", "none"], style=["Minimal"]
    )
    analyzer, _ = claude(json.dumps(raw))
    result = run(analyzer.analyze(AnalyzeRequest(message="x", catalog=Catalog(**CATALOG))))
    assert result.slots.material == ["silver_925"]
    assert result.slots.gemstone == ["none"]
    assert result.slots.style == ["minimal"]  # case-insensitive match to the listed value
    assert result.unmatched == ["platinum", "diamond"]


def test_claude_empty_catalog_list_allows_no_value():
    catalog = Catalog(materials=[], gemstones=["cz"], styles=["minimal"])
    schema = build_schema(catalog)
    # Non-nullable on the wire (union limit); anything returned is moved out of the slot.
    assert schema["properties"]["slots"]["properties"]["material"] == {
        "type": "array",
        "items": {"type": "string"},
    }
    text = json.dumps({**output(), "slots": {**output()["slots"], "material": ["gold_24k"]}})
    result = parse_result(text, AnalyzeRequest(message="nhẫn vàng 24k", catalog=catalog))
    assert result.slots.material is None and "gold_24k" in result.unmatched


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "",
        None,
        json.dumps({**output(), "extra": 1}),
        json.dumps({**output(), "intents": []}),
        json.dumps({**output(), "intents": [{"name": "recommend_ring", "confidence": 1.5}]}),
        json.dumps({**output(), "intents": [{"name": "buy_now", "confidence": 0.5}]}),
        json.dumps({**output(), "intents": [{"name": "greeting", "confidence": 0.5}] * 3}),
        json.dumps({**output(), "slots": {"occasion": "proposal"}}),
        json.dumps({**output(), "missing_slots": ["shoe_size"]}),
    ],
)
def test_claude_invalid_output_is_502(text):
    analyzer, _ = claude(text)
    with pytest.raises(Exception) as caught:
        run(analyzer.analyze(AnalyzeRequest(message="x")))
    assert (caught.value.http_status, caught.value.failure_code) == (502, "ANALYZE_INVALID_OUTPUT")  # type: ignore[attr-defined]


def test_claude_provider_error_is_503():
    analyzer, _ = claude(None, error=ConnectionError("down"))
    with pytest.raises(Exception) as caught:
        run(analyzer.analyze(AnalyzeRequest(message="x")))
    assert (caught.value.http_status, caught.value.failure_code) == (503, "LLM_UNAVAILABLE")  # type: ignore[attr-defined]


def test_build_analyzer_picks_provider_without_network():
    assert isinstance(build_analyzer(load_settings(ANTHROPIC_ENV)), ClaudeAnalyzer)
    assert isinstance(build_analyzer(load_settings(BASE_ENV)), OpenAIAnalyzer)


def test_schema_enums_match_models():
    schema = build_schema(None)
    names = schema["properties"]["intents"]["items"]["properties"]["name"]["enum"]
    assert names == list(get_args(IntentName)) and len(names) == 10
    topic = schema["properties"]["slots"]["properties"]["topic"]
    # Nullable enums are anyOf [enum, null]: Claude rejects `type: [kind, "null"]` + `enum`.
    assert topic == {"anyOf": [{"type": "string", "enum": list(get_args(Topic))}, {"type": "null"}]}
    assert len(get_args(Topic)) == 20
    quantity = schema["properties"]["slots"]["properties"]["quantity"]
    assert quantity == {"anyOf": [{"type": "integer", "enum": [1, 2]}, {"type": "null"}]}
    assert schema["properties"]["slots"]["required"] == SLOTS and len(SLOTS) == 14
    assert set(NeedProfile.model_fields) == set(SLOTS)


def _union_count(node: Any) -> int:
    if isinstance(node, dict):
        own = 1 if ("anyOf" in node or isinstance(node.get("type"), list)) else 0
        return own + sum(_union_count(v) for v in node.values())
    if isinstance(node, list):
        return sum(_union_count(v) for v in node)
    return 0


@pytest.mark.parametrize(
    "catalog",
    [None, Catalog(materials=["silver_925"], gemstones=["cz"], styles=["minimal"])],
)
def test_schema_stays_under_claude_union_limit(catalog):
    # Claude rejects schemas with more than 16 nullable / union-typed parameters (live 400).
    assert _union_count(build_schema(catalog)) <= 16


def test_normalize_wire_turns_empty_lists_and_zero_budget_into_null():
    wire = {
        "slots": {
            "material": [],
            "gemstone": ["none"],
            "style": [],
            "budget_vnd": {"min": 0, "max": 10_000_000},
        }
    }
    slots = normalize_wire(wire)["slots"]
    assert slots["material"] is None and slots["style"] is None
    assert slots["gemstone"] == ["none"]
    assert slots["budget_vnd"] == {"min": None, "max": 10_000_000}
    no_budget = normalize_wire({"slots": {"budget_vnd": {"min": 0, "max": 0}}})["slots"]
    assert no_budget["budget_vnd"] is None


# ------------------------------------------------------------------ OpenAIAnalyzer
class FakeCompletions:
    def __init__(self, text: str) -> None:
        self.text = text
        self.calls: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        message = SimpleNamespace(content=self.text)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def test_openai_request_shape():
    completions = FakeCompletions(json.dumps(output(occasion="gift")))
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    analyzer = OpenAIAnalyzer(load_settings(BASE_ENV), client)
    result = run(analyzer.analyze(AnalyzeRequest(message="quà tặng", catalog=Catalog(**CATALOG))))
    call = completions.calls[0]
    fmt = call["response_format"]
    assert fmt["type"] == "json_schema"
    assert fmt["json_schema"]["name"] == "memora_analysis" and fmt["json_schema"]["strict"] is True
    assert call["messages"][0]["role"] == "system"
    assert result.slots.occasion == "gift"


# ------------------------------------------------------------------ needProfile prompt
def test_need_profile_block_vi():
    req = QueryRequest(
        question="Q",
        needProfile=NeedProfile(
            occasion="proposal",
            budget_vnd={"min": None, "max": 10_000_000},
            material=["silver_925"],
            gemstone=[],
            ring_size="12",
        ),
    )
    text = build_user_prompt(req)
    assert "Thông tin khách đã cung cấp:" in text
    assert "- occasion: proposal" in text
    assert "- budget_vnd: ? - 10,000,000 VND" in text
    assert "- material: silver_925" in text and "- ring_size: 12" in text
    assert "gemstone" not in text and "recipient" not in text  # null / empty values are skipped
    assert text.startswith("Không có danh sách sản phẩm")  # product block unchanged


def test_need_profile_block_en_and_empty():
    en = QueryRequest(question="Q", language="en", needProfile=NeedProfile(quantity=2))
    assert "What the customer told us:\n- quantity: 2" in build_user_prompt(en)
    empty = QueryRequest(question="Q", needProfile=NeedProfile())
    assert build_user_prompt(empty) == build_user_prompt(QueryRequest(question="Q"))


def test_need_profile_rejects_unknown_keys(client):
    body = {"question": "Q", "needProfile": {"phone": "0912345678"}}
    r = client.post("/v1/query", json=body, headers=HEADERS)
    assert r.status_code == 400 and r.json()["code"] == "INVALID_REQUEST"


def test_query_accepts_need_profile(client, engine):
    body = {"question": "Q", "needProfile": {"occasion": "gift"}}
    assert client.post("/v1/query", json=body, headers=HEADERS).status_code == 200
    assert engine.queries[0].needProfile is not None


# ------------------------------------------------------------------ config
def test_analyze_config_defaults():
    s = load_settings(ANTHROPIC_ENV)
    assert s.analyze_timeout_seconds == 5.0 and s.analyze_effort == "low"
    openai = load_settings(BASE_ENV)
    assert openai.analyze_effort == ""  # no effort parameter on the OpenAI-compatible path


def test_analyze_config_overrides():
    s = load_settings(
        {**ANTHROPIC_ENV, "ANALYZE_TIMEOUT_SECONDS": "2.5", "ANALYZE_EFFORT": " High "}
    )
    assert s.analyze_timeout_seconds == 2.5 and s.analyze_effort == "high"
    ok = {**ANTHROPIC_ENV, "ANALYZE_EFFORT": "max", "LLM_THINKING": "default"}
    assert load_settings(ok).analyze_effort == "max"


@pytest.mark.parametrize(
    ("patch", "message"),
    [
        ({"ANALYZE_TIMEOUT_SECONDS": "abc"}, "ANALYZE_TIMEOUT_SECONDS must be a number"),
        ({"ANALYZE_TIMEOUT_SECONDS": "0"}, "ANALYZE_TIMEOUT_SECONDS must be positive"),
        ({"ANALYZE_TIMEOUT_SECONDS": "-1"}, "ANALYZE_TIMEOUT_SECONDS must be positive"),
        ({"ANALYZE_TIMEOUT_SECONDS": "nan"}, "ANALYZE_TIMEOUT_SECONDS must be positive"),
        ({"ANALYZE_EFFORT": "fast"}, "ANALYZE_EFFORT must be empty or one of"),
        ({"ANALYZE_EFFORT": "xhigh"}, "needs LLM_THINKING=default"),
        ({"ANALYZE_EFFORT": "max", "LLM_THINKING": "off"}, "needs LLM_THINKING=default"),
    ],
)
def test_analyze_config_rejects(patch, message):
    with pytest.raises(ConfigError, match=message):
        load_settings({**ANTHROPIC_ENV, **patch})


def test_analyze_effort_only_with_anthropic():
    with pytest.raises(ConfigError, match="only supported with LLM_PROVIDER=anthropic"):
        load_settings({**BASE_ENV, "ANALYZE_EFFORT": "low"})


def test_analysis_prompt_carries_today_for_relative_dates():
    from datetime import date

    from app.analysis.prompts import build_user_prompt as build_analysis_prompt

    text = build_analysis_prompt(AnalyzeRequest(message="cần trước 14/2"), today=date(2026, 11, 25))
    assert text.startswith("<today>2026-11-25</today>")
    assert text.rstrip().endswith("</message>")


@pytest.mark.parametrize(
    ("intent", "slots", "model_missing", "expected"),
    [
        ("after_sales_issue", {"issue_type": "resize_wanted"}, ["product_ref"], []),
        ("after_sales_issue", {}, [], ["issue_type"]),
        ("recommend_ring", {"budget_vnd": {"min": None, "max": 10**7}}, ["occasion"], []),
        ("recommend_ring", {}, [], ["occasion", "budget_vnd"]),
        ("price_question", {}, [], ["product_ref"]),
        ("knowledge_question", {"topic": "care"}, ["topic"], []),
    ],
)
def test_missing_slots_follow_the_plan_rule_not_the_model(intent, slots, model_missing, expected):
    out = output(**slots)
    out["intents"] = [{"name": intent, "confidence": 0.9}]
    out["missing_slots"] = model_missing
    out["clarifying_question"] = "Bạn cho mình biết thêm nhé?"
    result = parse_result(json.dumps(out), AnalyzeRequest(message="x"))
    assert result.missing_slots == expected
    assert (result.clarifying_question is None) == (expected == [])


def test_claude_omitted_catalog_list_does_not_constrain():
    catalog = Catalog(materials=["silver", "gold"], gemstones=["sapphire"])  # styles omitted
    schema = build_schema(catalog)
    assert schema["properties"]["slots"]["properties"]["style"] == {
        "type": "array",
        "items": {"type": "string"},
    }
    text = json.dumps(
        {**output(), "slots": {**output()["slots"], "style": ["minimal"], "material": ["silver"]}}
    )
    result = parse_result(text, AnalyzeRequest(message="nhẫn bạc tối giản", catalog=catalog))
    assert result.slots.style == ["minimal"] and result.slots.material == ["silver"]
    assert "minimal" not in result.unmatched


# ------------------------------------------------------------------ language decided in code
def test_analyze_language_comes_from_the_message(api, analyzer):
    # The caller says vi and the model says vi, but the message is English.
    body = {"message": "I want a gold wedding ring please", "language": "vi"}
    r = api.post("/v1/analyze", json=body, headers=HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["language"] == "en"
    assert analyzer.requests[-1].language == "en"  # the model gets the decided language


def test_analyze_unclear_message_keeps_the_hint_then_the_model(api, analyzer):
    r = api.post("/v1/analyze", json={"message": "BAR_001_SW", "language": "en"}, headers=HEADERS)
    assert r.json()["data"]["language"] == "en"
    r = api.post("/v1/analyze", json={"message": "BAR_001_SW"}, headers=HEADERS)
    assert r.json()["data"]["language"] == "vi"  # FakeAnalyzer answers vi
    assert analyzer.requests[-1].language is None
