"""Analyzer implementations: Claude Messages API (structured output) or an OpenAI-compatible API."""

from __future__ import annotations

import json
import logging
from typing import Any, Protocol

from ..core.config import Settings
from ..core.errors import analyze_invalid_output, llm_unavailable
from ..schemas import AnalysisResult, AnalyzeRequest
from .prompts import SYSTEM_PROMPT, build_user_prompt
from .schema import apply_minimum_slots, build_schema, enforce_catalog, normalize_wire

logger = logging.getLogger("memora.lightrag.analysis")

MAX_TOKENS = 800
SCHEMA_NAME = "memora_analysis"


class Analyzer(Protocol):
    """What the API needs from the analysis; tests provide a fake. Raises `ServiceError`."""

    model: str

    async def analyze(self, request: AnalyzeRequest) -> AnalysisResult: ...


def parse_result(text: str, request: AnalyzeRequest) -> AnalysisResult:
    """One parse attempt; anything invalid is a 502 (never retried, the 3 s budget is short)."""
    try:
        result = AnalysisResult.model_validate(normalize_wire(json.loads(text)))
    except ValueError as exc:  # json.JSONDecodeError and pydantic.ValidationError
        logger.warning("analysis output invalid", extra={"ctx": {"error": type(exc).__name__}})
        raise analyze_invalid_output() from exc
    return apply_minimum_slots(enforce_catalog(result, request.catalog))


class ClaudeAnalyzer:
    def __init__(self, settings: Settings, client: Any | None = None) -> None:
        self._settings = settings
        self.model = settings.llm_model
        if client is None:
            from anthropic import AsyncAnthropic

            # The route enforces the time budget; SDK retries would only eat it.
            client = AsyncAnthropic(
                api_key=settings.llm_api_key,
                base_url=settings.llm_base_url or None,
                max_retries=0,
                timeout=settings.analyze_timeout_seconds + 2,
            )
        self._client: Any = client

    def build_params(self, request: AnalyzeRequest) -> dict[str, Any]:
        s = self._settings
        output_config: dict[str, Any] = {
            "format": {"type": "json_schema", "schema": build_schema(request.catalog)}
        }
        if s.analyze_effort:
            output_config["effort"] = s.analyze_effort
        params: dict[str, Any] = {
            "model": s.llm_model,
            "max_tokens": MAX_TOKENS,
            "system": SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": build_user_prompt(request)}],
            "output_config": output_config,
        }
        if s.llm_thinking == "off":
            params["thinking"] = {"type": "disabled"}
        return params

    async def analyze(self, request: AnalyzeRequest) -> AnalysisResult:
        try:
            response = await self._client.messages.create(**self.build_params(request))
        except Exception as exc:  # noqa: BLE001 - provider errors surface as 503
            logger.warning("analysis failed", extra={"ctx": {"error": type(exc).__name__}})
            raise llm_unavailable() from exc
        text = "".join(
            block.text for block in response.content if getattr(block, "type", None) == "text"
        )
        return parse_result(text, request)

    async def aclose(self) -> None:
        await self._client.close()


class OpenAIAnalyzer:
    """OpenAI-compatible endpoint (for example OpenRouter) with strict json_schema output."""

    def __init__(self, settings: Settings, client: Any | None = None) -> None:
        self._settings = settings
        self.model = settings.llm_model
        if client is None:
            from openai import AsyncOpenAI

            client = AsyncOpenAI(
                api_key=settings.llm_api_key,
                base_url=settings.llm_base_url,
                max_retries=0,
                timeout=settings.analyze_timeout_seconds + 2,
            )
        self._client: Any = client

    def build_params(self, request: AnalyzeRequest) -> dict[str, Any]:
        return {
            "model": self._settings.llm_model,
            "max_tokens": MAX_TOKENS,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": build_user_prompt(request)},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": SCHEMA_NAME,
                    "strict": True,
                    "schema": build_schema(request.catalog),
                },
            },
        }

    async def analyze(self, request: AnalyzeRequest) -> AnalysisResult:
        try:
            response = await self._client.chat.completions.create(**self.build_params(request))
        except Exception as exc:  # noqa: BLE001 - provider errors surface as 503
            logger.warning("analysis failed", extra={"ctx": {"error": type(exc).__name__}})
            raise llm_unavailable() from exc
        choices = getattr(response, "choices", None) or []
        text = (choices[0].message.content or "") if choices else ""
        return parse_result(text, request)

    async def aclose(self) -> None:
        await self._client.close()


def build_analyzer(settings: Settings) -> ClaudeAnalyzer | OpenAIAnalyzer:
    if settings.llm_provider == "anthropic":
        return ClaudeAnalyzer(settings)
    return OpenAIAnalyzer(settings)
