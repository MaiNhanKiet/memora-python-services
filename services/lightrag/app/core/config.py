"""Environment configuration with validation. Values are never logged."""

from __future__ import annotations

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache

_REQUIRED = (
    "LIGHTRAG_SHARED_SECRET",
    "S3_ENDPOINT",
    "S3_REGION",
    "S3_BUCKET",
    "S3_ACCESS_KEY_ID",
    "S3_SECRET_ACCESS_KEY",
    "LLM_API_KEY",
    "LLM_MODEL",
    "EMBEDDING_MODEL",
    "EMBEDDING_DIM",
)
MIN_SECRET_LENGTH = 16
VECTOR_STORAGES = {"QdrantVectorDBStorage", "NanoVectorDBStorage"}
GRAPH_STORAGES = {"Neo4JStorage", "NetworkXStorage"}
# openai = any OpenAI-compatible API (OpenRouter, OpenAI). anthropic = Claude Messages API.
LLM_PROVIDERS = {"openai", "anthropic"}
# off = send thinking {"type": "disabled"} (faster, LightRAG advises no reasoning for indexing);
# default = omit the field and keep the model's default. Claude models that reject a disabled
# thinking config (e.g. claude-sonnet-5-5, claude-opus-5-5) need `default`.
LLM_THINKING_MODES = {"off", "default"}
# Claude output_config.effort (thoroughness vs. tokens/latency). Empty = the model's default.
LLM_EFFORTS = ("low", "medium", "high", "xhigh", "max")
# Claude accepts a disabled thinking config only at effort `high` or below.
EFFORTS_REQUIRING_THINKING = {"xhigh", "max"}
DEFAULT_OPENAI_BASE_URL = "https://openrouter.ai/api/v1"


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Settings:
    shared_secret: str
    s3_endpoint: str
    s3_region: str
    s3_bucket: str
    s3_access_key_id: str
    s3_secret_access_key: str
    llm_base_url: str
    llm_api_key: str
    llm_model: str
    embedding_base_url: str
    embedding_api_key: str
    embedding_model: str
    embedding_dim: int
    working_dir: str = "/data"
    workspace: str = "memora_consultation"
    vector_storage: str = "QdrantVectorDBStorage"
    graph_storage: str = "Neo4JStorage"
    query_timeout_seconds: float = 18.0
    max_document_bytes: int = 20 * 1024 * 1024
    docs_enabled: bool = False
    llm_provider: str = "openai"
    llm_thinking: str = "off"
    llm_effort: str = ""
    analyze_timeout_seconds: float = 5.0
    analyze_effort: str = ""
    # /v1/ring-design/analyze (Claude only). Own model so LLM_MODEL stays the indexing model.
    ring_design_model: str = "claude-haiku-5-5"
    ring_design_effort: str = ""
    ring_design_thinking: str = "off"
    ring_design_timeout_seconds: float = 10.0
    # A turn with the customer's picture uploads up to 10 MB to Claude first.
    ring_design_image_timeout_seconds: float = 20.0


def _flag(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def _int(source: Mapping[str, str], name: str, default: int) -> int:
    raw = (source.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer.") from exc
    if value <= 0:
        raise ConfigError(f"{name} must be positive.")
    return value


def _positive_float(source: Mapping[str, str], name: str, default: float) -> float:
    raw = (source.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number.") from exc
    if not math.isfinite(value) or value <= 0:
        raise ConfigError(f"{name} must be positive.")
    return value


def _analyze_effort(source: Mapping[str, str], provider: str, thinking: str) -> str:
    """ANALYZE_EFFORT defaults to `low` with Claude; the OpenAI-compatible path has no effort."""
    raw = (source.get("ANALYZE_EFFORT") or "").strip().lower()
    if not raw:
        return "low" if provider == "anthropic" else ""
    if raw not in LLM_EFFORTS:
        raise ConfigError("ANALYZE_EFFORT must be empty or one of " + ", ".join(LLM_EFFORTS))
    if provider != "anthropic":
        raise ConfigError("ANALYZE_EFFORT is only supported with LLM_PROVIDER=anthropic.")
    if raw in EFFORTS_REQUIRING_THINKING and thinking == "off":
        raise ConfigError(
            f"ANALYZE_EFFORT={raw} needs LLM_THINKING=default "
            "(thinking can be disabled only at effort high or below)."
        )
    return raw


def _ring_design(source: Mapping[str, str]) -> tuple[str, str, str, float, float]:
    """RING_DESIGN_MODEL (default claude-haiku-5-5), RING_DESIGN_EFFORT (default low),
    RING_DESIGN_THINKING (default off; claude-sonnet-5-5 / claude-opus-5-5 need `default`),
    RING_DESIGN_TIMEOUT_SECONDS (default 10), RING_DESIGN_IMAGE_TIMEOUT_SECONDS (default 20, for
    a turn with a picture)."""
    model = (source.get("RING_DESIGN_MODEL") or "claude-haiku-5-5").strip()
    effort = (source.get("RING_DESIGN_EFFORT") or "low").strip().lower()
    if effort not in LLM_EFFORTS:
        raise ConfigError("RING_DESIGN_EFFORT must be one of " + ", ".join(LLM_EFFORTS))
    thinking = (source.get("RING_DESIGN_THINKING") or "off").strip().lower()
    if thinking not in LLM_THINKING_MODES:
        raise ConfigError(
            "RING_DESIGN_THINKING must be one of " + ", ".join(sorted(LLM_THINKING_MODES))
        )
    if effort in EFFORTS_REQUIRING_THINKING and thinking == "off":
        raise ConfigError(
            f"RING_DESIGN_EFFORT={effort} needs RING_DESIGN_THINKING=default "
            "(thinking can be disabled only at effort high or below)."
        )
    timeout = _positive_float(source, "RING_DESIGN_TIMEOUT_SECONDS", 10.0)
    image_timeout = _positive_float(source, "RING_DESIGN_IMAGE_TIMEOUT_SECONDS", 20.0)
    return model, effort, thinking, timeout, image_timeout


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    source = os.environ if env is None else env
    values = {name: (source.get(name) or "").strip() for name in _REQUIRED}
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise ConfigError("Missing required environment variables: " + ", ".join(missing))
    if len(values["LIGHTRAG_SHARED_SECRET"]) < MIN_SECRET_LENGTH:
        raise ConfigError(
            f"LIGHTRAG_SHARED_SECRET must be at least {MIN_SECRET_LENGTH} characters."
        )
    if not values["S3_ENDPOINT"].startswith(("http://", "https://")):
        raise ConfigError("S3_ENDPOINT must start with http:// or https://.")

    vector = (source.get("LIGHTRAG_VECTOR_STORAGE") or "QdrantVectorDBStorage").strip()
    graph = (source.get("LIGHTRAG_GRAPH_STORAGE") or "Neo4JStorage").strip()
    if vector not in VECTOR_STORAGES:
        raise ConfigError("LIGHTRAG_VECTOR_STORAGE must be one of " + ", ".join(VECTOR_STORAGES))
    if graph not in GRAPH_STORAGES:
        raise ConfigError("LIGHTRAG_GRAPH_STORAGE must be one of " + ", ".join(GRAPH_STORAGES))
    # LightRAG reads these itself from the environment; fail fast here instead of at first use.
    if vector == "QdrantVectorDBStorage" and not (source.get("QDRANT_URL") or "").strip():
        raise ConfigError("QDRANT_URL is required with QdrantVectorDBStorage.")
    if graph == "Neo4JStorage":
        for name in ("NEO4J_URI", "NEO4J_USERNAME", "NEO4J_PASSWORD"):
            if not (source.get(name) or "").strip():
                raise ConfigError(f"{name} is required with Neo4JStorage.")

    provider = (source.get("LLM_PROVIDER") or "openai").strip().lower()
    if provider not in LLM_PROVIDERS:
        raise ConfigError("LLM_PROVIDER must be one of " + ", ".join(sorted(LLM_PROVIDERS)))
    thinking = (source.get("LLM_THINKING") or "off").strip().lower()
    if thinking not in LLM_THINKING_MODES:
        raise ConfigError("LLM_THINKING must be one of " + ", ".join(sorted(LLM_THINKING_MODES)))
    effort = (source.get("LLM_EFFORT") or "").strip().lower()
    if effort:
        if effort not in LLM_EFFORTS:
            raise ConfigError("LLM_EFFORT must be empty or one of " + ", ".join(LLM_EFFORTS))
        if provider != "anthropic":
            raise ConfigError("LLM_EFFORT is only supported with LLM_PROVIDER=anthropic.")
        if effort in EFFORTS_REQUIRING_THINKING and thinking == "off":
            raise ConfigError(
                f"LLM_EFFORT={effort} needs LLM_THINKING=default "
                "(thinking can be disabled only at effort high or below)."
            )

    analyze_effort = _analyze_effort(source, provider, thinking)
    analyze_timeout = _positive_float(source, "ANALYZE_TIMEOUT_SECONDS", 5.0)
    ring_model, ring_effort, ring_thinking, ring_timeout, ring_image_timeout = _ring_design(source)

    llm_base_url = (source.get("LLM_BASE_URL") or "").strip()
    embedding_base_url = (source.get("EMBEDDING_BASE_URL") or "").strip()
    embedding_api_key = (source.get("EMBEDDING_API_KEY") or "").strip()
    if provider == "openai":
        # One OpenAI-compatible provider can serve both chat and embeddings.
        llm_base_url = llm_base_url or DEFAULT_OPENAI_BASE_URL
        embedding_base_url = embedding_base_url or llm_base_url
        embedding_api_key = embedding_api_key or values["LLM_API_KEY"]
    else:
        # Anthropic has no embeddings API: the embedding provider must be configured on its own.
        # An empty LLM_BASE_URL keeps the Anthropic SDK default endpoint.
        for name, value in (
            ("EMBEDDING_BASE_URL", embedding_base_url),
            ("EMBEDDING_API_KEY", embedding_api_key),
        ):
            if not value:
                raise ConfigError(f"{name} is required with LLM_PROVIDER=anthropic.")

    timeout = (source.get("QUERY_TIMEOUT_SECONDS") or "").strip()
    try:
        query_timeout = float(timeout) if timeout else 18.0
    except ValueError as exc:
        raise ConfigError("QUERY_TIMEOUT_SECONDS must be a number.") from exc

    return Settings(
        shared_secret=values["LIGHTRAG_SHARED_SECRET"],
        s3_endpoint=values["S3_ENDPOINT"],
        s3_region=values["S3_REGION"],
        s3_bucket=values["S3_BUCKET"],
        s3_access_key_id=values["S3_ACCESS_KEY_ID"],
        s3_secret_access_key=values["S3_SECRET_ACCESS_KEY"],
        llm_base_url=llm_base_url,
        llm_api_key=values["LLM_API_KEY"],
        llm_model=values["LLM_MODEL"],
        embedding_base_url=embedding_base_url,
        embedding_api_key=embedding_api_key,
        embedding_model=values["EMBEDDING_MODEL"],
        embedding_dim=_int(source, "EMBEDDING_DIM", 0),
        working_dir=(source.get("LIGHTRAG_WORKING_DIR") or "/data").strip(),
        workspace=(source.get("LIGHTRAG_WORKSPACE") or "memora_consultation").strip(),
        vector_storage=vector,
        graph_storage=graph,
        query_timeout_seconds=query_timeout,
        max_document_bytes=_int(source, "MAX_DOCUMENT_BYTES", 20 * 1024 * 1024),
        docs_enabled=_flag(source.get("LIGHTRAG_DOCS_ENABLED")),
        llm_provider=provider,
        llm_thinking=thinking,
        llm_effort=effort,
        analyze_timeout_seconds=analyze_timeout,
        analyze_effort=analyze_effort,
        ring_design_model=ring_model,
        ring_design_effort=ring_effort,
        ring_design_thinking=ring_thinking,
        ring_design_timeout_seconds=ring_timeout,
        ring_design_image_timeout_seconds=ring_image_timeout,
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return load_settings()
