"""Constants and capability mappings shared by the Research agent package."""

from __future__ import annotations

from travel_agent.domain.enums import (
    CandidateType,
    Capability,
    EvidenceStatus,
    InformationStatus,
    LocalTransportPreference,
)

_CANDIDATE_CATEGORY: dict[Capability, CandidateType] = {
    Capability.TRAIN: CandidateType.INTERCITY_TRANSPORT,
    Capability.ROUTE: CandidateType.LOCAL_TRANSPORT,
    Capability.POI: CandidateType.ATTRACTION,
    Capability.POI_DETAIL: CandidateType.ATTRACTION,
    Capability.NEARBY: CandidateType.ATTRACTION,
    Capability.HOTEL: CandidateType.HOTEL,
    Capability.TICKET: CandidateType.TICKET,
    Capability.WEB: CandidateType.OTHER,
}

_NON_CANDIDATE_CAPABILITIES: frozenset[Capability] = frozenset(
    {
        Capability.WEATHER,
        Capability.WEB,
        Capability.GEOCODE,
        Capability.REVERSE_GEOCODE,
        Capability.DISTANCE,
        Capability.NAV_LINK,
        Capability.TAXI_LINK,
        Capability.PERSONAL_MAP,
    }
)

_EVIDENCE_INFO_STATUS: dict[EvidenceStatus, InformationStatus] = {
    EvidenceStatus.LIVE: InformationStatus.LIVE_VERIFIED,
    EvidenceStatus.CACHED: InformationStatus.CACHED_FRESH,
    EvidenceStatus.ESTIMATED: InformationStatus.ESTIMATED,
    EvidenceStatus.UNAVAILABLE: InformationStatus.UNAVAILABLE,
    EvidenceStatus.CONFLICTING: InformationStatus.CONFLICTING,
}

_DEFAULT_TTL: dict[Capability, int] = {
    Capability.TRAIN: 900,
    Capability.ROUTE: 3600,
    Capability.WEATHER: 3600,
    Capability.POI: 86400,
    Capability.POI_DETAIL: 3600,
    Capability.NEARBY: 3600,
    Capability.HOTEL: 3600,
    Capability.TICKET: 3600,
    Capability.WEB: 86400,
    Capability.GEOCODE: 86400,
    Capability.REVERSE_GEOCODE: 86400,
    Capability.DISTANCE: 600,
    Capability.NAV_LINK: 600,
    Capability.TAXI_LINK: 600,
    Capability.PERSONAL_MAP: 600,
}

_SECOND_PHASE_CAPABILITIES: frozenset[Capability] = frozenset(
    {
        Capability.ROUTE,
        Capability.TICKET,
        Capability.POI_DETAIL,
        Capability.NEARBY,
        Capability.DISTANCE,
        Capability.NAV_LINK,
        Capability.TAXI_LINK,
        Capability.PERSONAL_MAP,
    }
)
_ENVELOPE_KEYS: frozenset[str] = frozenset(
    {"provider", "capability", "evidence", "candidates"}
)
_MAX_POIS_FOR_SECOND_PHASE = 2
_INTERCITY_FALLBACK_WARNING = (
    "当前城际实时工具仅覆盖 12306 铁路，已按铁路查询，其他交通偏好需人工确认"
)
_ROUTE_MODES: dict[LocalTransportPreference, str] = {
    LocalTransportPreference.PUBLIC_TRANSIT: "bus",
    LocalTransportPreference.WALKING: "walk",
    LocalTransportPreference.CYCLING: "bike",
    LocalTransportPreference.DRIVING: "driving",
    LocalTransportPreference.FLEXIBLE: "driving",
}
