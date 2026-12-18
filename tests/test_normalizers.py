"""Tests for normalizing MCP responses into Evidence and Candidate models."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from langchain_core.messages import ToolMessage

from travel_agent.domain.enums import (
    BookingStatus,
    CandidateType,
    Capability,
    EvidenceStatus,
    InformationStatus,
    LinkType,
)
from travel_agent.tools.normalizers import extract_structured_payload, normalize_mcp_result

FETCHED_AT = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)


def test_normalize_train_results_preserves_provenance_and_fields() -> None:
    raw = {
        "trains": [
            {
                "train_no": "G7331",
                "from": "上海虹桥",
                "to": "杭州东",
                "departure_time": "08:00",
                "price": "¥73.0",
                "source_url": "https://www.12306.cn/train/G7331",
                "booking_url": "https://www.12306.cn/order/G7331",
            }
        ]
    }
    result = normalize_mcp_result(
        raw,
        provider="12306",
        capability=Capability.TRAIN,
        query="上海->杭州 2026-12-20",
        fetched_at=FETCHED_AT,
        ttl=180,
        status=EvidenceStatus.LIVE,
    )

    assert result.provider == "12306"
    assert result.capability is Capability.TRAIN
    assert result.query == "上海->杭州 2026-12-20"
    assert result.fetched_at == FETCHED_AT
    assert result.ttl == 180
    assert result.status is EvidenceStatus.LIVE
    assert result.raw_hash.startswith("sha256:")
    assert len(result.evidence) == 1
    assert len(result.candidates) == 1

    evidence = result.evidence[0]
    assert evidence.provider == "12306"
    assert evidence.capability is Capability.TRAIN
    assert evidence.query == result.query
    assert evidence.fetched_at == FETCHED_AT
    assert evidence.ttl == 180
    assert evidence.status is EvidenceStatus.LIVE
    assert evidence.raw_hash == result.raw_hash
    assert evidence.source_url == "https://www.12306.cn/train/G7331"
    assert evidence.action_url == "https://www.12306.cn/order/G7331"
    assert evidence.link_type is LinkType.BOOKING
    assert evidence.data["train_no"] == "G7331"

    candidate = result.candidates[0]
    assert candidate.provider == "12306"
    assert candidate.external_id == "G7331"
    assert candidate.category is CandidateType.INTERCITY_TRANSPORT
    assert candidate.name == "G7331"
    assert candidate.price == 73.0
    assert candidate.currency == "CNY"
    assert candidate.information_status is InformationStatus.LIVE_VERIFIED
    assert candidate.booking_status is BookingStatus.NOT_BOOKED
    assert candidate.evidence_ids == [evidence.evidence_id]
    assert candidate.source_url == evidence.source_url
    assert candidate.action_url == evidence.action_url
    assert candidate.link_type is LinkType.BOOKING
    assert candidate.data["raw_hash"] == result.raw_hash
    assert candidate.data["query"] == result.query


def test_missing_provider_values_are_not_fabricated() -> None:
    raw = [{"id": "poi-1", "name": "西湖", "city": "杭州"}]
    result = normalize_mcp_result(
        raw,
        provider="amap",
        capability=Capability.POI,
        query="杭州 西湖",
        fetched_at=FETCHED_AT,
        ttl=3600,
        status=EvidenceStatus.CACHED,
    )

    candidate = result.candidates[0]
    assert candidate.category is CandidateType.ATTRACTION
    assert candidate.price is None
    assert candidate.summary == ""
    assert candidate.source_url is None
    assert candidate.action_url is None
    assert candidate.link_type is LinkType.NONE
    assert candidate.information_status is InformationStatus.CACHED_FRESH
    assert candidate.booking_status is BookingStatus.NOT_BOOKED
    assert result.evidence[0].status is EvidenceStatus.CACHED
    assert result.evidence[0].ttl == 3600
    assert "price" not in result.evidence[0].data


def test_extract_content_blocks_and_json_strings() -> None:
    raw_message = SimpleNamespace(
        content=[
            {
                "type": "text",
                "text": json.dumps(
                    {"hotels": [{"hotel_id": "h1", "hotel_name": "湖畔酒店", "price": 320}]},
                    ensure_ascii=False,
                ),
            }
        ],
        artifact=None,
    )
    payload = extract_structured_payload(raw_message)
    assert payload["hotels"][0]["hotel_name"] == "湖畔酒店"

    result = normalize_mcp_result(
        raw_message,
        provider="fliggy",
        capability=Capability.HOTEL,
        query="杭州 2026-12-20~2026-12-22 2guests",
        fetched_at=FETCHED_AT,
        ttl=600,
    )
    candidate = result.candidates[0]
    assert candidate.category is CandidateType.HOTEL
    assert candidate.external_id == "h1"
    assert candidate.name == "湖畔酒店"
    assert candidate.price == 320.0

    json_string = json.dumps({"pois": [{"id": "p2", "title": "灵隐寺"}]}, ensure_ascii=False)
    assert extract_structured_payload(json_string)["pois"][0]["title"] == "灵隐寺"


def test_langchain_tool_message_content_blocks_are_extracted() -> None:
    message = ToolMessage(
        content=[
            {
                "type": "text",
                "text": json.dumps({"pois": [{"id": "p3", "name": "断桥"}]}, ensure_ascii=False),
            }
        ],
        tool_call_id="call-1",
        name="maps_text_search",
    )
    result = normalize_mcp_result(
        message,
        provider="amap",
        capability=Capability.POI,
        query="杭州 断桥",
        fetched_at=FETCHED_AT,
    )
    assert result.candidates[0].name == "断桥"
    assert result.candidates[0].external_id == "p3"


def test_structured_artifact_takes_precedence() -> None:
    raw = SimpleNamespace(
        content="plain text",
        artifact={"structured_content": {"tickets": [{"ticket_id": "t1", "name": "门票"}]}},
    )
    result = normalize_mcp_result(
        raw,
        provider="trip.com",
        capability=Capability.TICKET,
        query="poi-1 x2",
        fetched_at=FETCHED_AT,
    )
    assert result.candidates[0].category is CandidateType.TICKET
    assert result.candidates[0].external_id == "t1"


def test_empty_results_keep_unavailable_evidence_without_candidates() -> None:
    result = normalize_mcp_result(
        [],
        provider="tavily",
        capability=Capability.WEB,
        query="杭州攻略",
        fetched_at=FETCHED_AT,
        ttl=3600,
        status=EvidenceStatus.UNAVAILABLE,
    )
    assert result.candidates == []
    assert len(result.evidence) == 1
    evidence = result.evidence[0]
    assert evidence.status is EvidenceStatus.UNAVAILABLE
    assert evidence.data["items"] == []
    assert evidence.data["count"] == 0
    assert evidence.raw_hash == result.raw_hash


def test_weather_returns_evidence_only_and_stable_raw_hash() -> None:
    raw = {
        "forecasts": [
            {"date": "2026-12-20", "text": "晴", "temperature": "5~15℃"},
            {"date": "2026-12-21", "text": "多云", "temperature": "6~14℃"},
        ]
    }
    first = normalize_mcp_result(
        raw,
        provider="amap",
        capability=Capability.WEATHER,
        query="杭州 2026-12-20 2d",
        fetched_at=FETCHED_AT,
        ttl=1800,
    )
    second = normalize_mcp_result(
        json.dumps(raw, ensure_ascii=False),
        provider="amap",
        capability=Capability.WEATHER,
        query="杭州 2026-12-20 2d",
        fetched_at=FETCHED_AT,
        ttl=1800,
    )
    assert len(first.evidence) == 2
    assert first.candidates == []
    assert first.raw_hash == second.raw_hash
    assert [item.evidence_id for item in first.evidence] == [
        item.evidence_id for item in second.evidence
    ]
    assert first.evidence[0].data["text"] == "晴"


def test_non_json_text_is_preserved_as_evidence_text() -> None:
    result = normalize_mcp_result(
        "service temporarily limited",
        provider="tavily",
        capability=Capability.WEB,
        query="q",
        fetched_at=FETCHED_AT,
    )
    assert result.candidates == []
    assert result.evidence[0].data["text"] == "service temporarily limited"


def test_explicit_urls_are_preserved_for_web_results() -> None:
    raw: dict[str, Any] = {
        "results": [
            {
                "title": "杭州三日游攻略",
                "url": "https://tavily.com/result/1",
                "content": "攻略正文",
            }
        ]
    }
    result = normalize_mcp_result(
        raw,
        provider="tavily",
        capability=Capability.WEB,
        query="杭州三日游",
        fetched_at=FETCHED_AT,
        action_url="https://example.com/guide",
        link_type=LinkType.GUIDE,
    )
    evidence = result.evidence[0]
    assert evidence.source_url == "https://tavily.com/result/1"
    assert evidence.action_url == "https://example.com/guide"
    assert evidence.link_type is LinkType.GUIDE
    candidate = result.candidates[0]
    assert candidate.category is CandidateType.OTHER
    assert candidate.summary == "攻略正文"


def test_normalize_real_12306_chinese_train_fields() -> None:
    raw = {
        "日期": "2026-12-20",
        "车次": [
            {
                "车次": "G7331",
                "出发站": "上海虹桥",
                "到达站": "杭州东",
                "出发时间": "06:13",
                "到达时间": "07:07",
                "余票": {"二等座": "无"},
            },
            {
                "车次": "G7331",
                "出发站": "上海南",
                "到达站": "杭州东",
                "出发时间": "07:45",
                "到达时间": "08:49",
                "余票": {"二等座": "15"},
            },
        ],
    }
    result = normalize_mcp_result(
        raw,
        provider="12306",
        capability=Capability.TRAIN,
        query="上海->杭州 2026-12-20",
        fetched_at=FETCHED_AT,
    )

    assert len(result.candidates) == 2
    first, second = result.candidates
    assert first.name == "G7331"
    assert first.external_id == "G7331-上海虹桥-杭州东-06:13"
    assert second.external_id == "G7331-上海南-杭州东-07:45"
    assert first.data["from_station"] == "上海虹桥"
    assert first.data["departure_time"] == "06:13"
    assert first.price is None


def test_normalize_real_fliggy_nested_hotel_list_and_masked_price() -> None:
    raw = {
        "data": {
            "itemList": [
                {
                    "shId": "52227361",
                    "name": "维也纳国际酒店·杭州火车东站店",
                    "address": "东宁路553号A座",
                    "price": "¥2xx",
                    "detailUrl": "https://router.feizhu.com/hotel/52227361",
                }
            ]
        },
        "message": "success",
    }
    result = normalize_mcp_result(
        raw,
        provider="fliggy",
        capability=Capability.HOTEL,
        query="杭州 2026-12-20~2026-12-22 2guests",
        fetched_at=FETCHED_AT,
        city="杭州",
    )

    assert len(result.candidates) == 1
    candidate = result.candidates[0]
    assert candidate.external_id == "52227361"
    assert candidate.name == "维也纳国际酒店·杭州火车东站店"
    assert candidate.city == "杭州"
    assert candidate.price is None
    assert candidate.action_url == "https://router.feizhu.com/hotel/52227361"
    assert candidate.link_type is LinkType.BOOKING
    assert candidate.data["price_basis"] == "lowest_room_type_price"
    assert result.evidence[0].data["price_basis"] == "lowest_room_type_price"


def test_amap_geo_and_reverse_geo_results_are_evidence_only() -> None:
    geo = normalize_mcp_result(
        {"results": [{"location": "120.15,30.28", "formatted_address": "杭州市西湖区"}]},
        provider="amap",
        capability=Capability.GEOCODE,
        query="杭州市西湖区 杭州",
        fetched_at=FETCHED_AT,
        ttl=3600,
    )
    assert geo.candidates == []
    assert len(geo.evidence) == 1
    assert geo.evidence[0].capability is Capability.GEOCODE
    assert geo.evidence[0].data["location"] == "120.15,30.28"
    assert geo.evidence[0].title is None

    regeo = normalize_mcp_result(
        {"results": [{"formatted_address": "杭州市西湖区北山街"}]},
        provider="amap",
        capability=Capability.REVERSE_GEOCODE,
        query="120.15,30.28",
        fetched_at=FETCHED_AT,
        ttl=3600,
    )
    assert regeo.candidates == []
    assert regeo.evidence[0].data["formatted_address"] == "杭州市西湖区北山街"


def test_amap_poi_detail_and_nearby_generate_attraction_candidates() -> None:
    detail = normalize_mcp_result(
        {"poi": {"id": "B0FF1", "name": "西湖", "address": "西湖区"}},
        provider="amap",
        capability=Capability.POI_DETAIL,
        query="B0FF1",
        fetched_at=FETCHED_AT,
        ttl=3600,
    )
    assert len(detail.evidence) == 1
    assert len(detail.candidates) == 1
    assert detail.candidates[0].category is CandidateType.ATTRACTION
    assert detail.candidates[0].external_id == "B0FF1"
    assert detail.candidates[0].name == "西湖"

    nearby = normalize_mcp_result(
        {"pois": [{"id": "B0FF2", "name": "楼外楼", "address": "孤山路30号"}]},
        provider="amap",
        capability=Capability.NEARBY,
        query="美食 @120.15,30.28",
        fetched_at=FETCHED_AT,
        ttl=3600,
    )
    assert nearby.candidates[0].category is CandidateType.ATTRACTION
    assert nearby.candidates[0].external_id == "B0FF2"
    assert nearby.candidates[0].name == "楼外楼"


def test_amap_distance_is_evidence_only() -> None:
    result = normalize_mcp_result(
        {"results": [{"distance": "1200", "duration": "300"}]},
        provider="amap",
        capability=Capability.DISTANCE,
        query="driving: 120.15,30.28->120.13,30.24",
        fetched_at=FETCHED_AT,
        ttl=3600,
    )
    assert result.candidates == []
    assert len(result.evidence) == 1
    assert result.evidence[0].data["distance"] == "1200"


def test_amap_deeplink_shapes_extract_action_url_and_map_link_type() -> None:
    expected_uri = "amapuri://navi?sourceApplication=travel&lon=120.15&lat=30.28"
    shapes: list[Any] = [
        [{"type": "text", "text": expected_uri}],
        {"text": expected_uri},
        expected_uri,
    ]
    first = normalize_mcp_result(
        shapes[0],
        provider="amap",
        capability=Capability.NAV_LINK,
        query="navi 120.15,30.28",
        fetched_at=FETCHED_AT,
        ttl=None,
    )
    for raw in shapes:
        result = normalize_mcp_result(
            raw,
            provider="amap",
            capability=Capability.NAV_LINK,
            query="navi 120.15,30.28",
            fetched_at=FETCHED_AT,
            ttl=None,
        )
        assert result.candidates == []
        assert len(result.evidence) == 1
        assert result.action_url == expected_uri
        assert result.evidence[0].action_url == expected_uri
        assert result.link_type is LinkType.MAP
        assert result.evidence[0].link_type is LinkType.MAP
        assert result.evidence[0].data["text"] == expected_uri
    assert [item.evidence_id for item in first.evidence] == [
        item.evidence_id
        for item in normalize_mcp_result(
            shapes[0],
            provider="amap",
            capability=Capability.NAV_LINK,
            query="navi 120.15,30.28",
            fetched_at=FETCHED_AT,
            ttl=None,
        ).evidence
    ]


def test_amap_taxi_and_personal_map_deeplinks_are_evidence_only() -> None:
    taxi_uri = "amapuri://drive/takeTaxi?slon=120.15&slat=30.28&dlon=120.13&dlat=30.24"
    taxi = normalize_mcp_result(
        {"text": taxi_uri},
        provider="amap",
        capability=Capability.TAXI_LINK,
        query="taxi 120.15,30.28->120.13,30.24",
        fetched_at=FETCHED_AT,
        ttl=None,
    )
    assert taxi.candidates == []
    assert taxi.action_url == taxi_uri
    assert taxi.evidence[0].action_url == taxi_uri
    assert taxi.link_type is LinkType.MAP
    assert taxi.evidence[0].data["text"] == taxi_uri

    map_uri = "amapuri://workInAmap/createWithToken?token=abc123"
    personal = normalize_mcp_result(
        [{"type": "text", "text": map_uri}],
        provider="amap",
        capability=Capability.PERSONAL_MAP,
        query="personal_map 杭州两日游 lines=1",
        fetched_at=FETCHED_AT,
        ttl=None,
    )
    assert personal.candidates == []
    assert personal.action_url == map_uri
    assert personal.evidence[0].action_url == map_uri
    assert personal.link_type is LinkType.MAP
    assert personal.evidence[0].data["text"] == map_uri
