"""Tests for the 12-task evaluation runner, baseline and report output."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evaluation.models import ErrorLayer, EvalCategory, EvalResult  # noqa: E402
from travel_agent.evaluation import report as report_module  # noqa: E402
from travel_agent.evaluation import runner  # noqa: E402


@pytest.fixture(scope="module")
def multi_results() -> list[EvalResult]:
    return runner.run_evaluation("multi_agent")


@pytest.fixture(scope="module")
def single_results() -> list[EvalResult]:
    return runner.run_evaluation("single_agent")


@pytest.fixture(scope="module")
def tasks() -> list[Any]:
    return runner.load_tasks()


def test_load_tasks_has_twelve_tasks_and_three_categories() -> None:
    tasks = runner.load_tasks()
    assert len(tasks) == 12
    ids = [task.id for task in tasks]
    assert len(ids) == len(set(ids))
    counts = {category: 0 for category in EvalCategory}
    for task in tasks:
        counts[task.category] += 1
    assert counts[EvalCategory.NORMAL] == 5
    assert counts[EvalCategory.BACK_EDGE] == 4
    assert counts[EvalCategory.NEGATIVE] == 3


def test_multi_agent_records_all_metrics_fields_and_error_layers(
    multi_results: list[EvalResult],
    tasks: list[Any],
) -> None:
    assert len(multi_results) == 12
    by_id = {result.task_id: result for result in multi_results}
    assert set(by_id) == {task.id for task in tasks}

    for result in multi_results:
        assert result.agent_rounds >= 0
        assert result.tool_calls >= 0
        assert result.duration_ms >= 0
        assert result.total_tokens >= 0
        assert result.repair_count >= 0
        assert result.approval_rounds >= 0
        assert result.duplicate_tool_calls == 0
        assert result.completed is True
        assert result.failure_reason is None
        assert result.error_layer is not None or result.task_id.startswith("normal-")

    for task in tasks:
        result = by_id[task.id]
        if task.category is EvalCategory.NORMAL:
            assert result.completed is True
            assert result.error_layer is None
            assert result.approval_rounds == 1
            assert result.repair_count == 0
            assert result.tool_calls > 0
        elif task.category is EvalCategory.BACK_EDGE:
            assert result.completed is True
            assert result.error_layer is task.expected_error_layer
            assert result.repair_count >= 1
            assert result.tool_calls > 0
        else:
            assert result.completed is True
            assert result.error_layer is task.expected_error_layer

    assert by_id["backedge-01"].approval_rounds == 2
    assert by_id["backedge-02"].error_layer is ErrorLayer.EXECUTION
    assert by_id["backedge-03"].error_layer is ErrorLayer.SEMANTIC
    assert by_id["backedge-04"].error_layer is ErrorLayer.RESULT
    assert by_id["negative-01"].error_layer is ErrorLayer.PARAMETER
    assert by_id["negative-01"].tool_calls == 0
    assert by_id["negative-02"].error_layer is ErrorLayer.SEMANTIC
    assert by_id["negative-02"].tool_calls == 0
    assert by_id["negative-03"].error_layer is ErrorLayer.RESULT
    assert by_id["negative-03"].approval_rounds == 0
    assert by_id["negative-03"].repair_count == 1


def test_single_agent_baseline_uses_same_tasks_but_fails_backedge_repairs(
    single_results: list[EvalResult],
) -> None:
    assert len(single_results) == 12
    by_id = {result.task_id: result for result in single_results}
    for result in single_results:
        assert result.duplicate_tool_calls == 0
        assert result.repair_count == 0
        if result.task_id.startswith("normal-"):
            assert result.completed is True
            assert result.error_layer is None
            assert result.approval_rounds == 1
        if result.task_id.startswith("negative-"):
            assert result.completed is True
        if result.task_id.startswith("backedge-"):
            assert result.completed is False
            assert result.failure_reason
            assert result.error_layer is not None
    assert by_id["backedge-01"].error_layer is ErrorLayer.RESULT
    assert by_id["backedge-02"].error_layer is ErrorLayer.EXECUTION
    assert by_id["backedge-03"].error_layer is ErrorLayer.SEMANTIC
    assert by_id["backedge-04"].error_layer is ErrorLayer.RESULT


def test_reports_have_success_metrics_error_distribution_and_same_controls(
    multi_results: list[EvalResult],
    single_results: list[EvalResult],
    tasks: list[Any],
) -> None:
    fixed_time = "2026-12-15T00:00:00+00:00"
    improved = report_module.build_report(
        multi_results,
        mode="multi_agent",
        tasks=tasks,
        run_at=fixed_time,
    )
    baseline = report_module.build_report(
        single_results,
        mode="single_agent",
        tasks=tasks,
        run_at=fixed_time,
    )

    improved_meta = improved["metadata"]
    baseline_meta = baseline["metadata"]
    for key in (
        "model",
        "model_version",
        "prompt_version",
        "tool_version",
        "dataset_version",
        "conditions",
    ):
        assert improved_meta[key] == baseline_meta[key]
    assert improved_meta["mode"] != baseline_meta["mode"]
    assert improved["orchestration"] != baseline["orchestration"]
    assert improved_meta["conditions"]["fake_tools"] is True
    assert improved_meta["conditions"]["network_access"] is False
    assert improved_meta["conditions"]["real_api_keys"] is False
    assert improved_meta["conditions"]["write_handler"] == "fake_write_handler"

    summary = improved["summary"]
    assert summary["total"] == 12
    assert summary["completed"] == 12
    assert summary["success_rate"] == 1.0
    assert summary["by_category"]["normal"]["total"] == 5
    assert summary["by_category"]["back_edge"]["total"] == 4
    assert summary["by_category"]["negative"]["total"] == 3
    for field in (
        "agent_rounds",
        "tool_calls",
        "duration_ms",
        "total_tokens",
        "repair_count",
        "approval_rounds",
        "duplicate_tool_calls",
        "estimated_cost",
    ):
        stats = summary["metrics"][field]
        assert {"mean", "median", "total"} <= set(stats)
    distribution = summary["error_layer_distribution"]
    assert set(distribution) == {layer.value for layer in ErrorLayer}
    for task in tasks:
        if task.expected_error_layer is not None:
            assert distribution[task.expected_error_layer.value] >= 1

    baseline_summary = baseline["summary"]
    assert baseline_summary["success_rate"] < summary["success_rate"]
    assert baseline_summary["metrics"]["repair_count"]["total"] == 0
    assert summary["metrics"]["repair_count"]["total"] > 0
    assert summary["metrics"]["agent_rounds"]["mean"] > 0

    markdown = report_module.render_markdown(improved)
    assert "# 旅游 Agent 评估结果" in markdown
    assert "指标统计（均值 / 中位数）" in markdown
    assert "错误层分布" in markdown
    assert "backedge-02" in markdown
    comparison = report_module.render_comparison_markdown(baseline, improved)
    assert "基线 vs 改进版评估对照" in comparison
    assert "完成率" in comparison

    dumped = report_module.to_json(improved)
    parsed = json.loads(dumped)
    assert parsed["summary"]["total"] == 12
    assert len(parsed["results"]) == 12


def test_cli_writes_json_and_markdown(
    tmp_path: Path,
    multi_results: list[EvalResult],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(runner, "run_evaluation", lambda *args, **kwargs: multi_results)
    json_path = tmp_path / "eval-results.json"
    md_path = tmp_path / "eval-results.md"
    exit_code = runner.main(
        [
            "--mode",
            "multi_agent",
            "--output",
            str(json_path),
            "--markdown-output",
            str(md_path),
        ]
    )
    assert exit_code == 0
    captured = capsys.readouterr()
    assert str(json_path) in captured.out
    data = json.loads(json_path.read_text(encoding="utf-8"))
    assert data["mode"] == "multi_agent"
    assert data["summary"]["total"] == 12
    assert len(data["results"]) == 12
    assert "旅游 Agent 评估结果" in md_path.read_text(encoding="utf-8")
