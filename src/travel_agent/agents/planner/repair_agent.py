"""Bounded ReAct repair agent for validation failures and user feedback."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel

from travel_agent.agents.planner.repair_models import (
    RepairOutcome,
    RepairProposal,
)
from travel_agent.agents.planner.repair_ops import apply_repair_proposal
from travel_agent.agents.react.loop import BoundedToolLoop, format_tools_for_prompt
from travel_agent.agents.react.models import (
    ReactLoopState,
    ReactPolicy,
    ReactStep,
)
from travel_agent.agents.research.models import _PlannedCall
from travel_agent.agents.research.normalization import _adapt_params, normalize_result
from travel_agent.agents.structured import invoke_structured_output
from travel_agent.core.hashing import canonical_json
from travel_agent.domain.enums import CandidateType, Capability, ItineraryItemType
from travel_agent.domain.models import (
    ApprovalState,
    Candidate,
    Evidence,
    Itinerary,
    TravelRequest,
    ValidationReport,
)
from travel_agent.domain.protocols import ResearchTask
from travel_agent.domain.state import (
    merge_by_evidence_id,
    merge_by_provider_external_id,
)
from travel_agent.prompts import (
    PLANNER_REPAIR_PROPOSAL,
    REPAIR_FACT_REACT,
)
from travel_agent.services.metrics import MetricsRecorder
from travel_agent.tools.base import SideEffectLevel, ToolContext
from travel_agent.tools.gateway import ToolGateway


def _summarize_candidates(
    candidates: Sequence[Candidate],
    *,
    limit: int = 200,
) -> str:
    """Serialize candidate references and facts for the proposal prompt."""

    lines: list[str] = []
    for candidate in candidates[:limit]:
        price = "待确认" if candidate.price is None else f"{candidate.price:g}"
        address = candidate.data.get("address")
        extra = f" | 地址={address}" if isinstance(address, str) and address.strip() else ""
        lines.append(
            f"{candidate.provider}:{candidate.external_id} | {candidate.category.value} | "
            f"{candidate.name} | 价格={price}{extra}"
        )
    if len(candidates) > limit:
        lines.append(f"... 其余 {len(candidates) - limit} 个候选省略")
    return "\n".join(lines) or "无"


def _weather_evidence_detail(item: Evidence) -> str:
    """Format concise forecast dates and conditions for weather evidence."""

    data = item.data
    date_text = (
        data.get("date")
        or data.get("forecast_date")
        or data.get("start_date")
        or ""
    )
    day_weather = (
        data.get("dayweather")
        or data.get("day_weather")
        or data.get("weather")
        or data.get("condition")
        or ""
    )
    night_weather = data.get("nightweather") or data.get("night_weather") or ""
    day_text = str(day_weather).strip()
    night_text = str(night_weather).strip()
    if day_text and night_text and night_text != day_text:
        description = f"{day_text}/{night_text}"
    else:
        description = day_text or night_text
    return " ".join(part for part in (str(date_text).strip(), description) if part)


def _summarize_evidence(evidence: Sequence[Evidence], *, limit: int = 60) -> str:
    """Serialize evidence ids and titles, prioritizing weather forecasts."""

    weather_items = [
        item for item in evidence if item.capability is Capability.WEATHER
    ][:12]
    weather_ids = {item.evidence_id for item in weather_items}
    other_items = [
        item
        for item in evidence
        if not (
            item.capability is Capability.WEATHER
            and item.evidence_id in weather_ids
        )
    ]
    selected = [*weather_items, *other_items[: max(0, limit - len(weather_items))]]
    lines: list[str] = []
    for item in selected:
        title = item.title or ""
        if item.capability is Capability.WEATHER:
            detail = _weather_evidence_detail(item)
            lines.append(
                f"{item.evidence_id} | {item.capability.value} | {title} | {detail}"
            )
        else:
            lines.append(f"{item.evidence_id} | {item.capability.value} | {title}")
    remaining = len(evidence) - len(selected)
    if remaining > 0:
        lines.append(f"... 其余 {remaining} 条证据省略")
    return "\n".join(lines) or "无"


def _summarize_steps(steps: Sequence[ReactStep]) -> str:
    """Serialize recent fact-finding steps for the next loop decision."""

    if not steps:
        return "尚无工具调用"
    payload = [
        {
            "step": step.index,
            "action": step.action,
            "tool": step.tool_name,
            "success": step.success,
            "error": step.error,
            "observation": step.observation,
            "reason": step.reason,
        }
        for step in steps[-4:]
    ]
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _repair_gaps(
    validation: ValidationReport | None,
    approval: ApprovalState | None,
    feedback: str | None,
) -> list[str]:
    """Collect validation and feedback items that drive repair fact-finding."""

    gaps: list[str] = []
    if validation is not None:
        for issue in validation.hard_errors[:12]:
            hint = f"；建议: {issue.suggested_fix}" if issue.suggested_fix else ""
            item = f"（item_id={issue.item_id}）" if issue.item_id else ""
            gaps.append(f"[{issue.code}] {issue.message}{item}{hint}")
        for gap in validation.evidence_gaps[:8]:
            gaps.append(f"[gap:{gap.code}] {gap.description}")
        for warning in validation.warnings[:6]:
            if warning.message not in gaps:
                gaps.append(f"[warning:{warning.code}] {warning.message}")
    effective_feedback = feedback or (approval.feedback if approval is not None else None)
    if effective_feedback:
        gaps.append(f"用户反馈: {effective_feedback}")
    return list(dict.fromkeys(gaps))


def _repair_context_text(
    validation: ValidationReport | None,
    feedback: str | None,
) -> tuple[str, set[str]]:
    """Collect issue text and codes used for deterministic pre-query decisions."""

    parts: list[str] = []
    codes: set[str] = set()
    if validation is not None:
        for issue in [*validation.hard_errors, *validation.warnings]:
            codes.add(issue.code)
            parts.extend(
                [issue.code, issue.message, issue.suggested_fix or ""]
            )
        for gap in validation.evidence_gaps:
            codes.add(gap.code)
            parts.extend(
                [gap.code, gap.description, gap.suggested_action or ""]
            )
    if feedback:
        parts.append(feedback)
    return " ".join(parts).casefold(), codes


class RepairAgent:
    """Use read-only ReAct fact-finding plus deterministic repairs."""

    def __init__(
        self,
        *,
        gateway: ToolGateway,
        model: BaseChatModel,
        metrics: MetricsRecorder | None = None,
        policy: ReactPolicy | None = None,
    ) -> None:
        self.gateway = gateway
        self.model = model
        self.metrics = metrics
        self.policy = policy

    def _react_normalizer(
        self,
        capability: Capability,
        tool_name: str,
        params: dict[str, Any],
        data: Any,
        cache_hit: bool,
        query_text: str,
    ) -> tuple[list[Evidence], list[Candidate], list[str]]:
        """Normalize a repair loop tool result using the research normalizer."""

        call = _PlannedCall(capability=capability, tool_name=tool_name, params=params)
        return normalize_result(call, data, cache_hit, query_text)

    def _fact_prompt_builder(
        self,
        *,
        previous: Itinerary,
        evidence: Sequence[Evidence],
        candidates: Sequence[Candidate],
    ) -> Callable[[ReactLoopState], str]:
        """Build a prompt callable for repair fact-finding iterations."""

        def _build(state: ReactLoopState) -> str:
            return REPAIR_FACT_REACT.render(
                goal=state.goal,
                itinerary=previous.model_dump_json(),
                gaps=json.dumps(state.gaps, ensure_ascii=False),
                candidates=_summarize_candidates(
                    [*state.candidates, *candidates],
                    limit=40,
                ),
                evidence=_summarize_evidence(
                    [*state.evidence, *evidence],
                    limit=30,
                ),
                observations=_summarize_steps(state.steps),
                tools=format_tools_for_prompt(state.available_tools),
                remaining_steps=state.remaining_steps,
                remaining_tool_calls=state.remaining_tool_calls,
            )

        return _build

    def _pre_query_specs(
        self,
        *,
        request: TravelRequest,
        task: ResearchTask,
        previous: Itinerary,
        validation: ValidationReport | None,
        feedback: str | None,
        candidates: Sequence[Candidate],
    ) -> list[tuple[Capability, dict[str, Any]]]:
        """Choose deterministic read-only queries for common validation gaps."""

        text, codes = _repair_context_text(validation, feedback)
        date_range = (
            request.constraints.date_range
            or task.date_range
            or previous.date_range
        )
        destinations = list(
            dict.fromkeys(
                [
                    *request.constraints.destinations,
                    *task.destinations,
                    *previous.destinations,
                ]
            )
        )
        city = destinations[0] if destinations else None
        if city is None:
            return []
        travelers = request.constraints.travelers or task.travelers or 1
        has_hotel_item = any(
            item.kind is ItineraryItemType.HOTEL
            for day in previous.days
            for item in day.items
        )
        has_hotel_candidate = any(
            candidate.category is CandidateType.HOTEL
            for candidate in candidates
        )
        queries: list[tuple[Capability, dict[str, Any]]] = []
        wants_hotel = (
            date_range is not None
            and date_range.nights > 0
            and (
                not has_hotel_item
                or not has_hotel_candidate
                or "住宿" in text
                or "酒店" in text
                or any(
                    code.startswith(("semantic_missing_accommodation", "hotel"))
                    or "accommodation" in code
                    for code in codes
                )
            )
        )
        if wants_hotel and date_range is not None:
            queries.append(
                (
                    Capability.HOTEL,
                    {
                        "city": city,
                        "check_in": date_range.start_date.isoformat(),
                        "check_out": date_range.end_date.isoformat(),
                        "guests": travelers,
                    },
                )
            )
        wants_indoor = any(
            keyword in text
            for keyword in (
                "雨",
                "户外",
                "室内",
                "weather",
                "rain",
                "outdoor",
                "backup",
                "攻略",
            )
        ) or any(
            "weather" in code or "outdoor" in code or "rain" in code
            for code in codes
        )
        if wants_indoor:
            queries.append(
                (
                    Capability.POI,
                    {"city": city, "keyword": "博物馆"},
                )
            )
        return queries

    async def _pre_query_facts(
        self,
        *,
        request: TravelRequest,
        task: ResearchTask,
        previous: Itinerary,
        validation: ValidationReport | None,
        feedback: str | None,
        evidence: Sequence[Evidence],
        candidates: Sequence[Candidate],
        context: ToolContext,
    ) -> tuple[list[Evidence], list[Candidate], list[str]]:
        """Run deterministic category-targeted queries before the ReAct loop."""

        if self.policy is None:
            return [], [], []
        queries = self._pre_query_specs(
            request=request,
            task=task,
            previous=previous,
            validation=validation,
            feedback=feedback,
            candidates=candidates,
        )
        if not queries:
            return [], [], []
        evidence_by_id = {item.evidence_id: item for item in evidence}
        candidate_by_key = {item.key: item for item in candidates}
        new_evidence: list[Evidence] = []
        new_candidates: list[Candidate] = []
        warnings: list[str] = []
        max_queries = min(2, self.policy.max_tool_calls)
        for capability, desired in queries[:max_queries]:
            allowed = self.policy.allowed_capabilities
            if allowed and capability not in allowed:
                continue
            registered = self.gateway.registry.find_by_capability(capability)
            if not registered:
                continue
            tool = registered[0]
            if tool.spec.side_effect is not SideEffectLevel.READ:
                continue
            params = _adapt_params(tool.spec, desired)
            result = await self.gateway.execute(tool.spec.name, params, context)
            if not result.success:
                error = result.error
                code = error.code if error is not None else "unknown_error"
                message = error.message if error is not None else "工具调用失败"
                warnings.append(f"定向补查 {tool.spec.name} 失败 [{code}]: {message}")
                continue
            try:
                evidence_items, candidate_items, result_warnings = self._react_normalizer(
                    capability,
                    tool.spec.name,
                    params,
                    result.data,
                    result.cache_hit,
                    canonical_json(params),
                )
            except Exception as exc:  # noqa: BLE001 - pre-query must fall back safely
                warnings.append(f"定向补查 {tool.spec.name} 归一化失败: {exc}")
                continue
            warnings.extend(result_warnings)
            for item in evidence_items:
                if item.evidence_id in evidence_by_id:
                    continue
                evidence_by_id[item.evidence_id] = item
                new_evidence.append(item)
            for candidate in candidate_items:
                if candidate.key in candidate_by_key:
                    continue
                candidate_by_key[candidate.key] = candidate
                new_candidates.append(candidate)
        return new_evidence, new_candidates, list(dict.fromkeys(warnings))

    async def repair(
        self,
        *,
        request: TravelRequest,
        task: ResearchTask,
        previous: Itinerary,
        validation: ValidationReport | None,
        approval: ApprovalState | None,
        evidence: Sequence[Evidence],
        candidates: Sequence[Candidate],
        next_revision: int,
        feedback: str | None = None,
    ) -> RepairOutcome | None:
        """Run bounded fact-finding and apply a validated repair proposal."""

        if self.policy is None or not self.policy.enabled:
            return None
        gaps = _repair_gaps(validation, approval, feedback)
        if not gaps:
            return None
        context = ToolContext(
            trip_id=previous.trip_id,
            node="repair",
            caller="planner",
            scopes=["travel:read"],
            metadata={"revision": next_revision},
        )
        original_evidence_ids = {item.evidence_id for item in evidence}
        original_candidate_keys = {item.key for item in candidates}
        effective_feedback = feedback or (
            approval.feedback if approval is not None else None
        )
        pre_evidence, pre_candidates, pre_warnings = await self._pre_query_facts(
            request=request,
            task=task,
            previous=previous,
            validation=validation,
            feedback=effective_feedback,
            evidence=evidence,
            candidates=candidates,
            context=context,
        )
        working_evidence = merge_by_evidence_id(list(evidence), pre_evidence)
        working_candidates = merge_by_provider_external_id(
            list(candidates),
            pre_candidates,
        )
        loop = BoundedToolLoop(
            gateway=self.gateway,
            policy=self.policy,
            model=self.model,
            normalizer=self._react_normalizer,
            metrics=self.metrics,
            node="repair",
            metadata={"trip_id": previous.trip_id, "revision": next_revision},
        )
        loop_outcome = await loop.run(
            goal=(
                "针对校验问题和用户反馈补查开放时间、天气、交通、周边候选等事实，"
                f"为定向修复提供依据。用户请求：{request.raw_input}"
            ),
            gaps=gaps,
            build_prompt=self._fact_prompt_builder(
                previous=previous,
                evidence=[*pre_evidence, *list(evidence)],
                candidates=[*pre_candidates, *list(candidates)],
            ),
            existing_evidence=working_evidence,
            existing_candidates=working_candidates,
            tool_context=context,
        )
        merged_evidence = merge_by_evidence_id(
            working_evidence,
            loop_outcome.evidence,
        )
        merged_candidates = merge_by_provider_external_id(
            working_candidates,
            loop_outcome.candidates,
        )
        new_evidence = [
            item
            for item in merged_evidence
            if item.evidence_id not in original_evidence_ids
        ]
        new_candidates = [
            candidate
            for candidate in merged_candidates
            if candidate.key not in original_candidate_keys
        ]
        new_keys = {candidate.key for candidate in new_candidates}
        ordered_candidates = [
            *new_candidates,
            *[
                candidate
                for candidate in merged_candidates
                if candidate.key not in new_keys
            ],
        ]
        validation_text = validation.model_dump_json() if validation is not None else "无"
        new_evidence_ids = {item.evidence_id for item in new_evidence}
        ordered_evidence = [
            *new_evidence,
            *[
                item
                for item in merged_evidence
                if item.evidence_id not in new_evidence_ids
            ],
        ]
        prompt = PLANNER_REPAIR_PROPOSAL.render(
            request=request.model_dump_json(),
            itinerary=previous.model_dump_json(),
            validation=validation_text,
            feedback=effective_feedback or "无",
            candidates=_summarize_candidates(ordered_candidates),
            evidence=_summarize_evidence(ordered_evidence),
        )
        proposal, _ = invoke_structured_output(
            self.model,
            RepairProposal,
            prompt,
            name="planner.repair_proposal",
            node="planner",
            metrics=self.metrics,
            metadata={"trip_id": previous.trip_id, "revision": next_revision},
        )
        if proposal is None:
            return None
        if not proposal.operations:
            return None
        application = apply_repair_proposal(
            proposal,
            itinerary=previous,
            evidence=merged_evidence,
            candidates=merged_candidates,
            request=request,
            task=task,
            next_revision=next_revision,
            change_reason=effective_feedback,
        )
        if application.applied_operations == 0:
            return None
        warnings = list(
            dict.fromkeys(
                [
                    *(f"定向补查: {item}" for item in pre_warnings),
                    *(f"ReAct 补查: {item}" for item in loop_outcome.warnings),
                    *(f"修复提示: {item}" for item in application.warnings),
                ]
            )
        )
        return RepairOutcome(
            itinerary=application.itinerary,
            evidence=new_evidence,
            candidates=new_candidates,
            warnings=warnings,
            applied_operations=application.applied_operations,
            stop_reason=loop_outcome.stop_reason,
        )


__all__ = ["RepairAgent"]
