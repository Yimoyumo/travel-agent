"""Graph flow tests: normal run, cache downgrade, repair, reject and cancel."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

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
from langgraph.types import Command

from travel_agent.agents import ResearchAgent, create_chat_model, model_factory
from travel_agent.config import Settings
from travel_agent.domain import (
    STATE_FIELDS,
    AgentResult,
    AgentRole,
    AgentStatus,
    ApprovalDecision,
    ApprovalStatus,
    Candidate,
    Capability,
    DateRange,
    ErrorLayer,
    Evidence,
    EvidenceStatus,
    InformationStatus,
    ResearchTask,
    TravelRequest,
    ValidationIssue,
    ValidationReport,
    ValidationStatus,
    WorkflowStatus,
    create_initial_state,
)
from travel_agent.graph import make_thread_config
from travel_agent.tools import ToolContext


def test_model_factory_uses_settings_and_init_chat_model(monkeypatch: Any) -> None:
    captured: dict[str, Any] = {}
    fake_model = MagicMock(spec=BaseChatModel)

    def fake_init(**kwargs: Any) -> Any:
        captured.update(kwargs)
        return fake_model

    monkeypatch.setattr(model_factory, "init_chat_model", fake_init)
    config = Settings(
        llm_api_key="sk-test",
        llm_base_url="https://api.deepseek.com/v1",
        llm_model="deepseek-chat",
        llm_temperature=0.15,
    )

    model = create_chat_model(config)

    assert model is fake_model
    assert captured == {
        "model": "deepseek-chat",
        "model_provider": "openai",
        "api_key": "sk-test",
        "base_url": "https://api.deepseek.com/v1",
        "temperature": 0.15,
        "timeout": 60.0,
    }


async def test_research_agent_downgrades_cache_hits_to_cached(tmp_path: Path) -> None:
    tools = make_fake_tools(
        poi_cache_ttl=60,
        poi_responses=[
            [
                {
                    "id": "poi-cache-1",
                    "name": "西湖",
                    "price": 60,
                    "city": "杭州",
                    "status": "live",
                }
            ]
        ],
    )
    registry = register_tools(tools)
    gateway = make_gateway(
        registry,
        idempotency_path=tmp_path / "idem.sqlite",
        approval_verifier=approval_verifier_for({}),
    )
    agent = ResearchAgent(gateway)
    task = ResearchTask(
        destinations=["杭州"],
        date_range=DateRange(
            start_date=date(2026, 12, 20),
            end_date=date(2026, 12, 24),
        ),
        origin="上海",
        travelers=2,
        required_capabilities=[Capability.POI],
    )
    context = ToolContext(scopes=["travel:read"], node="research")

    first = await agent.run(task, context)
    second = await agent.run(task, context)

    assert first.evidence
    assert first.candidates
    assert first.evidence[0].status is EvidenceStatus.LIVE
    assert first.candidates[0].information_status is InformationStatus.LIVE_VERIFIED

    assert second.evidence
    assert second.candidates
    assert all(item.status is EvidenceStatus.CACHED for item in second.evidence)
    assert all(
        candidate.information_status is InformationStatus.CACHED_FRESH
        for candidate in second.candidates
    )
    assert tools["search-pois"].call_count == 1
    assert any(event.event == "cache_hit" for event in gateway.audit.events)


def test_normal_flow_clarify_research_plan_validate_approve_save(tmp_path: Path) -> None:
    tools = make_fake_tools()
    registry = register_tools(tools)
    expected: dict[str, str] = {}
    gateway = make_gateway(
        registry,
        idempotency_path=tmp_path / "idem.sqlite",
        approval_verifier=approval_verifier_for(expected),
        audit_path=tmp_path / "audit.jsonl",
    )
    with make_builder(
        gateway,
        checkpoint_path=tmp_path / "checkpoints.sqlite",
        output_dir=tmp_path / "output",
    ) as builder:
        graph = builder.compile()
        config = make_thread_config("thread-normal")
        request = make_complete_request()
        paused = graph.invoke(create_initial_state(request), config)
        interrupt_value = extract_interrupt(paused)
        assert interrupt_value["type"] == "approval"
        assert interrupt_value["action"] == "save-itinerary"
        params = interrupt_value["params"]
        assert set(params) == {
            "trip_id",
            "revision",
            "output_dir",
            "formats",
            "content_hash",
            "overwrite_policy",
        }
        expected["approval_id"] = interrupt_value["approval_id"]
        expected["revision"] = str(params["revision"])

        paused_state = graph.get_state(config)
        assert list(paused_state.next) == ["approval"]
        paused_values = paused_state.values
        assert set(paused_values) == set(STATE_FIELDS)
        assert paused_values["validation"].status is ValidationStatus.PASS
        assert paused_values["runtime"].status is WorkflowStatus.AWAITING_APPROVAL
        assert paused_values["runtime"].next_node == "approval"
        assert paused_values["approval"].status is ApprovalStatus.PENDING
        assert paused_values["approval"].request is not None
        assert paused_values["itinerary"].revision == 1
        assert len(paused_values["itinerary"].days) == 5
        assert paused_values["evidence"]
        assert paused_values["candidates"]
        itinerary = paused_values["itinerary"]
        amap_items = [
            item for day in itinerary.days for item in day.items if item.provider == "amap"
        ]
        assert amap_items
        evidence_by_id = {item.evidence_id: item for item in paused_values["evidence"]}
        for item in amap_items:
            assert item.latitude is not None
            assert item.longitude is not None
            assert item.map_url is not None
            assert item.map_url.startswith("amapuri://navi")
            linked = {
                evidence_by_id[evidence_id].capability
                for evidence_id in item.evidence_ids
                if evidence_id in evidence_by_id
            }
            assert Capability.POI_DETAIL in linked
            assert Capability.NAV_LINK in linked
        assert itinerary.personal_map_url is not None
        assert itinerary.personal_map_url.startswith("amapuri://workInAmap")
        assert any(day.transit_legs for day in itinerary.days)
        selected_ids = {item.external_id for item in amap_items}
        detail_ids = {params["poi_id"] for params, _context in tools["get-poi-detail"].calls}
        assert detail_ids == selected_ids
        nav_calls = [params for params, _context in tools["create-nav-link"].calls]
        for item in amap_items[:1]:
            assert any(
                params["lon"] == item.longitude and params["lat"] == item.latitude
                for params in nav_calls
            )
        personal_params = tools["create-personal-map"].calls[0][0]
        personal_ids = {
            point["poiId"]
            for line in personal_params["line_list"]
            for point in line["pointInfoList"]
        }
        assert personal_ids == selected_ids
        assert "enrich" in [entry.node for entry in paused_values["runtime"].node_trace]
        paused_metrics = paused_values["runtime"].metrics
        assert paused_metrics.tool_calls > 0
        assert paused_metrics.tool_calls == gateway.metrics.summary().tool_calls

        final = graph.invoke(Command(resume={"decision": "approve"}), config)

    assert set(final) == set(STATE_FIELDS)
    assert final["request"].constraints.is_complete
    assert final["research_task"] is not None
    assert final["validation"].status is ValidationStatus.PASS
    assert final["approval"].status is ApprovalStatus.APPROVED
    assert final["approval"].response is not None
    assert final["approval"].response.decision is ApprovalDecision.APPROVE
    assert "itinerary:write" in final["approval"].granted_scopes
    assert final["runtime"].status is WorkflowStatus.COMPLETED
    assert final["runtime"].next_node is None
    assert final["runtime"].progress == 1.0
    trace_nodes = [entry.node for entry in final["runtime"].node_trace]
    for expected_node in (
        "clarify",
        "research",
        "plan",
        "enrich",
        "validate",
        "request_approval",
        "approval",
        "save",
    ):
        assert expected_node in trace_nodes
    assert tools["save-itinerary"].call_count == 1
    final_metrics = final["runtime"].metrics
    assert final_metrics.tool_calls == paused_metrics.tool_calls + 1
    assert final_metrics.tool_calls == gateway.metrics.summary().tool_calls
    assert not hasattr(tools["search-pois"], "private_state")
    audited = [event.event for event in gateway.audit.events]
    assert "approval" in audited
    assert "execute" in audited


class _ScriptedValidator:
    """Validator test double returning scripted ValidationReports."""

    def __init__(
        self,
        statuses: list[ValidationStatus],
        *,
        issue_layer: ErrorLayer = ErrorLayer.SEMANTIC,
    ) -> None:
        self.statuses = list(statuses)
        self.issue_layer = issue_layer
        self.calls = 0

    def review(
        self,
        itinerary: Any,
        evidence: list[Evidence],
        candidates: list[Candidate],
        request: TravelRequest,
        *,
        now: datetime | None = None,
    ) -> AgentResult:
        del evidence, candidates, request, now
        index = min(self.calls, len(self.statuses) - 1)
        status = self.statuses[index]
        self.calls += 1
        if status is ValidationStatus.PASS:
            report = ValidationReport(status=status, revision=itinerary.revision)
            return AgentResult(
                agent=AgentRole.VALIDATOR,
                status=AgentStatus.SUCCESS,
                itinerary=itinerary,
                validation=report,
                next_node="request_approval",
            )
        issue = ValidationIssue(
            code="scripted_issue",
            message="注入的确定性校验失败",
            layer=self.issue_layer,
            suggested_fix="调整行程顺序",
        )
        report = ValidationReport(
            status=status,
            revision=itinerary.revision,
            hard_errors=[issue],
            suggested_actions=[issue.suggested_fix or "调整行程顺序"],
        )
        return AgentResult(
            agent=AgentRole.VALIDATOR,
            status=AgentStatus.PARTIAL,
            itinerary=itinerary,
            validation=report,
            next_node="repair",
        )


def test_validation_failure_repairs_once_then_passes(tmp_path: Path) -> None:
    tools = make_fake_tools()
    registry = register_tools(tools)
    expected: dict[str, str] = {}
    gateway = make_gateway(
        registry,
        idempotency_path=tmp_path / "idem.sqlite",
        approval_verifier=approval_verifier_for(expected),
    )
    validator = _ScriptedValidator([ValidationStatus.NEEDS_REPAIR, ValidationStatus.PASS])
    with make_builder(
        gateway,
        checkpoint_path=tmp_path / "checkpoints.sqlite",
        output_dir=tmp_path / "output",
        validator=validator,
    ) as builder:
        graph = builder.compile()
        config = make_thread_config("thread-repair")
        paused = graph.invoke(create_initial_state(make_complete_request()), config)
        interrupt_value = extract_interrupt(paused)
        params = interrupt_value["params"]
        expected["approval_id"] = interrupt_value["approval_id"]
        expected["revision"] = str(params["revision"])
        paused_values = graph.get_state(config).values

        assert validator.calls == 2
        assert params["revision"] == 2
        assert paused_values["itinerary"].revision == 2
        assert paused_values["runtime"].repair_count == 1
        assert paused_values["runtime"].max_repairs == 1
        assert paused_values["runtime"].status is WorkflowStatus.AWAITING_APPROVAL
        trace_nodes = [entry.node for entry in paused_values["runtime"].node_trace]
        assert trace_nodes.count("repair") == 1

        final = graph.invoke(Command(resume={"decision": "approve"}), config)

    assert final["runtime"].status is WorkflowStatus.COMPLETED
    assert tools["save-itinerary"].call_count == 1


def test_validation_failure_at_repair_limit_releases_to_approval(tmp_path: Path) -> None:
    tools = make_fake_tools()
    registry = register_tools(tools)
    gateway = make_gateway(
        registry,
        idempotency_path=tmp_path / "idem.sqlite",
        approval_verifier=approval_verifier_for({}),
    )
    validator = _ScriptedValidator([ValidationStatus.NEEDS_REPAIR])
    with make_builder(
        gateway,
        checkpoint_path=tmp_path / "checkpoints.sqlite",
        output_dir=tmp_path / "output",
        validator=validator,
    ) as builder:
        graph = builder.compile()
        config = make_thread_config("thread-repair-limit")
        paused = graph.invoke(create_initial_state(make_complete_request()), config)
        values = graph.get_state(config).values

    interrupt_value = extract_interrupt(paused)
    assert interrupt_value["type"] == "approval"
    assert validator.calls == 2
    assert values["runtime"].repair_count == 1
    assert values["runtime"].status is WorkflowStatus.AWAITING_APPROVAL
    assert values["runtime"].next_node == "approval"
    assert values["validation"].status is ValidationStatus.NEEDS_REPAIR
    assert values["approval"] is not None
    assert any("已达到自动修复上限" in risk for risk in values["itinerary"].risks)
    assert any("已达到自动修复上限" in item for item in values["itinerary"].pending_confirmations)
    assert tools["save-itinerary"].call_count == 0


def test_result_layer_hard_error_also_releases_to_approval(tmp_path: Path) -> None:
    tools = make_fake_tools()
    registry = register_tools(tools)
    gateway = make_gateway(
        registry,
        idempotency_path=tmp_path / "idem.sqlite",
        approval_verifier=approval_verifier_for({}),
    )
    validator = _ScriptedValidator(
        [ValidationStatus.NEEDS_REPAIR],
        issue_layer=ErrorLayer.RESULT,
    )
    with make_builder(
        gateway,
        checkpoint_path=tmp_path / "checkpoints.sqlite",
        output_dir=tmp_path / "output",
        validator=validator,
    ) as builder:
        graph = builder.compile()
        config = make_thread_config("thread-result-released")
        paused = graph.invoke(create_initial_state(make_complete_request()), config)
        values = graph.get_state(config).values

    interrupt_value = extract_interrupt(paused)
    assert interrupt_value["type"] == "approval"
    assert validator.calls == 2
    assert values["runtime"].repair_count == 1
    assert values["runtime"].status is WorkflowStatus.AWAITING_APPROVAL
    assert values["approval"] is not None
    assert any("已达到自动修复上限" in risk for risk in values["itinerary"].risks)
    assert tools["save-itinerary"].call_count == 0


def test_approval_rejection_writes_feedback_and_revises_itinerary(tmp_path: Path) -> None:
    tools = make_fake_tools()
    registry = register_tools(tools)
    expected: dict[str, str] = {}
    gateway = make_gateway(
        registry,
        idempotency_path=tmp_path / "idem.sqlite",
        approval_verifier=approval_verifier_for(expected),
    )
    with make_builder(
        gateway,
        checkpoint_path=tmp_path / "checkpoints.sqlite",
        output_dir=tmp_path / "output",
    ) as builder:
        graph = builder.compile()
        config = make_thread_config("thread-reject")
        paused = graph.invoke(create_initial_state(make_complete_request()), config)
        first_interrupt = extract_interrupt(paused)
        first_params = first_interrupt["params"]
        assert first_params["revision"] == 1
        first_itinerary = graph.get_state(config).values["itinerary"]
        assert any(item.title == "西湖酒店" for day in first_itinerary.days for item in day.items)

        feedback = "酒店太贵，换一家"
        second_paused = graph.invoke(
            Command(resume={"decision": "reject", "feedback": feedback}),
            config,
        )
        second_interrupt = extract_interrupt(second_paused)
        second_params = second_interrupt["params"]
        assert second_interrupt["type"] == "approval"
        assert second_interrupt["round"] == 2
        assert second_params["revision"] == 2
        assert second_params["content_hash"] != first_params["content_hash"]

        second_state = graph.get_state(config).values
        assert second_state["approval"].status is ApprovalStatus.PENDING
        assert second_state["approval"].feedback == feedback
        assert second_state["approval"].round == 2
        assert second_state["itinerary"].revision == 2
        assert feedback in (second_state["itinerary"].change_reason or "")
        assert any(
            item.title == "湖滨酒店" for day in second_state["itinerary"].days for item in day.items
        )
        assert second_state["runtime"].approval_rounds == 2
        assert tools["save-itinerary"].call_count == 0

        expected["approval_id"] = second_interrupt["approval_id"]
        expected["revision"] = "2"
        final = graph.invoke(Command(resume={"decision": "approve"}), config)

    assert final["runtime"].status is WorkflowStatus.COMPLETED
    assert final["approval"].status is ApprovalStatus.APPROVED
    assert tools["save-itinerary"].call_count == 1
    saved_params, saved_context = tools["save-itinerary"].calls[0]
    assert saved_params["revision"] == 2
    assert saved_context.approval_id == second_interrupt["approval_id"]


def test_approval_cancel_ends_without_writing(tmp_path: Path) -> None:
    tools = make_fake_tools()
    registry = register_tools(tools)
    gateway = make_gateway(
        registry,
        idempotency_path=tmp_path / "idem.sqlite",
        approval_verifier=approval_verifier_for({}),
    )
    with make_builder(
        gateway,
        checkpoint_path=tmp_path / "checkpoints.sqlite",
        output_dir=tmp_path / "output",
    ) as builder:
        graph = builder.compile()
        config = make_thread_config("thread-cancel")
        graph.invoke(create_initial_state(make_complete_request()), config)
        final = graph.invoke(Command(resume={"decision": "cancel"}), config)

    assert final["approval"].status is ApprovalStatus.CANCELLED
    assert final["runtime"].status is WorkflowStatus.CANCELLED
    assert final["runtime"].next_node is None
    assert tools["save-itinerary"].call_count == 0
    assert final["itinerary"] is not None
