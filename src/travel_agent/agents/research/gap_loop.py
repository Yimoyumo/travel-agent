"""ReAct-driven evidence gap filling for research and itinerary enrichment."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel

from travel_agent.agents.planner.weather_backups import (
    _looks_like_guide_article,
    attach_weather_backups,
)
from travel_agent.agents.react.loop import BoundedToolLoop, format_tools_for_prompt
from travel_agent.agents.react.models import (
    ReactLoopOutcome,
    ReactLoopState,
    ReactPolicy,
    ReactStep,
)
from travel_agent.agents.research.base import ResearchAgentBase
from travel_agent.agents.research.cost_estimation import (
    cost_estimate_gap_text,
    unknown_cost_items,
)
from travel_agent.agents.research.helpers import _add_warning, _candidate_coordinates
from travel_agent.agents.research.models import _PlannedCall
from travel_agent.agents.research.normalization import normalize_result
from travel_agent.domain.enums import CandidateType, Capability, ResearchStatus
from travel_agent.domain.models import Candidate, Evidence, Itinerary, TravelRequest
from travel_agent.domain.protocols import ResearchResult, ResearchTask
from travel_agent.domain.state import (
    merge_by_evidence_id,
    merge_by_provider_external_id,
)
from travel_agent.prompts import RESEARCH_GAP_REACT
from travel_agent.services.metrics import MetricsRecorder
from travel_agent.services.weather import (
    extract_weather_forecasts,
    is_rainy_weather,
)
from travel_agent.tools.base import ToolContext

_INDOOR_HINTS: tuple[str, ...] = (
    "博物馆",
    "纪念馆",
    "美术馆",
    "展览馆",
    "科技馆",
    "图书馆",
    "剧院",
    "室内",
    "体验馆",
)
_FOOD_KEYWORDS: tuple[str, ...] = ("美食", "小吃", "餐厅", "火锅", "餐饮", "菜")
_DESCRIPTION_KEYS: tuple[str, ...] = (
    "description",
    "intro",
    "introduction",
    "summary",
)


def _candidate_name_tokens(name: str) -> tuple[str, ...]:
    """Return candidate name and safe hyphen-split aliases for intro matching."""

    cleaned = name.strip()
    if not cleaned:
        return ()
    tokens: list[str] = [cleaned]
    for separator in ("-", "—", "·"):
        if separator in cleaned:
            tokens.extend(
                part.strip() for part in cleaned.split(separator) if len(part.strip()) >= 2
            )
    return tuple(dict.fromkeys(tokens))


def _web_text_values(evidence: Sequence[Evidence]) -> list[str]:
    """Extract searchable text from WEB evidence content and titles."""

    chunks: list[str] = []
    for item in evidence:
        if item.capability is not Capability.WEB:
            continue
        if item.title:
            chunks.append(item.title)
        for key in ("content", "raw_content", "snippet", "description", "text"):
            value = item.data.get(key)
            if isinstance(value, str) and value.strip():
                chunks.append(value)
    return chunks


def _candidate_has_intro(candidate: Candidate, evidence: Sequence[Evidence]) -> bool:
    """Return whether a candidate already has a usable description source."""

    address = str(candidate.data.get("address") or "").strip()
    for data in (candidate.data,):
        for key in _DESCRIPTION_KEYS:
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                text = value.strip()
                if text != address and text != candidate.name.strip() and len(text) >= 8:
                    return True
    tokens = _candidate_name_tokens(candidate.name)
    for text in _web_text_values(evidence):
        if any(token in text for token in tokens):
            return True
    for evidence_id in candidate.evidence_ids:
        linked = next(
            (item for item in evidence if item.evidence_id == evidence_id),
            None,
        )
        if linked is None:
            continue
        linked_address = str(linked.data.get("address") or "").strip()
        for key in _DESCRIPTION_KEYS:
            value = linked.data.get(key)
            if isinstance(value, str) and value.strip():
                text = value.strip()
                if text != linked_address and text != candidate.name.strip() and len(text) >= 8:
                    return True
    return False


def _missing_attraction_intros(
    candidates: Sequence[Candidate],
    evidence: Sequence[Evidence],
    *,
    limit: int = 3,
) -> list[Candidate]:
    """Find attraction candidates lacking any description or linked guide intro."""

    missing: list[Candidate] = []
    for candidate in candidates:
        if candidate.category is not CandidateType.ATTRACTION:
            continue
        if _looks_like_guide_article(candidate.name, candidate.summary, candidate.data):
            continue
        if candidate.provider.strip().casefold() in {"tavily", "search-web", "web"}:
            continue
        keyword = str(candidate.data.get("keyword") or "").strip()
        if keyword in _FOOD_KEYWORDS:
            continue
        if _candidate_has_intro(candidate, evidence):
            continue
        missing.append(candidate)
        if len(missing) >= limit:
            break
    return missing


def _summarize_candidates(candidates: Sequence[Candidate], *, limit: int = 30) -> str:
    """Summarize existing candidates compactly for a ReAct prompt."""

    lines: list[str] = []
    for candidate in candidates[:limit]:
        price = "待确认" if candidate.price is None else f"{candidate.price:g}"
        lines.append(
            f"{candidate.provider}:{candidate.external_id} | {candidate.category.value} | "
            f"{candidate.name} | {price}"
        )
    if len(candidates) > limit:
        lines.append(f"... 其余 {len(candidates) - limit} 个候选省略")
    return "\n".join(lines) or "无"


def _summarize_evidence(evidence: Sequence[Evidence]) -> str:
    """Summarize evidence counts and titles for a ReAct prompt."""

    counts: dict[str, int] = {}
    titles: list[str] = []
    for item in evidence:
        counts[item.capability.value] = counts.get(item.capability.value, 0) + 1
        if item.title and len(titles) < 12:
            titles.append(item.title)
    count_text = ", ".join(f"{key}={value}" for key, value in sorted(counts.items()))
    title_text = "、".join(titles)
    return f"计数: {count_text or '无'}；标题样例: {title_text or '无'}"


def _summarize_steps(steps: Sequence[ReactStep]) -> str:
    """Serialize recent ReAct steps for the next decision."""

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


def _has_indoor_candidate(candidates: Sequence[Candidate]) -> bool:
    """Return whether any candidate looks like an actionable indoor venue."""

    for candidate in candidates:
        if _looks_like_guide_article(candidate.name, candidate.summary, candidate.data):
            continue
        if candidate.provider.strip().casefold() in {"tavily", "search-web", "web"}:
            continue
        if any(hint in candidate.name for hint in _INDOOR_HINTS):
            return True
    return False


def _research_gaps(task: ResearchTask, result: ResearchResult) -> list[str]:
    """Derive human-readable evidence gaps from a deterministic research run."""

    gaps: list[str] = []
    evidence_caps = {item.capability for item in result.evidence}
    for capability in dict.fromkeys(task.required_capabilities):
        if capability in evidence_caps:
            continue
        gaps.append(f"缺少能力 {capability.value} 的证据（{capability.value} 查询无结果）")
    for capability in result.failed_capabilities:
        gaps.append(f"能力 {capability.value} 查询失败，需要重试或换查询参数")
    if (
        Capability.HOTEL in task.required_capabilities
        and task.date_range.nights > 0
        and not any(candidate.category is CandidateType.HOTEL for candidate in result.candidates)
    ):
        gaps.append("跨夜行程缺少酒店候选，请用 search-hotels 重试或调整查询条件后补齐住宿")
    located = {
        (candidate.provider, candidate.external_id)
        for candidate in result.candidates
        if _candidate_coordinates(candidate) is not None
    }
    missing_coords = [
        candidate.name
        for candidate in result.candidates[:12]
        if (candidate.provider, candidate.external_id) not in located
    ][:5]
    if missing_coords:
        gaps.append("以下候选缺少坐标，必要时用 geocode-address 补查：" + "、".join(missing_coords))
    forecasts = extract_weather_forecasts(result.evidence)
    rainy = [
        day
        for day, description in forecasts.items()
        if task.date_range.start_date <= day <= task.date_range.end_date
        and is_rainy_weather(description)
    ]
    if rainy and not _has_indoor_candidate(result.candidates):
        gaps.append(
            "出行日期内有降雨预报，但缺少具体可执行的室内备选场馆，"
            "请查询博物馆/室内展馆等 POI 或攻略"
        )
    missing_intros = _missing_attraction_intros(result.candidates, result.evidence)
    if missing_intros:
        gaps.append(
            "以下景点缺少介绍信息，可用 Tavily 网页搜索（search-web/tavily_search）"
            "按“目的地 + 景点名 + 介绍/攻略/开放时间”查询并保留来源链接；"
            "攻略网页只用于补充景点介绍与参考，不能作为天气备选："
            + "、".join(candidate.name for candidate in missing_intros)
        )
    unpriced = [
        candidate
        for candidate in result.candidates
        if candidate.price is None
        and candidate.category
        in {
            CandidateType.ATTRACTION,
            CandidateType.TICKET,
            CandidateType.HOTEL,
            CandidateType.INTERCITY_TRANSPORT,
            CandidateType.LOCAL_TRANSPORT,
        }
    ]
    if unpriced:
        gaps.append(
            "以下候选缺少价格，可用 Tavily 网页搜索（search-web/tavily_search）"
            "查询公开参考价，只写估算参考并保留来源链接，不得当作已确认价格："
            + "、".join(candidate.name for candidate in unpriced[:5])
        )
    return gaps


def _weather_backup_gaps(
    itinerary: Itinerary,
    evidence: Sequence[Evidence],
) -> list[str]:
    """Find rainy days whose weather backup is missing or not actionable."""

    forecasts = extract_weather_forecasts(evidence)
    gaps: list[str] = []
    for day in itinerary.days:
        weather = forecasts.get(day.date)
        if weather is None or not is_rainy_weather(weather):
            continue
        backups = day.weather_backups
        actionable = any(
            backup.backup_name
            and not backup.is_fallback_missing
            and backup.address is not None
            and bool(backup.evidence_ids)
            and not _looks_like_guide_article(backup.backup_name, backup.reason)
            for backup in backups
        )
        if actionable:
            continue
        gaps.append(
            f"第 {day.day} 天（{day.date.isoformat()}）天气为「{weather}」，"
            "需要具名、有地址和证据的室内备选场所（例如博物馆、美术馆、室内展馆）"
        )
    return gaps


class GapLoopMixin(ResearchAgentBase):
    """Bounded ReAct gap-filling mixin for ResearchAgent."""

    model: BaseChatModel | None
    metrics: MetricsRecorder | None
    policy: ReactPolicy | None

    def _react_normalizer(
        self,
        capability: Capability,
        tool_name: str,
        params: dict[str, Any],
        data: Any,
        cache_hit: bool,
        query_text: str,
    ) -> tuple[list[Evidence], list[Candidate], list[str]]:
        """Normalize a ReAct tool result with the existing research normalizer."""

        call = _PlannedCall(capability=capability, tool_name=tool_name, params=params)
        return normalize_result(call, data, cache_hit, query_text)

    def _react_prompt_builder(
        self,
        *,
        task: ResearchTask,
        goal: str,
        existing_evidence: Sequence[Evidence],
        existing_candidates: Sequence[Candidate],
    ) -> Callable[[ReactLoopState], str]:
        """Build a prompt callable bound to one research/enrichment goal."""

        task_summary = task.model_dump_json()

        def _build(state: ReactLoopState) -> str:
            return RESEARCH_GAP_REACT.render(
                goal=state.goal,
                request=task_summary,
                gaps=json.dumps(state.gaps, ensure_ascii=False),
                candidates=_summarize_candidates([*existing_candidates, *state.candidates]),
                evidence=_summarize_evidence([*existing_evidence, *state.evidence]),
                observations=_summarize_steps(state.steps),
                tools=format_tools_for_prompt(state.available_tools),
                remaining_steps=state.remaining_steps,
                remaining_tool_calls=state.remaining_tool_calls,
            )

        return _build

    async def _run_gap_loop(
        self,
        *,
        task: ResearchTask,
        goal: str,
        gaps: list[str],
        evidence: Sequence[Evidence],
        candidates: Sequence[Candidate],
        context: ToolContext | None,
        node: str,
    ) -> ReactLoopOutcome | None:
        """Run the bounded ReAct loop when enabled and configured."""

        if self.model is None or self.policy is None or not self.policy.enabled:
            return None
        if not gaps:
            return None
        loop = BoundedToolLoop(
            gateway=self.gateway,
            model=self.model,
            policy=self.policy,
            normalizer=self._react_normalizer,
            metrics=self.metrics,
            node=node,
            metadata={"task_id": task.task_id},
        )
        prompt_builder = self._react_prompt_builder(
            task=task,
            goal=goal,
            existing_evidence=evidence,
            existing_candidates=candidates,
        )
        return await loop.run(
            goal=goal,
            gaps=gaps,
            build_prompt=prompt_builder,
            existing_evidence=evidence,
            existing_candidates=candidates,
            tool_context=context,
        )

    async def _fill_gap_evidence(
        self,
        task: ResearchTask,
        evidence: Sequence[Evidence],
        candidates: Sequence[Candidate],
        context: ToolContext | None,
    ) -> tuple[list[Evidence], list[str]]:
        """Query Tavily once for missing attraction intros when ReAct is unavailable."""

        missing = _missing_attraction_intros(candidates, evidence)
        if not missing:
            return [], []
        web_tool = self._registered_tool(Capability.WEB)
        if web_tool is None:
            return [], []
        city = task.destinations[0] if task.destinations else ""
        names = "、".join(candidate.name for candidate in missing)
        query = f"{city} {names} 景点介绍 攻略".strip()
        outcome = await self._call_registered(
            web_tool,
            Capability.WEB,
            {"query": query, "max_results": 3},
            context or ToolContext(scopes=["travel:read"], node="research"),
        )
        warnings = list(outcome.warnings)
        if outcome.error is not None:
            warnings.append(f"景点介绍补查失败：{outcome.error}")
        return outcome.evidence, warnings

    async def _fill_research_gaps(
        self,
        task: ResearchTask,
        result: ResearchResult,
        context: ToolContext | None,
    ) -> ResearchResult:
        """Run ReAct gap filling after the deterministic research pipeline."""

        gaps = _research_gaps(task, result)
        if not gaps:
            return result
        outcome = await self._run_gap_loop(
            task=task,
            goal="补齐规划前查数缺口，确保行程具备交通、天气、景点、酒店与攻略依据",
            gaps=gaps,
            evidence=result.evidence,
            candidates=result.candidates,
            context=context,
            node="research",
        )
        merged_evidence = list(result.evidence)
        merged_candidates = list(result.candidates)
        warnings = list(result.warnings)
        status = result.status
        if outcome is not None:
            merged_evidence = merge_by_evidence_id(merged_evidence, outcome.evidence)
            merged_candidates = merge_by_provider_external_id(
                merged_candidates,
                outcome.candidates,
            )
            warnings = list(dict.fromkeys([*warnings, *outcome.warnings]))
            if outcome.evidence or outcome.candidates:
                if status is ResearchStatus.FAILED:
                    status = ResearchStatus.PARTIAL
            got_web = any(item.capability is Capability.WEB for item in outcome.evidence)
        else:
            got_web = False
        has_intro_gap = any("景点缺少介绍信息" in gap for gap in gaps)
        if has_intro_gap and not got_web:
            fallback_evidence, fallback_warnings = await self._fill_gap_evidence(
                task,
                merged_evidence,
                merged_candidates,
                context,
            )
            if fallback_evidence:
                merged_evidence = merge_by_evidence_id(
                    merged_evidence,
                    fallback_evidence,
                )
                if status is ResearchStatus.FAILED:
                    status = ResearchStatus.PARTIAL
            warnings = list(dict.fromkeys([*warnings, *fallback_warnings]))
        return result.model_copy(
            update={
                "status": status,
                "evidence": merged_evidence,
                "candidates": merged_candidates,
                "warnings": warnings,
            }
        )

    async def _fill_enrichment_gaps(
        self,
        itinerary: Itinerary,
        task: ResearchTask | None,
        request: TravelRequest | None,
        evidence: Sequence[Evidence],
        candidates: Sequence[Candidate],
        context: ToolContext,
        evidence_by_id: dict[str, Evidence],
    ) -> tuple[Itinerary, list[str]]:
        """Resolve rainy-day backup gaps with ReAct and deterministic POI fallback."""

        if task is None:
            return itinerary, []
        gaps = _weather_backup_gaps(itinerary, list(evidence_by_id.values()))
        unpriced_items = unknown_cost_items(itinerary)
        if unpriced_items:
            gaps.append(cost_estimate_gap_text(unpriced_items))
        if not gaps:
            return itinerary, []
        warnings: list[str] = []
        working_candidates = list(candidates)
        if self.model is not None and self.policy is not None and self.policy.enabled:
            outcome = await self._run_gap_loop(
                task=task,
                goal=(
                    "为雨天行程寻找具体可执行的室内备选场所，需要有名称、地址和可追溯证据；"
                    "第三方攻略网页/文章不能作为天气备选；"
                    f"用户请求：{request.raw_input if request is not None else task.task_id}"
                ),
                gaps=gaps,
                evidence=list(evidence_by_id.values()),
                candidates=working_candidates,
                context=context,
                node="enrich",
            )
            if outcome is not None:
                for item in outcome.evidence:
                    evidence_by_id[item.evidence_id] = item
                working_candidates = merge_by_provider_external_id(
                    working_candidates,
                    outcome.candidates,
                )
                for warning in outcome.warnings:
                    _add_warning(warnings, warning)
                updated_days = attach_weather_backups(
                    list(itinerary.days),
                    evidence=list(evidence_by_id.values()),
                    candidates=working_candidates,
                    evidence_by_id=evidence_by_id,
                )
                itinerary = itinerary.model_copy(update={"days": updated_days})
        remaining = _weather_backup_gaps(itinerary, list(evidence_by_id.values()))
        if remaining:
            poi_tool = self._registered_tool(Capability.POI)
            if poi_tool is not None:
                cities = list(dict.fromkeys([*task.destinations, *itinerary.destinations]))[:2]
                for city in cities:
                    call_outcome = await self._call_registered(
                        poi_tool,
                        Capability.POI,
                        {"city": city, "keyword": "博物馆"},
                        context,
                    )
                    self._absorb_outcome(call_outcome, evidence_by_id, warnings)
                    if call_outcome.error is not None:
                        _add_warning(
                            warnings,
                            f"雨天室内备选补查失败（{city}）：{call_outcome.error}",
                        )
        merged_evidence = list(evidence_by_id.values())
        updated_days = attach_weather_backups(
            list(itinerary.days),
            evidence=merged_evidence,
            candidates=working_candidates,
            evidence_by_id=evidence_by_id,
        )
        return itinerary.model_copy(update={"days": updated_days}), warnings


__all__ = ["GapLoopMixin"]
