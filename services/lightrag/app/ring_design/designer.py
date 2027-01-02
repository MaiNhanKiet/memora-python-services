"""Claude client of the ring-shape analysis (Messages API with structured output). Claude only:
the route answers 503 when `LLM_PROVIDER` is not `anthropic`."""

from __future__ import annotations

import json
import logging
from typing import Any, Protocol

from ..core.config import Settings
from ..core.errors import llm_unavailable, ring_design_invalid_output, ring_design_refused
from ..core.language import detect_language
from .compose import MissingDescription, apply_answers, compose
from .copy_wish import copy_wish
from .models import ModelOutput, RingDesignRequest, RingSpec
from .prompts import SYSTEM_PROMPT, build_user_content, question_rounds_used
from .wire import OUTPUT_SCHEMA

logger = logging.getLogger("memora.lightrag.ring_design")

MAX_TOKENS = 2000


class RingDesigner(Protocol):
    """What the route needs; tests provide a fake. Raises `ServiceError`."""

    model: str

    async def analyze(self, request: RingDesignRequest) -> dict[str, Any]: ...


def parse_output(text: str) -> ModelOutput:
    """One parse attempt; invalid output is a 502 (no retry, the customer is waiting)."""
    try:
        return ModelOutput.model_validate(json.loads(text))
    except ValueError as exc:  # json.JSONDecodeError and pydantic.ValidationError
        logger.warning("ring design output invalid", extra={"ctx": {"error": type(exc).__name__}})
        raise ring_design_invalid_output() from exc


class ClaudeRingDesigner:
    def __init__(self, settings: Settings, client: Any | None = None) -> None:
        self._settings = settings
        self.model = settings.ring_design_model
        if client is None:
            from anthropic import AsyncAnthropic

            # The route enforces the time budget; SDK retries would only eat it.
            client = AsyncAnthropic(
                api_key=settings.llm_api_key,
                base_url=settings.llm_base_url or None,
                max_retries=0,
                timeout=max(
                    settings.ring_design_timeout_seconds, settings.ring_design_image_timeout_seconds
                )
                + 2,
            )
        self._client: Any = client

    def build_params(
        self, request: RingDesignRequest, spec: RingSpec, remind: bool = False
    ) -> dict[str, Any]:
        language = detect_language(request.message, request.language) or request.language
        s = self._settings
        output_config: dict[str, Any] = {"format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}}
        if s.ring_design_effort:
            output_config["effort"] = s.ring_design_effort
        params: dict[str, Any] = {
            "model": s.ring_design_model,
            "max_tokens": MAX_TOKENS,
            # The system prompt never changes: cache it across turns and customers.
            "system": [
                {"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}
            ],
            "messages": [
                {"role": "user", "content": build_user_content(request, spec, remind, language)}
            ],
            "output_config": output_config,
        }
        if s.ring_design_thinking == "off":
            params["thinking"] = {"type": "disabled"}
        return params

    async def analyze(self, request: RingDesignRequest) -> dict[str, Any]:
        spec = apply_answers(request.spec or RingSpec(), request.answers)
        try:
            return self._compose(await self._ask(self.build_params(request, spec)), request, spec)
        except MissingDescription:
            logger.warning("ring design without description, asking again")
        try:
            output = await self._ask(self.build_params(request, spec, remind=True))
            return self._compose(output, request, spec)
        except MissingDescription as exc:
            logger.warning("ring design without description twice")
            raise ring_design_invalid_output() from exc

    async def _ask(self, params: dict[str, Any]) -> ModelOutput:
        try:
            response = await self._client.messages.create(**params)
        except Exception as exc:  # noqa: BLE001 - provider errors surface as 503
            logger.warning("ring design failed", extra={"ctx": {"error": type(exc).__name__}})
            raise llm_unavailable() from exc
        stop = getattr(response, "stop_reason", None)
        if stop == "refusal":
            logger.warning("ring design refused", extra={"ctx": {"stopReason": stop}})
            raise ring_design_refused()
        if stop == "max_tokens":
            logger.warning("ring design truncated", extra={"ctx": {"stopReason": stop}})
            raise ring_design_invalid_output()
        text = "".join(
            block.text for block in response.content if getattr(block, "type", None) == "text"
        )
        return parse_output(text)

    @staticmethod
    def _compose(output: ModelOutput, request: RingDesignRequest, spec: RingSpec) -> dict[str, Any]:
        return compose(
            output,
            spec,
            request.answers,
            detect_language(request.message, request.language) or request.language,
            has_message=request.message is not None,
            picture_count=len(request.images),
            copy_requested=copy_wish(request.message, request.history, output.copyRequested),
            message=request.message,
            reference_numbers=[
                n for n, image in enumerate(request.images, start=1) if image.role == "REFERENCE"
            ],
            rounds_used=question_rounds_used(request),
        )

    async def aclose(self) -> None:
        await self._client.close()


def build_ring_designer(settings: Settings) -> ClaudeRingDesigner | None:
    if settings.llm_provider != "anthropic":
        return None
    return ClaudeRingDesigner(settings)
