"""Shared tool contracts: specifications, context, results and structured errors."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import Field

from travel_agent.domain.enums import Capability, ErrorLayer, ToolSource
from travel_agent.domain.models import DomainModel, new_id, utc_now


class SideEffectLevel(StrEnum):
    """Side-effect classification for a tool."""

    READ = "read"
    WRITE = "write"


class RateLimit(DomainModel):
    """Sliding-window rate limit expressed as calls per period."""

    max_calls: int = Field(ge=1)
    period_seconds: float = Field(default=60.0, gt=0)

    @classmethod
    def per_minute(cls, max_calls: int) -> RateLimit:
        """Build a rate limit allowing ``max_calls`` calls per minute."""
        return cls(max_calls=max_calls, period_seconds=60.0)


class ToolSpec(DomainModel):
    """Complete registry specification for one tool.

    Tool names follow the verb-noun convention, for example ``search-pois``
    or ``save-itinerary``. Native MCP tools retain their discovered names
    (which may contain underscores or dots). Every tool declares a JSON
    Schema for its params, its side-effect level, timeout, truncation cap and
    optional caching, retry and rate-limit policy.
    """

    name: str = Field(min_length=1, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    description: str = Field(min_length=1)
    capability: Capability | None = None
    source: ToolSource = ToolSource.CANONICAL
    parameters_schema: dict[str, Any] = Field(default_factory=dict)
    side_effect: SideEffectLevel = SideEffectLevel.READ
    timeout_seconds: float = Field(default=10.0, gt=0)
    max_results: int | None = Field(default=None, ge=1, description="Maximum result items kept.")
    result_items_key: str | None = Field(
        default=None,
        description="For dict results, the key whose list value is truncated.",
    )
    cache_ttl_seconds: int = Field(default=0, ge=0)
    max_retries: int | None = Field(default=None, ge=0)
    required_scope: str | None = None
    requires_approval: bool = False
    rate_limit: RateLimit | None = None
    version: str = "1.0"

    @property
    def effective_required_scope(self) -> str:
        """Scope required to call this tool (write tools default to itinerary:write)."""

        if self.required_scope is not None:
            return self.required_scope
        if self.side_effect is SideEffectLevel.WRITE:
            return "itinerary:write"
        return "travel:read"

    @property
    def effective_requires_approval(self) -> bool:
        """Write tools always require an approval id, even if not set explicitly."""

        return self.requires_approval or self.side_effect is SideEffectLevel.WRITE


class ToolContext(DomainModel):
    """Per-call execution context used for authorization and audit correlation."""

    trace_id: str = Field(default_factory=lambda: new_id("trace"))
    thread_id: str | None = None
    trip_id: str | None = None
    node: str | None = None
    caller: str | None = None
    scopes: list[str] = Field(default_factory=lambda: ["travel:read"])
    approval_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    def has_scope(self, scope: str | None) -> bool:
        """Return whether this context grants the requested scope."""

        if scope is None:
            return True
        return scope in self.scopes


class ToolError(DomainModel):
    """Structured tool failure classified by the unified error layers."""

    layer: ErrorLayer
    code: str = Field(min_length=1)
    message: str = Field(min_length=1)
    retryable: bool = False
    details: dict[str, Any] = Field(default_factory=dict)


class ToolFailure(Exception):
    """Exception wrapper allowing tools and the registry to raise a ToolError."""

    def __init__(self, error: ToolError) -> None:
        super().__init__(f"[{error.layer.value}] {error.code}: {error.message}")
        self.error = error


class ToolResult(DomainModel):
    """Structured result returned by the tool gateway for every invocation."""

    tool_name: str = Field(min_length=1)
    call_id: str = Field(default_factory=lambda: new_id("call"))
    success: bool = True
    data: Any = None
    error: ToolError | None = None
    cache_hit: bool = False
    idempotent_replay: bool = False
    truncated: bool = False
    original_count: int | None = Field(default=None, ge=0)
    returned_count: int | None = Field(default=None, ge=0)
    attempts: int = Field(default=0, ge=0)
    latency_ms: int = Field(default=0, ge=0)
    completed_at: datetime = Field(default_factory=utc_now)


ToolHandler = Callable[[dict[str, Any], ToolContext], Awaitable[Any] | Any]
ApprovalVerifier = Callable[[str, str, dict[str, Any]], bool]
