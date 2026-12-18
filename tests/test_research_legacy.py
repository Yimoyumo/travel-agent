"""Research legacy normalizer candidate rules and deeplink extraction tests."""

from __future__ import annotations

from typing import Any

import pytest
from research_helpers import (
    _gateway,
    _stage2_task,
)

from travel_agent.agents import ResearchAgent
from travel_agent.agents.research import _PlannedCall
from travel_agent.domain import (
    CandidateType,
    Capability,
    LinkType,
    ResearchStatus,
)
from travel_agent.tools import (
    ToolGateway,
    ToolRegistry,
    make_fake_tool,
)


def test_research_legacy_normalizer_new_capability_candidate_rules() -> None:
    agent = ResearchAgent(ToolGateway(ToolRegistry(), max_retries=0))
    non_candidate_ttls = {
        Capability.GEOCODE: 86400,
        Capability.REVERSE_GEOCODE: 86400,
        Capability.DISTANCE: 600,
        Capability.NAV_LINK: 600,
        Capability.TAXI_LINK: 600,
        Capability.PERSONAL_MAP: 600,
    }
    for capability, expected_ttl in non_candidate_ttls.items():
        call = _PlannedCall(
            capability=capability,
            tool_name=f"fake-{capability.value}",
            params={},
        )
        evidence, candidates = agent._normalize_legacy_result(
            call,
            [{"id": "item-1", "name": "示例", "action_url": "https://example.com/a"}],
            False,
            "query",
        )
        assert len(evidence) == 1
        assert evidence[0].capability is capability
        assert evidence[0].ttl == expected_ttl
        assert candidates == []

    for capability in (Capability.POI_DETAIL, Capability.NEARBY):
        call = _PlannedCall(
            capability=capability,
            tool_name=f"fake-{capability.value}",
            params={},
        )
        evidence, candidates = agent._normalize_legacy_result(
            call,
            [{"id": "poi-1", "name": "西湖", "address": "杭州"}],
            False,
            "query",
        )
        assert len(evidence) == 1
        assert evidence[0].ttl == 3600
        assert len(candidates) == 1
        assert candidates[0].category is CandidateType.ATTRACTION
        assert candidates[0].external_id == "poi-1"
        assert candidates[0].name == "西湖"


@pytest.mark.parametrize(
    ("payload", "expected_data"),
    [
        (
            {
                "title": "导航",
                "deeplink": "amapuri://navi?sourceApplication=test&lat=30.28&lon=120.15",
                "meta": {"source": "amap"},
            },
            {
                "title": "导航",
                "deeplink": "amapuri://navi?sourceApplication=test&lat=30.28&lon=120.15",
                "meta": {"source": "amap"},
            },
        ),
        (
            [
                {
                    "name": "西湖",
                    "url": "amapuri://navi?sourceApplication=test&lat=30.28&lon=120.15",
                }
            ],
            {
                "name": "西湖",
                "url": "amapuri://navi?sourceApplication=test&lat=30.28&lon=120.15",
            },
        ),
        (
            {
                "deeplink": "amapuri://navi?sourceApplication=test&lat=30.28&lon=120.15",
                "results": [{"name": "西湖"}],
            },
            {"name": "西湖"},
        ),
        (
            "amapuri://navi?sourceApplication=test&lat=30.28&lon=120.15",
            {"value": "amapuri://navi?sourceApplication=test&lat=30.28&lon=120.15"},
        ),
    ],
)
async def test_research_legacy_extracts_amap_deeplink(
    payload: Any,
    expected_data: dict[str, Any],
) -> None:
    expected_url = "amapuri://navi?sourceApplication=test&lat=30.28&lon=120.15"
    tool = make_fake_tool(
        name="geocode-address",
        capability=Capability.GEOCODE,
        properties={"address": {"type": "string"}, "city": {"type": "string"}},
        required=["address"],
        default_response=payload,
        max_retries=0,
    )
    agent = ResearchAgent(_gateway(tool))

    result = await agent.run(_stage2_task([Capability.GEOCODE]))

    assert result.status is ResearchStatus.SUCCESS
    assert len(result.evidence) == 1
    evidence = result.evidence[0]
    assert evidence.action_url == expected_url
    assert evidence.link_type is LinkType.MAP
    assert evidence.data == expected_data
    assert result.candidates == []


def test_research_legacy_normalizer_drops_insecure_http_links() -> None:
    agent = ResearchAgent(ToolGateway(ToolRegistry(), max_retries=0))
    call = _PlannedCall(
        capability=Capability.POI,
        tool_name="search-pois",
        params={},
    )

    evidence, candidates = agent._normalize_legacy_result(
        call,
        [
            {
                "id": "poi-http",
                "name": "西湖",
                "url": "http://example.com/guide",
                "action_url": "http://example.com/book",
            },
            {
                "id": "poi-https",
                "name": "灵隐寺",
                "url": "https://example.com/poi",
                "action_url": "https://example.com/book",
            },
        ],
        False,
        "query",
    )

    assert len(evidence) == 2
    assert evidence[0].source_url is None
    assert evidence[0].action_url is None
    assert evidence[0].link_type is LinkType.NONE
    assert candidates[0].source_url is None
    assert candidates[0].action_url is None
    assert evidence[1].source_url == "https://example.com/poi"
    assert candidates[1].action_url == "https://example.com/book"
