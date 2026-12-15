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
