"""Tests for the standard-library-only shared core helper layer."""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

from pydantic import BaseModel

from travel_agent.core import (
    alias_get,
    amap_web_url,
    canonical_json,
    canonical_json_params,
    clean_text,
    compute_idempotency_key,
    compute_params_hash,
    compute_value_hash,
    coordinates_from_mapping,
    date_with_weekday,
    dedupe,
    extract_amap_uri,
    first_float,
    first_string,
    format_coordinates,
    format_number,
    format_time_text,
    infer_link_type,
    is_allowed_amap_deeplink_endpoint,
    is_amap_deeplink,
    jsonable,
    normalize_whitespace,
    parse_coordinates,
    scalar_text,
    sha256_hex,
    sha256_prefixed,
    utc_now,
    valid_coordinates,
    weekday_label,
)
from travel_agent.core.time import utc_now as core_utc_now


def test_canonical_json_and_hashes_are_deterministic() -> None:
    first: dict[str, Any] = {"b": "中文", "a": [1, 2]}
    reordered: dict[str, Any] = {"a": [1, 2], "b": "中文"}
    assert canonical_json(first) == '{"a":[1,2],"b":"中文"}'
    assert canonical_json_params(first) == canonical_json_params(reordered)
    assert canonical_json_params(first) == '{"a":[1,2],"b":"中文"}'

    payload = f"save-itinerary{canonical_json_params(first)}"
    expected = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    assert compute_idempotency_key("save-itinerary", first) == expected
    assert compute_idempotency_key("save-itinerary", reordered) == expected
    params_digest = hashlib.sha256(
        canonical_json_params(first).encode("utf-8")
    ).hexdigest()
    assert compute_params_hash(first) == f"sha256:{params_digest}"
    assert compute_value_hash(first) == compute_params_hash(first)
    assert sha256_hex("abc") == (
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )
    assert sha256_prefixed("abc") == f"sha256:{sha256_hex('abc')}"


def test_idempotency_and_utc_now_legacy_imports_are_preserved() -> None:
    from travel_agent.domain import models
    from travel_agent.services import idempotency

    assert idempotency.canonical_json is canonical_json
    assert idempotency.canonical_json_params is canonical_json_params
    assert idempotency.compute_idempotency_key is compute_idempotency_key
    assert idempotency.compute_params_hash is compute_params_hash
    assert idempotency.compute_value_hash is compute_value_hash
    assert models.utc_now is core_utc_now
    now = models.utc_now()
    assert now.tzinfo is not None
    assert now.utcoffset() == UTC.utcoffset(now)


def test_valid_and_invalid_coordinates() -> None:
    assert valid_coordinates(120.0, 30.0)
    assert valid_coordinates(-180.0, -90.0)
    assert not valid_coordinates(180.1, 30.0)
    assert not valid_coordinates(120.0, 90.1)
    assert not valid_coordinates(float("nan"), 30.0)
    assert not valid_coordinates(120.0, float("inf"))


def test_coordinates_from_mapping_supports_flat_nested_and_string_forms() -> None:
    assert coordinates_from_mapping({"lng": 120.15, "lat": 30.28}) == (120.15, 30.28)
    assert coordinates_from_mapping({"longitude": "120.15", "latitude": "30.28"}) == (
        120.15,
        30.28,
    )
    assert coordinates_from_mapping(
        {"location": {"coordinates": [120.15, "30.28"]}}
    ) == (120.15, 30.28)
    assert coordinates_from_mapping({"position": " 120.15 , 30.28 "}) == (120.15, 30.28)
    assert coordinates_from_mapping({"coordinate": ("120.15", 30.28)}) == (120.15, 30.28)
    assert coordinates_from_mapping({"lon": True, "lat": 30.0}) is None
    assert coordinates_from_mapping({"lng": 181.0, "lat": 30.0}) is None
    assert coordinates_from_mapping({"location": "120.15,not-a-lat"}) is None
    assert coordinates_from_mapping({"coordinates": [120.15]}) is None
    assert coordinates_from_mapping({"position": b"120.15,30.28"}) is None
    assert coordinates_from_mapping({}) is None


def test_parse_and_format_coordinates() -> None:
    assert parse_coordinates("120.15,30.28") == (120.15, 30.28)
    assert parse_coordinates(["120.15", "30.28"]) == (120.15, 30.28)
    assert parse_coordinates({"lng": 120.15, "lat": 30.28}) == (120.15, 30.28)
    assert parse_coordinates("1,2,3") is None
    assert parse_coordinates(["a", "b"]) is None
    assert parse_coordinates([120.15, 91.0]) is None
    assert parse_coordinates(None) is None
    assert format_coordinates((120.15, 30.28)) == "120.15,30.28"


def test_extract_amap_uri_and_deeplink_detection() -> None:
    expected = "amapuri://navi?sourceApplication=travel&lon=120.15&lat=30.28"
    assert extract_amap_uri(f"goto ({expected}).") == expected
    assert extract_amap_uri({"nested": [{"url": expected}]}) == expected
    assert extract_amap_uri("no link here") is None
    assert extract_amap_uri(None) is None
    too_deep: Any = expected
    for _ in range(6):
        too_deep = {"next": too_deep}
    assert extract_amap_uri(too_deep) is None
    assert is_amap_deeplink(expected)
    assert is_amap_deeplink(f"  {expected.upper()}  ")
    assert not is_amap_deeplink("https://uri.amap.com/route")
    assert not is_amap_deeplink(None)


def test_link_type_inference_uses_shared_domain_rules() -> None:
    assert infer_link_type("poi", None, None, "official") == "official"
    assert infer_link_type("poi", None, None) == "none"
    assert infer_link_type("poi", "amapuri://navi?x=1", None) == "map"
    assert infer_link_type("poi", "https://ditu.amap.com/x", None) == "map"
    assert infer_link_type("web", "https://ditu.amap.com/x", None) == "official"
    assert (
        infer_link_type(
            "hotel",
            "https://example.com/hotel",
            "https://hotel.fliggy.com/book",
        )
        == "booking"
    )
    assert infer_link_type("train", None, "https://www.12306.cn/order/1") == "booking"
    assert infer_link_type("poi", None, "https://www.12306.cn/order/1") == "official"
    assert infer_link_type("web", None, "https://www.mafengwo.cn/a") == "guide"
    assert infer_link_type("poi", None, "https://www.mafengwo.cn/a") == "reference"
    assert infer_link_type("poi", None, "https://example.com/a") == "reference"
    assert infer_link_type("web", None, "https://example.com/a") == "guide"


def test_allowed_amap_deeplink_endpoints() -> None:
    assert is_allowed_amap_deeplink_endpoint("navi", "")
    assert is_allowed_amap_deeplink_endpoint("NAVI", "/")
    assert is_allowed_amap_deeplink_endpoint("drive", "/takeTaxi")
    assert is_allowed_amap_deeplink_endpoint("workInAmap", "/createWithToken")
    assert not is_allowed_amap_deeplink_endpoint("evil.com", "/navi")
    assert not is_allowed_amap_deeplink_endpoint("drive", "/other")
    assert not is_allowed_amap_deeplink_endpoint("navi", "/extra")
    assert not is_allowed_amap_deeplink_endpoint(None, None)


def test_amap_deeplinks_convert_to_browser_usable_https_links() -> None:
    marker = amap_web_url(
        "amapuri://navi?sourceApplication=travel&lon=120.15&lat=30.28",
        name="西湖",
    )
    assert marker is not None
    assert marker.startswith("https://uri.amap.com/marker?")
    assert "position=120.15%2C30.28" in marker
    assert "coordinate=gaode" in marker
    assert "callnative=0" in marker
    assert "name=%E8%A5%BF%E6%B9%96" in marker

    route = amap_web_url(
        "amapuri://drive/takeTaxi?slon=120.15&slat=30.28&sname=西湖"
        "&dlon=120.13&dlat=30.24&dname=灵隐寺"
    )
    assert route is not None
    assert route.startswith("https://uri.amap.com/navigation?")
    assert "from=120.15%2C30.28%2C%E8%A5%BF%E6%B9%96" in route
    assert "to=120.13%2C30.24%2C%E7%81%B5%E9%9A%90%E5%AF%BA" in route

    assert amap_web_url("amapuri://workInAmap/createWithToken?token=x") is None
    assert amap_web_url("amapuri://navi?lon=120.15") is None
    assert amap_web_url("https://uri.amap.com/marker?position=1,2") is None
    assert amap_web_url(None) is None


def test_mapping_helpers_and_jsonable() -> None:
    payload: dict[str, Any] = {"Name": "西湖", "Empty": "", "None": None}
    assert alias_get(payload, ("missing", "name")) == "西湖"
    assert alias_get({"Count": 0}, ("count",)) == 0
    assert alias_get({"Flag": False}, ("flag",)) is False
    assert alias_get(payload, ("empty", "none")) is None
    assert first_string({"a": "  ", "b": " x "}, ("a", "b")) == "x"
    assert first_string({"a": 1}, ("a",)) is None
    assert first_float({"a": True, "b": " 1.5 "}, ("a", "b")) == 1.5
    assert first_float({"a": "bad"}, ("a",)) is None

    class Model(BaseModel):
        value: int

    converted = jsonable(
        {
            "model": Model(value=1),
            "tuple": (1, 2),
            "mapping": {1: "x"},
            "object": SimpleNamespace(value=1),
            "scalar": None,
        }
    )
    assert converted == {
        "model": {"value": 1},
        "tuple": [1, 2],
        "mapping": {"1": "x"},
        "object": "namespace(value=1)",
        "scalar": None,
    }


def test_text_helpers() -> None:
    assert normalize_whitespace(" a\r\nb\n c\r d ") == "a b c d"
    assert normalize_whitespace(12) == "12"
    assert clean_text("  a\n b  ") == "a b"
    assert clean_text("   ") is None
    assert clean_text(1) is None
    assert scalar_text(" x ") == "x"
    assert scalar_text(12) == "12"
    assert scalar_text(1.5) == "1.5"
    assert scalar_text(True) is None
    assert scalar_text(None) is None
    assert dedupe(["a", "b", "a", "c", "b"]) == ["a", "b", "c"]
    assert format_number(3.0) == "3"
    assert format_number(3.04) == "3"
    assert format_number(3.06) == "3.1"


def test_time_helpers() -> None:
    assert utc_now is core_utc_now
    assert weekday_label(date(2026, 12, 16)) == "周三"
    assert date_with_weekday(date(2026, 12, 16)) == "2026-12-16（周三）"
    timestamp = datetime(2026, 12, 16, 8, 30, tzinfo=UTC)
    assert format_time_text(timestamp) == timestamp.isoformat()
