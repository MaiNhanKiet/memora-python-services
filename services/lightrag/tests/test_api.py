import re

import pytest
from conftest import HEADERS

from app.core.errors import object_not_found
from app.storage import s3 as storage

ISO_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")
TEXT = (
    "Bạc 925 là hợp kim gồm 92,5% bạc nguyên chất. Nên lau nhẫn bằng khăn mềm và cất "
    "riêng trong túi kín để hạn chế xỉn màu."
).encode()
BODY = {
    "docId": "kd-1-v1",
    "sourceKey": "knowledge/documents/1/v1/source.md",
    "contentType": "text/markdown",
    "title": "Bảo quản nhẫn bạc",
    "documentType": "care_guide",
}


def assert_error(r, status, code, path):
    assert r.status_code == status, r.text
    body = r.json()
    assert set(body) == {"statusCode", "code", "message", "path", "timestamp"}
    assert body["statusCode"] == status and body["code"] == code and body["path"] == path
    assert ISO_UTC.match(body["timestamp"])


@pytest.fixture
def stored(monkeypatch):
    objects = {BODY["sourceKey"]: TEXT}

    def get_object(key):
        if key not in objects:
            raise object_not_found(key)
        return objects[key]

    monkeypatch.setattr(storage, "get_object", get_object)
    return objects


def test_health_is_public(client, monkeypatch):
    monkeypatch.setattr(storage, "check", lambda: True)
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"statusCode", "message", "data"}
    assert body["data"] == {
        "status": "UP",
        "index": True,
        "storage": True,
        "vectorStorage": "NanoVectorDBStorage",
        "graphStorage": "NetworkXStorage",
    }


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("post", "/v1/documents/index"),
        ("get", "/v1/documents/kd-1-v1"),
        ("delete", "/v1/documents/kd-1-v1"),
        ("post", "/v1/query"),
    ],
)
def test_secret_required_before_validation(client, method, path):
    for headers in ({}, {"X-Memora-Lightrag-Secret": "wrong"}):
        kwargs = {"headers": headers}
        if method == "post":
            kwargs["json"] = {}
        assert_error(getattr(client, method)(path, **kwargs), 401, "UNAUTHORIZED", path)


def test_index_then_reuse(client, engine, stored):
    r = client.post("/v1/documents/index", json=BODY, headers={**HEADERS, "X-Request-Id": "r-1"})
    assert r.status_code == 200, r.text
    assert r.headers["X-Request-Id"] == "r-1"
    data = r.json()["data"]
    assert data["status"] == "INDEXED" and data["reused"] is False
    assert data["workspace"] == "memora_consultation"
    assert engine.indexed_text["kd-1-v1"].startswith("Bạc 925")

    again = client.post("/v1/documents/index", json=BODY, headers=HEADERS)
    assert again.json()["data"]["reused"] is True


def test_index_retries_a_failed_document(client, engine, stored):
    engine.fail_next_index = True
    first = client.post("/v1/documents/index", json=BODY, headers=HEADERS)
    assert first.json()["data"]["status"] == "FAILED"
    second = client.post("/v1/documents/index", json=BODY, headers=HEADERS)
    assert second.json()["data"]["status"] == "INDEXED"
    assert second.json()["data"]["reused"] is False


@pytest.mark.parametrize(
    ("patch", "field"),
    [
        ({"contentType": "application/msword"}, "contentType"),
        ({"documentType": "secret"}, "documentType"),
        ({"docId": "bad id!"}, "docId"),
        ({"sourceKey": "../etc/passwd"}, "sourceKey"),
    ],
)
def test_index_validation(client, patch, field):
    r = client.post("/v1/documents/index", json={**BODY, **patch}, headers=HEADERS)
    assert_error(r, 400, "INVALID_REQUEST", "/v1/documents/index")
    assert field in r.json()["message"]


def test_index_missing_object(client, stored):
    r = client.post(
        "/v1/documents/index", json={**BODY, "sourceKey": "knowledge/none.md"}, headers=HEADERS
    )
    assert_error(r, 404, "OBJECT_NOT_FOUND", "/v1/documents/index")


def test_index_empty_and_unreadable(client, stored):
    stored[BODY["sourceKey"]] = b"   short   "
    assert_error(
        client.post("/v1/documents/index", json=BODY, headers=HEADERS),
        422,
        "DOCUMENT_EMPTY",
        "/v1/documents/index",
    )
    stored[BODY["sourceKey"]] = b"\xff\xfe\xfa" * 40
    assert_error(
        client.post("/v1/documents/index", json=BODY, headers=HEADERS),
        422,
        "DOCUMENT_UNREADABLE",
        "/v1/documents/index",
    )


def test_status_and_delete(client, stored):
    assert_error(
        client.get("/v1/documents/kd-1-v1", headers=HEADERS),
        404,
        "DOCUMENT_NOT_FOUND",
        "/v1/documents/kd-1-v1",
    )
    client.post("/v1/documents/index", json=BODY, headers=HEADERS)
    assert (
        client.get("/v1/documents/kd-1-v1", headers=HEADERS).json()["data"]["status"] == "INDEXED"
    )
    first = client.delete("/v1/documents/kd-1-v1", headers=HEADERS).json()["data"]
    second = client.delete("/v1/documents/kd-1-v1", headers=HEADERS).json()["data"]
    assert first == {"docId": "kd-1-v1", "deleted": True}
    assert second == {"docId": "kd-1-v1", "deleted": False}


def test_query_passes_candidates_and_history(client, engine):
    body = {
        "question": "Nhẫn bạc có bị xỉn không?",
        "history": [{"role": "user", "content": "Tôi muốn mua nhẫn cặp"}],
        "productCandidates": [
            {
                "id": "BAR_001_SW",
                "name": "Bar Soundwave",
                "priceFrom": 1200000,
                "material": "Bạc 925",
            }
        ],
    }
    r = client.post("/v1/query", json=body, headers=HEADERS)
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["answered"] is True and data["mode"] == "mix"
    assert data["references"] == [{"referenceId": "1", "filePath": "care_guide/Bảo quản"}]
    sent = engine.queries[0]
    assert sent.productCandidates[0].id == "BAR_001_SW" and sent.history[0].role == "user"


@pytest.mark.parametrize(
    "patch",
    [
        {"question": ""},
        {"history": [{"role": "user", "content": "x"}] * 11},
        {"history": [{"role": "system", "content": "x"}]},
        {"mode": "bypass"},
        {"language": "fr"},
    ],
)
def test_query_validation(client, patch):
    r = client.post("/v1/query", json={"question": "Xin chào", **patch}, headers=HEADERS)
    assert_error(r, 400, "INVALID_REQUEST", "/v1/query")


def test_index_not_ready_is_503(client, engine):
    engine.ready = False

    async def not_ready(_):
        from app.core.errors import index_unavailable

        raise index_unavailable()

    engine.query = not_ready
    assert_error(
        client.post("/v1/query", json={"question": "Xin chào"}, headers=HEADERS),
        503,
        "INDEX_UNAVAILABLE",
        "/v1/query",
    )


def test_docs_toggle(client, monkeypatch):
    from app.core import config

    assert client.get("/docs").status_code == 200
    paths = set(client.get("/openapi.json").json()["paths"])
    assert {"/health", "/v1/documents/index", "/v1/documents/{docId}", "/v1/query"} <= paths
    monkeypatch.setenv("LIGHTRAG_DOCS_ENABLED", "false")
    config.get_settings.cache_clear()
    assert client.get("/docs").status_code == 404


# ------------------------------------------------------------------ language of the answer
def test_query_answers_in_the_language_of_the_question(client, engine):
    body = {"question": "How much is a silver couple ring?", "language": "vi"}
    r = client.post("/v1/query", json=body, headers=HEADERS)
    assert r.status_code == 200, r.text
    assert engine.queries[-1].language == "en"


def test_query_keeps_the_request_language_when_the_question_does_not_tell(client, engine):
    r = client.post(
        "/v1/query", json={"question": "BAR_001_SW?", "language": "en"}, headers=HEADERS
    )
    assert r.status_code == 200, r.text
    assert engine.queries[-1].language == "en"
    r = client.post("/v1/query", json={"question": "nhẫn bạc giá bao nhiêu"}, headers=HEADERS)
    assert engine.queries[-1].language == "vi"
