"""Planner itinerary generation, candidate selection and repair helpers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from datetime import date, datetime, time, timedelta

from travel_agent.agents.planner.common import (
    _FOOD_KEYWORDS,
    PlannerPrivateState,
    _candidate_clock,
    sanitize_agent_note,
    trip_id_for_request,
)
from travel_agent.agents.planner.reminders import build_risks_and_pending
from travel_agent.agents.planner.scoring import (
    attraction_core_anchor,
    candidate_interest_match_strength,
    candidate_interest_score,
    city_fallback_anchor,
    hotel_siting_note,
    hotel_sort_key,
    interest_coverage_warning,
)
from travel_agent.agents.planner.weather_backups import attach_weather_backups
from travel_agent.core.links import sanitize_public_url
from travel_agent.core.time import utc_now
from travel_agent.domain.enums import (
    AgentRole,
    AgentStatus,
    BudgetCategory,
    CandidateType,
    EvidenceStatus,
    InformationStatus,
    ItineraryItemType,
    Pace,
    PriceBasis,
)
from travel_agent.domain.models import (
    BudgetLine,
    Candidate,
    Evidence,
    Itinerary,
    ItineraryDay,
    ItineraryItem,
    TravelRequest,
)
from travel_agent.domain.protocols import AgentResult, ResearchTask
from travel_agent.services.budget import calculate_budget
from travel_agent.services.evidence import is_stale
from travel_agent.services.scheduler import CHINA_TZ, repair_schedule


def _transport_datetimes(
    day_date: date,
    departure: time,
    arrival: time,
) -> tuple[datetime, datetime]:
    """Combine transport clock times with a date, rolling overnight arrivals."""

    start_at = datetime.combine(day_date, departure, tzinfo=CHINA_TZ)
    arrival_date = day_date + timedelta(days=1) if arrival < departure else day_date
    end_at = datetime.combine(arrival_date, arrival, tzinfo=CHINA_TZ)
    return start_at, end_at


class PlannerItineraryMixin(ABC):
    """Itinerary assembly, repair planning and candidate selection for PlannerAgent."""

    @abstractmethod
    def plan_research(self, request: TravelRequest) -> AgentResult:
        """Build the structured ResearchTask for the current request."""
        raise NotImplementedError

    def generate_itinerary(
        self,
        request: TravelRequest,
        task: ResearchTask,
        evidence: list[Evidence],
        candidates: list[Candidate],
        *,
        revision: int = 1,
        change_reason: str | None = None,
        feedback: str | None = None,
        repair_actions: list[str] | None = None,
        previous: Itinerary | None = None,
    ) -> AgentResult:
        """Deterministically assemble an itinerary from evidence and candidates."""

        private = PlannerPrivateState(repair_notes=list(repair_actions or []))
        constraints = request.constraints
        date_range = constraints.date_range or task.date_range
        destinations = constraints.destinations or list(task.destinations)
        existing_now = utc_now()
        evidence_by_id = {item.evidence_id: item for item in evidence}
        usable = self._usable_candidates(candidates, evidence_by_id, now=existing_now)
        previous_keys: set[tuple[str, str]] = set()
        for day in previous.days if previous is not None else []:
            for item in day.items:
                if item.provider is not None and item.external_id is not None:
                    previous_keys.add((item.provider, item.external_id))

        def _price_key(item: Candidate) -> tuple[float, str, str]:
            return (
                item.price if item.price is not None else 0.0,
                item.name,
                item.external_id,
            )

        poi_candidates = [item for item in usable if item.category is CandidateType.ATTRACTION]
        foods = sorted(
            (
                item
                for item in poi_candidates
                if str(item.data.get("keyword") or "") in _FOOD_KEYWORDS
            ),
            key=lambda item: (
                -candidate_interest_score(item, task.interests, evidence_by_id),
                *_price_key(item),
            ),
        )
        attraction_interests = [
            interest
            for interest in task.interests
            if interest.strip() and interest not in _FOOD_KEYWORDS
        ]

        def _attraction_key(item: Candidate) -> tuple[object, ...]:
            return (
                -candidate_interest_score(item, attraction_interests, evidence_by_id),
                -candidate_interest_match_strength(
                    item,
                    attraction_interests,
                    evidence_by_id,
                ),
                *_price_key(item),
            )

        attractions = sorted(
            (item for item in poi_candidates if item not in foods),
            key=_attraction_key,
        )
        attraction_anchor = attraction_core_anchor(attractions, evidence_by_id)
        if attraction_anchor is None:
            attraction_anchor = city_fallback_anchor(evidence_by_id, destinations)
        transports = sorted(
            (
                item
                for item in usable
                if item.category
                in {CandidateType.INTERCITY_TRANSPORT, CandidateType.LOCAL_TRANSPORT}
            ),
            key=_price_key,
        )
        outbound_transports = [
            item for item in transports if item.data.get("direction") != "return"
        ]
        return_transports = sorted(
            (item for item in transports if item.data.get("direction") == "return"),
            key=lambda item: (
                0 if (_candidate_clock(item, "departure_time") or time(0, 0)).hour >= 14 else 1,
                0
                if (_candidate_clock(item, "arrival_time") or time(0, 0))
                >= (_candidate_clock(item, "departure_time") or time(0, 0))
                else 1,
                *_price_key(item),
            ),
        )
        hotels = sorted(
            (item for item in usable if item.category is CandidateType.HOTEL),
            key=lambda item: hotel_sort_key(
                item,
                attraction_anchor,
                evidence_by_id,
                _price_key(item),
            ),
        )

        transport = self._select_candidate(
            outbound_transports,
            previous_keys=previous_keys,
            feedback=feedback,
            keywords=("交通", "车次", "火车", "高铁", "换"),
        )
        return_transport = self._select_candidate(
            return_transports,
            previous_keys=previous_keys,
            feedback=feedback,
            keywords=("返程", "回程", "交通", "高铁", "换"),
        )
        hotel = self._select_candidate(
            hotels,
            previous_keys=previous_keys,
            feedback=feedback,
            keywords=("酒店", "住宿", "住", "换"),
        )
        hotel_note, hotel_warning = (
            hotel_siting_note(hotel, attraction_anchor, evidence_by_id)
            if hotel is not None
            else ("", None)
        )

        day_dates: list[date] = []
        cursor = date_range.start_date
        while cursor <= date_range.end_date:
            day_dates.append(cursor)
            cursor += timedelta(days=1)

        days: list[ItineraryDay] = []
        selected_attractions: list[Candidate] = []
        shift = 1 if feedback and ("换" in feedback or "调整" in feedback) else 0
        for index, day_date in enumerate(day_dates):
            day_number = index + 1
            city = destinations[min(index, len(destinations) - 1)] if destinations else None
            items: list[ItineraryItem] = []
            if day_number == 1 and transport is not None:
                departure = _candidate_clock(transport, "departure_time") or time(7, 30)
                arrival = _candidate_clock(transport, "arrival_time") or time(9, 30)
                start_at, end_at = _transport_datetimes(day_date, departure, arrival)
                items.append(
                    self._item_from_candidate(
                        transport,
                        item_id=f"transport-{revision}-{transport.external_id}",
                        kind=ItineraryItemType.TRANSPORT,
                        title=transport.name,
                        start_at=start_at,
                        end_at=end_at,
                        city=transport.city or city,
                    )
                )

            attraction: Candidate | None = None
            if attractions:
                offset = (index + shift) % len(attractions)
                ordered_attractions = attractions[offset:] + attractions[:offset]
                attraction = self._select_candidate(
                    ordered_attractions,
                    previous_keys=previous_keys,
                    feedback=feedback,
                    keywords=("景点", "换"),
                )
                if attraction is not None:
                    selected_attractions.append(attraction)
            if attraction is not None:
                start_hour = 10
                minute = 30 if (day_number == 1 and transport is not None) else 0
                start = datetime.combine(day_date, time(start_hour, minute), tzinfo=CHINA_TZ)
                end = start + timedelta(hours=2)
                items.append(
                    self._item_from_candidate(
                        attraction,
                        item_id=f"attraction-{revision}-{day_number}-{attraction.external_id}",
                        kind=ItineraryItemType.ATTRACTION,
                        title=attraction.name,
                        start_at=start,
                        end_at=end,
                        city=attraction.city or city,
                    )
                )
            else:
                fallback_city = city or (destinations[0] if destinations else "目的地")
                start = datetime.combine(day_date, time(9, 30), tzinfo=CHINA_TZ)
                end = datetime.combine(day_date, time(11, 30), tzinfo=CHINA_TZ)
                items.append(
                    ItineraryItem(
                        item_id=f"free-{revision}-{day_number}",
                        kind=ItineraryItemType.FREE_TIME,
                        title=f"{fallback_city}自由活动",
                        start_at=start,
                        end_at=end,
                        city=fallback_city,
                        information_status=InformationStatus.USER_PROVIDED,
                    )
                )

            if foods:
                food = foods[(index + shift) % len(foods)]
                meal_start = datetime.combine(day_date, time(12, 30), tzinfo=CHINA_TZ)
                items.append(
                    self._item_from_candidate(
                        food,
                        item_id=f"meal-{revision}-{day_number}-{food.external_id}",
                        kind=ItineraryItemType.MEAL,
                        title=food.name,
                        start_at=meal_start,
                        end_at=meal_start + timedelta(hours=1),
                        city=food.city or city,
                    )
                )

            if day_number == 1 and hotel is not None:
                hotel_item = self._item_from_candidate(
                    hotel,
                    item_id=f"hotel-{revision}-{hotel.external_id}",
                    kind=ItineraryItemType.HOTEL,
                    title=hotel.name,
                    start_at=datetime.combine(day_date, time(15, 0), tzinfo=CHINA_TZ),
                    end_at=datetime.combine(day_date, time(15, 30), tzinfo=CHINA_TZ),
                    city=hotel.city or city,
                )
                if hotel_note:
                    hotel_item.notes.append(hotel_note)
                items.append(hotel_item)

            if day_number == len(day_dates) and return_transport is not None:
                departure = _candidate_clock(return_transport, "departure_time") or time(16, 0)
                arrival = _candidate_clock(return_transport, "arrival_time") or time(18, 0)
                start_at, end_at = _transport_datetimes(day_date, departure, arrival)
                items.append(
                    self._item_from_candidate(
                        return_transport,
                        item_id=f"return-transport-{revision}-{return_transport.external_id}",
                        kind=ItineraryItemType.TRANSPORT,
                        title=f"返程 {return_transport.name}",
                        start_at=start_at,
                        end_at=end_at,
                        city=city or return_transport.city,
                    )
                )

            title = city or ""
            days.append(
                ItineraryDay(
                    day=day_number,
                    date=day_date,
                    title=title,
                    items=items,
                    notes=[],
                )
            )

        days = attach_weather_backups(
            days,
            evidence=evidence,
            candidates=usable,
            evidence_by_id=evidence_by_id,
        )

        travelers = constraints.travelers or task.travelers or 1
        budget_lines: list[BudgetLine] = []
        category_for_kind = {
            ItineraryItemType.TRANSPORT: BudgetCategory.TRANSPORTATION,
            ItineraryItemType.HOTEL: BudgetCategory.ACCOMMODATION,
            ItineraryItemType.TICKET: BudgetCategory.TICKETS,
            ItineraryItemType.ATTRACTION: BudgetCategory.TICKETS,
            ItineraryItemType.MEAL: BudgetCategory.FOOD,
        }
        for day in days:
            for item in day.items:
                category = category_for_kind.get(item.kind)
                if category is None:
                    continue
                quantity = (
                    max(1, date_range.nights)
                    if item.kind is ItineraryItemType.HOTEL
                    else travelers
                    if item.kind
                    in {
                        ItineraryItemType.TRANSPORT,
                        ItineraryItemType.ATTRACTION,
                        ItineraryItemType.TICKET,
                        ItineraryItemType.MEAL,
                    }
                    else 1
                )
                budget_lines.append(
                    BudgetLine(
                        category=category,
                        label=item.title,
                        amount=item.cost,
                        quantity=quantity,
                        source_item_id=item.item_id,
                        information_status=item.information_status,
                        cost_known=item.cost_known,
                    )
                )

        limit = (
            constraints.budget_range.max_amount
            if constraints.budget_range is not None
            else task.budget_range.max_amount
            if task.budget_range is not None
            else None
        )
        currency = (
            constraints.budget_range.currency if constraints.budget_range is not None else "CNY"
        )
        budget = calculate_budget(
            budget_lines,
            travelers=travelers,
            limit=limit,
            currency=currency,
        )
        assumptions = list(request.default_assumptions)
        assumptions.append("交通、酒店与门票均未预订，价格为查询结果，出行前需再次确认。")
        risks, pending = build_risks_and_pending(
            days,
            evidence,
            evidence_by_id,
            budget=budget,
            date_range=date_range,
        )
        coverage_warning = interest_coverage_warning(
            selected_attractions,
            attractions,
            task.interests,
            food_keywords=_FOOD_KEYWORDS,
            evidence_by_id=evidence_by_id,
        )
        for extra in (hotel_warning, coverage_warning):
            if not extra:
                continue
            if extra not in risks:
                risks.append(extra)
            if extra not in pending and len(pending) < 10:
                pending.append(extra)

        notes = [
            cleaned
            for raw_note in private.repair_notes
            if (cleaned := sanitize_agent_note(raw_note))
        ]
        if feedback:
            feedback_note = sanitize_agent_note(f"根据用户反馈调整：{feedback}")
            if feedback_note:
                notes.append(feedback_note)
        itinerary = Itinerary(
            trip_id=previous.trip_id if previous is not None else trip_id_for_request(request),
            revision=revision,
            title=f"{'、'.join(destinations)} {len(day_dates)} 日行程",
            origin=constraints.origin or task.origin,
            destinations=list(destinations),
            date_range=date_range,
            days=days,
            budget=budget,
            assumptions=assumptions,
            risks=risks,
            pending_confirmations=pending[:10],
            change_reason=change_reason,
        )
        itinerary = repair_schedule(
            itinerary,
            evidence=evidence,
            pace=constraints.pace or Pace.BALANCED,
        )
        if notes:
            itinerary = itinerary.model_copy(update={"risks": [*itinerary.risks, *notes]})
        private.draft_itinerary = itinerary
        return AgentResult(
            agent=AgentRole.PLANNER,
            status=AgentStatus.SUCCESS,
            itinerary=itinerary,
            next_node="validate",
            warnings=list(private.repair_notes),
        )

    def _usable_candidates(
        self,
        candidates: Sequence[Candidate],
        evidence_by_id: dict[str, Evidence],
        *,
        now: datetime,
    ) -> list[Candidate]:
        usable: list[Candidate] = []
        for candidate in candidates:
            if not candidate.evidence_ids:
                continue
            linked: list[Evidence] = []
            missing = False
            for evidence_id in candidate.evidence_ids:
                referenced = evidence_by_id.get(evidence_id)
                if referenced is None:
                    missing = True
                    break
                linked.append(referenced)
            if missing or not linked:
                continue
            if any(
                item.status in {EvidenceStatus.UNAVAILABLE, EvidenceStatus.CONFLICTING}
                or is_stale(item, now=now)
                or item.data.get("closed") is True
                or item.data.get("open") is False
                for item in linked
            ):
                continue
            usable.append(candidate)
        return usable

    def _select_candidate(
        self,
        ordered: Sequence[Candidate],
        *,
        previous_keys: set[tuple[str, str]],
        feedback: str | None,
        keywords: tuple[str, ...],
    ) -> Candidate | None:
        if not ordered:
            return None
        if feedback and any(keyword in feedback for keyword in keywords):
            for candidate in ordered:
                if (candidate.provider, candidate.external_id) not in previous_keys:
                    return candidate
            if len(ordered) > 1:
                return ordered[1]
        return ordered[0]

    def _item_from_candidate(
        self,
        candidate: Candidate,
        *,
        item_id: str,
        kind: ItineraryItemType,
        title: str,
        start_at: datetime,
        end_at: datetime,
        city: str | None,
    ) -> ItineraryItem:
        lowest_room_price = (
            candidate.category is CandidateType.HOTEL
            and candidate.data.get("price_basis") == PriceBasis.LOWEST_ROOM_TYPE.value
        )
        if candidate.price is None:
            cost = 0.0
            cost_known = False
        elif lowest_room_price:
            cost = candidate.price
            cost_known = False
        else:
            cost = candidate.price
            cost_known = True
        notes: list[str] = []
        if lowest_room_price and candidate.price is not None:
            notes.append(
                f"平台返回的 {candidate.price:g} 元为最低价房型起价（可能为床位房），"
                "需核实是否整间、可入住人数、是否含税及取消政策后再确认。"
            )
        return ItineraryItem(
            item_id=item_id,
            kind=kind,
            title=title or candidate.name,
            start_at=start_at,
            end_at=end_at,
            city=city or candidate.city,
            location=candidate.summary or None,
            provider=candidate.provider,
            external_id=candidate.external_id,
            evidence_ids=list(candidate.evidence_ids),
            information_status=candidate.information_status,
            booking_status=candidate.booking_status,
            cost=cost,
            cost_known=cost_known,
            currency=candidate.currency,
            source_url=sanitize_public_url(candidate.source_url),
            action_url=sanitize_public_url(candidate.action_url),
            link_type=candidate.link_type,
            notes=notes,
        )
