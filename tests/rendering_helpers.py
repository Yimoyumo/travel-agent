"""Shared builders and assertion helpers for rendering tests."""

from __future__ import annotations

import html as html_lib
import re
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any

from travel_agent.domain.enums import (
    BookingStatus,
    BudgetCategory,
    Capability,
    EvidenceStatus,
    InformationStatus,
    ItineraryItemType,
    LinkType,
)
from travel_agent.domain.models import (
    Budget,
    BudgetLine,
    DateRange,
    Evidence,
    Itinerary,
    ItineraryDay,
    ItineraryItem,
    TravelLeg,
)

CST = timezone(timedelta(hours=8))


def visible_html_text(document: str) -> str:
    """Extract user-visible text from an HTML document for assertions."""

    body = document.split("<body>", 1)[-1].split("</body>", 1)[0]
    body = re.sub(r"<script.*?</script>", " ", body, flags=re.DOTALL)
    body = re.sub(r"<style.*?</style>", " ", body, flags=re.DOTALL)
    text = html_lib.unescape(re.sub(r"<[^>]+>", " ", body))
    return " ".join(text.split())


def make_evidence() -> list[Evidence]:
    return [
        Evidence(
            evidence_id="ev-train-1",
            provider="12306",
            capability=Capability.TRAIN,
            query="上海 到 杭州 2026-12-20",
            fetched_at=datetime(2026, 12, 15, 9, 0, tzinfo=UTC),
            ttl=900,
            status=EvidenceStatus.LIVE,
            title="G7301 车次",
            source_url="https://example.com/train/g7301",
            action_url="https://example.com/book/g7301",
            link_type=LinkType.BOOKING,
            data={"train_no": "G7301", "price": 73},
        ),
        Evidence(
            evidence_id="ev-poi-1",
            provider="amap",
            capability=Capability.POI,
            query="杭州 西湖",
            fetched_at=datetime(2026, 12, 15, 8, 30, tzinfo=UTC),
            ttl=86400,
            status=EvidenceStatus.CACHED,
            title="西湖",
            source_url="https://example.com/poi/xihu",
            link_type=LinkType.MAP,
            data={"name": "西湖"},
        ),
    ]


def make_amap_evidence() -> list[Evidence]:
    return [
        Evidence(
            evidence_id="ev-route-1",
            provider="amap",
            capability=Capability.ROUTE,
            query="bus: 西湖->灵隐寺",
            fetched_at=datetime(2026, 12, 15, 9, 10, tzinfo=UTC),
            ttl=600,
            status=EvidenceStatus.LIVE,
            title="西湖→灵隐寺路线",
            source_url="https://uri.amap.com/route?p=120.15,30.28",
            data={
                "distance": 5200,
                "duration": 900,
                "origin": "西湖",
                "destination": "灵隐寺",
            },
        ),
        Evidence(
            evidence_id="ev-distance-1",
            provider="amap",
            capability=Capability.DISTANCE,
            query="straight: 西湖->灵隐寺",
            fetched_at=datetime(2026, 12, 15, 9, 11, tzinfo=UTC),
            ttl=600,
            status=EvidenceStatus.LIVE,
            title="直线距离",
            data={"distance": 1200, "duration": 300, "mode": "straight"},
        ),
        Evidence(
            evidence_id="ev-geo-1",
            provider="amap",
            capability=Capability.GEOCODE,
            query="杭州 杭州",
            fetched_at=datetime(2026, 12, 15, 9, 12, tzinfo=UTC),
            ttl=86400,
            status=EvidenceStatus.LIVE,
            title="杭州坐标",
            source_url="https://example.com/geo/hangzhou",
            data={
                "formatted_address": "浙江省杭州市西湖区",
                "location": "120.15,30.28",
                "city": "杭州",
            },
        ),
        Evidence(
            evidence_id="ev-poi-detail-1",
            provider="amap",
            capability=Capability.POI_DETAIL,
            query="B0POI001",
            fetched_at=datetime(2026, 12, 15, 9, 13, tzinfo=UTC),
            ttl=3600,
            status=EvidenceStatus.CACHED,
            title="西湖详情",
            source_url="https://uri.amap.com/marker?p=120.15,30.28",
            data={"name": "西湖", "address": "浙江省杭州市西湖区"},
        ),
        Evidence(
            evidence_id="ev-nearby-1",
            provider="amap",
            capability=Capability.NEARBY,
            query="博物馆 @120.15,30.28",
            fetched_at=datetime(2026, 12, 15, 9, 14, tzinfo=UTC),
            ttl=3600,
            status=EvidenceStatus.LIVE,
            title="周边博物馆",
            data={
                "name": "浙江省博物馆",
                "keyword": "博物馆",
                "radius": 2000,
            },
        ),
        Evidence(
            evidence_id="ev-weather-1",
            provider="amap",
            capability=Capability.WEATHER,
            query="杭州 2026-12-20 3d",
            fetched_at=datetime(2026, 12, 15, 9, 15, tzinfo=UTC),
            ttl=3600,
            status=EvidenceStatus.LIVE,
            title="杭州天气",
            data={"city": "杭州", "condition": "晴", "temperature": 18},
        ),
        Evidence(
            evidence_id="ev-nav-1",
            provider="amap",
            capability=Capability.NAV_LINK,
            query="navi 120.15,30.28",
            fetched_at=datetime(2026, 12, 15, 9, 16, tzinfo=UTC),
            ttl=600,
            status=EvidenceStatus.LIVE,
            title="高德导航",
            action_url=(
                "amapuri://navi?sourceApplication=travel-agent"
                "&lat=30.28&lon=120.15"
            ),
            link_type=LinkType.MAP,
            data={"name": "西湖"},
        ),
        Evidence(
            evidence_id="ev-taxi-1",
            provider="amap",
            capability=Capability.TAXI_LINK,
            query="taxi 120.15,30.28->120.13,30.24",
            fetched_at=datetime(2026, 12, 15, 9, 17, tzinfo=UTC),
            ttl=600,
            status=EvidenceStatus.LIVE,
            title="高德打车",
            action_url=(
                "amapuri://drive/taketaxi?sourceApplication=travel-agent"
                "&slon=120.15&slat=30.28&dlon=120.13&dlat=30.24"
            ),
            link_type=LinkType.MAP,
            data={"distance": 3500},
        ),
        Evidence(
            evidence_id="ev-map-1",
            provider="amap",
            capability=Capability.PERSONAL_MAP,
            query="personal_map 杭州行程点位 lines=1",
            fetched_at=datetime(2026, 12, 15, 9, 18, tzinfo=UTC),
            ttl=600,
            status=EvidenceStatus.LIVE,
            title="杭州行程点位",
            action_url=(
                "amapuri://workinamap/createwithtoken"
                "?sourceApplication=travel-agent&orgName=Hangzhou"
            ),
            link_type=LinkType.MAP,
            data={"name": "推荐点位", "org_name": "杭州行程点位"},
        ),
    ]


def make_itinerary() -> Itinerary:
    day_one = ItineraryDay(
        day=1,
        date=date(2026, 12, 20),
        title="杭州",
        items=[
            ItineraryItem(
                item_id="transport-1",
                kind=ItineraryItemType.TRANSPORT,
                title="G7301 上海→杭州",
                start_at=datetime(2026, 12, 20, 7, 30, tzinfo=CST),
                end_at=datetime(2026, 12, 20, 9, 30, tzinfo=CST),
                city="杭州",
                location="杭州东站",
                provider="12306",
                external_id="g7301",
                evidence_ids=["ev-train-1"],
                information_status=InformationStatus.LIVE_VERIFIED,
                booking_status=BookingStatus.REQUIRES_EXTERNAL_BOOKING,
                cost=73.0,
                source_url="https://example.com/train/g7301",
                action_url="https://example.com/book/g7301",
                link_type=LinkType.BOOKING,
                notes=["二等座查询价"],
            ),
            ItineraryItem(
                item_id="poi-1",
                kind=ItineraryItemType.ATTRACTION,
                title="西湖",
                start_at=datetime(2026, 12, 20, 10, 30, tzinfo=CST),
                end_at=datetime(2026, 12, 20, 12, 30, tzinfo=CST),
                city="杭州",
                provider="amap",
                external_id="poi-1",
                evidence_ids=["ev-poi-1"],
                information_status=InformationStatus.CACHED_FRESH,
                booking_status=BookingStatus.NOT_BOOKED,
                cost=0.0,
                source_url="https://example.com/poi/xihu",
                link_type=LinkType.MAP,
            ),
        ],
        notes=["雨天备选室内安排需自行确认"],
    )
    day_two = ItineraryDay(
        day=2,
        date=date(2026, 12, 21),
        title="杭州",
        items=[
            ItineraryItem(
                item_id="hotel-1",
                kind=ItineraryItemType.HOTEL,
                title="西湖酒店",
                start_at=datetime(2026, 12, 21, 15, 0, tzinfo=CST),
                city="杭州",
                provider="fliggy",
                external_id="hotel-1",
                evidence_ids=["ev-hotel-1"],
                information_status=InformationStatus.ESTIMATED,
                booking_status=BookingStatus.NOT_BOOKED,
                cost=400.0,
                action_url="https://example.com/hotel/hotel-1",
                link_type=LinkType.BOOKING,
            ),
            ItineraryItem(
                item_id="free-1",
                kind=ItineraryItemType.FREE_TIME,
                title="杭州自由活动",
                start_at=datetime(2026, 12, 21, 9, 30, tzinfo=CST),
                end_at=datetime(2026, 12, 21, 11, 30, tzinfo=CST),
                city="杭州",
                information_status=InformationStatus.USER_PROVIDED,
            ),
        ],
    )
    budget = Budget(
        currency="CNY",
        lines=[
            BudgetLine(
                category=BudgetCategory.TRANSPORTATION,
                label="G7301 上海→杭州",
                amount=73.0,
                quantity=1,
                source_item_id="transport-1",
                information_status=InformationStatus.LIVE_VERIFIED,
            ),
            BudgetLine(
                category=BudgetCategory.ACCOMMODATION,
                label="西湖酒店",
                amount=400.0,
                quantity=1,
                source_item_id="hotel-1",
                information_status=InformationStatus.ESTIMATED,
            ),
        ],
        total=473.0,
        per_person=236.5,
        limit=1000.0,
        within_budget=True,
        notes=["按 2 人分摊"],
    )
    return Itinerary(
        trip_id="trip-render-001",
        revision=2,
        title="杭州 2 日行程",
        origin="上海",
        destinations=["杭州"],
        date_range=DateRange(start_date=date(2026, 12, 20), end_date=date(2026, 12, 21)),
        days=[day_one, day_two],
        budget=budget,
        assumptions=["价格为查询时点展示价"],
        risks=["酒店证据为估算，出行前需复核"],
        pending_confirmations=["西湖预约规则待确认"],
        change_reason="调整酒店",
        generated_at=datetime(2026, 12, 15, 10, 0, tzinfo=UTC),
    )


def make_cost_mixed_itinerary() -> Itinerary:
    """Build an itinerary with known-free, priced and unknown-cost items."""

    itinerary = make_itinerary()
    day_one = itinerary.days[0]
    free_item = ItineraryItem(
        item_id="free-museum",
        kind=ItineraryItemType.ATTRACTION,
        title="免费博物馆",
        start_at=datetime(2026, 12, 20, 14, 0, tzinfo=CST),
        end_at=datetime(2026, 12, 20, 15, 0, tzinfo=CST),
        city="杭州",
        information_status=InformationStatus.LIVE_VERIFIED,
        booking_status=BookingStatus.NOT_BOOKED,
        cost=0.0,
        cost_known=True,
    )
    unknown_item = ItineraryItem(
        item_id="unknown-venue",
        kind=ItineraryItemType.ATTRACTION,
        title="待确认展馆",
        start_at=datetime(2026, 12, 20, 15, 30, tzinfo=CST),
        end_at=datetime(2026, 12, 20, 16, 30, tzinfo=CST),
        city="杭州",
        information_status=InformationStatus.ESTIMATED,
        booking_status=BookingStatus.NOT_BOOKED,
        cost=0.0,
        cost_known=False,
    )
    updated_day_one = day_one.model_copy(
        update={"items": [*day_one.items, free_item, unknown_item]}
    )
    budget = itinerary.budget.model_copy(
        update={
            "lines": [
                *itinerary.budget.lines,
                BudgetLine(
                    category=BudgetCategory.TICKETS,
                    label="免费博物馆",
                    amount=0.0,
                    quantity=1,
                    source_item_id="free-museum",
                    information_status=InformationStatus.LIVE_VERIFIED,
                    cost_known=True,
                ),
                BudgetLine(
                    category=BudgetCategory.TICKETS,
                    label="待确认展馆",
                    amount=0.0,
                    quantity=1,
                    source_item_id="unknown-venue",
                    information_status=InformationStatus.ESTIMATED,
                    cost_known=False,
                ),
            ],
            "unconfirmed_count": 1,
            "unconfirmed_labels": ["待确认展馆"],
        }
    )
    return itinerary.model_copy(
        update={"days": [updated_day_one, itinerary.days[1]], "budget": budget}
    )


def make_weather_evidence(dates: list[str] | None) -> list[Evidence]:
    if dates is None:
        data: dict[str, Any] = {"city": "杭州", "condition": "晴", "temperature": 18}
    else:
        data = {"city": "杭州", "condition": "晴", "temperature": 18}
        if len(dates) == 1:
            data["date"] = dates[0]
        else:
            data["start_date"] = dates[0]
            data["days"] = len(dates)
    return [
        Evidence(
            evidence_id="ev-weather-coverage",
            provider="amap",
            capability=Capability.WEATHER,
            query="杭州天气",
            fetched_at=datetime(2026, 12, 15, 9, 30, tzinfo=UTC),
            ttl=3600,
            status=EvidenceStatus.LIVE,
            title="杭州天气",
            data=data,
        )
    ]


def _make_transit_itinerary(*, sufficient_buffer: bool = False) -> Itinerary:
    """Build an itinerary with Amap links, transit legs and a return buffer."""

    itinerary = make_itinerary()
    day_one = itinerary.days[0]
    day_one_items = [
        item.model_copy(
            update={
                "map_url": (
                    "amapuri://navi?sourceApplication=travel-agent"
                    "&lat=30.25&lon=120.15"
                )
                if item.item_id == "poi-1"
                else item.map_url
            }
        )
        for item in day_one.items
    ]
    day_one = day_one.model_copy(
        update={
            "items": day_one_items,
            "transit_legs": [
                TravelLeg(
                    from_item_id="transport-1",
                    to_item_id="poi-1",
                    from_name="杭州东",
                    to_name="西湖",
                    mode="bus",
                    distance_meters=5200,
                    duration_minutes=15,
                    evidence_ids=["ev-route-1"],
                    taxi_url=(
                        "amapuri://drive/taketaxi?sourceApplication=travel-agent"
                        "&slon=120.15&slat=30.28&dlon=120.15&dlat=30.25"
                    ),
                    status="live",
                ),
                TravelLeg(
                    from_item_id="poi-1",
                    to_item_id="hotel-1",
                    from_name="西湖",
                    to_name="西湖酒店",
                    mode="bus",
                    distance_meters=None,
                    duration_minutes=None,
                    evidence_ids=[],
                    status="estimated",
                ),
            ],
        }
    )
    day_two = itinerary.days[1]
    activity_end = (12, 0) if sufficient_buffer else (13, 30)
    free_item = day_two.items[1].model_copy(
        update={
            "end_at": datetime(
                2026,
                12,
                21,
                activity_end[0],
                activity_end[1],
                tzinfo=CST,
            )
        }
    )
    return_item = ItineraryItem(
        item_id="return-transport-1",
        kind=ItineraryItemType.TRANSPORT,
        title="返程 G7301 杭州→上海",
        start_at=datetime(2026, 12, 21, 14, 39, tzinfo=CST),
        end_at=datetime(2026, 12, 21, 15, 50, tzinfo=CST),
        city="杭州",
        location="杭州东 14:39 → 上海虹桥 15:50",
        provider="12306",
        external_id="return:g7301",
        information_status=InformationStatus.LIVE_VERIFIED,
        booking_status=BookingStatus.REQUIRES_EXTERNAL_BOOKING,
        cost=73.0,
        action_url="https://example.com/book/g7301-return",
        link_type=LinkType.BOOKING,
    )
    day_two = day_two.model_copy(
        update={
            "items": [free_item, return_item],
            "transit_legs": [
                TravelLeg(
                    from_item_id="free-1",
                    to_item_id="return-transport-1",
                    from_name="杭州自由活动",
                    to_name="杭州东",
                    mode="bus",
                    distance_meters=4800,
                    duration_minutes=60,
                    evidence_ids=["ev-route-2"],
                    taxi_url=(
                        "amapuri://drive/taketaxi?sourceApplication=travel-agent"
                        "&slon=120.15&slat=30.28&dlon=120.20&dlat=30.29"
                    ),
                    status="cached",
                )
            ],
        }
    )
    return itinerary.model_copy(
        update={
            "days": [day_one, day_two],
            "personal_map_url": (
                "amapuri://workInAmap/createWithToken"
                "?sourceApplication=travel-agent&orgName=Hangzhou"
            ),
        }
    )
