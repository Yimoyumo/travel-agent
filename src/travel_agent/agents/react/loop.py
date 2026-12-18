"""Bounded ReAct loop that executes whitelisted read-only tools via the gateway."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable, Sequence
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel

from travel_agent.agents.react.models import (
    ReactAction,
    ReactActionType,
    ReactLoopOutcome,
    ReactLoopState,
    ReactPolicy,
    ReactStep,
    ReactToolInfo,
)
from travel_agent.agents.structured import invoke_structured_output
from travel_agent.core.hashing import canonical_json
from travel_agent.domain.enums import Capability, ToolSource
from travel_agent.domain.models import Candidate, Evidence
from travel_agent.services.metrics import MetricsRecorder
from travel_agent.tools.base import SideEffectLevel, ToolContext, ToolResult, ToolSpec
from travel_agent.tools.gateway import ToolGateway

ReactNormalizer = Callable[
    [Capability, str, dict[str, Any], Any, bool, str],
    tuple[list[Evidence], list[Candidate], list[str]],
]
PromptBuilder = Callable[[ReactLoopState], str]


def format_tools_for_prompt(tools: Sequence[ReactToolInfo]) -> str:
    """Serialize available tools into a compact JSON prompt fragment."""

    payload = [
        {
            "name": tool.name,
            "capability": tool.capability.value,
            "description": tool.description,
            "parameters_schema": tool.parameters_schema,
        }
        for tool in tools
    ]
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _observation_summary(
    evidence: Sequence[Evidence],
    candidates: Sequence[Candidate],
) -> str:
    """Summarize newly returned evidence/candidates for the next model step."""

    names = [candidate.name for candidate in candidates[:8]]
    titles = [item.title for item in evidence[:8] if item.title]
    parts: list[str] = []
    if names:
        parts.append("候选: " + "、".join(names))
    if titles:
        parts.append("证据: " + "、".join(titles))
    if not parts:
        return "无新增证据"
    return "；".join(parts)[:280]


def _merge_evidence(
    bucket: dict[str, Evidence],
    items: Sequence[Evidence],
) -> list[Evidence]:
    """Merge evidence by id and return only newly added items."""

    added: list[Evidence] = []
    for item in items:
        if item.evidence_id in bucket:
            continue
        bucket[item.evidence_id] = item
        added.append(item)
    return added


def _merge_candidates(
    bucket: dict[tuple[str, str], Candidate],
    items: Sequence[Candidate],
) -> list[Candidate]:
    """Merge candidates by provider/external key and return newly added items."""

    added: list[Candidate] = []
    for candidate in items:
        key = candidate.key
        existing = bucket.get(key)
        if existing is not None:
            merged_ids = list(dict.fromkeys([*existing.evidence_ids, *candidate.evidence_ids]))
            if merged_ids != existing.evidence_ids:
                bucket[key] = existing.model_copy(update={"evidence_ids": merged_ids})
            continue
        bucket[key] = candidate
        added.append(candidate)
    return added


def _tool_info(registered: Any) -> ReactToolInfo | None:
    """Return prompt metadata for one registered tool if it is read-only."""

    spec: ToolSpec = registered.spec
    if spec.side_effect is not SideEffectLevel.READ or spec.capability is None:
        return None
    return ReactToolInfo(
        name=spec.name,
        capability=spec.capability,
        description=spec.description,
        parameters_schema=spec.parameters_schema,
    )


class BoundedToolLoop:
    """Execute a model-driven, bounded sequence of read-only tool calls."""

    def __init__(
        self,
        *,
        gateway: ToolGateway,
        model: BaseChatModel,
        policy: ReactPolicy,
        normalizer: ReactNormalizer,
        metrics: MetricsRecorder | None = None,
        node: str = "react",
        trace_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.gateway = gateway
        self.model = model
        self.policy = policy
        self.normalizer = normalizer
        self.metrics = metrics
        self.node = node
        self.trace_id = trace_id
        self.metadata = dict(metadata or {})
        self._clock = clock or time.monotonic

    def _available_tools(self) -> tuple[list[ReactToolInfo], dict[str, ReactToolInfo]]:
        """Collect whitelisted read-only tools, preferring native MCP schemas."""

        tools: list[ReactToolInfo] = []
        by_name: dict[str, ReactToolInfo] = {}
        for capability in self.policy.allowed_capabilities:
            registered_tools = self.gateway.registry.find_by_capability(capability)
            native_tools = [
                registered
                for registered in registered_tools
                if registered.spec.source is ToolSource.MCP_NATIVE
            ]
            for registered in (native_tools or registered_tools):
                info = _tool_info(registered)
                if info is None or info.name in by_name:
                    continue
                tools.append(info)
                by_name[info.name] = info
        return tools, by_name

    def _default_context(self) -> ToolContext:
        """Build a correlation context for loop tool calls."""

        return ToolContext(scopes=["travel:read"], node=self.node, caller=self.node)

    async def run(
        self,
        *,
        goal: str,
        gaps: Sequence[str],
        build_prompt: PromptBuilder,
        existing_evidence: Sequence[Evidence] = (),
        existing_candidates: Sequence[Candidate] = (),
        tool_context: ToolContext | None = None,
    ) -> ReactLoopOutcome:
        """Run the bounded reasoning/action loop and return new findings."""

        available_tools, tools_by_name = self._available_tools()
        existing_evidence_ids = {item.evidence_id for item in existing_evidence}
        existing_candidate_keys = {item.key for item in existing_candidates}
        evidence_bucket = {item.evidence_id: item for item in existing_evidence}
        candidate_bucket = {item.key: item for item in existing_candidates}
        state = ReactLoopState(
            goal=goal,
            gaps=list(gaps),
            existing_evidence=list(existing_evidence),
            existing_candidates=list(existing_candidates),
            available_tools=available_tools,
        )
        warnings: list[str] = []
        steps: list[ReactStep] = []
        stop_reason = "finished"
        tool_calls = 0
        llm_calls = 0
        consecutive_failures = 0
        no_progress_steps = 0
        called_signatures: set[str] = set()
        deadline = self._clock() + self.policy.timeout_seconds
        context = tool_context.model_copy(update={"node": self.node}) if (
            tool_context is not None
        ) else self._default_context()

        for index in range(1, self.policy.max_steps + 1):
            if self._clock() >= deadline:
                stop_reason = "timeout"
                break
            if tool_calls >= self.policy.max_tool_calls:
                stop_reason = "max_tool_calls"
                break
            state.remaining_steps = self.policy.max_steps - index + 1
            state.remaining_tool_calls = self.policy.max_tool_calls - tool_calls
            prompt = build_prompt(state)
            remaining_seconds = max(0.1, deadline - self._clock())
            try:
                action, error = await asyncio.wait_for(
                    asyncio.to_thread(
                        invoke_structured_output,
                        self.model,
                        ReactAction,
                        prompt,
                        name=f"{self.node}.react_action",
                        node=self.node,
                        metrics=self.metrics,
                        trace_id=self.trace_id,
                        metadata={"step": index, **self.metadata},
                    ),
                    timeout=remaining_seconds,
                )
            except TimeoutError:
                message = "ReAct 模型调用超时，回退确定性流程"
                warnings.append(message)
                state.warnings = list(warnings)
                stop_reason = "timeout"
                break
            llm_calls += 1
            if action is None:
                message = f"ReAct 模型调用失败，回退确定性流程: {error or '未知错误'}"
                warnings.append(message)
                state.warnings = list(warnings)
                stop_reason = "llm_error"
                break
            if action.action is ReactActionType.FINISH:
                steps.append(
                    ReactStep(
                        index=index,
                        action="finish",
                        success=True,
                        reason=action.reason,
                    )
                )
                state.steps = list(steps)
                stop_reason = "finished"
                break

            tool_name = (action.tool_name or "").strip()
            tool_info = tools_by_name.get(tool_name)
            if tool_info is None:
                message = f"ReAct 选择了未授权或未注册的工具: {tool_name or '<empty>'}"
                warnings.append(message)
                steps.append(
                    ReactStep(
                        index=index,
                        action="tool_call",
                        tool_name=tool_name or None,
                        params=dict(action.params),
                        success=False,
                        error="tool_not_allowed",
                        reason=action.reason,
                    )
                )
                state.steps = list(steps)
                state.warnings = list(warnings)
                consecutive_failures += 1
                if consecutive_failures >= self.policy.max_consecutive_failures:
                    stop_reason = "consecutive_failures"
                    break
                continue

            signature = canonical_json({"tool": tool_name, "params": action.params})
            if signature in called_signatures:
                warnings.append(f"ReAct 重复调用相同工具参数，停止循环: {tool_name}")
                steps.append(
                    ReactStep(
                        index=index,
                        action="tool_call",
                        tool_name=tool_name,
                        capability=tool_info.capability,
                        params=dict(action.params),
                        success=False,
                        error="duplicate_call",
                        reason=action.reason,
                    )
                )
                state.steps = list(steps)
                state.warnings = list(warnings)
                stop_reason = "duplicate_action"
                break
            called_signatures.add(signature)
            if self._clock() >= deadline:
                stop_reason = "timeout"
                break
            tool_calls += 1
            result: ToolResult | None
            try:
                result = await self.gateway.execute(tool_name, action.params, context)
            except Exception as exc:  # noqa: BLE001 - loop boundary must fail closed
                result = None
                failure_message = f"{tool_name} 调用异常: {exc}"
            else:
                failure_message = ""
            if result is None or not result.success:
                if result is not None and result.error is not None:
                    failure_message = (
                        f"{tool_name} 调用失败 [{result.error.code}]: {result.error.message}"
                    )
                message = failure_message or f"{tool_name} 调用失败"
                warnings.append(message)
                steps.append(
                    ReactStep(
                        index=index,
                        action="tool_call",
                        tool_name=tool_name,
                        capability=tool_info.capability,
                        params=dict(action.params),
                        success=False,
                        error=message,
                        reason=action.reason,
                    )
                )
                state.steps = list(steps)
                state.warnings = list(warnings)
                consecutive_failures += 1
                if consecutive_failures >= self.policy.max_consecutive_failures:
                    stop_reason = "consecutive_failures"
                    break
                continue

            try:
                evidence_items, candidate_items, result_warnings = self.normalizer(
                    tool_info.capability,
                    tool_name,
                    dict(action.params),
                    result.data,
                    result.cache_hit,
                    canonical_json(action.params),
                )
            except Exception as exc:  # noqa: BLE001 - normalization must not crash graph
                message = f"{tool_name} 结果归一化失败: {exc}"
                warnings.append(message)
                steps.append(
                    ReactStep(
                        index=index,
                        action="tool_call",
                        tool_name=tool_name,
                        capability=tool_info.capability,
                        params=dict(action.params),
                        success=False,
                        error=message,
                        reason=action.reason,
                    )
                )
                state.steps = list(steps)
                state.warnings = list(warnings)
                consecutive_failures += 1
                if consecutive_failures >= self.policy.max_consecutive_failures:
                    stop_reason = "consecutive_failures"
                    break
                continue
            warnings.extend(result_warnings)
            new_evidence = _merge_evidence(evidence_bucket, evidence_items)
            new_candidates = _merge_candidates(candidate_bucket, candidate_items)
            state.evidence = [
                item
                for item in evidence_bucket.values()
                if item.evidence_id not in existing_evidence_ids
            ]
            state.candidates = [
                candidate
                for candidate in candidate_bucket.values()
                if candidate.key not in existing_candidate_keys
            ]
            steps.append(
                ReactStep(
                    index=index,
                    action="tool_call",
                    tool_name=tool_name,
                    capability=tool_info.capability,
                    params=dict(action.params),
                    success=True,
                    new_evidence_count=len(new_evidence),
                    new_candidate_count=len(new_candidates),
                    observation=_observation_summary(evidence_items, candidate_items),
                    reason=action.reason,
                )
            )
            state.steps = list(steps)
            state.warnings = list(warnings)
            consecutive_failures = 0
            if not new_evidence and not new_candidates:
                no_progress_steps += 1
                if no_progress_steps >= self.policy.max_no_progress_steps:
                    stop_reason = "no_progress"
                    break
            else:
                no_progress_steps = 0
        else:
            stop_reason = "max_steps"

        new_evidence_items = [
            item
            for item in evidence_bucket.values()
            if item.evidence_id not in existing_evidence_ids
        ]
        new_candidate_items = [
            item for item in candidate_bucket.values() if item.key not in existing_candidate_keys
        ]
        return ReactLoopOutcome(
            evidence=new_evidence_items,
            candidates=new_candidate_items,
            warnings=list(dict.fromkeys(warnings)),
            steps=steps,
            stop_reason=stop_reason,
            tool_calls=tool_calls,
            llm_calls=llm_calls,
        )


__all__ = ["BoundedToolLoop", "ReactNormalizer", "format_tools_for_prompt"]
