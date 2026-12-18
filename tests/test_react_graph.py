"""Graph and service integration tests for ReAct repair wiring."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from graph_support import (
    approval_verifier_for,
    extract_interrupt,
    make_builder,
    make_complete_request,
    make_fake_tools,
    make_gateway,
    register_tools,
)
from langchain_core.language_models.chat_models import BaseChatModel
from test_llm_integration import FakeChatModel

import travel_agent.api.service as service_module
from travel_agent.agents.planner import ExtractedConstraints, PlannerAgent
from travel_agent.agents.planner.repair_models import (
    RepairOperation,
    RepairProposal,
)
from travel_agent.agents.react import ReactAction, ReactActionType
from travel_agent.api.service import TravelService
from travel_agent.config import Settings
from travel_agent.domain.enums import (
    AgentRole,
    AgentStatus,
    ErrorLayer,
    RepairOperationType,
    ValidationStatus,
    WorkflowStatus,
)
from travel_agent.domain.models import ValidationIssue, ValidationReport
from travel_agent.domain.protocols import AgentResult
from travel_agent.domain.state import create_initial_state
from travel_agent.graph import make_thread_config
from travel_agent.services.metrics import MetricsRecorder
from travel_agent.tools.registry import ToolRegistry


class _SequenceValidator:
    def __init__(self, reports: list[ValidationReport]) -> None:
        self.reports = list(reports)
        self.calls = 0

    def review(
        self,
        itinerary: Any,
        evidence: Any,
        candidates: Any,
        request: Any,
        *,
        now: Any = None,
    ) -> AgentResult:
        del evidence, candidates, request, now
        report = self.reports[min(self.calls, len(self.reports) - 1)]
        self.calls += 1
        return AgentResult(
            agent=AgentRole.VALIDATOR,
            status=(
                AgentStatus.SUCCESS
                if report.status is ValidationStatus.PASS
                else AgentStatus.PARTIAL
            ),
            itinerary=itinerary,
            validation=report,
        )


def test_graph_plan_node_uses_react_repair_before_approval(tmp_path: Path) -> None:
    tools = make_fake_tools()
    registry = register_tools(tools)
    gateway = make_gateway(
        registry,
        idempotency_path=tmp_path / "idem.sqlite",
        approval_verifier=approval_verifier_for({}),
        audit_path=tmp_path / "audit.jsonl",
    )
    model = FakeChatModel(
        responses=[
            ExtractedConstraints(),
            ReactAction(action=ReactActionType.FINISH, reason="无需补查"),
            RepairProposal(
                summary="补充雨天改期说明",
                operations=[
                    RepairOperation(
                        action=RepairOperationType.ADD_NOTE,
                        day=1,
                        note="雨天改期规则：遇大雨优先安排室内场馆",
                    )
                ],
            ),
        ]
    )
    metrics = MetricsRecorder()
    planner = PlannerAgent(model=model, metrics=metrics)
    validator = _SequenceValidator(
        [
            ValidationReport(
                status=ValidationStatus.NEEDS_REPAIR,
                revision=1,
                hard_errors=[
                    ValidationIssue(
                        code="semantic_weather_outdoor_conflict",
                        message="第 1 天大雨却安排户外活动",
                        layer=ErrorLayer.SEMANTIC,
                        suggested_fix="补充雨天规则或改室内",
                    )
                ],
            ),
            ValidationReport(status=ValidationStatus.PASS, revision=2),
        ]
    )
    with make_builder(
        gateway,
        checkpoint_path=tmp_path / "checkpoints.sqlite",
        output_dir=tmp_path / "output",
        planner=planner,
        validator=validator,
    ) as builder:
        graph = builder.compile()
        paused = graph.invoke(
            create_initial_state(make_complete_request()),
            make_thread_config("thread-react-repair"),
        )
        interrupt_value = extract_interrupt(paused)
        assert interrupt_value["type"] == "approval"
        paused_state = graph.get_state(make_thread_config("thread-react-repair"))
        itinerary = paused_state.values["itinerary"]
        assert itinerary.revision == 2
        assert "雨天改期规则：遇大雨优先安排室内场馆" in itinerary.days[0].notes
        assert paused_state.values["runtime"].status is WorkflowStatus.AWAITING_APPROVAL
        assert paused_state.values["validation"].hard_errors == []
        assert any(
            entry.node == "plan" and (entry.detail or "").startswith("ReAct 定向修复")
            for entry in paused_state.values["runtime"].node_trace
        )
        assert validator.calls == 2
        assert len(model.calls) == 3
        assert any(record.name == "planner.repair_proposal" for record in metrics.records)


def test_service_injects_model_and_policy_into_research_agent(
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    fake_model = FakeChatModel()

    def fake_create(settings: Settings | None = None) -> BaseChatModel:
        del settings
        return fake_model

    monkeypatch.setattr(service_module, "create_chat_model", fake_create)
    settings = Settings(
        data_dir=str(tmp_path / "data"),
        output_dir=str(tmp_path / "output"),
        checkpoint_db_path=str(tmp_path / "checkpoints.sqlite"),
        approval_db_path=str(tmp_path / "approvals.sqlite"),
        idempotency_db_path=str(tmp_path / "idempotency.sqlite"),
        audit_log_path=str(tmp_path / "audit.jsonl"),
        llm_api_key="sk-test",
    )
    service = TravelService(settings=settings, registry=ToolRegistry())
    try:
        assert service.research.model is fake_model
        assert service.research.metrics is service.metrics
        assert service.research.policy is not None
        assert service.graph_builder is not None
        assert getattr(service.graph_builder.research, "model", None) is fake_model
    finally:
        service.close()
