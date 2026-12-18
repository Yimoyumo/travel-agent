"""Two-phase research execution pipeline for the Research agent."""

from __future__ import annotations

import asyncio
from typing import Any

from travel_agent.agents.research.constants import (
    _INTERCITY_FALLBACK_WARNING,
    _SECOND_PHASE_CAPABILITIES,
)
from travel_agent.agents.research.models import (
    ResearchPrivateState,
    _PlannedCall,
)
from travel_agent.agents.research.normalization import (
    consume_mcp_envelope,
    normalize_legacy_result,
    normalize_result,
)
from travel_agent.agents.research.planning import PlanningMixin
from travel_agent.core.hashing import canonical_json_params
from travel_agent.domain.enums import Capability, IntercityTransportPreference, ResearchStatus
from travel_agent.domain.models import Candidate, Evidence, utc_now
from travel_agent.domain.protocols import ResearchResult, ResearchTask
from travel_agent.tools.base import ToolContext
from travel_agent.tools.normalizers import NormalizedMCPResult


class PipelineMixin(PlanningMixin):
    """Run the two-phase research pipeline and normalize tool results."""

    async def run(
        self,
        task: ResearchTask,
        context: ToolContext | None = None,
    ) -> ResearchResult:
        """Execute the research task in two phases and aggregate evidence."""
        private = ResearchPrivateState()
        tool_context = context or ToolContext(scopes=["travel:read"], node="research")
        if task.intercity_transport not in {
            IntercityTransportPreference.TRAIN,
            IntercityTransportPreference.FLEXIBLE,
        }:
            private.warnings.append(_INTERCITY_FALLBACK_WARNING)
        requested = list(dict.fromkeys(task.required_capabilities))
        first_phase_caps = [
            capability
            for capability in requested
            if capability not in _SECOND_PHASE_CAPABILITIES
        ]
        second_phase_caps = [
            capability
            for capability in requested
            if capability in _SECOND_PHASE_CAPABILITIES
        ]

        failures: list[Capability] = []
        failed_capabilities: list[Capability] = []
        evidence_by_id: dict[str, Evidence] = {}
        candidates_by_key: dict[tuple[str, str], Candidate] = {}
        poi_candidates: list[Candidate] = []
        detail_candidates_by_key: dict[tuple[str, str], Candidate] = {}
        detail_candidates_by_request: dict[str, Candidate] = {}
        detail_evidence_by_request: dict[str, list[Evidence]] = {}
        success_count = 0

        needs_hotel = Capability.HOTEL in first_phase_caps
        initial_first_caps = [
            capability
            for capability in first_phase_caps
            if capability is not Capability.HOTEL
        ]
        first_calls, missing_first = self._plan_calls_for_capabilities(
            initial_first_caps,
            task,
        )
        for capability in missing_first:
            self._record_failure(
                capability,
                failures,
                failed_capabilities,
                private,
                f"能力 {capability.value} 没有已注册的只读工具",
            )

        if len(first_calls) > task.tool_budget:
            private.warnings.append(
                f"第一阶段查询共 {len(first_calls)} 次调用，已按工具预算裁剪为 "
                f"{task.tool_budget} 次"
            )
            first_calls = first_calls[: task.tool_budget]
        remaining_budget = max(0, task.tool_budget - len(first_calls))

        def consume(call: _PlannedCall, result: Any) -> None:
            nonlocal success_count
            private.executed_calls += 1
            private.tool_trace.append(
                f"{call.tool_name}:{call.capability.value}:"
                f"{'ok' if result.success else 'error'}"
            )
            if not result.success:
                error = result.error
                code = error.code if error is not None else "unknown_error"
                message = error.message if error is not None else "工具调用失败"
                self._record_failure(
                    call.capability,
                    failures,
                    failed_capabilities,
                    private,
                    f"{call.tool_name} 查询失败 [{code}]: {message}",
                )
                return

            query_text = canonical_json_params(call.params)
            try:
                normalized_evidence, normalized_candidates, result_warnings = (
                    self._normalize_result(
                        call,
                        result.data,
                        result.cache_hit,
                        query_text,
                    )
                )
            except Exception as exc:  # pragma: no cover - defensive result boundary
                self._record_failure(
                    call.capability,
                    failures,
                    failed_capabilities,
                    private,
                    f"{call.tool_name} 结果归一化失败: {exc}",
                )
                return

            success_count += 1
            private.warnings.extend(result_warnings)
            if call.capability is Capability.TRAIN:
                is_return = (
                    call.params.get("origin") in task.destinations
                    and call.params.get("destination") == task.origin
                )
                preferred = [
                    candidate
                    for candidate in normalized_candidates
                    if isinstance(candidate.data.get("departure_time"), str)
                    and (
                        candidate.data["departure_time"] >= "14:00"
                        if is_return
                        else candidate.data["departure_time"] < "12:00"
                    )
                ]
                normalized_candidates = (preferred or normalized_candidates)[:50]
                for candidate in normalized_candidates:
                    candidate.data["direction"] = "return" if is_return else "outbound"
                    if is_return:
                        candidate.external_id = f"return:{candidate.external_id}"
            elif call.capability is Capability.POI:
                keyword = call.params.get("keyword")
                for candidate in normalized_candidates:
                    if isinstance(keyword, str):
                        candidate.data["keyword"] = keyword
            if call.capability is Capability.POI_DETAIL:
                requested_id = call.params.get("poi_id")
                request_key = requested_id if isinstance(requested_id, str) else None
                if request_key is not None:
                    detail_evidence_by_request.setdefault(request_key, []).extend(
                        normalized_evidence
                    )
                for candidate in normalized_candidates:
                    detail_candidates_by_key[candidate.key] = candidate
                    if (
                        request_key is not None
                        and request_key not in detail_candidates_by_request
                    ):
                        detail_candidates_by_request[request_key] = candidate
            for item in normalized_evidence:
                evidence_by_id[item.evidence_id] = item
            for candidate in normalized_candidates:
                candidates_by_key[candidate.key] = candidate
                if (
                    call.capability is Capability.POI
                    and candidate.key not in {
                        existing.key for existing in poi_candidates
                    }
                ):
                    poi_candidates.append(candidate)

        if first_calls:
            first_results = await asyncio.gather(
                *(
                    self.gateway.execute(call.tool_name, call.params, tool_context)
                    for call in first_calls
                )
            )
        else:
            first_results = []
        for call, result in zip(first_calls, first_results, strict=True):
            consume(call, result)
        private.planned_calls = len(first_calls)

        if needs_hotel:
            hotel_calls, missing_hotel = self._plan_hotel_calls(task, poi_candidates)
            for capability in missing_hotel:
                self._record_failure(
                    capability,
                    failures,
                    failed_capabilities,
                    private,
                    f"能力 {capability.value} 没有已注册的只读工具",
                )
            if len(hotel_calls) > remaining_budget:
                private.warnings.append(
                    f"酒店查询共 {len(hotel_calls)} 次调用，已按剩余工具预算裁剪为 "
                    f"{remaining_budget} 次"
                )
                hotel_calls = hotel_calls[:remaining_budget]
            remaining_budget -= len(hotel_calls)
            private.planned_calls += len(hotel_calls)
            if hotel_calls:
                hotel_results = await asyncio.gather(
                    *(
                        self.gateway.execute(call.tool_name, call.params, tool_context)
                        for call in hotel_calls
                    )
                )
            else:
                hotel_results = []
            for call, result in zip(hotel_calls, hotel_results, strict=True):
                consume(call, result)

        has_poi_detail = Capability.POI_DETAIL in second_phase_caps
        other_second_phase_caps = [
            capability
            for capability in second_phase_caps
            if capability is not Capability.POI_DETAIL
        ]
        if has_poi_detail:
            detail_calls = self._plan_second_phase_calls(
                [Capability.POI_DETAIL],
                task,
                poi_candidates,
                failures,
                failed_capabilities,
                private,
            )
            if len(detail_calls) > remaining_budget:
                private.warnings.append(
                    f"POI 详情查询共 {len(detail_calls)} 次调用，已按剩余工具预算裁剪为 "
                    f"{remaining_budget} 次"
                )
                detail_calls = detail_calls[:remaining_budget]
            remaining_budget -= len(detail_calls)
            private.planned_calls += len(detail_calls)

            if detail_calls:
                detail_results = await asyncio.gather(
                    *(
                        self.gateway.execute(call.tool_name, call.params, tool_context)
                        for call in detail_calls
                    )
                )
            else:
                detail_results = []
            for call, result in zip(detail_calls, detail_results, strict=True):
                consume(call, result)

            refreshed_pois = self._refresh_poi_candidates(
                poi_candidates,
                detail_candidates_by_key,
                detail_candidates_by_request,
                detail_evidence_by_request,
            )
            poi_candidates = refreshed_pois
            for poi in refreshed_pois:
                candidates_by_key[poi.key] = poi

        second_calls = self._plan_second_phase_calls(
            other_second_phase_caps,
            task,
            poi_candidates,
            failures,
            failed_capabilities,
            private,
        )
        if len(second_calls) > remaining_budget:
            private.warnings.append(
                f"第二阶段查询共 {len(second_calls)} 次调用，已按剩余工具预算裁剪为 "
                f"{remaining_budget} 次"
            )
            second_calls = second_calls[:remaining_budget]

        if second_calls:
            second_results = await asyncio.gather(
                *(
                    self.gateway.execute(call.tool_name, call.params, tool_context)
                    for call in second_calls
                )
            )
        else:
            second_results = []
        for call, result in zip(second_calls, second_results, strict=True):
            consume(call, result)
        private.planned_calls += len(second_calls)

        if failures:
            status = ResearchStatus.FAILED if success_count == 0 else ResearchStatus.PARTIAL
        else:
            status = ResearchStatus.SUCCESS

        return ResearchResult(
            task_id=task.task_id,
            status=status,
            candidates=list(candidates_by_key.values()),
            evidence=list(evidence_by_id.values()),
            warnings=list(dict.fromkeys(private.warnings)),
            failed_capabilities=list(dict.fromkeys(failed_capabilities)),
            fetched_at=utc_now(),
        )

    def _normalize_result(
        self,
        call: _PlannedCall,
        data: Any,
        cache_hit: bool,
        query_text: str,
    ) -> tuple[list[Evidence], list[Candidate], list[str]]:
        """Normalize a raw tool result into evidence, candidates and warnings."""

        return normalize_result(call, data, cache_hit, query_text)

    def _consume_mcp_envelope(
        self,
        envelope: NormalizedMCPResult,
        cache_hit: bool,
    ) -> tuple[list[Evidence], list[Candidate], list[str]]:
        """Normalize a structured MCP envelope with cache-hit semantics."""

        return consume_mcp_envelope(envelope, cache_hit)

    def _normalize_legacy_result(
        self,
        call: _PlannedCall,
        data: Any,
        cache_hit: bool,
        query_text: str,
    ) -> tuple[list[Evidence], list[Candidate]]:
        """Normalize a legacy non-envelope tool payload."""

        return normalize_legacy_result(call, data, cache_hit, query_text)
