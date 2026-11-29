"""Runs the real LightRAG library with file storages and a fake LLM/embedding (no network),
to check LightRagEngine against the actual LightRAG API."""

import asyncio
import hashlib

import numpy as np
import pytest
from conftest import BASE_ENV

from app.core.config import load_settings
from app.rag.engine import LightRagEngine
from app.schemas import QueryRequest

DIM = 8
TEXT = (
    "Bạc 925 là hợp kim gồm 92,5% bạc nguyên chất và 7,5% kim loại khác như đồng. "
    "Nhẫn bạc có thể bị xỉn màu khi tiếp xúc với hóa chất, mồ hôi hoặc không khí ẩm. "
    "Để bảo quản, nên lau nhẫn bằng khăn mềm sau khi dùng và cất trong túi kín."
)


class _FakeEmbed:
    """Mimics `openai_embed` (a decorated EmbeddingFunc exposing `.func`)."""

    @staticmethod
    async def func(texts, **_):
        rows = []
        for t in texts:
            digest = hashlib.sha256(t.encode()).digest()
            rows.append(np.frombuffer(digest[: DIM * 4], dtype=np.uint8)[:DIM].astype(float))
        return np.array(rows)


@pytest.fixture
def engine(tmp_path, monkeypatch):
    import lightrag.llm.openai as lr_openai

    async def fake_llm(model, prompt, system_prompt=None, history_messages=None, **_):
        if system_prompt and "MEMORA" in system_prompt:
            return "Nên lau nhẫn bạc bằng khăn mềm và cất trong túi kín."
        return ""  # extraction prompts: no entities, chunks are still indexed

    monkeypatch.setattr(lr_openai, "openai_complete_if_cache", fake_llm)
    monkeypatch.setattr(lr_openai, "openai_embed", _FakeEmbed())
    settings = load_settings(
        {**BASE_ENV, "EMBEDDING_DIM": str(DIM), "LIGHTRAG_WORKING_DIR": str(tmp_path)}
    )
    return LightRagEngine(settings)


def test_index_status_query_delete_with_real_lightrag(engine):
    async def scenario():
        await engine.start()
        try:
            assert engine.ready
            indexed = await engine.index("kd-care-v1", TEXT, "care_guide/Bảo quản nhẫn bạc")
            assert indexed.status == "INDEXED"
            assert (await engine.status("kd-care-v1")).status == "INDEXED"
            answer = await engine.query(
                QueryRequest(question="Bảo quản nhẫn bạc thế nào?", mode="naive")
            )
            assert answer.mode == "naive" and answer.latencyMs >= 0
            assert await engine.delete("kd-care-v1") is True
            assert await engine.status("kd-care-v1") is None
            assert await engine.delete("kd-care-v1") is False
            return answer
        finally:
            await engine.stop()

    answer = asyncio.run(scenario())
    assert isinstance(answer.answer, str)


@pytest.mark.parametrize(
    ("effort", "expected_output_config"),
    [("", None), ("low", {"effort": "low"})],
)
def test_anthropic_provider_routes_llm_calls_with_thinking_off(
    tmp_path, monkeypatch, effort, expected_output_config
):
    import lightrag.llm.anthropic as lr_anthropic
    import lightrag.llm.openai as lr_openai

    calls = []

    async def fake_claude(model, prompt, system_prompt=None, history_messages=None, **kwargs):
        calls.append(
            (
                model,
                kwargs.get("thinking"),
                kwargs.get("api_key"),
                kwargs.get("base_url"),
                kwargs.get("output_config"),
            )
        )
        if system_prompt and "MEMORA" in system_prompt:
            return "Nên lau nhẫn bạc bằng khăn mềm."
        return ""

    async def openai_must_not_be_called(*_, **__):
        raise AssertionError("OpenAI chat must not be used with LLM_PROVIDER=anthropic")

    monkeypatch.setattr(lr_anthropic, "anthropic_complete_if_cache", fake_claude)
    monkeypatch.setattr(lr_openai, "openai_complete_if_cache", openai_must_not_be_called)
    monkeypatch.setattr(lr_openai, "openai_embed", _FakeEmbed())
    settings = load_settings(
        {
            **BASE_ENV,
            "EMBEDDING_DIM": str(DIM),
            "LIGHTRAG_WORKING_DIR": str(tmp_path),
            "LLM_PROVIDER": "anthropic",
            "LLM_API_KEY": "sk-ant-test",
            "LLM_MODEL": "claude-haiku-5-5",
            "EMBEDDING_BASE_URL": "https://openrouter.ai/api/v1",
            "EMBEDDING_API_KEY": "sk-or-test",
            "LLM_EFFORT": effort,
        }
    )
    engine = LightRagEngine(settings)

    async def scenario():
        await engine.start()
        try:
            await engine.index("kd-care-v1", TEXT, "care_guide/Bảo quản nhẫn bạc")
            return await engine.query(QueryRequest(question="Bảo quản nhẫn bạc?", mode="naive"))
        finally:
            await engine.stop()

    answer = asyncio.run(scenario())
    assert calls, "the Claude binding was never called"
    assert {c[0] for c in calls} == {"claude-haiku-5-5"}
    assert all(c[1] == {"type": "disabled"} for c in calls)
    assert all(c[2] == "sk-ant-test" and c[3] is None for c in calls)
    assert all(c[4] == expected_output_config for c in calls)
    assert answer.answer
