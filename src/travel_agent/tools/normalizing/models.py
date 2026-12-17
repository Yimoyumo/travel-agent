"""Normalized MCP response envelope model."""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from travel_agent.domain.enums import Capability, EvidenceStatus, LinkType
from travel_agent.domain.models import Candidate, DomainModel, Evidence


class NormalizedMCPResult(DomainModel):
    """Normalized MCP response envelope with evidence and selectable candidates."""

    provider: str = Field(min_length=1)
    capability: Capability
    query: str = ""
    fetched_at: datetime
    ttl: int | None = Field(default=None, ge=0)
    status: EvidenceStatus
    source_url: str | None = None
    action_url: str | None = None
    link_type: LinkType = LinkType.NONE
    raw_hash: str = Field(min_length=1)
    evidence: list[Evidence] = Field(default_factory=list)
    candidates: list[Candidate] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    fallback_from: str | None = None
