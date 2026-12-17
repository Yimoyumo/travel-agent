"""Structure and compatibility tests for the split evaluation scenarios package."""

from __future__ import annotations

from importlib import import_module
from pathlib import Path

from graph_support import make_complete_request

from travel_agent.evaluation.dataset import load_tasks
from travel_agent.evaluation.scenarios import (
    ScenarioData,
    TaskToolkit,
    _scenario_for,
    build_task_toolkit,
)

PACKAGE_DIR = Path(_scenario_for.__code__.co_filename).parent


def test_scenarios_import_path_resolves_to_package_exports() -> None:
    package = import_module("travel_agent.evaluation.scenarios")

    assert Path(package.__file__ or "").name == "__init__.py"
    assert Path(package.__file__ or "").parent.name == "scenarios"
    assert package.__all__ == ["ScenarioData", "TaskToolkit", "build_task_toolkit"]
    assert package.build_task_toolkit is build_task_toolkit
    assert package.ScenarioData is ScenarioData
    assert package.TaskToolkit is TaskToolkit
    assert callable(package._duplicate_tool_calls)
    assert callable(package._tool_error_layers)


def test_scenarios_package_modules_stay_within_size_budget() -> None:
    expected_modules = {
        "__init__.py",
        "back_edge.py",
        "common.py",
        "negative.py",
        "normal.py",
        "resolver.py",
        "toolkit.py",
    }
    modules = {path.name for path in PACKAGE_DIR.glob("*.py")}

    assert expected_modules <= modules
    for path in PACKAGE_DIR.glob("*.py"):
        line_count = len(path.read_text(encoding="utf-8").splitlines())
        assert line_count <= 450, (path.name, line_count)
        first_line = path.read_text(encoding="utf-8").splitlines()[0]
        assert first_line.startswith('"""'), path.name


def test_all_twelve_tasks_resolve_to_matching_category_scenarios() -> None:
    request = make_complete_request()
    tasks = load_tasks()
    expected_train_ids = {
        "normal-01": "train-g2",
        "normal-02": "train-g7301",
        "normal-03": "train-g8501",
        "normal-04": "train-g1901",
        "normal-05": "train-d6201",
        "backedge-01": "train-g7301",
        "backedge-02": None,
        "backedge-03": "train-g7002",
        "backedge-04": "train-g2",
        "negative-01": "train-generic",
        "negative-02": "train-generic",
        "negative-03": "train-z164",
    }

    assert {task.id for task in tasks} == set(expected_train_ids)
    for task in tasks:
        scenario = _scenario_for(task, request)
        assert isinstance(scenario, ScenarioData)
        assert scenario.destination == "杭州"
        assert scenario.train_responses
        assert scenario.poi_responses
        assert scenario.hotel_responses
        train_id = expected_train_ids[task.id]
        if train_id is not None:
            assert scenario.train_responses[0][0]["id"] == train_id
