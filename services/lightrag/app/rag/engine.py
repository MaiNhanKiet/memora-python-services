"""LightRAG wrapper. The index holds ACTIVE knowledge only: the Experience service indexes a
document when a Manager activates it and deletes it on deactivation (MF01-BR20, NFR-S-01)."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from functools import partial
from typing import Any, Protocol

from ..core.config import Settings
from ..core.errors import (
    index_unavailable,
    indexing_failed,
    llm_unavailable,
    query_timeout,
)
from ..schemas import (
    Catalog,
    DocumentStatus,
    QueryData,
    QueryRequest,
    Reference,
    SuggestedFilters,
)
from .prompts import FILTERS_CLOSE, FILTERS_OPEN, build_user_prompt, system_prompt

logger = logging.getLogger("memora.lightrag.engine")

_STATUS = {
    "pending": "PENDING",
    "parsing": "PROCESSING",
    "analyzing": "PROCESSING",
    "preprocessed": "PROCESSING",
    "processing": "PROCESSING",
    "processed": "INDEXED",
    "failed": "FAILED",
}


_FILTERS = re.compile(re.escape(FILTERS_OPEN) + r"(.*?)" + re.escape(FILTERS_CLOSE), re.DOTALL)


def _pick(values: Any, allowed: list[str] | None) -> list[str]:
    if not isinstance(values, list) or not allowed:
        return []
    lowered = {a.lower(): a for a in allowed}
    out: list[str] = []
    for value in values:
        match = lowered.get(value.strip().lower()) if isinstance(value, str) else None
        if match is not None and match not in out:
            out.append(match)
    return out


def split_filters(content: str, catalog: Catalog | None) -> tuple[str, SuggestedFilters | None]:
    """Removes every <filters> tag from the answer and returns the last one, limited to the
    request catalog. No catalog -> None; a missing or unreadable tag -> empty filters."""
    found = _FILTERS.findall(content)
    text = _FILTERS.sub("", content).strip()
    if catalog is None:
        return text, None
    data: Any = {}
    if found:
        try:
            data = json.loads(found[-1])
        except ValueError:
            data = {}
    if not isinstance(data, dict):
        data = {}
    return text, SuggestedFilters(
        materials=_pick(data.get("materials"), catalog.materials),
        gemstones=_pick(data.get("gemstones"), catalog.gemstones),
    )


_REF_HEADING = re.compile(
    r"^[ \t]*(?:#{1,6}[ \t]*|\*\*)?(?:references|tài liệu tham khảo|nguồn tham khảo)"
    r"(?:\*\*)?[ \t]*:?[ \t]*(?:\*\*)?[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)
_REF_ID = re.compile(r"\[(\d+)\]")


def split_references(content: str) -> tuple[str, set[str]]:
    """Removes the references section LightRAG appends to the answer (the API returns references
    as data) and returns the ids it cites. No section or no id: nothing is cited (a "no
    information" answer must not list every retrieved document as its source)."""
    match = _REF_HEADING.search(content)
    if match is None:
        return content.strip(), set()
    cited = set(_REF_ID.findall(content[match.end() :]))
    return content[: match.start()].rstrip(), cited


class KnowledgeEngine(Protocol):
    """What the API needs from the index; tests provide a fake."""

    ready: bool
    workspace: str
    model: str

    async def index(self, doc_id: str, text: str, file_path: str) -> DocumentStatus: ...

    async def status(self, doc_id: str) -> DocumentStatus | None: ...

    async def delete(self, doc_id: str) -> bool: ...

    async def query(self, request: QueryRequest) -> QueryData: ...


def _field(raw: Any, name: str) -> Any:
    # JSON doc-status storages return plain dicts; typed storages return DocProcessingStatus.
    return raw.get(name) if isinstance(raw, dict) else getattr(raw, name, None)


def _status(doc_id: str, raw: Any) -> DocumentStatus:
    value = _field(raw, "status")
    value = getattr(value, "value", value)
    return DocumentStatus(
        docId=doc_id,
        status=_STATUS.get(str(value).lower(), "PROCESSING"),
        chunksCount=_field(raw, "chunks_count"),
        contentLength=_field(raw, "content_length"),
        error=_field(raw, "error_msg"),
    )


class LightRagEngine:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._rag: Any = None
        self.ready = False
        self.workspace = settings.workspace
        self.model = settings.llm_model

    async def start(self) -> None:
        from lightrag import LightRAG
        from lightrag.llm.openai import openai_complete_if_cache, openai_embed
        from lightrag.utils import EmbeddingFunc

        s = self._settings

        if s.llm_provider == "anthropic":
            # Native Claude Messages API (the OpenAI-compatible endpoint rejects the
            # json_object response_format LightRAG sends for keyword extraction).
            from lightrag.llm.anthropic import anthropic_complete_if_cache

            async def llm(
                prompt: str,
                system_prompt: str | None = None,
                history_messages: list[dict[str, Any]] | None = None,
                **kwargs: Any,
            ) -> str:
                if s.llm_thinking == "off":
                    kwargs.setdefault("thinking", {"type": "disabled"})
                if s.llm_effort:
                    kwargs.setdefault("output_config", {"effort": s.llm_effort})
                return await anthropic_complete_if_cache(
                    s.llm_model,
                    prompt,
                    system_prompt=system_prompt,
                    history_messages=history_messages or [],
                    base_url=s.llm_base_url or None,
                    api_key=s.llm_api_key,
                    **kwargs,
                )

        else:

            async def llm(
                prompt: str,
                system_prompt: str | None = None,
                history_messages: list[dict[str, Any]] | None = None,
                **kwargs: Any,
            ) -> str:
                return await openai_complete_if_cache(
                    s.llm_model,
                    prompt,
                    system_prompt=system_prompt,
                    history_messages=history_messages or [],
                    base_url=s.llm_base_url,
                    api_key=s.llm_api_key,
                    **kwargs,
                )

        embed = EmbeddingFunc(
            embedding_dim=s.embedding_dim,
            max_token_size=8192,
            func=partial(
                openai_embed.func,
                model=s.embedding_model,
                base_url=s.embedding_base_url,
                api_key=s.embedding_api_key,
            ),
        )
        self._rag = LightRAG(
            working_dir=s.working_dir,
            workspace=s.workspace,
            kv_storage="JsonKVStorage",
            doc_status_storage="JsonDocStatusStorage",
            vector_storage=s.vector_storage,
            graph_storage=s.graph_storage,
            llm_model_func=llm,
            llm_model_name=s.llm_model,
            embedding_func=embed,
            # No cached chat answers: a cached answer survives a deactivated document and
            # ignores the catalog, traits and history of the turn. Indexing keeps its cache.
            enable_llm_cache=False,
            enable_llm_cache_for_entity_extract=True,
            addon_params={"language": "Vietnamese"},
        )
        await self._rag.initialize_storages()
        self.ready = True
        logger.info(
            "index ready",
            extra={
                "ctx": {
                    "workspace": s.workspace,
                    "vector": s.vector_storage,
                    "graph": s.graph_storage,
                }
            },
        )

    async def stop(self) -> None:
        if self._rag is not None:
            await self._rag.finalize_storages()
        self.ready = False

    def _require(self) -> Any:
        if not self.ready or self._rag is None:
            raise index_unavailable()
        return self._rag

    async def status(self, doc_id: str) -> DocumentStatus | None:
        rag = self._require()
        found = await rag.aget_docs_by_ids([doc_id])
        raw = found.get(doc_id) if found else None
        return _status(doc_id, raw) if raw is not None else None

    async def index(self, doc_id: str, text: str, file_path: str) -> DocumentStatus:
        rag = self._require()
        try:
            await rag.ainsert(text, ids=[doc_id], file_paths=[file_path])
        except Exception as exc:  # noqa: BLE001 - provider/storage errors surface as 502
            logger.warning(
                "indexing failed", extra={"ctx": {"docId": doc_id, "error": type(exc).__name__}}
            )
            raise indexing_failed(type(exc).__name__) from exc
        result = await self.status(doc_id)
        if result is None or result.status == "FAILED":
            raise indexing_failed((result.error if result else None) or "not indexed")
        return result

    async def delete(self, doc_id: str) -> bool:
        rag = self._require()
        result = await rag.adelete_by_doc_id(doc_id)
        status = getattr(result, "status", "fail")
        if status == "not_found":
            return False
        if status != "success":
            raise indexing_failed(getattr(result, "message", "delete failed"))
        return True

    async def query(self, request: QueryRequest) -> QueryData:
        from lightrag import QueryParam

        rag = self._require()
        param = QueryParam(
            mode=request.mode,
            conversation_history=[t.model_dump() for t in request.history],
            user_prompt=build_user_prompt(request),
            include_references=True,
        )
        started = time.monotonic()
        try:
            result = await asyncio.wait_for(
                rag.aquery_llm(
                    request.question,
                    param=param,
                    system_prompt=system_prompt(request.language, request.mode),
                ),
                timeout=self._settings.query_timeout_seconds,
            )
        except TimeoutError as exc:
            raise query_timeout(self._settings.query_timeout_seconds) from exc
        except Exception as exc:  # noqa: BLE001 - provider errors surface as 503
            logger.warning("query failed", extra={"ctx": {"error": type(exc).__name__}})
            raise llm_unavailable() from exc
        latency = int((time.monotonic() - started) * 1000)
        content = ((result or {}).get("llm_response") or {}).get("content") or ""
        refs = ((result or {}).get("data") or {}).get("references") or []
        has_context = (result or {}).get("status") == "success"
        text, filters = split_filters(content, request.catalog if has_context else None)
        text, cited = split_references(text)
        cited_refs = [
            Reference(
                referenceId=str(r.get("reference_id", "")), filePath=str(r.get("file_path", ""))
            )
            for r in refs
            # Only the documents the answer cites.
            if isinstance(r, dict) and str(r.get("reference_id", "")) in cited
        ]
        return QueryData(
            # Without context LightRAG returns its English fail text ("...[no-context]"); the
            # caller writes its own localized "not found" line, so send no answer text.
            answer=text if has_context else "",
            suggestedFilters=filters,
            # Grounded only when the answer cites a document; "Tôi chưa có tài liệu ..." cites none.
            answered=has_context and len(cited_refs) > 0,
            mode=request.mode,
            language=request.language,
            references=cited_refs,
            latencyMs=latency,
            model=self.model,
        )
