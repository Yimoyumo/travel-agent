"""Standard-library-only shared helpers used across travel_agent layers."""

from __future__ import annotations

from travel_agent.core.geo import (
    coordinates_from_mapping,
    format_coordinates,
    parse_coordinates,
    valid_coordinates,
)
from travel_agent.core.hashing import (
    canonical_json,
    canonical_json_params,
    compute_idempotency_key,
    compute_params_hash,
    compute_value_hash,
    sha256_hex,
    sha256_prefixed,
)
from travel_agent.core.links import (
    ALLOWED_AMAP_DEEPLINK_ENDPOINTS,
    AMAP_DEEPLINK_PREFIX,
    AMAP_URI_RE,
    AMAP_URI_SCHEME,
    BOOKING_DOMAINS,
    GUIDE_DOMAINS,
    MAP_DOMAINS,
    OFFICIAL_DOMAINS,
    amap_web_url,
    extract_amap_uri,
    infer_link_type,
    is_allowed_amap_deeplink_endpoint,
    is_amap_deeplink,
)
from travel_agent.core.mapping import alias_get, first_float, first_string, jsonable
from travel_agent.core.text import (
    clean_text,
    dedupe,
    format_number,
    normalize_whitespace,
    scalar_text,
)
from travel_agent.core.time import (
    WEEKDAY_LABELS,
    date_with_weekday,
    format_time_text,
    utc_now,
    weekday_label,
)

__all__ = [
    "ALLOWED_AMAP_DEEPLINK_ENDPOINTS",
    "AMAP_DEEPLINK_PREFIX",
    "AMAP_URI_RE",
    "AMAP_URI_SCHEME",
    "BOOKING_DOMAINS",
    "GUIDE_DOMAINS",
    "MAP_DOMAINS",
    "OFFICIAL_DOMAINS",
    "WEEKDAY_LABELS",
    "alias_get",
    "amap_web_url",
    "canonical_json",
    "canonical_json_params",
    "clean_text",
    "compute_idempotency_key",
    "compute_params_hash",
    "compute_value_hash",
    "coordinates_from_mapping",
    "date_with_weekday",
    "dedupe",
    "extract_amap_uri",
    "first_float",
    "first_string",
    "format_coordinates",
    "format_number",
    "format_time_text",
    "infer_link_type",
    "is_allowed_amap_deeplink_endpoint",
    "is_amap_deeplink",
    "jsonable",
    "normalize_whitespace",
    "parse_coordinates",
    "scalar_text",
    "sha256_hex",
    "sha256_prefixed",
    "utc_now",
    "valid_coordinates",
    "weekday_label",
]
