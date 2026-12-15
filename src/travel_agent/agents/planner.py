"""Planner Agent: clarification, query planning, itinerary generation and repair."""

from __future__ import annotations

from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel

from travel_agent.agents.planner_common import (
    PlannerPrivateState,
    build_save_itinerary_params,
    compute_itinerary_content_hash,
    trip_id_for_request,
)
from travel_agent.agents.planner_itinerary import PlannerItineraryMixin
from travel_agent.agents.planner_parsing import (
    _CN_DIGITS,
    _CN_TRAVELERS_RE,
    _DESTINATION_RE,
    _INTERESTS_RE,
    _OPTIONAL_CLARIFICATION_FIELDS,
    _ORIGIN_RE,
    _TRAVELERS_RE,
    _TRIP_DAYS_RE,
    ExtractedConstraints,
    _default_optional_value,
    _infer_intercity_from_text,
    _infer_local_transport_from_text,
    _is_skip_answer,
    _parse_budget_answer,
    _parse_budget_range_from_text,
    _parse_cn_number,
    _parse_date_range_answer,
    _parse_date_range_from_text,
    _parse_destinations_answer,
    _parse_intercity_answer,
    _parse_interests_answer,
    _parse_local_transport_answer,
    _parse_pace_answer,
    _parse_travelers_answer,
    _parse_trip_days_answer,
)
from travel_agent.agents.structured import invoke_structured_output
from travel_agent.domain.enums import (
    AgentRole,
    AgentStatus,
    Capability,
    IntercityTransportPreference,
    LocalTransportPreference,
)
from travel_agent.domain.models import (
    BudgetRange,
    ClarificationAnswer,
    ClarificationQuestion,
    Constraints,
    DateRange,
    TravelRequest,
)
from travel_agent.domain.protocols import (
    AgentResult,
    FreshnessRequirement,
    ResearchTask,
)
from travel_agent.services.metrics import MetricsRecorder


class PlannerAgent(PlannerItineraryMixin):
    """Deterministic Planner with optional structured-LLM enrichment hooks."""

    def __init__(
        self,
        model: BaseChatModel | None = None,
        *,
        metrics: MetricsRecorder | None = None,
    ) -> None:
        self.model = model
        self.metrics = metrics
        self._extraction_cache: dict[str, ExtractedConstraints | None] = {}

    # ------------------------------------------------------------------
    # Clarification
    # ------------------------------------------------------------------
    def enrich_request(self, request: TravelRequest) -> TravelRequest:
        """Extract missing constraints from the raw user input.

        Deterministic regex parsing runs first and remains authoritative. When a
        chat model is injected it may fill any fields still missing (including
        interests and pace); model failures silently fall back to the regex
        result.
        """

        constraints = request.constraints
        extracted_fields: list[str] = []
        updates: dict[str, Any] = {}
        text = request.raw_input

        if not constraints.origin:
            match = _ORIGIN_RE.search(text)
            if match is not None:
                updates["origin"] = match.group(1).strip()
                extracted_fields.append("origin")
        if not constraints.destinations:
            match = _DESTINATION_RE.search(text)
            if match is not None:
                destination = match.group(1).strip()
                if destination:
                    updates["destinations"] = [destination]
                    extracted_fields.append("destinations")
        if constraints.date_range is None:
            parsed_range = _parse_date_range_from_text(text)
            if parsed_range is not None:
                updates["date_range"] = parsed_range
                extracted_fields.append("date_range")
        if constraints.travelers is None:
            match = _TRAVELERS_RE.search(text)
            if match is not None:
                updates["travelers"] = int(match.group(1))
                extracted_fields.append("travelers")
            else:
                cn_match = _CN_TRAVELERS_RE.search(text)
                if cn_match is not None:
                    updates["travelers"] = _CN_DIGITS[cn_match.group(1)]
                    extracted_fields.append("travelers")
        if constraints.budget_range is None:
            parsed_budget = _parse_budget_range_from_text(text)
            if parsed_budget is not None:
                updates["budget_range"] = parsed_budget
                extracted_fields.append("budget_range")
        if constraints.trip_days is None:
            days_match = _TRIP_DAYS_RE.search(text)
            if days_match is not None:
                parsed_days = _parse_cn_number(days_match.group(1))
                if parsed_days is not None and (
                    constraints.date_range is None
                    or constraints.date_range.days == parsed_days
                ):
                    updates["trip_days"] = parsed_days
                    extracted_fields.append("trip_days")
        if constraints.intercity_transport is None:
            parsed_intercity = _infer_intercity_from_text(text)
            if parsed_intercity is not None:
                updates["intercity_transport"] = parsed_intercity
                extracted_fields.append("intercity_transport")
        if constraints.local_transport is None:
            parsed_local = _infer_local_transport_from_text(text)
            if parsed_local is not None:
                updates["local_transport"] = parsed_local
                extracted_fields.append("local_transport")
        if constraints.pace is None:
            parsed_pace = _parse_pace_answer(text)
            if parsed_pace is not None:
                updates["pace"] = parsed_pace
                extracted_fields.append("pace")
        if not constraints.interests:
            interest_match = _INTERESTS_RE.search(text)
            if interest_match is not None:
                parsed_interests = _parse_interests_answer(interest_match.group(1))
                if parsed_interests:
                    updates["interests"] = parsed_interests
                    extracted_fields.append("interests")

        if self.model is not None:
            extracted = self._extract_constraints_with_model(text)
            if extracted is not None:
                model_updates = self._missing_fields_from_extraction(
                    constraints,
                    updates,
                    extracted,
                )
                updates.update(model_updates)
                extracted_fields.extend(
                    field for field in model_updates if field not in extracted_fields
                )

        if not updates:
            return request

        merged = {**constraints.model_dump(), **updates}
        new_constraints = Constraints.model_validate(merged)
        return request.model_copy(update={"constraints": new_constraints})

    def _extract_constraints_with_model(self, text: str) -> ExtractedConstraints | None:
        if self.model is None:
            return None
        if text in self._extraction_cache:
            return self._extraction_cache[text]
        prompt = (
            "从用户的中文或英文旅行请求中抽取结构化约束。只返回明确或高置信度信息，"
            "无法确定的字段留空，不要编造。字段包括 origin、destinations、date_range、"
            "travelers、trip_days、budget_range、intercity_transport"
            "（train/flight/car/bus/flexible）、local_transport"
            "（public_transit/walking/cycling/driving/flexible）、interests、"
            "pace（relaxed/balanced/packed）。\n"
            f"用户请求: {text}"
        )
        extracted, _ = invoke_structured_output(
            self.model,
            ExtractedConstraints,
            prompt,
            name="planner.extract_constraints",
            node="planner",
            metrics=self.metrics,
            metadata={"raw_input_length": len(text)},
        )
        self._extraction_cache[text] = extracted
        return extracted

    @staticmethod
    def _missing_fields_from_extraction(
        constraints: Constraints,
        deterministic_updates: dict[str, Any],
        extracted: ExtractedConstraints,
    ) -> dict[str, Any]:
        missing: dict[str, Any] = {}
        if (
            not constraints.origin
            and "origin" not in deterministic_updates
            and extracted.origin
        ):
            origin = extracted.origin.strip()
            if origin:
                missing["origin"] = origin
        if (
            not constraints.destinations
            and "destinations" not in deterministic_updates
            and extracted.destinations
        ):
            destinations = [
                item.strip() for item in extracted.destinations if item and item.strip()
            ]
            if destinations:
                missing["destinations"] = list(dict.fromkeys(destinations))
        if (
            constraints.date_range is None
            and "date_range" not in deterministic_updates
            and extracted.date_range is not None
        ):
            missing["date_range"] = extracted.date_range
        if (
            constraints.travelers is None
            and "travelers" not in deterministic_updates
            and extracted.travelers is not None
        ):
            missing["travelers"] = extracted.travelers
        if (
            constraints.trip_days is None
            and "trip_days" not in deterministic_updates
            and extracted.trip_days is not None
            and (
                constraints.date_range is None
                or constraints.date_range.days == extracted.trip_days
            )
        ):
            missing["trip_days"] = extracted.trip_days
        if (
            constraints.budget_range is None
            and "budget_range" not in deterministic_updates
            and extracted.budget_range is not None
        ):
            missing["budget_range"] = extracted.budget_range
        if (
            constraints.intercity_transport is None
            and "intercity_transport" not in deterministic_updates
            and extracted.intercity_transport is not None
        ):
            missing["intercity_transport"] = extracted.intercity_transport
        if (
            constraints.local_transport is None
            and "local_transport" not in deterministic_updates
            and extracted.local_transport is not None
        ):
            missing["local_transport"] = extracted.local_transport
        if (
            not constraints.interests
            and "interests" not in deterministic_updates
            and extracted.interests
        ):
            interests = [
                item.strip() for item in extracted.interests if item and item.strip()
            ]
            if interests:
                missing["interests"] = list(dict.fromkeys(interests))
        if (
            "pace" not in deterministic_updates
            and constraints.pace is None
            and extracted.pace is not None
        ):
            missing["pace"] = extracted.pace
        return missing

    def clarify(self, request: TravelRequest) -> AgentResult:
        """Return a structured clarification request when constraints are missing."""

        request = self.enrich_request(request)
        constraints = request.constraints
        answered_fields = {
            answer.field for answer in request.clarification_answers
        }
        questions: list[ClarificationQuestion] = []
        if not constraints.origin:
            questions.append(
                ClarificationQuestion(
                    question_id="q-origin",
                    field="origin",
                    prompt="请告诉我出发城市（例如：上海）",
                )
            )
        if not constraints.destinations:
            questions.append(
                ClarificationQuestion(
                    question_id="q-destinations",
                    field="destinations",
                    prompt="请告诉我目的地城市（例如：杭州）",
                )
            )
        if constraints.date_range is None:
            questions.append(
                ClarificationQuestion(
                    question_id="q-date_range",
                    field="date_range",
                    prompt="请告诉我出行日期范围（例如：2026-12-20 至 2026-12-24）",
                )
            )
        if constraints.travelers is None:
            questions.append(
                ClarificationQuestion(
                    question_id="q-travelers",
                    field="travelers",
                    prompt="请告诉我出行人数（例如：2）",
                )
            )
        if (
            constraints.budget_range is None
            and "budget_range" not in answered_fields
        ):
            questions.append(
                ClarificationQuestion(
                    question_id="q-budget_range",
                    field="budget_range",
                    prompt="请告诉我整体预算范围（例如：5000，或回复“跳过”使用默认预算）",
                    options=["5000", "跳过"],
                )
            )
        if (
            constraints.intercity_transport is None
            and "intercity_transport" not in answered_fields
        ):
            questions.append(
                ClarificationQuestion(
                    question_id="q-intercity_transport",
                    field="intercity_transport",
                    prompt="城际交通偏好？（火车/飞机/汽车/大巴/都可以）",
                    options=["train", "flight", "car", "bus", "flexible"],
                )
            )
        if (
            constraints.local_transport is None
            and "local_transport" not in answered_fields
        ):
            questions.append(
                ClarificationQuestion(
                    question_id="q-local_transport",
                    field="local_transport",
                    prompt="市内交通偏好？（公共交通/步行/骑行/自驾/都可以）",
                    options=[
                        "public_transit",
                        "walking",
                        "cycling",
                        "driving",
                        "flexible",
                    ],
                )
            )
        if (
            constraints.trip_days is None
            and constraints.date_range is None
            and "trip_days" not in answered_fields
        ):
            questions.append(
                ClarificationQuestion(
                    question_id="q-trip_days",
                    field="trip_days",
                    prompt="计划出行几天？（例如：3天，或回复“跳过”使用默认天数）",
                    options=["3天", "跳过"],
                )
            )
        if constraints.pace is None and "pace" not in answered_fields:
            questions.append(
                ClarificationQuestion(
                    question_id="q-pace",
                    field="pace",
                    prompt="游玩节奏偏好？（轻松/适中/紧凑，或回复“跳过”使用默认节奏）",
                    options=["relaxed", "balanced", "packed", "跳过"],
                )
            )
        if not constraints.interests and "interests" not in answered_fields:
            questions.append(
                ClarificationQuestion(
                    question_id="q-interests",
                    field="interests",
                    prompt="兴趣偏好？（例如：美食、博物馆、自然风光，或回复“跳过”）",
                    options=["美食", "博物馆", "自然风光", "跳过"],
                )
            )
        if questions:
            return AgentResult(
                agent=AgentRole.PLANNER,
                status=AgentStatus.NEEDS_INPUT,
                clarification_questions=questions,
                next_node="clarify",
            )
        return AgentResult(
            agent=AgentRole.PLANNER,
            status=AgentStatus.SUCCESS,
            next_node="research",
        )

    def apply_clarification_answers(
        self,
        request: TravelRequest,
        payload: object,
        questions: list[ClarificationQuestion] | None = None,
    ) -> TravelRequest:
        """Apply a resumed clarification payload to the request constraints."""

        question_list = questions or []
        by_id = {question.question_id: question for question in question_list}
        by_field = {question.field: question for question in question_list}
        field_answers: dict[str, Any] = {}

        def _ingest(item: object) -> None:
            if isinstance(item, dict):
                if "answers" in item and isinstance(item["answers"], (dict, list)):
                    _ingest(item["answers"])
                    return
                field_value = item.get("field")
                answer_value = item.get("answer")
                question_id = item.get("question_id")
                if isinstance(field_value, str):
                    field_answers[field_value] = answer_value
                    return
                if isinstance(question_id, str):
                    question = by_id.get(question_id)
                    field_name = question.field if question is not None else question_id
                    field_answers[field_name] = answer_value
                    return
                for key, value in item.items():
                    if key in by_field:
                        field_answers[key] = value
                    elif key in by_id:
                        field_answers[by_id[key].field] = value
                    else:
                        field_answers[str(key)] = value
                return
            if isinstance(item, list):
                for entry in item:
                    if isinstance(entry, str):
                        continue
                    _ingest(entry)

        if isinstance(payload, list):
            for index, entry in enumerate(payload):
                if isinstance(entry, str) and index < len(question_list):
                    field_answers[question_list[index].field] = entry
                else:
                    _ingest(entry)
        else:
            _ingest(payload)

        constraints_updates: dict[str, Any] = {}
        answers: list[ClarificationAnswer] = list(request.clarification_answers)
        default_assumptions: list[str] = list(request.default_assumptions)
        skipped_fields: set[str] = set()
        constraints = request.constraints

        for field_name, raw_value in field_answers.items():
            question = by_field.get(field_name) or by_id.get(field_name)
            resolved_field = question.field if question is not None else field_name
            question_id = (
                question.question_id
                if question is not None
                else f"q-{resolved_field}"
            )
            if (
                resolved_field in _OPTIONAL_CLARIFICATION_FIELDS
                and _is_skip_answer(raw_value)
            ):
                default_result = _default_optional_value(resolved_field, constraints)
                if default_result is None:
                    continue
                default_value, assumption = default_result
                constraints_updates[resolved_field] = default_value
                skipped_fields.add(resolved_field)
                if assumption and assumption not in default_assumptions:
                    default_assumptions.append(assumption)
                skip_text = (
                    str(raw_value).strip()
                    if isinstance(raw_value, str) and raw_value.strip()
                    else "跳过"
                )
                answers.append(
                    ClarificationAnswer(
                        question_id=question_id,
                        field=resolved_field,
                        answer=skip_text,
                    )
                )
                continue
            if raw_value is None:
                continue
            normalized: Any
            if resolved_field == "origin":
                normalized = str(raw_value).strip()
                if not normalized:
                    continue
            elif resolved_field == "destinations":
                normalized = _parse_destinations_answer(raw_value)
                if not normalized:
                    continue
            elif resolved_field == "date_range":
                normalized = _parse_date_range_answer(raw_value)
                if normalized is None:
                    continue
            elif resolved_field == "travelers":
                normalized = _parse_travelers_answer(raw_value)
                if normalized is None:
                    continue
            elif resolved_field == "trip_days":
                normalized = _parse_trip_days_answer(raw_value)
                if normalized is None:
                    continue
            elif resolved_field == "budget_range":
                normalized = _parse_budget_answer(raw_value)
                if normalized is None:
                    continue
            elif resolved_field == "intercity_transport":
                normalized = _parse_intercity_answer(raw_value)
                if normalized is None:
                    continue
            elif resolved_field == "local_transport":
                normalized = _parse_local_transport_answer(raw_value)
                if normalized is None:
                    continue
            elif resolved_field == "interests":
                normalized = _parse_interests_answer(raw_value)
                if not normalized:
                    continue
            elif resolved_field == "pace":
                normalized = _parse_pace_answer(raw_value)
                if normalized is None:
                    continue
            else:
                normalized = str(raw_value).strip()
                if not normalized:
                    continue
            constraints_updates[resolved_field] = normalized
            if isinstance(normalized, list):
                answer_text = ",".join(normalized)
            elif isinstance(normalized, DateRange):
                answer_text = (
                    f"{normalized.start_date.isoformat()}..{normalized.end_date.isoformat()}"
                )
            elif isinstance(normalized, BudgetRange):
                answer_text = (
                    f"{normalized.currency}:{normalized.min_amount}-{normalized.max_amount}"
                )
            else:
                answer_text = str(normalized)
            answers.append(
                ClarificationAnswer(
                    question_id=question_id,
                    field=resolved_field,
                    answer=answer_text,
                )
            )

        if "trip_days" in skipped_fields:
            date_range_update = constraints_updates.get(
                "date_range",
                constraints.date_range,
            )
            if isinstance(date_range_update, DateRange):
                constraints_updates["trip_days"] = date_range_update.days
                days_assumption = f"未明确出行天数，默认按 {date_range_update.days} 天规划。"
                default_assumptions = [
                    assumption
                    for assumption in default_assumptions
                    if not assumption.startswith("未明确出行天数")
                ]
                if days_assumption not in default_assumptions:
                    default_assumptions.append(days_assumption)

        if (
            not constraints_updates
            and len(answers) == len(request.clarification_answers)
            and len(default_assumptions) == len(request.default_assumptions)
        ):
            return request
        merged_constraints = {**constraints.model_dump(), **constraints_updates}
        try:
            new_constraints = Constraints.model_validate(merged_constraints)
        except Exception:
            return request.model_copy(
                update={
                    "clarification_answers": answers,
                    "default_assumptions": default_assumptions,
                }
            )
        return request.model_copy(
            update={
                "constraints": new_constraints,
                "clarification_answers": answers,
                "default_assumptions": default_assumptions,
            }
        )

    # ------------------------------------------------------------------
    # Query planning
    # ------------------------------------------------------------------
    def plan_research(self, request: TravelRequest) -> AgentResult:
        """Build the structured ResearchTask for the current request."""

        request = self.enrich_request(request)
        constraints = request.constraints
        if not constraints.is_complete or constraints.date_range is None:
            return AgentResult(
                agent=AgentRole.PLANNER,
                status=AgentStatus.NEEDS_INPUT,
                clarification_questions=self.clarify(request).clarification_questions,
                next_node="clarify",
            )

        capabilities: list[Capability] = []
        if constraints.origin and constraints.origin not in constraints.destinations:
            capabilities.append(Capability.TRAIN)
        capabilities.append(Capability.POI)
        capabilities.append(Capability.WEATHER)
        if constraints.date_range.nights > 0:
            capabilities.append(Capability.HOTEL)
        if constraints.interests:
            capabilities.append(Capability.WEB)
        capabilities.append(Capability.ROUTE)
        capabilities.append(Capability.TICKET)

        freshness = [
            FreshnessRequirement(capability=Capability.TRAIN, max_age_seconds=900),
            FreshnessRequirement(capability=Capability.ROUTE, max_age_seconds=600),
            FreshnessRequirement(capability=Capability.TICKET, max_age_seconds=600),
            FreshnessRequirement(capability=Capability.POI, max_age_seconds=86400),
            FreshnessRequirement(capability=Capability.WEATHER, max_age_seconds=3600),
            FreshnessRequirement(capability=Capability.HOTEL, max_age_seconds=3600),
            FreshnessRequirement(capability=Capability.WEB, max_age_seconds=86400),
        ]
        task = ResearchTask(
            destinations=list(constraints.destinations),
            date_range=constraints.date_range,
            origin=constraints.origin or "",
            travelers=constraints.travelers or 1,
            budget_range=constraints.budget_range,
            intercity_transport=constraints.intercity_transport
            or IntercityTransportPreference.FLEXIBLE,
            local_transport=constraints.local_transport
            or LocalTransportPreference.FLEXIBLE,
            interests=list(constraints.interests),
            required_capabilities=capabilities,
            tool_budget=max(16, len(constraints.destinations) * 6 + 6),
            freshness_requirements=[
                item for item in freshness if item.capability in capabilities
            ],
        )
        return AgentResult(
            agent=AgentRole.PLANNER,
            status=AgentStatus.SUCCESS,
            research_task=task,
            next_node="research",
        )


__all__ = [
    "ExtractedConstraints",
    "PlannerAgent",
    "PlannerPrivateState",
    "build_save_itinerary_params",
    "compute_itinerary_content_hash",
    "trip_id_for_request",
]
