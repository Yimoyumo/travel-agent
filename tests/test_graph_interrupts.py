"""Interrupt/resume tests for clarification and structured approval."""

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
    make_incomplete_request,
    register_tools,
)
from langgraph.types import Command

from travel_agent.domain import (
    STATE_FIELDS,
    ApprovalStatus,
    ValidationStatus,
    WorkflowStatus,
    create_initial_state,
)
from travel_agent.graph import make_thread_config


def _answer_by_question_id(
    questions: list[dict[str, Any]],
    values: dict[str, str],
) -> dict[str, str]:
    answers: dict[str, str] = {}
    for question in questions:
        field = question["field"]
        if field in values:
            answers[question["question_id"]] = values[field]
    return answers


def test_clarification_interrupt_and_resume_reaches_approval(tmp_path: Path) -> None:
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
        config = make_thread_config("thread-clarify")
        paused = graph.invoke(create_initial_state(make_incomplete_request()), config)
        clarification = extract_interrupt(paused)
        assert clarification["type"] == "clarification"
        questions = clarification["questions"]
        assert {question["field"] for question in questions} == {
            "origin",
            "date_range",
            "travelers",
            "budget_range",
            "intercity_transport",
            "local_transport",
            "trip_days",
            "pace",
            "interests",
        }
        assert all(question["prompt"] for question in questions)

        paused_state = graph.get_state(config)
        assert list(paused_state.next) == ["ask_clarification"]
        values = paused_state.values
        assert values["request"].constraints.is_complete is False
        assert values["runtime"].status is WorkflowStatus.CLARIFYING
        assert values["runtime"].next_node == "ask_clarification"
        assert not values["evidence"]
        assert tools["search-pois"].call_count == 0

        answer_payload = _answer_by_question_id(
            questions,
            {
                "origin": "上海",
                "date_range": "2026-12-20 至 2026-12-24",
                "travelers": "2",
                "budget_range": "跳过",
                "intercity_transport": "都可以",
                "local_transport": "跳过",
                "trip_days": "跳过",
                "pace": "跳过",
                "interests": "跳过",
            },
        )
        second_pause = graph.invoke(Command(resume=answer_payload), config)
        approval = extract_interrupt(second_pause)
        assert approval["type"] == "approval"
        assert approval["params"]["revision"] == 1

        approval_state = graph.get_state(config)
        assert list(approval_state.next) == ["approval"]
        values = approval_state.values
        assert set(values) == set(STATE_FIELDS)
        constraints = values["request"].constraints
        assert constraints.is_complete
        assert constraints.origin == "上海"
        assert constraints.destinations == ["杭州"]
        assert constraints.travelers == 2
        assert constraints.date_range is not None
        assert constraints.date_range.start_date.isoformat() == "2026-12-20"
        assert constraints.date_range.end_date.isoformat() == "2026-12-24"
        answered_fields = {
            answer.field for answer in values["request"].clarification_answers
        }
        assert answered_fields == {
            "origin",
            "date_range",
            "travelers",
            "budget_range",
            "intercity_transport",
            "local_transport",
            "trip_days",
            "pace",
            "interests",
        }
        assert values["validation"].status is ValidationStatus.PASS
        assert values["approval"].status is ApprovalStatus.PENDING
        assert values["runtime"].status is WorkflowStatus.AWAITING_APPROVAL
        trace_nodes = [entry.node for entry in values["runtime"].node_trace]
        assert "clarify" in trace_nodes
        assert "research" in trace_nodes
        assert "plan" in trace_nodes
        assert "validate" in trace_nodes
        assert tools["save-itinerary"].call_count == 0

        final = graph.invoke(Command(resume={"decision": "cancel"}), config)

    assert final["runtime"].status is WorkflowStatus.CANCELLED
    assert tools["save-itinerary"].call_count == 0


def test_clarification_can_pause_more_than_once_until_complete(tmp_path: Path) -> None:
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
        config = make_thread_config("thread-clarify-loop")
        paused = graph.invoke(create_initial_state(make_incomplete_request()), config)
        clarification = extract_interrupt(paused)
        questions = clarification["questions"]

        partial_payload = _answer_by_question_id(questions, {"origin": "上海"})
        second_pause = graph.invoke(Command(resume=partial_payload), config)
        second_clarification = extract_interrupt(second_pause)
        assert second_clarification["type"] == "clarification"
        remaining_questions = second_clarification["questions"]
        assert {question["field"] for question in remaining_questions} == {
            "date_range",
            "travelers",
            "budget_range",
            "intercity_transport",
            "local_transport",
            "trip_days",
            "pace",
            "interests",
        }
        paused_values = graph.get_state(config).values
        assert paused_values["request"].constraints.origin == "上海"
        assert paused_values["request"].constraints.is_complete is False
        assert len(paused_values["request"].clarification_answers) == 1
        assert tools["search-pois"].call_count == 0

        remaining_payload = _answer_by_question_id(
            remaining_questions,
            {
                "date_range": "2026-12-20..2026-12-24",
                "travelers": "2",
                "budget_range": "5000",
                "intercity_transport": "火车",
                "local_transport": "公交",
                "trip_days": "5天",
                "pace": "轻松",
                "interests": "美食、博物馆",
            },
        )
        third_pause = graph.invoke(Command(resume=remaining_payload), config)
        approval = extract_interrupt(third_pause)
        assert approval["type"] == "approval"
        final = graph.invoke(Command(resume={"decision": "cancel"}), config)

    assert final["request"].constraints.is_complete
    assert final["runtime"].status is WorkflowStatus.CANCELLED


def test_complete_request_skips_clarification_and_approval_is_structured(
    tmp_path: Path,
) -> None:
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
        config = make_thread_config("thread-structured-approval")
        response = graph.invoke(
            create_initial_state(make_complete_request()),
            config,
        )
        approval = extract_interrupt(response)
        params = approval["params"]
        assert approval["type"] == "approval"
        assert approval["action"] == "save-itinerary"
        assert params["trip_id"].startswith("trip-")
        assert params["revision"] == 1
        assert params["formats"] == ["md", "json", "html", "ics"]
        assert params["content_hash"].startswith("sha256:")
        assert params["overwrite_policy"] == "reject_if_exists"
        assert params["output_dir"].endswith(params["trip_id"])
        assert tools["save-itinerary"].call_count == 0
