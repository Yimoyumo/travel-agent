"""Tests for core domain models, protocol schemas and state reducers."""

from datetime import UTC, date, datetime
from typing import Annotated, get_args, get_origin, get_type_hints

import pytest
from pydantic import ValidationError

from travel_agent.domain import (
    STATE_FIELDS,
    AgentError,
    AgentResult,
    AgentRole,
    AgentStatus,
    ApprovalDecision,
    ApprovalRequest,
    ApprovalResponse,
    ApprovalState,
    ApprovalStatus,
    BookingStatus,
    Budget,
    BudgetCategory,
    BudgetLine,
    BudgetRange,
    Candidate,
    CandidateType,
    Capability,
    Constraints,
    DateRange,
    ErrorLayer,
    Evidence,
    EvidenceGap,
    EvidenceStatus,
    FreshnessRequirement,
    InformationStatus,
    Itinerary,
    ItineraryDay,
    ItineraryItem,
    ItineraryItemType,
    LinkType,
    Metrics,
    NodeTrace,
    OverwritePolicy,
    ParentState,
    ResearchResult,
    ResearchStatus,
    ResearchTask,
    RuntimeState,
    SaveItineraryParams,
    TravelRequest,
    ValidationIssue,
    ValidationReport,
    ValidationStatus,
    WorkflowStatus,
    create_initial_state,
    merge_by_evidence_id,
    merge_by_issue_code_and_item_id,
    merge_by_provider_external_id,
    merge_parent_state,
    merge_runtime,
    replace,
)


def _dt(hour: int) -> datetime:
    return datetime(2026, 12, 15, hour, 0, tzinfo=UTC)


def _date_range() -> DateRange:
    return DateRange(start_date=date(2026, 12, 20), end_date=date(2026, 12, 24))


def _request() -> TravelRequest:
    return TravelRequest(
        request_id="req-1",
        raw_input="12月20日从上海去杭州玩5天，2个人，预算5000",
        constraints=Constraints(
            origin="上海",
            destinations=["杭州"],
            date_range=_date_range(),
            travelers=2,
            budget_range=BudgetRange(min_amount=2000, max_amount=5000),
            interests=["博物馆", "美食"],
            preferences=["少走路"],
        ),
    )


def _evidence(
    evidence_id: str = "ev-1",
    *,
    status: EvidenceStatus = EvidenceStatus.LIVE,
    fetched_hour: int = 10,
    capability: Capability = Capability.POI,
) -> Evidence:
    return Evidence(
        evidence_id=evidence_id,
        provider="amap",
        capability=capability,
        query="西湖",
        fetched_at=_dt(fetched_hour),
        ttl=3600,
        status=status,
        data={"name": "西湖", "open": "08:00-22:00"},
        title="西湖",
        source_url="https://example.com/poi/1",
        action_url="https://example.com/map/1",
        link_type=LinkType.MAP,
        raw_hash="sha256:abc",
    )


def _candidate(
    external_id: str = "poi-1",
    *,
    provider: str = "amap",
    evidence_ids: list[str] | None = None,
) -> Candidate:
    return Candidate(
        provider=provider,
        external_id=external_id,
        category=CandidateType.ATTRACTION,
        name="西湖",
        city="杭州",
        price=0,
        information_status=InformationStatus.LIVE_VERIFIED,
        evidence_ids=evidence_ids or ["ev-1"],
    )


def _itinerary(revision: int = 1) -> Itinerary:
    return Itinerary(
        trip_id="trip-2026-001",
        revision=revision,
        title="杭州五日",
        days=[
            ItineraryDay(
                day=1,
                date=date(2026, 12, 20),
                items=[
                    ItineraryItem(
                        item_id="item-1",
                        kind=ItineraryItemType.ATTRACTION,
                        title="西湖",
                        start_at=_dt(9),
                        end_at=_dt(11),
                        information_status=InformationStatus.LIVE_VERIFIED,
                    )
                ],
            )
        ],
        budget=Budget(
            lines=[BudgetLine(category=BudgetCategory.TICKETS, label="门票", amount=100)],
            total=100,
            per_person=50,
            limit=5000,
            within_budget=True,
        ),
    )


def _issue(code: str = "time_conflict", item_id: str | None = "item-1") -> ValidationIssue:
    return ValidationIssue(
        code=code,
        message=f"{code} message",
        layer=ErrorLayer.SEMANTIC,
        item_id=item_id,
    )


def test_travel_request_schema_and_json_roundtrip() -> None:
    request = _request()
    assert request.constraints.is_complete
    assert request.constraints.date_range is not None
    assert request.constraints.date_range.nights == 4
    dumped = request.model_dump(mode="json")
    assert TravelRequest.model_validate(dumped) == request


def test_cost_known_and_budget_unconfirmed_fields_default_for_compatibility() -> None:
    item = ItineraryItem(
        item_id="item-default",
        kind=ItineraryItemType.ATTRACTION,
        title="免费博物馆",
        start_at=_dt(9),
        information_status=InformationStatus.LIVE_VERIFIED,
    )
    line = BudgetLine(
        category=BudgetCategory.TICKETS,
        label="免费博物馆",
        amount=0.0,
    )
    budget = Budget()

    assert item.cost_known is True
    assert line.cost_known is True
    assert budget.unconfirmed_count == 0
    assert budget.unconfirmed_labels == []

    unknown_item = item.model_copy(update={"cost_known": False})
    assert unknown_item.model_dump(mode="json")["cost_known"] is False


def test_schema_validation_rejects_invalid_values() -> None:
    with pytest.raises(ValidationError):
        DateRange(start_date=date(2026, 12, 24), end_date=date(2026, 12, 20))
    with pytest.raises(ValidationError):
        BudgetRange(min_amount=5000, max_amount=2000)
    with pytest.raises(ValidationError):
        Constraints(travelers=0)
    with pytest.raises(ValidationError):
        TravelRequest(raw_input="")
    with pytest.raises(ValidationError):
        TravelRequest(raw_input="ok", unknown_field="nope")  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        Evidence(
            evidence_id="ev-1",
            provider="amap",
            capability=Capability.POI,
            status="unknown",  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        ItineraryItem(
            item_id="item-1",
            kind=ItineraryItemType.ATTRACTION,
            title="西湖",
            start_at=_dt(11),
            end_at=_dt(9),
            information_status=InformationStatus.LIVE_VERIFIED,
        )


def test_candidate_ticket_and_params_validation() -> None:
    candidate = _candidate()
    assert candidate.key == ("amap", "poi-1")
    assert candidate.booking_status is BookingStatus.NOT_BOOKED
    assert candidate.link_type.value == "none"

    with pytest.raises(ValidationError):
        SaveItineraryParams(
            trip_id="trip-1",
            revision=1,
            output_dir="output/trip-1",
            formats=["md", "json", "pdf", "docx", "html", "txt", "csv"],
            content_hash="sha256:abc",
            overwrite_policy=OverwritePolicy.REJECT_IF_EXISTS,
        )
    with pytest.raises(ValidationError):
        SaveItineraryParams(
            trip_id="trip-1",
            revision=1,
            output_dir="output/trip-1",
            formats=["md"],
            content_hash="sha256:abc",
            overwrite_policy="always",  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        SaveItineraryParams(
            trip_id="trip-1",
            revision=1,
            output_dir="output/trip-1",
            formats=["md"],
            content_hash="sha256:abc",
            unexpected=True,  # type: ignore[call-arg]
        )


def test_approval_request_response_and_state() -> None:
    params = SaveItineraryParams(
        trip_id="trip-2026-001",
        revision=2,
        output_dir="output/trip-2026-001",
        formats=["md", "json"],
        content_hash="sha256:deadbeef",
        overwrite_policy=OverwritePolicy.REJECT_IF_EXISTS,
    )
    request = ApprovalRequest(params=params, round=1)
    assert request.action == "save-itinerary"
    assert request.required_scope == "itinerary:write"

    with pytest.raises(ValidationError):
        ApprovalResponse(approval_id=request.approval_id, decision=ApprovalDecision.REJECT)
    response = ApprovalResponse(
        approval_id=request.approval_id,
        decision=ApprovalDecision.REJECT,
        feedback="酒店太贵，换一家",
    )
    assert response.feedback == "酒店太贵，换一家"

    approved = ApprovalResponse(
        approval_id=request.approval_id,
        decision=ApprovalDecision.APPROVE,
        granted_scopes=["itinerary:write"],
    )
    state = ApprovalState(
        status=ApprovalStatus.APPROVED,
        request=request,
        response=approved,
        round=1,
        granted_scopes=approved.granted_scopes,
    )
    assert state.request is not None
    assert state.request.params.revision == 2
    assert state.granted_scopes == ["itinerary:write"]


def test_research_protocol_and_agent_eval_models() -> None:
    task = ResearchTask(
        destinations=["杭州"],
        date_range=_date_range(),
        origin="上海",
        travelers=2,
        required_capabilities=[Capability.TRAIN, Capability.POI],
        tool_budget=12,
        freshness_requirements=[
            FreshnessRequirement(capability=Capability.TRAIN, max_age_seconds=600)
        ],
    )
    assert task.tool_budget == 12
    assert task.freshness_requirements[0].capability is Capability.TRAIN

    with pytest.raises(ValidationError):
        ResearchTask(destinations=["杭州"], origin="上海")  # type: ignore[call-arg]

    result = ResearchResult(
        task_id=task.task_id,
        status=ResearchStatus.PARTIAL,
        candidates=[_candidate()],
        evidence=[_evidence()],
        warnings=["酒店价格来自缓存"],
        failed_capabilities=[Capability.HOTEL],
    )
    assert result.status is ResearchStatus.PARTIAL
    assert result.candidates[0].provider == "amap"

    agent_result = AgentResult(
        agent=AgentRole.VALIDATOR,
        status=AgentStatus.SUCCESS,
        task_id="trip-task-1",
        itinerary=_itinerary(),
        validation=ValidationReport(status=ValidationStatus.PASS, revision=1),
        errors=[
            AgentError(
                layer=ErrorLayer.EXECUTION,
                code="train_mcp_302",
                message="12306 返回 302",
                retryable=True,
                capability=Capability.TRAIN,
            )
        ],
        next_node="awaiting_approval",
    )
    assert agent_result.errors[0].layer is ErrorLayer.EXECUTION
    assert agent_result.validation is not None


def test_merge_by_evidence_id_deduplicates_and_latest_wins() -> None:
    old = _evidence("ev-1", status=EvidenceStatus.CACHED, fetched_hour=9)
    other = _evidence("ev-2", capability=Capability.HOTEL)
    updated = _evidence("ev-1", status=EvidenceStatus.LIVE, fetched_hour=10)

    merged = merge_by_evidence_id([old, other], [updated])

    assert [item.evidence_id for item in merged] == ["ev-1", "ev-2"]
    assert merged[0].status is EvidenceStatus.LIVE
    assert merged[1].capability is Capability.HOTEL


def test_merge_by_provider_external_id_deduplicates_and_unions_evidence() -> None:
    first = _candidate("poi-1", provider="amap", evidence_ids=["ev-1"])
    second = _candidate("poi-2", provider="amap", evidence_ids=["ev-2"])
    duplicate = _candidate("poi-1", provider="amap", evidence_ids=["ev-3"]).model_copy(
        update={"name": "西湖景区"}
    )
    same_external_other_provider = _candidate("poi-1", provider="trip", evidence_ids=["ev-4"])

    merged = merge_by_provider_external_id(
        [first, second], [duplicate, same_external_other_provider]
    )

    assert [candidate.key for candidate in merged] == [
        ("amap", "poi-1"),
        ("amap", "poi-2"),
        ("trip", "poi-1"),
    ]
    assert merged[0].name == "西湖景区"
    assert merged[0].evidence_ids == ["ev-1", "ev-3"]


def test_merge_validation_merges_issues_by_code_and_item_id() -> None:
    old_report = ValidationReport(
        status=ValidationStatus.PASS,
        revision=1,
        hard_errors=[_issue("budget_overrun")],
        warnings=[_issue("time_conflict")],
        evidence_gaps=[
            EvidenceGap(
                code="missing_evidence",
                item_id="item-2",
                capability=Capability.HOTEL,
                description="缺少酒店证据",
            )
        ],
        suggested_actions=["补查酒店"],
        reviewed_at=_dt(9),
    )
    new_report = ValidationReport(
        status=ValidationStatus.NEEDS_REPAIR,
        revision=2,
        hard_errors=[
            _issue("time_conflict").model_copy(update={"message": "时间重叠"}),
            _issue("missing_ticket", item_id=None),
        ],
        warnings=[_issue("long_walk")],
        evidence_gaps=[
            EvidenceGap(
                code="missing_evidence",
                item_id="item-1",
                capability=Capability.TICKET,
                description="缺少门票证据",
            )
        ],
        suggested_actions=["调整西湖时间", "补查门票"],
        reviewed_at=_dt(10),
    )

    merged = merge_by_issue_code_and_item_id(old_report, new_report)

    assert merged is not None
    assert merged.status is ValidationStatus.NEEDS_REPAIR
    assert merged.revision == 2
    assert merged.reviewed_at == _dt(10)
    assert merged.suggested_actions == ["调整西湖时间", "补查门票"]
    assert [issue.code for issue in merged.hard_errors] == [
        "budget_overrun",
        "time_conflict",
        "missing_ticket",
    ]
    assert merged.hard_errors[1].message == "时间重叠"
    assert [issue.code for issue in merged.warnings] == ["long_walk"]
    assert [gap.item_id for gap in merged.evidence_gaps] == ["item-2", "item-1"]
    assert merge_by_issue_code_and_item_id(None, new_report) == new_report
    assert merge_by_issue_code_and_item_id(old_report, None) == old_report


def test_merge_runtime_overwrites_status_and_appends_unique_trace() -> None:
    trace_a = NodeTrace(node="clarify", event="completed", timestamp=_dt(9))
    trace_b = NodeTrace(node="research", event="completed", timestamp=_dt(10))
    current = RuntimeState(
        status=WorkflowStatus.CLARIFYING,
        next_node="clarify",
        last_step="init",
        progress=0.1,
        node_trace=[trace_a],
        metrics=Metrics(llm_calls=1),
    )
    new = RuntimeState(
        status=WorkflowStatus.RESEARCHING,
        next_node="research",
        last_step="plan",
        progress=0.4,
        repair_count=1,
        node_trace=[trace_a, trace_b],
        metrics=Metrics(llm_calls=3, tool_calls=5),
    )

    merged = merge_runtime(current, new)

    assert merged.status is WorkflowStatus.RESEARCHING
    assert merged.next_node == "research"
    assert merged.last_step == "plan"
    assert merged.progress == 0.4
    assert merged.repair_count == 1
    assert merged.metrics.llm_calls == 3
    assert merged.metrics.tool_calls == 5
    assert [trace.node for trace in merged.node_trace] == ["clarify", "research"]


def test_parent_state_has_exactly_eight_fields_with_reducers() -> None:
    assert len(STATE_FIELDS) == 8
    annotations = get_type_hints(ParentState, include_extras=True)
    assert set(annotations) == {
        "request",
        "research_task",
        "evidence",
        "candidates",
        "itinerary",
        "validation",
        "approval",
        "runtime",
    }
    expected_reducers = {
        "request": replace,
        "research_task": replace,
        "evidence": merge_by_evidence_id,
        "candidates": merge_by_provider_external_id,
        "itinerary": replace,
        "validation": merge_by_issue_code_and_item_id,
        "approval": replace,
        "runtime": merge_runtime,
    }
    for field_name, reducer in expected_reducers.items():
        annotation = annotations[field_name]
        assert get_origin(annotation) is Annotated
        assert reducer in get_args(annotation)[1:]


def test_parent_state_overwrite_and_append_semantics() -> None:
    initial = create_initial_state(_request())
    assert set(initial) == set(STATE_FIELDS)
    assert initial["runtime"].status is WorkflowStatus.CLARIFYING
    assert initial["evidence"] == []

    updated_request = _request().model_copy(update={"request_id": "req-2"})
    itinerary = _itinerary(revision=1)
    approval = ApprovalState(status=ApprovalStatus.PENDING, round=1)
    research_task = ResearchTask(
        destinations=["杭州"],
        date_range=_date_range(),
        origin="上海",
        travelers=2,
    )

    after_first = merge_parent_state(
        initial,
        ParentState(
            request=updated_request,
            research_task=research_task,
            evidence=[_evidence("ev-1")],
            candidates=[_candidate("poi-1", evidence_ids=["ev-1"])],
            itinerary=itinerary,
            approval=approval,
            runtime=RuntimeState(status=WorkflowStatus.RESEARCHING, progress=0.3),
        ),
    )

    assert after_first["request"].request_id == "req-2"
    assert after_first["research_task"] == research_task
    assert after_first["itinerary"] == itinerary
    assert after_first["approval"] == approval
    assert after_first["runtime"].status is WorkflowStatus.RESEARCHING
    assert [item.evidence_id for item in after_first["evidence"]] == ["ev-1"]

    validation_v1 = ValidationReport(
        status=ValidationStatus.NEEDS_REPAIR,
        hard_errors=[_issue("budget_overrun")],
    )
    after_second = merge_parent_state(
        after_first,
        ParentState(
            evidence=[_evidence("ev-1", status=EvidenceStatus.CONFLICTING), _evidence("ev-2")],
            candidates=[_candidate("poi-1", evidence_ids=["ev-2"]), _candidate("poi-2")],
            itinerary=_itinerary(revision=2),
            validation=validation_v1,
            runtime=RuntimeState(
                status=WorkflowStatus.VALIDATING,
                progress=0.7,
                node_trace=[NodeTrace(node="validate", timestamp=_dt(11))],
            ),
        ),
    )

    assert [item.evidence_id for item in after_second["evidence"]] == ["ev-1", "ev-2"]
    assert after_second["evidence"][0].status is EvidenceStatus.CONFLICTING
    assert [candidate.external_id for candidate in after_second["candidates"]] == ["poi-1", "poi-2"]
    assert after_second["candidates"][0].evidence_ids == ["ev-1", "ev-2"]
    assert after_second["itinerary"] is not None
    assert after_second["itinerary"].revision == 2
    assert after_second["approval"] == approval
    assert after_second["runtime"].status is WorkflowStatus.VALIDATING
    assert after_second["runtime"].progress == 0.7
    assert [trace.node for trace in after_second["runtime"].node_trace] == ["validate"]

    validation_v2 = ValidationReport(
        status=ValidationStatus.PASS,
        hard_errors=[_issue("budget_overrun").model_copy(update={"message": "已修复"})],
    )
    after_third = merge_parent_state(after_second, ParentState(validation=validation_v2))

    assert after_third["validation"] is not None
    assert after_third["validation"].status is ValidationStatus.PASS
    assert after_third["validation"].hard_errors[0].message == "已修复"
    assert after_third["request"].request_id == "req-2"
    assert after_third["itinerary"] is not None
    assert after_third["itinerary"].revision == 2
