"""Scriptable fake tool handler for tests and local wiring without providers."""

from __future__ import annotations

import asyncio
import inspect
from dataclasses import dataclass, field
from typing import Any

from travel_agent.domain.enums import Capability
from travel_agent.tools.base import (
    RateLimit,
    SideEffectLevel,
    ToolContext,
    ToolSpec,
)

FakeResponse = Any


@dataclass
class FakeTool:
    """Deterministic fake tool that records calls and can simulate failures.

    ``responses`` is consumed in order; the last response is reused when calls
    outnumber scripted responses. An Exception response is raised, anything
    else is returned. A callable response receives ``(params, context)``.
    """

    spec: ToolSpec
    responses: list[FakeResponse] = field(default_factory=list)
    calls: list[tuple[dict[str, Any], ToolContext]] = field(default_factory=list)
    default_response: Any = None
    delay_seconds: float = 0.0

    async def __call__(self, params: dict[str, Any], context: ToolContext) -> Any:
        self.calls.append((dict(params), context))
        if self.delay_seconds > 0:
            await asyncio.sleep(self.delay_seconds)
        response = self._next_response()
        if isinstance(response, BaseException):
            raise response
        if callable(response):
            result = response(params, context)
            if inspect.isawaitable(result):
                return await result
            return result
        return response

    def _next_response(self) -> FakeResponse:
        if not self.responses:
            return self.default_response
        if len(self.responses) == 1:
            return self.responses[0]
        return self.responses.pop(0)

    @property
    def call_count(self) -> int:
        """Return the number of recorded invocations."""
        return len(self.calls)


def make_fake_tool(
    *,
    name: str,
    capability: Capability | None = None,
    side_effect: SideEffectLevel = SideEffectLevel.READ,
    responses: list[FakeResponse] | None = None,
    default_response: Any = None,
    properties: dict[str, Any] | None = None,
    required: list[str] | None = None,
    timeout_seconds: float = 5.0,
    max_results: int | None = None,
    result_items_key: str | None = None,
    cache_ttl_seconds: int = 0,
    max_retries: int | None = None,
    required_scope: str | None = None,
    requires_approval: bool = False,
    rate_limit: RateLimit | None = None,
) -> FakeTool:
    """Build a FakeTool with a strict object JSON Schema."""

    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties or {},
        "required": required or [],
        "additionalProperties": False,
    }
    spec = ToolSpec(
        name=name,
        description=f"Fake tool {name}",
        capability=capability,
        parameters_schema=schema,
        side_effect=side_effect,
        timeout_seconds=timeout_seconds,
        max_results=max_results,
        result_items_key=result_items_key,
        cache_ttl_seconds=cache_ttl_seconds,
        max_retries=max_retries,
        required_scope=required_scope,
        requires_approval=requires_approval,
        rate_limit=rate_limit,
    )
    return FakeTool(
        spec=spec,
        responses=list(responses or []),
        default_response=default_response,
    )


__all__ = [
    "FakeResponse",
    "FakeTool",
    "make_fake_tool",
]
