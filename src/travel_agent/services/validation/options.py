"""Configuration and default whitelist values for itinerary validation."""

from __future__ import annotations

from pydantic import Field

from travel_agent.domain.models import DomainModel
from travel_agent.services.scheduling.models import ScheduleOptions

DEFAULT_ALLOWED_LINK_DOMAINS: frozenset[str] = frozenset(
    {
        "12306.cn",
        "mcp.pianam.cn",
        "amap.com",
        "gaode.com",
        "fliggy.com",
        "feizhu.com",
        "alitrip.com",
        "taobao.com",
        "trip.com",
        "trip.cn",
        "ctrip.com",
        "qunar.com",
        "tuniu.com",
        "meituan.com",
        "dianping.com",
        "mafengwo.cn",
        "tavily.com",
    }
)


class ValidationOptions(DomainModel):
    """Configuration for deterministic validation checks."""

    allowed_link_domains: set[str] = Field(
        default_factory=lambda: set(DEFAULT_ALLOWED_LINK_DOMAINS)
    )
    allowed_link_schemes: set[str] = Field(default_factory=lambda: {"https"})
    schedule_options: ScheduleOptions = Field(default_factory=ScheduleOptions)
    check_weather: bool = True
    default_evidence_max_age_seconds: int | None = None
    budget_tolerance: float = Field(default=0.01, ge=0)
