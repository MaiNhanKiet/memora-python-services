import pytest
from conftest import BASE_ENV

from app.core.config import ConfigError, load_settings
from app.core.errors import ServiceError
from app.rag.extract import extract_text
from app.rag.prompts import build_user_prompt, system_prompt
from app.schemas import QueryRequest


def test_config_defaults_and_overrides():
    s = load_settings(BASE_ENV)
    assert s.llm_provider == "openai" and s.llm_thinking == "off"
    assert s.llm_base_url == "https://openrouter.ai/api/v1"
    assert s.embedding_base_url == s.llm_base_url and s.embedding_api_key == "sk-test"
    assert s.embedding_dim == 8 and s.workspace == "memora_consultation"
    assert s.query_timeout_seconds == 18.0 and s.docs_enabled is True


ANTHROPIC_ENV = {
    **BASE_ENV,
    "LLM_PROVIDER": "anthropic",
    "LLM_API_KEY": "sk-ant-test",
    "LLM_MODEL": "claude-haiku-5-5",
    "EMBEDDING_BASE_URL": "https://openrouter.ai/api/v1",
    "EMBEDDING_API_KEY": "sk-or-test",
}


def test_config_anthropic_llm_with_separate_embedding_provider():
    s = load_settings(ANTHROPIC_ENV)
    assert (s.llm_provider, s.llm_model, s.llm_api_key) == (
        "anthropic",
        "claude-haiku-5-5",
        "sk-ant-test",
    )
    assert s.llm_base_url == ""  # Anthropic SDK default endpoint
    assert s.embedding_base_url == "https://openrouter.ai/api/v1"
    assert s.embedding_api_key == "sk-or-test"
    assert load_settings({**ANTHROPIC_ENV, "LLM_THINKING": "default"}).llm_thinking == "default"
    assert s.llm_effort == ""  # model default


@pytest.mark.parametrize(
    ("patch", "effort"),
    [
        ({"LLM_EFFORT": "low"}, "low"),
        ({"LLM_EFFORT": " High "}, "high"),
        ({"LLM_EFFORT": "max", "LLM_THINKING": "default"}, "max"),
    ],
)
def test_config_anthropic_effort(patch, effort):
    assert load_settings({**ANTHROPIC_ENV, **patch}).llm_effort == effort


@pytest.mark.parametrize(
    ("patch", "message"),
    [
        ({"LLM_EFFORT": "fast"}, "LLM_EFFORT must be empty or one of"),
        ({"LLM_EFFORT": "xhigh"}, "needs LLM_THINKING=default"),
        ({"LLM_EFFORT": "max", "LLM_THINKING": "off"}, "needs LLM_THINKING=default"),
    ],
)
def test_config_anthropic_effort_rejects(patch, message):
    with pytest.raises(ConfigError, match=message):
        load_settings({**ANTHROPIC_ENV, **patch})


def test_config_effort_only_with_anthropic():
    with pytest.raises(ConfigError, match="only supported with LLM_PROVIDER=anthropic"):
        load_settings({**BASE_ENV, "LLM_EFFORT": "low"})


@pytest.mark.parametrize("missing", ["EMBEDDING_BASE_URL", "EMBEDDING_API_KEY"])
def test_config_anthropic_requires_own_embedding_provider(missing):
    with pytest.raises(ConfigError, match=missing):
        load_settings({**ANTHROPIC_ENV, missing: ""})


@pytest.mark.parametrize(
    ("patch", "message"),
    [
        ({"LLM_API_KEY": ""}, "LLM_API_KEY"),
        ({"LIGHTRAG_SHARED_SECRET": "short"}, "at least"),
        ({"EMBEDDING_DIM": "abc"}, "EMBEDDING_DIM"),
        ({"LIGHTRAG_VECTOR_STORAGE": "QdrantVectorDBStorage"}, "QDRANT_URL"),
        ({"LIGHTRAG_GRAPH_STORAGE": "Neo4JStorage"}, "NEO4J_URI"),
        ({"LIGHTRAG_VECTOR_STORAGE": "Milvus"}, "LIGHTRAG_VECTOR_STORAGE"),
        ({"LLM_PROVIDER": "gemini"}, "LLM_PROVIDER"),
        ({"LLM_THINKING": "high"}, "LLM_THINKING"),
    ],
)
def test_config_rejects(patch, message):
    with pytest.raises(ConfigError, match=message):
        load_settings({**BASE_ENV, **patch})


def test_production_storages_accept_full_config():
    env = {
        **BASE_ENV,
        "LIGHTRAG_VECTOR_STORAGE": "QdrantVectorDBStorage",
        "LIGHTRAG_GRAPH_STORAGE": "Neo4JStorage",
        "QDRANT_URL": "http://qdrant:6333",
        "NEO4J_URI": "bolt://neo4j:7687",
        "NEO4J_USERNAME": "neo4j",
        "NEO4J_PASSWORD": "pw",
    }
    s = load_settings(env)
    assert (s.vector_storage, s.graph_storage) == ("QdrantVectorDBStorage", "Neo4JStorage")


def test_extract_normalizes_text():
    raw = "  Tiêu đề  \r\n\r\n\r\n\r\nĐoạn   một\t\tcó   khoảng trắng thừa và đủ dài để index.  "
    raw = raw.encode()
    text = extract_text(raw, "text/plain")
    assert text == "Tiêu đề\n\nĐoạn một có khoảng trắng thừa và đủ dài để index."


def test_extract_rejects_bad_pdf_and_short_text():
    with pytest.raises(ServiceError) as bad:
        extract_text(b"%PDF-1.4 not really a pdf", "application/pdf")
    assert bad.value.failure_code in {"DOCUMENT_UNREADABLE", "DOCUMENT_EMPTY"}
    with pytest.raises(ServiceError) as short:
        extract_text(b"ngan", "text/plain")
    assert short.value.failure_code == "DOCUMENT_EMPTY"


@pytest.mark.parametrize(("mode", "field"), [("mix", "context_data"), ("naive", "content_data")])
def test_system_prompt_keeps_lightrag_placeholders(mode, field):
    template = system_prompt("vi", mode)
    assert template.startswith("Bạn là trợ lý tư vấn trang sức của MEMORA")
    rendered = template.format(
        response_type="Multiple Paragraphs", user_prompt="U", **{field: "CTX"}
    )
    assert "CTX" in rendered and "Không báo giá" in rendered


def test_user_prompt_lists_only_backend_candidates():
    empty = build_user_prompt(QueryRequest(question="Q"))
    assert "không giới thiệu mẫu cụ thể" in empty
    req = QueryRequest(
        question="Q",
        productCandidates=[
            {
                "id": "SIGNET_001_FP",
                "name": "Signet Fingerprint",
                "priceFrom": 2500000,
                "material": "Bạc 925",
                "gemstone": "CZ",
            }
        ],
    )
    text = build_user_prompt(req)
    assert "[SIGNET_001_FP] Signet Fingerprint" in text
    assert "giá tham khảo từ 2,500,000 VND" in text and "đá: CZ" in text


def test_user_prompt_adds_traits_and_filter_instruction_only_when_given():
    from app.schemas import Catalog

    plain = build_user_prompt(QueryRequest(question="Q"))
    assert "<filters>" not in plain and "Đặc điểm khách" not in plain
    req = QueryRequest(
        question="da ngăm thì nên chọn nhẫn nào",
        personalTraits=["da ngăm"],
        catalog=Catalog(materials=["silver", "gold"], gemstones=["ruby"]),
    )
    text = build_user_prompt(req)
    assert "Đặc điểm khách tự kể (chỉ dùng để tư vấn kiểu dáng):\n- da ngăm" in text
    assert '<filters>{"materials": [...], "gemstones": [...]}</filters>' in text
    assert '{"materials": ["silver", "gold"], "gemstones": ["ruby"]}' in text


def test_split_filters_strips_tag_and_keeps_catalog_values_only():
    from app.rag.engine import split_filters
    from app.schemas import Catalog

    catalog = Catalog(materials=["silver", "gold"], gemstones=["ruby"])
    answer = (
        "Da ngăm hợp vàng.\n"
        '<filters>{"materials": ["Gold", "platinum"], "gemstones": ["ruby", "ruby"]}</filters>'
    )
    text, filters = split_filters(answer, catalog)
    assert text == "Da ngăm hợp vàng."
    assert filters is not None and filters.materials == ["gold"] and filters.gemstones == ["ruby"]
    # Missing or broken tag -> empty advice; no catalog -> no filters, tag still removed.
    assert split_filters("Không có thẻ", catalog)[1].materials == []
    assert split_filters("x <filters>{oops</filters>", catalog)[1].gemstones == []
    assert split_filters('a <filters>{"materials": ["gold"]}</filters>', None) == ("a", None)


def test_split_references_strips_section_and_returns_cited_ids():
    from app.rag.engine import split_references

    answer = (
        "Da ngăm hợp vàng.\n\n### References\n\n- [1] Chọn nhẫn theo tông da\n- [3] Chất liệu nhẫn"
    )
    assert split_references(answer) == ("Da ngăm hợp vàng.", {"1", "3"})
    assert split_references("**References:**\n- [2] X") == ("", {"2"})
    # No section, or a heading without ids: nothing is cited.
    assert split_references("Không có mục nguồn") == ("Không có mục nguồn", set())
    assert split_references("A\n### References\n") == ("A", set())


def test_vietnamese_rules_fix_the_pronoun():
    from app.rag.prompts import _RULES_VI

    assert 'xưng "mình"' in _RULES_VI and "{" not in _RULES_VI


def test_rules_limit_questions_inside_the_answer():
    from app.rag.prompts import _RULES_EN, _RULES_VI

    assert "tối đa một câu ngắn" in _RULES_VI and "{" not in _RULES_VI
    assert "at most one short question" in _RULES_EN and "{" not in _RULES_EN


def test_product_block_says_cards_follow_when_catalog_is_sent():
    from app.schemas import Catalog

    with_catalog = build_user_prompt(
        QueryRequest(question="Q", catalog=Catalog(materials=["gold"], gemstones=["ruby"]))
    )
    assert with_catalog.startswith("Hệ thống sẽ tự tìm và hiển thị các mẫu nhẫn")
    assert "không nói là không có danh sách sản phẩm" in with_catalog
    plain = build_user_prompt(QueryRequest(question="Q"))
    assert plain.startswith("Không có danh sách sản phẩm") and "Hệ thống sẽ tự tìm" not in plain
