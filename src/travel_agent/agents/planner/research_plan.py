"""Planner research task planning and repair preparation mixins."""

from __future__ import annotations

from abc import ABC, abstractmethod

from travel_agent.agents.planner.common import _capabilities_for_feedback
from travel_agent.domain.enums import (
    AgentRole,
    AgentStatus,
    ApprovalStatus,
    Capability,
    IntercityTransportPreference,
    LocalTransportPreference,
    ValidationStatus,
)
from travel_agent.domain.models import (
    ApprovalState,
    Candidate,
    Evidence,
    TravelRequest,
    ValidationReport,
)
from travel_agent.domain.protocols import (
    AgentResult,
    FreshnessRequirement,
    ResearchTask,
)


class PlannerResearchPlanMixin(ABC):
    """Build research tasks and targeted repair plans for PlannerAgent."""

    @abstractmethod
    def enrich_request(self, request: TravelRequest) -> TravelRequest:
        """Enrich a request before planning research."""

    @abstractmethod
    def clarify(self, request: TravelRequest) -> AgentResult:
        """Clarify incomplete requests before planning research."""

    @abstractmethod
    def apply_default_assumptions(self, request: TravelRequest) -> TravelRequest:
        """Fill unmentioned optional constraints with documented defaults."""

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
        request = self.apply_default_assumptions(request)
        constraints = request.constraints
        if constraints.date_range is None:  # pragma: no cover - guarded above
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
        capabilities.append(Capability.WEB)
        capabilities.append(Capability.WEATHER)
        capabilities.append(Capability.GEOCODE)
        if constraints.date_range.nights > 0:
            capabilities.append(Capability.HOTEL)
        capabilities.append(Capability.TICKET)
        capabilities = list(dict.fromkeys(capabilities))

        freshness = [
            FreshnessRequirement(capability=Capability.TRAIN, max_age_seconds=900),
            FreshnessRequirement(capability=Capability.ROUTE, max_age_seconds=600),
            FreshnessRequirement(capability=Capability.TICKET, max_age_seconds=600),
            FreshnessRequirement(capability=Capability.POI, max_age_seconds=86400),
            FreshnessRequirement(capability=Capability.POI_DETAIL, max_age_seconds=3600),
            FreshnessRequirement(capability=Capability.NEARBY, max_age_seconds=3600),
            FreshnessRequirement(capability=Capability.WEATHER, max_age_seconds=3600),
            FreshnessRequirement(capability=Capability.HOTEL, max_age_seconds=3600),
            FreshnessRequirement(capability=Capability.WEB, max_age_seconds=86400),
            FreshnessRequirement(capability=Capability.GEOCODE, max_age_seconds=86400),
            FreshnessRequirement(
                capability=Capability.REVERSE_GEOCODE,
                max_age_seconds=86400,
            ),
            FreshnessRequirement(capability=Capability.DISTANCE, max_age_seconds=600),
            FreshnessRequirement(capability=Capability.NAV_LINK, max_age_seconds=600),
            FreshnessRequirement(capability=Capability.TAXI_LINK, max_age_seconds=600),
            FreshnessRequirement(
                capability=Capability.PERSONAL_MAP,
                max_age_seconds=600,
            ),
        ]
        task = ResearchTask(
            destinations=list(constraints.destinations),
            date_range=constraints.date_range,
            origin=constraints.origin or "",
            travelers=constraints.travelers or 1,
            budget_range=constraints.budget_range,
            intercity_transport=constraints.intercity_transport
            or IntercityTransportPreference.FLEXIBLE,
            local_transport=constraints.local_transport or LocalTransportPreference.FLEXIBLE,
            interests=list(constraints.interests),
            required_capabilities=capabilities,
            tool_budget=max(30, len(constraints.destinations) * 12 + 10),
            freshness_requirements=[item for item in freshness if item.capability in capabilities],
        )
        return AgentResult(
            agent=AgentRole.PLANNER,
            status=AgentStatus.SUCCESS,
            research_task=task,
            next_node="research",
        )

    def prepare_repair(
        self,
        request: TravelRequest,
        task: ResearchTask | None,
        validation: ValidationReport | None,
        approval: ApprovalState | None,
        evidence: list[Evidence],
        candidates: list[Candidate],
        *,
        next_revision: int,
    ) -> AgentResult:
        """Plan a targeted repair and decide which capabilities need re-querying."""

        del evidence, candidates, next_revision
        base_result = self.plan_research(request)
        base_task = base_result.research_task
        if base_task is None:
            return AgentResult(
                agent=AgentRole.PLANNER,
                status=AgentStatus.NEEDS_INPUT,
                clarification_questions=base_result.clarification_questions,
                next_node="clarify",
            )

        rejection = (
            approval is not None
            and approval.status is ApprovalStatus.REJECTED
            and bool(approval.feedback)
        )
        missing_capabilities: list[Capability] = []
        if (
            not rejection
            and validation is not None
            and validation.status is not ValidationStatus.PASS
        ):
            for gap in validation.evidence_gaps:
                if gap.capability is not None and gap.capability not in missing_capabilities:
                    missing_capabilities.append(gap.capability)
            for issue in validation.hard_errors:
                if issue.code in {"weather_missing", "weather_stale", "weather_unavailable"}:
                    if Capability.WEATHER not in missing_capabilities:
                        missing_capabilities.append(Capability.WEATHER)
        if rejection and approval is not None and approval.feedback:
            for capability in _capabilities_for_feedback(approval.feedback):
                if capability not in missing_capabilities:
                    missing_capabilities.append(capability)

        repair_task = base_task.model_copy(update={"required_capabilities": missing_capabilities})
        warnings: list[str] = []
        if rejection and approval is not None and approval.feedback:
            warnings.append(approval.feedback)
        elif validation is not None:
            warnings.extend(validation.suggested_actions)
        if task is not None:
            warnings.append(f"修复基于原查询计划 {task.task_id}")
        return AgentResult(
            agent=AgentRole.PLANNER,
            status=AgentStatus.SUCCESS,
            research_task=repair_task,
            next_node="research" if missing_capabilities else "plan",
            warnings=warnings,
        )
