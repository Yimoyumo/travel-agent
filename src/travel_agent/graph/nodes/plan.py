"""Planning graph node and routing."""

from __future__ import annotations

from langgraph.graph import END

from travel_agent.agents.planner.repair_agent import RepairAgent
from travel_agent.agents.react.policies import repair_policy
from travel_agent.domain.enums import ValidationStatus, WorkflowStatus
from travel_agent.domain.state import ParentState
from travel_agent.graph.runtime import GraphNodeContext, run_coroutine_sync


class PlanNodes(GraphNodeContext):
    """Planning node implementation mixed into the graph builder."""

    def _plan_node(self, state: ParentState) -> ParentState:
        request = state["request"]
        task = state.get("research_task")
        if task is None:
            task = self.planner.plan_research(request).research_task
        if task is None:
            runtime = self._runtime(
                state,
                node="plan",
                status=WorkflowStatus.FAILED,
                next_node=None,
                progress=0.45,
                event="failed",
                detail="缺少 ResearchTask，无法生成行程",
            )
            return ParentState(runtime=runtime)

        existing = state.get("itinerary")
        approval = state.get("approval")
        validation = state.get("validation")
        feedback = approval.feedback if approval is not None and approval.feedback else None
        actions: list[str] = []
        if validation is not None and validation.status is not ValidationStatus.PASS:
            actions.extend(validation.suggested_actions)
        if feedback is not None and feedback not in actions:
            actions.insert(0, feedback)
        if existing is None:
            revision = 1
            change_reason: str | None = None
        else:
            revision = existing.revision + 1
            change_reason = feedback or ("; ".join(actions) if actions else "定向修复")

        react_model = getattr(self.planner, "model", None)
        repair_mode = existing is not None and (
            (validation is not None and validation.status is not ValidationStatus.PASS)
            or feedback is not None
        )
        if (
            repair_mode
            and self.settings.react_agents_enabled
            and react_model is not None
            and existing is not None
        ):
            repair_agent = RepairAgent(
                gateway=self.gateway,
                model=react_model,
                metrics=getattr(self.planner, "metrics", None),
                policy=repair_policy(self.settings),
            )
            outcome = run_coroutine_sync(
                repair_agent.repair(
                    request=request,
                    task=task,
                    previous=existing,
                    validation=validation,
                    approval=approval,
                    evidence=list(state.get("evidence", [])),
                    candidates=list(state.get("candidates", [])),
                    next_revision=revision,
                    feedback=feedback,
                )
            )
            if outcome is not None:
                detail = f"ReAct 定向修复: {outcome.applied_operations} 项操作"
                if outcome.warnings:
                    detail += f"; warnings={len(outcome.warnings)}"
                runtime = self._runtime(
                    state,
                    node="plan",
                    status=WorkflowStatus.SCHEDULING,
                    next_node="enrich",
                    progress=0.55,
                    revision=outcome.itinerary.revision,
                    detail=detail,
                )
                return ParentState(
                    itinerary=outcome.itinerary,
                    evidence=outcome.evidence,
                    candidates=outcome.candidates,
                    runtime=runtime,
                )

        result = self.planner.generate_itinerary(
            request,
            task,
            list(state.get("evidence", [])),
            list(state.get("candidates", [])),
            revision=revision,
            change_reason=change_reason,
            feedback=feedback,
            repair_actions=actions,
            previous=existing,
        )
        if result.itinerary is None:
            runtime = self._runtime(
                state,
                node="plan",
                status=WorkflowStatus.FAILED,
                next_node=None,
                progress=0.45,
                event="failed",
                detail="; ".join(result.warnings) or "行程生成失败",
            )
            return ParentState(runtime=runtime)
        runtime = self._runtime(
            state,
            node="plan",
            status=WorkflowStatus.SCHEDULING,
            next_node="enrich",
            progress=0.55,
            revision=result.itinerary.revision,
            detail=change_reason or f"revision {result.itinerary.revision}",
        )
        return ParentState(itinerary=result.itinerary, runtime=runtime)

    def _after_plan(self, state: ParentState) -> str:
        return "enrich" if state.get("itinerary") is not None else END


__all__ = ["PlanNodes"]
