from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core import config
from app.main import create_app
from app.schemas import DocumentStatus, QueryData, QueryRequest, Reference

SECRET = "test-secret-0123456789abcdef"
HEADERS = {"X-Memora-Lightrag-Secret": SECRET}
BASE_ENV = {
    "LIGHTRAG_SHARED_SECRET": SECRET,
    "S3_ENDPOINT": "http://garage.test:3900",
    "S3_REGION": "garage",
    "S3_BUCKET": "memora-knowledge",
    "S3_ACCESS_KEY_ID": "GKtest",
    "S3_SECRET_ACCESS_KEY": "test-secret-key",
    "LLM_API_KEY": "sk-test",
    "LLM_MODEL": "openai/gpt-4o-mini",
    "EMBEDDING_MODEL": "openai/text-embedding-3-small",
    "EMBEDDING_DIM": "8",
    "LIGHTRAG_VECTOR_STORAGE": "NanoVectorDBStorage",
    "LIGHTRAG_GRAPH_STORAGE": "NetworkXStorage",
    "LIGHTRAG_DOCS_ENABLED": "true",
}


class FakeEngine:
    """In-memory stand-in for LightRagEngine."""

    def __init__(self) -> None:
        self.ready = True
        self.workspace = "memora_consultation"
        self.model = "openai/gpt-4o-mini"
        self.docs: dict[str, DocumentStatus] = {}
        self.indexed_text: dict[str, str] = {}
        self.queries: list[QueryRequest] = []
        self.fail_next_index = False

    async def index(self, doc_id: str, text: str, file_path: str) -> DocumentStatus:
        status = "FAILED" if self.fail_next_index else "INDEXED"
        self.fail_next_index = False
        self.indexed_text[doc_id] = text
        self.docs[doc_id] = DocumentStatus(
            docId=doc_id, status=status, chunksCount=1, contentLength=len(text)
        )
        return self.docs[doc_id]

    async def status(self, doc_id: str) -> DocumentStatus | None:
        return self.docs.get(doc_id)

    async def delete(self, doc_id: str) -> bool:
        return self.docs.pop(doc_id, None) is not None

    async def query(self, request: QueryRequest) -> QueryData:
        self.queries.append(request)
        return QueryData(
            answer="Bạc 925 nên lau khô sau khi dùng.",
            answered=True,
            mode=request.mode,
            references=[Reference(referenceId="1", filePath="care_guide/Bảo quản")],
            latencyMs=5,
            model=self.model,
        )


@pytest.fixture(autouse=True)
def env(monkeypatch):
    for key, value in BASE_ENV.items():
        monkeypatch.setenv(key, value)
    config.get_settings.cache_clear()
    yield
    config.get_settings.cache_clear()


@pytest.fixture
def engine() -> FakeEngine:
    return FakeEngine()


@pytest.fixture
def client(engine):
    with TestClient(create_app(engine)) as c:
        yield c
