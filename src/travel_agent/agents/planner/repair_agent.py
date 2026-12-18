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
from travel_agent.agents.research.normalization import normalize_result
from travel_agent.agents.structured import invoke_structured_output
from travel_agent.domain.enums import Capability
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
from travel_agent.tools.base import ToolContext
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


def _summarize_evidence(evidence: Sequence[Evidence], *, limit: int = 60) -> str:
    """Serialize evidence ids and titles for the proposal prompt."""

    lines: list[str] = []
    for item in evidence[:limit]:
        title = item.title or ""
        lines.append(f"{item.evidence_id} | {item.capability.value} | {title}")
    if len(evidence) > limit:
        lines.append(f"... 其余 {len(evidence) - limit} 条证据省略")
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
        loop = BoundedToolLoop(
            gateway=self.gateway,
            model=self.model,
            policy=self.policy,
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
                evidence=evidence,
                candidates=candidates,
            ),
            existing_evidence=evidence,
            existing_candidates=candidates,
            tool_context=context,
        )
        merged_evidence = merge_by_evidence_id(list(evidence), loop_outcome.evidence)
        merged_candidates = merge_by_provider_external_id(
            list(candidates),
            loop_outcome.candidates,
        )
        new_keys = {candidate.key for candidate in loop_outcome.candidates}
        ordered_candidates = [
            *loop_outcome.candidates,
            *[
                candidate
                for candidate in merged_candidates
                if candidate.key not in new_keys
            ],
        ]
        validation_text = validation.model_dump_json() if validation is not None else "无"
        effective_feedback = feedback or (
            approval.feedback if approval is not None else None
        )
        new_evidence_ids = {item.evidence_id for item in loop_outcome.evidence}
        ordered_evidence = [
            *loop_outcome.evidence,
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
                    *(f"ReAct 补查: {item}" for item in loop_outcome.warnings),
                    *(f"修复提示: {item}" for item in application.warnings),
                ]
            )
        )
        return RepairOutcome(
            itinerary=application.itinerary,
            evidence=loop_outcome.evidence,
            candidates=loop_outcome.candidates,
            warnings=warnings,
            applied_operations=application.applied_operations,
            stop_reason=loop_outcome.stop_reason,
        )


__all__ = ["RepairAgent"]
