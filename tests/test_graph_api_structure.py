"""Structure and import-compatibility tests for split graph and API modules."""

from __future__ import annotations

import importlib
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[1] / "src" / "travel_agent"
GRAPH_DIR = PACKAGE_ROOT / "graph"
API_DIR = PACKAGE_ROOT / "api"


def test_graph_builder_facade_preserves_public_and_private_imports() -> None:
    builder = importlib.import_module("travel_agent.graph.builder")
    runtime = importlib.import_module("travel_agent.graph.runtime")
    graph_package = importlib.import_module("travel_agent.graph")

    for name in (
        "TravelGraphBuilder",
        "make_thread_config",
        "run_coroutine_sync",
        "_parse_approval_response",
        "_coerce_decision",
    ):
        assert hasattr(builder, name), f"graph.builder missing {name}"

    assert builder.make_thread_config is runtime.make_thread_config
    assert builder.run_coroutine_sync is runtime.run_coroutine_sync
    assert graph_package.TravelGraphBuilder is builder.TravelGraphBuilder
    assert graph_package.make_thread_config is runtime.make_thread_config

    expected_methods = (
        "_clarify_node",
        "_ask_clarification_node",
        "_after_clarify",
        "_research_node",
        "_plan_node",
        "_after_plan",
        "_enrich_node",
        "_after_enrich",
        "_validate_node",
        "_after_validate",
        "_repair_node",
        "_after_repair",
        "_request_approval_node",
        "_approval_node",
        "_after_approval",
        "_save_node",
        "_runtime",
        "compile",
        "build",
        "close",
    )
    for method in expected_methods:
        assert callable(getattr(builder.TravelGraphBuilder, method)), method


def test_api_service_facade_preserves_imports_and_helpers() -> None:
    service = importlib.import_module("travel_agent.api.service")
    bootstrap = importlib.import_module("travel_agent.api.bootstrap")
    errors = importlib.import_module("travel_agent.api.errors")
    trips = importlib.import_module("travel_agent.api.trips")
    views = importlib.import_module("travel_agent.api.views")

    for name in (
        "ApiService",
        "InvalidResumeError",
        "PackageNotFoundError",
        "ReplanNotAllowedError",
        "TravelService",
        "TravelServiceError",
        "TripNotFoundError",
        "TripService",
        "Verifier",
        "_CAPABILITY_SERVERS",
        "_DEFAULT_CREATE_CHAT_MODEL",
        "create_chat_model",
        "_capability_for_spec",
        "_get_field",
        "_model_or_none",
        "_request_id_for_trip",
        "_result_values",
        "_snapshot_tasks",
        "_snapshot_values",
        "_status_from_interrupts",
        "_trip_id_for_request_id",
    ):
        assert hasattr(service, name), f"api.service missing {name}"

    for error_name in (
        "TravelServiceError",
        "TripNotFoundError",
        "InvalidResumeError",
        "PackageNotFoundError",
        "ReplanNotAllowedError",
    ):
        assert getattr(service, error_name) is getattr(errors, error_name)

    assert service._CAPABILITY_SERVERS is bootstrap._CAPABILITY_SERVERS
    assert service.create_chat_model is bootstrap.create_chat_model
    assert service._DEFAULT_CREATE_CHAT_MODEL is bootstrap._DEFAULT_CREATE_CHAT_MODEL
    assert service._snapshot_values is views._snapshot_values
    assert service._model_or_none is views._model_or_none
    assert service._request_id_for_trip is trips._request_id_for_trip

    expected_methods = (
        "__init__",
        "create_trip",
        "get_trip",
        "resume_trip",
        "replan_trip",
        "get_package",
        "close",
        "verify_approval",
        "_build_default_registry",
        "_server_availability",
        "_register_mcp_read_tools",
        "_make_mcp_handler",
        "_persist_pending_approval",
        "_build_view",
        "_result_interrupts",
        "_pending_interrupts",
    )
    for method in expected_methods:
        assert callable(getattr(service.TravelService, method)), method


def test_split_graph_and_api_modules_stay_within_size_budget() -> None:
    graph_modules = [
        *sorted((GRAPH_DIR / "nodes").glob("*.py")),
        GRAPH_DIR / "runtime.py",
    ]
    for path in graph_modules:
        line_count = len(path.read_text(encoding="utf-8").splitlines())
        assert line_count <= 450, f"{path.name} has {line_count} lines"
    for facade in (GRAPH_DIR / "builder.py",):
        line_count = len(facade.read_text(encoding="utf-8").splitlines())
        assert line_count <= 300, f"{facade.name} has {line_count} lines"

    for path in (
        API_DIR / "bootstrap.py",
        API_DIR / "errors.py",
        API_DIR / "trips.py",
        API_DIR / "views.py",
    ):
        line_count = len(path.read_text(encoding="utf-8").splitlines())
        assert line_count <= 450, f"{path.name} has {line_count} lines"
    service_lines = len((API_DIR / "service.py").read_text(encoding="utf-8").splitlines())
    assert service_lines <= 300, f"service.py has {service_lines} lines"
