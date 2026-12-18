"""Policy builders translating application settings into ReAct limits."""

from __future__ import annotations

from travel_agent.agents.react.models import ReactPolicy
from travel_agent.config import Settings
from travel_agent.domain.enums import Capability

RESEARCH_REACT_CAPABILITIES: tuple[Capability, ...] = (
    Capability.TRAIN,
    Capability.ROUTE,
    Capability.WEATHER,
    Capability.POI,
    Capability.HOTEL,
    Capability.TICKET,
    Capability.WEB,
    Capability.GEOCODE,
    Capability.POI_DETAIL,
    Capability.NEARBY,
    Capability.DISTANCE,
)

REPAIR_REACT_CAPABILITIES: tuple[Capability, ...] = (
    Capability.WEATHER,
    Capability.POI,
    Capability.HOTEL,
    Capability.TICKET,
    Capability.WEB,
    Capability.GEOCODE,
    Capability.POI_DETAIL,
    Capability.NEARBY,
    Capability.ROUTE,
    Capability.TRAIN,
)


def _policy_for(
    settings: Settings,
    capabilities: tuple[Capability, ...],
    *,
    enabled: bool | None = None,
) -> ReactPolicy:
    """Build a bounded ReAct policy from application settings."""

    return ReactPolicy(
        enabled=settings.react_agents_enabled if enabled is None else enabled,
        max_steps=settings.react_max_steps,
        max_tool_calls=settings.react_max_tool_calls,
        timeout_seconds=settings.react_timeout_seconds,
        max_consecutive_failures=settings.react_max_consecutive_failures,
        max_no_progress_steps=settings.react_max_no_progress_steps,
        allowed_capabilities=list(capabilities),
    )


def research_policy(settings: Settings, *, enabled: bool | None = None) -> ReactPolicy:
    """Return the policy for research/enrich evidence-gap loops."""

    return _policy_for(settings, RESEARCH_REACT_CAPABILITIES, enabled=enabled)


def repair_policy(settings: Settings, *, enabled: bool | None = None) -> ReactPolicy:
    """Return the policy for itinerary repair loops."""

    return _policy_for(settings, REPAIR_REACT_CAPABILITIES, enabled=enabled)


__all__ = [
    "REPAIR_REACT_CAPABILITIES",
    "RESEARCH_REACT_CAPABILITIES",
    "repair_policy",
    "research_policy",
]
