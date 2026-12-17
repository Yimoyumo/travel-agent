"""Shared envelope, gateway and task builders for research agent tests."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from travel_agent.domain import (
    Capability,
    DateRange,
    EvidenceStatus,
    ResearchTask,
)
from travel_agent.tools import (
    FakeTool,
    NormalizedMCPResult,
    ToolGateway,
    ToolRegistry,
    make_fake_tool,
)
from travel_agent.tools.normalizers import normalize_mcp_result


def _poi_envelope(
    raw: dict[str, Any],
    *,
    fetched_at: datetime,
    warnings: list[str] | None = None,
    fallback_from: str | None = None,
    provider: str = "amap",
) -> NormalizedMCPResult:
    return normalize_mcp_result(
        raw,
        provider=provider,
        capability=Capability.POI,
        query="杭州 景点",
        fetched_at=fetched_at,
        ttl=3600,
        status=EvidenceStatus.LIVE,
        source_url="https://www.amap.com/place/B0POI001",
        action_url="https://uri.amap.com/marker?p=120.15,30.28",
        warnings=warnings,
        fallback_from=fallback_from,
    )


def _gateway(*tools: FakeTool) -> ToolGateway:
    registry = ToolRegistry()
    for tool in tools:
        registry.register(tool.spec, tool)
    return ToolGateway(registry, max_retries=0)


def _poi_tool(envelope: NormalizedMCPResult, *, cache_ttl_seconds: int = 0) -> FakeTool:
    return make_fake_tool(
        name="search-pois",
        capability=Capability.POI,
        properties={"city": {"type": "string"}, "keyword": {"type": "string"}},
        required=["city", "keyword"],
        default_response=envelope.model_dump(mode="json"),
        cache_ttl_seconds=cache_ttl_seconds,
        max_retries=0,
    )


def _stage2_task(
    required_capabilities: list[Capability],
    *,
    tool_budget: int = 16,
    destinations: list[str] | None = None,
    interests: list[str] | None = None,
) -> ResearchTask:
    return ResearchTask(
        destinations=destinations or ["杭州"],
        date_range=DateRange(
            start_date=date(2026, 12, 20),
            end_date=date(2026, 12, 24),
        ),
        origin="上海",
        travelers=2,
        interests=list(interests or []),
        required_capabilities=required_capabilities,
        tool_budget=tool_budget,
    )


def _empty_tool(
    name: str,
    capability: Capability,
    properties: dict[str, Any],
    required: list[str],
) -> FakeTool:
    return make_fake_tool(
        name=name,
        capability=capability,
        properties=properties,
        required=required,
        default_response=[],
        max_retries=0,
    )
