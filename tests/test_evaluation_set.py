import json
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evaluation.models import ErrorLayer, EvalCategory, EvalResult, EvalTask  # noqa: E402

TASKS_FILE = ROOT / "evaluation" / "tasks.json"
REQUIRED_FIELDS = {
    "id",
    "category",
    "input",
    "constraints",
    "expected_behavior",
    "required_capabilities",
    "expected_error_layer",
    "tags",
    "success_criteria",
}


def load_raw_tasks() -> list[dict[str, object]]:
    data = json.loads(TASKS_FILE.read_text(encoding="utf-8"))
    assert isinstance(data, list)
    return data


def load_tasks() -> list[EvalTask]:
    return [EvalTask.model_validate(item) for item in load_raw_tasks()]


def test_task_count_is_twelve() -> None:
    assert len(load_tasks()) == 12


def test_category_counts() -> None:
    tasks = load_tasks()
    counts = {category: 0 for category in EvalCategory}
    for task in tasks:
        counts[task.category] += 1
    assert counts[EvalCategory.NORMAL] == 5
    assert counts[EvalCategory.BACK_EDGE] == 4
    assert counts[EvalCategory.NEGATIVE] == 3


def test_task_ids_are_unique() -> None:
    ids = [task.id for task in load_tasks()]
    assert len(ids) == len(set(ids))


def test_all_tasks_have_complete_fields() -> None:
    raw_tasks = load_raw_tasks()
    for raw in raw_tasks:
        assert REQUIRED_FIELDS.issubset(raw.keys())
        assert raw["id"]
        assert raw["input"]
        assert raw["constraints"]
        assert raw["expected_behavior"]
        assert raw["required_capabilities"]
        assert raw["tags"]
        assert raw["success_criteria"]
        assert "expected_error_layer" in raw


def test_negative_tasks_exist() -> None:
    tasks = load_tasks()
    negative = [task for task in tasks if task.category is EvalCategory.NEGATIVE]
    assert len(negative) == 3
    assert all(task.expected_error_layer is not None for task in negative)
    assert all("negative" in task.tags for task in negative)


def test_error_layers_are_valid_or_null() -> None:
    valid_layers = {layer.value for layer in ErrorLayer}
    for task in load_tasks():
        if task.expected_error_layer is None:
            assert task.category is EvalCategory.NORMAL
        else:
            assert task.expected_error_layer.value in valid_layers


def test_error_layer_enum_has_six_layers() -> None:
    assert [layer.value for layer in ErrorLayer] == [
        "parsing",
        "routing",
        "parameter",
        "semantic",
        "execution",
        "result",
    ]


def test_invalid_task_is_rejected() -> None:
    with pytest.raises(ValidationError):
        EvalTask.model_validate(
            {
                "id": "invalid-01",
                "category": "unknown",
                "input": "test",
                "constraints": ["c"],
                "expected_behavior": "b",
                "required_capabilities": ["search-trains"],
                "expected_error_layer": None,
                "tags": ["t"],
                "success_criteria": ["s"],
            }
        )


def test_eval_result_accepts_metrics_and_error_layer() -> None:
    result = EvalResult(
        task_id="backedge-02",
        completed=False,
        agent_rounds=3,
        tool_calls=8,
        duration_ms=1200,
        total_tokens=500,
        failure_reason="12306 returned 302 after bounded retries",
        error_layer=ErrorLayer.EXECUTION,
        approval_rounds=0,
        duplicate_tool_calls=0,
    )
    assert result.error_layer is ErrorLayer.EXECUTION
    assert result.model_dump()["error_layer"] == "execution"
    assert EvalResult.model_validate_json(result.model_dump_json()) == result


def test_eval_result_rejects_negative_counters() -> None:
    with pytest.raises(ValidationError):
        EvalResult(
            task_id="normal-01",
            completed=True,
            agent_rounds=-1,
            tool_calls=0,
            duration_ms=0,
            total_tokens=0,
        )
