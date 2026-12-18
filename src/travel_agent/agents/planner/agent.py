"""PlannerAgent core: clarification, constraint enrichment and answer application."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel

from travel_agent.agents.planner.extraction import PlannerExtractionMixin
from travel_agent.agents.planner.itinerary import PlannerItineraryMixin
from travel_agent.agents.planner.parsing import (
    _CN_DIGITS,
    _CN_TRAVELERS_RE,
    _DEFAULT_TRIP_DAYS,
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
    _parse_single_date_answer,
    _parse_travelers_answer,
    _parse_trip_days_answer,
)
from travel_agent.agents.planner.research_plan import PlannerResearchPlanMixin
from travel_agent.domain.enums import AgentRole, AgentStatus
from travel_agent.domain.models import (
    BudgetRange,
    ClarificationAnswer,
    ClarificationQuestion,
    Constraints,
    DateRange,
    TravelRequest,
)
from travel_agent.domain.protocols import AgentResult
from travel_agent.prompts import CLARIFICATION_PROMPTS
from travel_agent.services.metrics import MetricsRecorder


class PlannerAgent(
    PlannerExtractionMixin,
    PlannerResearchPlanMixin,
    PlannerItineraryMixin,
):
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
                    constraints.date_range is None or constraints.date_range.days == parsed_days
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

        resolved_days = updates.get("trip_days", constraints.trip_days)
        if (
            constraints.date_range is None
            and "date_range" not in updates
            and isinstance(resolved_days, int)
            and resolved_days >= 1
        ):
            departure = _parse_single_date_answer(text)
            if departure is not None:
                updates["date_range"] = DateRange(
                    start_date=departure,
                    end_date=departure + timedelta(days=resolved_days - 1),
                )
                extracted_fields.append("date_range")

        if not updates:
            return request

        merged = {**constraints.model_dump(), **updates}
        new_constraints = Constraints.model_validate(merged)
        return request.model_copy(update={"constraints": new_constraints})

    def clarify(self, request: TravelRequest) -> AgentResult:
        """Return a structured clarification request when constraints are missing."""

        request = self.enrich_request(request)
        if request.clarification_answers:
            # Older runs could store answers while dropping the matching
            # constraints. Re-apply them (last answer wins) so they are not
            # asked again.
            request = self.apply_clarification_answers(
                request,
                [answer.model_dump(mode="json") for answer in request.clarification_answers],
            )
        constraints = request.constraints

        destination_text = "、".join(constraints.destinations)

        def _question(field: str) -> ClarificationQuestion:
            definition = CLARIFICATION_PROMPTS[field]
            prompt = definition.prompt
            if field == "origin" and destination_text:
                prompt = f"从哪个城市出发去{destination_text}？（请填写出发城市，例如：上海）"
            elif field == "destinations" and constraints.origin:
                prompt = (
                    f"从{constraints.origin}出发，目的地想去哪里？请填写目的地城市（例如：杭州）"
                )
            elif field == "date_range":
                if destination_text and constraints.trip_days:
                    prompt = (
                        f"去{destination_text}玩{constraints.trip_days}天，"
                        "计划哪天出发？请选择出发日期（返程日期按旅游天数自动计算）"
                    )
                elif constraints.trip_days:
                    prompt = (
                        f"计划玩{constraints.trip_days}天，请选择出发日期"
                        "（返程日期按旅游天数自动计算）"
                    )
                elif destination_text:
                    prompt = (
                        f"去{destination_text}计划哪天出发？请选择出发日期（返程按旅游天数计算）"
                    )
            elif field == "trip_days" and destination_text:
                prompt = f"去{destination_text}计划旅游几天？请填写旅游天数（例如：3天）"
            elif field == "travelers" and destination_text:
                prompt = f"去{destination_text}一共几个人出行？请填写出行人数（例如：2）"
            return ClarificationQuestion(
                question_id=definition.question_id,
                field=definition.field,
                prompt=prompt,
                options=list(definition.options),
            )

        questions: list[ClarificationQuestion] = []
        if not constraints.origin:
            questions.append(_question("origin"))
        if not constraints.destinations:
            questions.append(_question("destinations"))
        if constraints.date_range is None:
            questions.append(_question("date_range"))
            if constraints.trip_days is None:
                questions.append(_question("trip_days"))
        if constraints.travelers is None:
            questions.append(_question("travelers"))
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

    def apply_default_assumptions(self, request: TravelRequest) -> TravelRequest:
        """Fill unmentioned optional constraints with documented defaults."""

        constraints = request.constraints
        updates: dict[str, Any] = {}
        assumptions = list(request.default_assumptions)
        if constraints.budget_range is None:
            default = _default_optional_value("budget_range", constraints)
            if default is not None:
                updates["budget_range"], assumption = default
                if assumption not in assumptions:
                    assumptions.append(assumption)
        if constraints.intercity_transport is None:
            default = _default_optional_value("intercity_transport", constraints)
            if default is not None:
                updates["intercity_transport"], assumption = default
                if assumption not in assumptions:
                    assumptions.append(assumption)
        if constraints.local_transport is None:
            default = _default_optional_value("local_transport", constraints)
            if default is not None:
                updates["local_transport"], assumption = default
                if assumption not in assumptions:
                    assumptions.append(assumption)
        if constraints.trip_days is None:
            default = _default_optional_value("trip_days", constraints)
            if default is not None:
                updates["trip_days"], assumption = default
                if assumption not in assumptions:
                    assumptions.append(assumption)
        elif (
            constraints.date_range is not None
            and constraints.trip_days != constraints.date_range.days
        ):
            updates["trip_days"] = constraints.date_range.days
        if constraints.pace is None:
            default = _default_optional_value("pace", constraints)
            if default is not None:
                updates["pace"], assumption = default
                if assumption not in assumptions:
                    assumptions.append(assumption)
        if not constraints.interests:
            default = _default_optional_value("interests", constraints)
            if default is not None:
                updates["interests"], assumption = default
                if assumption not in assumptions:
                    assumptions.append(assumption)
        if not updates and len(assumptions) == len(request.default_assumptions):
            return request
        merged = {**constraints.model_dump(), **updates}
        new_constraints = Constraints.model_validate(merged)
        return request.model_copy(
            update={
                "constraints": new_constraints,
                "default_assumptions": assumptions,
            }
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
        answer_keys = {(answer.question_id, answer.field, answer.answer) for answer in answers}

        def _record_answer(entry: ClarificationAnswer) -> None:
            key = (entry.question_id, entry.field, entry.answer)
            if key in answer_keys:
                return
            answer_keys.add(key)
            answers.append(entry)

        default_assumptions: list[str] = list(request.default_assumptions)
        skipped_fields: set[str] = set()
        constraints = request.constraints
        departure_date: date | None = None
        departure_question_id = "q-date_range"

        for field_name, raw_value in field_answers.items():
            question = by_field.get(field_name) or by_id.get(field_name)
            resolved_field = question.field if question is not None else field_name
            question_id = question.question_id if question is not None else f"q-{resolved_field}"
            if resolved_field in _OPTIONAL_CLARIFICATION_FIELDS and _is_skip_answer(raw_value):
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
                _record_answer(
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
                    single_date = _parse_single_date_answer(raw_value)
                    if single_date is None:
                        continue
                    departure_date = single_date
                    departure_question_id = question_id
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
            _record_answer(
                ClarificationAnswer(
                    question_id=question_id,
                    field=resolved_field,
                    answer=answer_text,
                )
            )

        if departure_date is not None:
            resolved_days = constraints_updates.get("trip_days", constraints.trip_days)
            if not isinstance(resolved_days, int) or resolved_days < 1:
                resolved_days = _DEFAULT_TRIP_DAYS
                constraints_updates["trip_days"] = resolved_days
                days_assumption = f"未明确出行天数，默认按 {resolved_days} 天规划。"
                if days_assumption not in default_assumptions:
                    default_assumptions.append(days_assumption)
            derived_range = DateRange(
                start_date=departure_date,
                end_date=departure_date + timedelta(days=resolved_days - 1),
            )
            constraints_updates["date_range"] = derived_range
            _record_answer(
                ClarificationAnswer(
                    question_id=departure_question_id,
                    field="date_range",
                    answer=(
                        f"{derived_range.start_date.isoformat()}.."
                        f"{derived_range.end_date.isoformat()}"
                    ),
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

        resolved_date_range = constraints_updates.get("date_range", constraints.date_range)
        resolved_trip_days = constraints_updates.get("trip_days", constraints.trip_days)
        if (
            isinstance(resolved_date_range, DateRange)
            and resolved_trip_days is not None
            and resolved_trip_days != resolved_date_range.days
        ):
            constraints_updates["trip_days"] = resolved_date_range.days
            mismatch_assumption = (
                f"出行天数 {resolved_trip_days} 天与日期范围 "
                f"{resolved_date_range.start_date.isoformat()} 至 "
                f"{resolved_date_range.end_date.isoformat()} 的 "
                f"{resolved_date_range.days} 天不一致，"
                f"已按日期范围 {resolved_date_range.days} 天规划。"
            )
            if mismatch_assumption not in default_assumptions:
                default_assumptions.append(mismatch_assumption)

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
            # Keep every answer that can be applied on its own instead of
            # discarding all updates because one field conflicts.
            new_constraints = constraints
            for field_name, value in constraints_updates.items():
                try:
                    trial = Constraints.model_validate(
                        {**new_constraints.model_dump(), field_name: value}
                    )
                except Exception:
                    continue
                new_constraints = trial
        return request.model_copy(
            update={
                "constraints": new_constraints,
                "clarification_answers": answers,
                "default_assumptions": default_assumptions,
            }
        )
