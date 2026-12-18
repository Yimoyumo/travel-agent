"""Pure URL, Amap deep-link and link-type classification helpers."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse, urlsplit

AMAP_URI_RE = re.compile(r"amapuri://[^\s\"'<>]+", re.IGNORECASE)
AMAP_DEEPLINK_PREFIX = "amapuri://"
AMAP_URI_SCHEME = "amapuri"

MAP_DOMAINS = ("amap.com", "gaode.com", "uri.amap.com")
BOOKING_DOMAINS = (
    "12306.cn",
    "fliggy.com",
    "feizhu.com",
    "alitrip.com",
    "taobao.com",
    "trip.com",
    "trip.cn",
    "ctrip.com",
    "qunar.com",
)
OFFICIAL_DOMAINS = ("mcp.pianam.cn", "12306.cn", "amap.com", "gaode.com")
GUIDE_DOMAINS = ("tavily.com", "mafengwo.cn")

ALLOWED_AMAP_DEEPLINK_ENDPOINTS: tuple[tuple[str, str], ...] = (
    ("navi", ""),
    ("navi", "/"),
    ("drive", "/taketaxi"),
    ("workinamap", "/createwithtoken"),
)

LINK_TYPE_OFFICIAL = "official"
LINK_TYPE_BOOKING = "booking"
LINK_TYPE_MAP = "map"
LINK_TYPE_GUIDE = "guide"
LINK_TYPE_REFERENCE = "reference"
LINK_TYPE_NONE = "none"


def extract_amap_uri(value: Any, *, depth: int = 0) -> str | None:
    """Extract the first complete ``amapuri://`` deep link from a payload."""

    if depth > 4 or value is None:
        return None
    if isinstance(value, str):
        match = AMAP_URI_RE.search(value)
        if match is None:
            return None
        return match.group(0).rstrip(".,;，。；）)]}")
    if isinstance(value, Mapping):
        for item in value.values():
            found = extract_amap_uri(item, depth=depth + 1)
            if found is not None:
                return found
        return None
    if isinstance(value, (list, tuple)):
        for item in value:
            found = extract_amap_uri(item, depth=depth + 1)
            if found is not None:
                return found
    return None


def is_amap_deeplink(url: str | None) -> bool:
    """Return whether a URL starts with the Amap ``amapuri://`` scheme."""

    return bool(url and url.strip().casefold().startswith(AMAP_DEEPLINK_PREFIX))


def sanitize_public_url(value: object) -> str | None:
    """Keep only safe HTTPS or whitelisted Amap deeplink URLs for delivery."""

    if not isinstance(value, str):
        return None
    stripped = value.strip()
    if not stripped or any(character.isspace() for character in stripped):
        return None
    lowered = stripped.casefold()
    if lowered.startswith("https://"):
        return stripped
    if lowered.startswith(AMAP_DEEPLINK_PREFIX):
        return stripped
    return None


def is_allowed_amap_deeplink_endpoint(host: str | None, path: str | None) -> bool:
    """Return whether a parsed amapuri host/path is on the nav/taxi/map whitelist."""

    normalized = ((host or "").casefold(), (path or "").casefold())
    return normalized in ALLOWED_AMAP_DEEPLINK_ENDPOINTS


def _amap_query_value(params: Mapping[str, list[str]], key: str) -> str | None:
    """Return the first non-empty query value for ``key``."""

    values = params.get(key)
    if not values:
        return None
    value = values[0].strip()
    return value or None


def _amap_coordinate_text(
    lon: str | None,
    lat: str | None,
    name: str | None = None,
) -> str | None:
    """Format an Amap coordinate triple ``lon,lat[,name]``."""

    if not lon or not lat:
        return None
    parts = [lon, lat]
    if name is not None and name.strip():
        parts.append(name.strip())
    return ",".join(parts)


def amap_web_url(url: str | None, *, name: str | None = None) -> str | None:
    """Convert supported ``amapuri://`` deep links to HTTPS Amap web links.

    ``amapuri://`` links require the Amap mobile app and are often blocked by
    desktop browsers or when an offline delivery package is opened from disk.
    The HTTPS ``uri.amap.com`` links work in ordinary browsers and on mobile
    devices, so user-facing package files render those instead. App-only
    personal-map links have no web equivalent and return ``None``.
    """

    if url is None:
        return None
    raw = url.strip()
    if not raw or not is_amap_deeplink(raw):
        return None
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return None
    host = (parsed.hostname or "").casefold()
    path = (parsed.path or "").casefold()
    params = parse_qs(parsed.query, keep_blank_values=False)
    if host == "navi" and path in {"", "/"}:
        lon = _amap_query_value(params, "lon")
        lat = _amap_query_value(params, "lat")
        position = _amap_coordinate_text(lon, lat)
        if position is None:
            return None
        query: dict[str, str] = {
            "position": position,
            "coordinate": "gaode",
            "callnative": "0",
        }
        if name is not None and name.strip():
            query["name"] = name.strip()
        return f"https://uri.amap.com/marker?{urlencode(query)}"
    if host == "drive" and path == "/taketaxi":
        from_point = _amap_coordinate_text(
            _amap_query_value(params, "slon"),
            _amap_query_value(params, "slat"),
            _amap_query_value(params, "sname"),
        )
        to_point = _amap_coordinate_text(
            _amap_query_value(params, "dlon"),
            _amap_query_value(params, "dlat"),
            _amap_query_value(params, "dname"),
        )
        if from_point is None or to_point is None:
            return None
        route_query: dict[str, str] = {
            "from": from_point,
            "to": to_point,
            "mode": "car",
            "coordinate": "gaode",
            "callnative": "0",
        }
        return f"https://uri.amap.com/navigation?{urlencode(route_query)}"
    return None


def _matches_domains(host: str, domains: Sequence[str]) -> bool:
    return any(host == domain or host.endswith(f".{domain}") for domain in domains)


def infer_link_type(
    capability: str,
    source_url: str | None,
    action_url: str | None,
    explicit: str | None = None,
) -> str:
    """Infer a link-type value from capability, URLs and an optional explicit type."""

    if explicit is not None:
        return explicit
    urls = [url for url in (source_url, action_url) if url]
    if not urls:
        return LINK_TYPE_NONE
    for url in urls:
        if is_amap_deeplink(url):
            return LINK_TYPE_MAP
        host = (urlparse(url).hostname or "").casefold()
        if not host:
            continue
        if _matches_domains(host, MAP_DOMAINS):
            if capability in {"route", "poi"}:
                return LINK_TYPE_MAP
        if action_url and capability in {"hotel", "ticket", "train"}:
            if _matches_domains(host, BOOKING_DOMAINS):
                return LINK_TYPE_BOOKING
        if _matches_domains(host, GUIDE_DOMAINS):
            return LINK_TYPE_GUIDE if capability == "web" else LINK_TYPE_REFERENCE
        if _matches_domains(host, OFFICIAL_DOMAINS):
            return LINK_TYPE_OFFICIAL
    return LINK_TYPE_REFERENCE if capability != "web" else LINK_TYPE_GUIDE
