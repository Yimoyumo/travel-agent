"""SQLite checkpoint recovery and write idempotency replay tests."""

from __future__ import annotations

import json
import os
import subprocess
import sys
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
    save_tool_context,
)
from langgraph.types import Command

from travel_agent.domain import (
    ApprovalStatus,
    OverwritePolicy,
    SaveItineraryParams,
    WorkflowStatus,
    create_initial_state,
)
from travel_agent.graph import make_thread_config


def _child_script() -> str:
    return """
import json
import sys
from pathlib import Path

from graph_support import (
    approval_verifier_for,
    extract_interrupt,
    make_builder,
    make_complete_request,
    make_fake_tools,
    make_gateway,
    register_tools,
)
from travel_agent.domain import create_initial_state
from travel_agent.graph import make_thread_config

base = Path(sys.argv[1])
tools = make_fake_tools()
registry = register_tools(tools)
gateway = make_gateway(
    registry,
    idempotency_path=base / "idem.sqlite",
    approval_verifier=approval_verifier_for({}),
)
with make_builder(
    gateway,
    checkpoint_path=base / "checkpoints.sqlite",
    output_dir=base / "output",
) as builder:
    graph = builder.compile()
    config = make_thread_config("thread-cross-process")
    response = graph.invoke(
        create_initial_state(make_complete_request(request_id="req-cross-process")),
        config,
    )
    payload = extract_interrupt(response)
    state = graph.get_state(config).values
    summary = {
        "approval_id": payload["approval_id"],
        "revision": payload["params"]["revision"],
        "interrupt_type": payload["type"],
        "trace": [entry.node for entry in state["runtime"].node_trace],
        "itinerary_revision": state["itinerary"].revision,
        "paused_next_node": state["runtime"].next_node,
        "read_calls": tools["search-pois"].call_count,
    }
(base / "paused.json").write_text(
    json.dumps(summary, ensure_ascii=False),
    encoding="utf-8",
)
"""


def test_cross_process_sqlite_pause_resume_does_not_rerun_research(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    script = tmp_path / "process_a.py"
    script.write_text(_child_script(), encoding="utf-8")
    env = dict(os.environ)
    existing = env.get("PYTHONPATH", "")
    parts = [str(root / "src"), str(root / "tests")]
    if existing:
        parts.append(existing)
    env["PYTHONPATH"] = os.pathsep.join(parts)

    completed = subprocess.run(
        [sys.executable, str(script), str(tmp_path)],
        cwd=str(root),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr + completed.stdout
    paused = json.loads((tmp_path / "paused.json").read_text(encoding="utf-8"))
    assert paused["interrupt_type"] == "approval"
    assert paused["paused_next_node"] == "approval"
    assert paused["itinerary_revision"] == 1
    assert paused["read_calls"] > 0
    assert "research" in paused["trace"]
    assert "approval" not in paused["trace"]

    # Parent process is process B: empty fake-tool call counters and a new SQLite
    # checkpointer connection load the same thread_id from disk.
    tools = make_fake_tools()
    registry = register_tools(tools)
    expected = {
        "approval_id": paused["approval_id"],
        "revision": str(paused["revision"]),
    }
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
        config = make_thread_config("thread-cross-process")
        loaded = graph.get_state(config)
        assert loaded.values["runtime"].next_node == "approval"
        assert loaded.values["request"].request_id == "req-cross-process"
        assert loaded.values["itinerary"].revision == 1

        final = graph.invoke(Command(resume={"decision": "approve"}), config)

    assert final["request"].request_id == "req-cross-process"
    assert final["runtime"].status is WorkflowStatus.COMPLETED
    assert final["approval"].status is ApprovalStatus.APPROVED
    assert final["runtime"].progress == 1.0
    for tool_name in ("search-trains", "search-pois", "search-weather", "search-hotels"):
        assert tools[tool_name].call_count == 0
    assert tools["save-itinerary"].call_count == 1
    trace_nodes = [entry.node for entry in final["runtime"].node_trace]
    assert "approval" in trace_nodes
    assert "save" in trace_nodes
    assert trace_nodes.count("research") == 1


async def test_sqlite_idempotency_store_replays_write_after_restart(tmp_path: Path) -> None:
    idem_path = tmp_path / "idem.sqlite"
    verifier = approval_verifier_for(
        {"approval_id": "approval-idem-1", "revision": "3"}
    )

    tools_a = make_fake_tools()
    gateway_a = make_gateway(
        register_tools(tools_a),
        idempotency_path=idem_path,
        approval_verifier=verifier,
    )
    params = SaveItineraryParams(
        trip_id="trip-idem-1",
        revision=3,
        output_dir="output/trip-idem-1",
        formats=["md", "json"],
        content_hash="sha256:abc123",
        overwrite_policy=OverwritePolicy.REJECT_IF_EXISTS,
    )
    context = save_tool_context(approval_id="approval-idem-1", trip_id="trip-idem-1")

    first = await gateway_a.execute("save-itinerary", params.model_dump(mode="json"), context)
    assert first.success is True
    assert first.idempotent_replay is False
    assert tools_a["save-itinerary"].call_count == 1

    # New gateway/handler instances point at the same SQLite idempotency store,
    # simulating a process restart before a duplicate write call.
    tools_b = make_fake_tools()
    gateway_b = make_gateway(
        register_tools(tools_b),
        idempotency_path=idem_path,
        approval_verifier=verifier,
    )
    second = await gateway_b.execute("save-itinerary", params.model_dump(mode="json"), context)

    assert second.success is True
    assert second.idempotent_replay is True
    assert second.data == first.data
    assert tools_b["save-itinerary"].call_count == 0
    assert gateway_b.audit.events[-1].event == "idempotent_replay"


async def test_recovered_thread_duplicate_write_replays_without_second_execution(
    tmp_path: Path,
) -> None:
    """Resume once, then replay the same approval write from a fresh process view."""

    tools = make_fake_tools()
    expected: dict[str, str] = {}
    verifier = approval_verifier_for(expected)
    gateway = make_gateway(
        register_tools(tools),
        idempotency_path=tmp_path / "idem.sqlite",
        approval_verifier=verifier,
    )
    with make_builder(
        gateway,
        checkpoint_path=tmp_path / "checkpoints.sqlite",
        output_dir=tmp_path / "output",
    ) as builder:
        graph = builder.compile()
        config = make_thread_config("thread-idem-graph")
        paused = graph.invoke(
            create_initial_state(make_complete_request(request_id="req-idem-graph")),
            config,
        )
        payload = extract_interrupt(paused)
        expected["approval_id"] = payload["approval_id"]
        expected["revision"] = str(payload["params"]["revision"])
        final = graph.invoke(Command(resume={"decision": "approve"}), config)
        assert final["runtime"].status is WorkflowStatus.COMPLETED
        assert tools["save-itinerary"].call_count == 1
        saved_params = dict(tools["save-itinerary"].calls[0][0])
        saved_context: Any = tools["save-itinerary"].calls[0][1]

    # Simulate duplicate recovery write with a brand-new gateway/handler using the
    # same SQLite idempotency store: the handler must not execute a second time.
    tools_after_restart = make_fake_tools()
    gateway_after_restart = make_gateway(
        register_tools(tools_after_restart),
        idempotency_path=tmp_path / "idem.sqlite",
        approval_verifier=verifier,
    )
    replay = await gateway_after_restart.execute(
        "save-itinerary",
        saved_params,
        saved_context,
    )
    assert replay.success is True
    assert replay.idempotent_replay is True
    assert tools_after_restart["save-itinerary"].call_count == 0
