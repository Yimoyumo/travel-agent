"""Shared helpers for structured LLM calls with unified metrics recording."""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any, TypeVar

from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import BaseModel

from travel_agent.domain.enums import ErrorLayer
from travel_agent.services.metrics import MetricsRecorder

ModelT = TypeVar("ModelT", bound=BaseModel)

# Approximate USD prices per one million tokens for cost estimation only.
_PRICING_PER_MILLION_USD: dict[str, tuple[float, float]] = {
    "deepseek-chat": (0.27, 1.10),
    "deepseek-reasoner": (0.55, 2.19),
}
_DEFAULT_PRICING_PER_MILLION_USD: tuple[float, float] = (0.50, 1.50)


def estimate_llm_cost(model_name: str, input_tokens: int, output_tokens: int) -> float:
    """Estimate model cost in USD from token counts."""

    normalized = model_name.strip().lower()
    if ":" in normalized:
        normalized = normalized.rsplit(":", 1)[-1]
    input_rate, output_rate = _PRICING_PER_MILLION_USD.get(
        normalized,
        _DEFAULT_PRICING_PER_MILLION_USD,
    )
    cost = (input_tokens / 1_000_000) * input_rate + (output_tokens / 1_000_000) * output_rate
    return round(cost, 8)


def _as_int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, float):
        return max(0, int(value))
    return 0


def _extract_token_usage(raw: Any) -> tuple[int, int]:
    if raw is None:
        return 0, 0
    if isinstance(raw, Mapping):
        return _extract_token_usage_from_mapping(raw)
    usage = getattr(raw, "usage_metadata", None)
    if isinstance(usage, Mapping):
        input_tokens = _as_int(usage.get("input_tokens"))
        output_tokens = _as_int(usage.get("output_tokens"))
        if input_tokens or output_tokens:
            return input_tokens, output_tokens
    response_metadata = getattr(raw, "response_metadata", None)
    if isinstance(response_metadata, Mapping):
        for key in ("token_usage", "usage", "usage_metadata"):
            nested = response_metadata.get(key)
            if isinstance(nested, Mapping):
                input_tokens, output_tokens = _extract_token_usage_from_mapping(nested)
                if input_tokens or output_tokens:
                    return input_tokens, output_tokens
    return 0, 0


def _extract_token_usage_from_mapping(data: Mapping[str, Any]) -> tuple[int, int]:
    input_tokens = _as_int(
        data.get("input_tokens", data.get("prompt_tokens"))
    )
    output_tokens = _as_int(
        data.get("output_tokens", data.get("completion_tokens"))
    )
    return input_tokens, output_tokens


def _resolve_model_name(model: BaseChatModel, explicit: str | None) -> str:
    if explicit is not None and explicit.strip():
        return explicit.strip()
    for attribute in ("model_name", "model"):
        value = getattr(model, attribute, None)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return "unknown"


def _coerce_output(candidate: Any, schema: type[ModelT]) -> ModelT:
    if isinstance(candidate, schema):
        return candidate
    if isinstance(candidate, BaseModel):
        return schema.model_validate(candidate.model_dump())
    if isinstance(candidate, Mapping):
        return schema.model_validate(dict(candidate))
    if candidate is None:
        raise ValueError("structured output was empty")
    return schema.model_validate(candidate)


def _is_message_like(value: Any) -> bool:
    return hasattr(value, "usage_metadata") or hasattr(value, "response_metadata")


def invoke_structured_output(
    model: BaseChatModel,
    schema: type[ModelT],
    prompt: str,
    *,
    name: str,
    node: str,
    metrics: MetricsRecorder | None = None,
    trace_id: str | None = None,
    metadata: dict[str, Any] | None = None,
    model_name: str | None = None,
) -> tuple[ModelT | None, str | None]:
    """Invoke a model with a Pydantic output schema, returning ``(output, error)``.

    Any model or parsing failure is converted into an error message so callers can
    fall back deterministically without raising. Every invocation is recorded when
    a :class:`MetricsRecorder` is supplied.
    """

    started = time.perf_counter()
    output: ModelT | None = None
    raw_message: Any = None
    error_message: str | None = None
    error_layer: ErrorLayer | None = None

    try:
        try:
            structured = model.with_structured_output(schema, include_raw=True)
        except TypeError:
            structured = model.with_structured_output(schema)
        result: Any = structured.invoke(prompt)
    except Exception as exc:  # noqa: BLE001 - optional LLM must fail gracefully
        error_message = str(exc) or exc.__class__.__name__
        error_layer = ErrorLayer.EXECUTION
    else:
        try:
            if isinstance(result, Mapping) and "parsed" in result:
                raw_message = result.get("raw")
                parsing_error = result.get("parsing_error")
                if parsing_error is not None:
                    raise ValueError(str(parsing_error))
                candidate = result.get("parsed")
            else:
                candidate = result
                if _is_message_like(result):
                    raw_message = result
            output = _coerce_output(candidate, schema)
        except Exception as exc:  # noqa: BLE001 - malformed output falls back
            error_message = str(exc) or exc.__class__.__name__
            error_layer = ErrorLayer.PARSING

    latency_ms = max(0, int(round((time.perf_counter() - started) * 1000)))
    resolved_model_name = _resolve_model_name(model, model_name)
    if metrics is not None:
        input_tokens, output_tokens = _extract_token_usage(raw_message)
        record_metadata = dict(metadata or {})
        record_metadata["model"] = resolved_model_name
        if error_message is not None:
            record_metadata["error"] = error_message
        metrics.record_llm_call(
            name=name,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            latency_ms=latency_ms,
            estimated_cost=estimate_llm_cost(
                resolved_model_name,
                input_tokens,
                output_tokens,
            ),
            success=output is not None and error_message is None,
            error_layer=error_layer,
            trace_id=trace_id,
            node=node,
            metadata=record_metadata,
        )
    return output, error_message


__all__ = [
    "estimate_llm_cost",
    "invoke_structured_output",
]
