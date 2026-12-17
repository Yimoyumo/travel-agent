"""Compatibility facade for normalizing heterogeneous MCP responses.

The implementation lives in :mod:`travel_agent.tools.normalizing`; this module
preserves the historical import surface.
"""

from __future__ import annotations

from travel_agent.tools.normalizing.models import NormalizedMCPResult
from travel_agent.tools.normalizing.payload import _find_items as _find_items
from travel_agent.tools.normalizing.payload import _parse_content_blocks as _parse_content_blocks
from travel_agent.tools.normalizing.payload import _try_parse_json_text as _try_parse_json_text
from travel_agent.tools.normalizing.payload import extract_structured_payload
from travel_agent.tools.normalizing.provider_fields import (
    _ACTION_URL_ALIASES as _ACTION_URL_ALIASES,
)
from travel_agent.tools.normalizing.provider_fields import (
    _AMAP_DEEPLINK_PREFIX as _AMAP_DEEPLINK_PREFIX,
)
from travel_agent.tools.normalizing.provider_fields import _AMAP_URI_RE as _AMAP_URI_RE
from travel_agent.tools.normalizing.provider_fields import _BOOKING_DOMAINS as _BOOKING_DOMAINS
from travel_agent.tools.normalizing.provider_fields import (
    _CAPABILITY_LIST_KEYS as _CAPABILITY_LIST_KEYS,
)
from travel_agent.tools.normalizing.provider_fields import _DEEPLINK_KEYS as _DEEPLINK_KEYS
from travel_agent.tools.normalizing.provider_fields import _DISTANCE_KEYS as _DISTANCE_KEYS
from travel_agent.tools.normalizing.provider_fields import _GEOCODE_KEYS as _GEOCODE_KEYS
from travel_agent.tools.normalizing.provider_fields import _GUIDE_DOMAINS as _GUIDE_DOMAINS
from travel_agent.tools.normalizing.provider_fields import _HOTEL_KEYS as _HOTEL_KEYS
from travel_agent.tools.normalizing.provider_fields import _ITEM_ID_ALIASES as _ITEM_ID_ALIASES
from travel_agent.tools.normalizing.provider_fields import _MAP_DOMAINS as _MAP_DOMAINS
from travel_agent.tools.normalizing.provider_fields import _NAME_ALIASES as _NAME_ALIASES
from travel_agent.tools.normalizing.provider_fields import _NEARBY_KEYS as _NEARBY_KEYS
from travel_agent.tools.normalizing.provider_fields import _OFFICIAL_DOMAINS as _OFFICIAL_DOMAINS
from travel_agent.tools.normalizing.provider_fields import _POI_DETAIL_KEYS as _POI_DETAIL_KEYS
from travel_agent.tools.normalizing.provider_fields import _POI_KEYS as _POI_KEYS
from travel_agent.tools.normalizing.provider_fields import _PRICE_ALIASES as _PRICE_ALIASES
from travel_agent.tools.normalizing.provider_fields import (
    _REVERSE_GEOCODE_KEYS as _REVERSE_GEOCODE_KEYS,
)
from travel_agent.tools.normalizing.provider_fields import _ROUTE_KEYS as _ROUTE_KEYS
from travel_agent.tools.normalizing.provider_fields import (
    _SOURCE_URL_ALIASES as _SOURCE_URL_ALIASES,
)
from travel_agent.tools.normalizing.provider_fields import _SUMMARY_ALIASES as _SUMMARY_ALIASES
from travel_agent.tools.normalizing.provider_fields import _TICKET_KEYS as _TICKET_KEYS
from travel_agent.tools.normalizing.provider_fields import _TRAIN_KEYS as _TRAIN_KEYS
from travel_agent.tools.normalizing.provider_fields import _WEATHER_KEYS as _WEATHER_KEYS
from travel_agent.tools.normalizing.provider_fields import _WEB_KEYS as _WEB_KEYS
from travel_agent.tools.normalizing.provider_fields import _candidate_type as _candidate_type
from travel_agent.tools.normalizing.provider_fields import _infer_link_type as _infer_link_type
from travel_agent.tools.normalizing.provider_fields import (
    _information_status as _information_status,
)
from travel_agent.tools.normalizing.provider_fields import _parse_price as _parse_price
from travel_agent.tools.normalizing.provider_fields import _stable_token as _stable_token
from travel_agent.tools.normalizing.result import normalize_mcp_result, normalize_result

__all__ = [
    "NormalizedMCPResult",
    "extract_structured_payload",
    "normalize_mcp_result",
    "normalize_result",
]
