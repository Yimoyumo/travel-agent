"""Aggregate evaluation results and render Markdown/JSON reports."""

from __future__ import annotations

import json
import statistics
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from travel_agent.domain.enums import ErrorLayer
from travel_agent.evaluation.dataset import EvalResult as EvalResultModel
from travel_agent.evaluation.dataset import EvalTask as EvalTaskModel
from travel_agent.evaluation.dataset import (
    dataset_version,
    load_tasks,
)
from travel_agent.prompts import EVALUATION_PROMPT_VERSION

MODEL_NAME = "deterministic-fake-agent"
MODEL_VERSION = "v1"
PROMPT_VERSION = EVALUATION_PROMPT_VERSION
TOOL_VERSION = "fake-tools-v1"
ORCHESTRATION_BY_MODE: dict[str, str] = {
    "multi_agent": "planner_research_validator_graph",
    "single_agent": "single_monolithic_executor",
}
METRIC_FIELDS: tuple[tuple[str, str], ...] = (
    ("agent_rounds", "Agent 轮数"),
    ("tool_calls", "工具调用次数"),
    ("duration_ms", "耗时(ms)"),
    ("total_tokens", "总 token"),
    ("repair_count", "修复次数"),
    ("approval_rounds", "审批轮次"),
    ("duplicate_tool_calls", "重复工具调用"),
    ("estimated_cost", "估算成本(USD)"),
)

ReportFormat = Literal["json", "markdown"]


def _numeric_values(results: Sequence[EvalResultModel]) -> dict[str, list[float]]:
    values: dict[str, list[float]] = {
        "agent_rounds": [],
        "tool_calls": [],
        "duration_ms": [],
        "total_tokens": [],
        "repair_count": [],
        "approval_rounds": [],
        "duplicate_tool_calls": [],
    }
    for result in results:
        values["agent_rounds"].append(float(result.agent_rounds))
        values["tool_calls"].append(float(result.tool_calls))
        values["duration_ms"].append(float(result.duration_ms))
        values["total_tokens"].append(float(result.total_tokens))
        values["repair_count"].append(float(result.repair_count))
        values["approval_rounds"].append(float(result.approval_rounds))
        values["duplicate_tool_calls"].append(float(result.duplicate_tool_calls))
    return values


def _metric_stats(values: Sequence[float], *, integer: bool = True) -> dict[str, float]:
    if not values:
        return {"mean": 0.0, "median": 0.0, "total": 0.0}
    mean = statistics.fmean(values)
    median = statistics.median(values)
    total = sum(values)
    if integer:
        return {
            "mean": round(mean, 3),
            "median": round(median, 3),
            "total": int(total),
        }
    return {
        "mean": round(mean, 6),
        "median": round(median, 6),
        "total": round(total, 6),
    }


def aggregate_results(
    results: Sequence[EvalResultModel],
    *,
    tasks: Sequence[EvalTaskModel] | None = None,
    cost_per_1k_tokens: float = 0.0,
) -> dict[str, Any]:
    """Compute completion rates, metric averages/medians and error distributions."""

    if tasks is None:
        tasks = load_tasks()
    categories_by_task = {task.id: task.category.value for task in tasks}
    all_categories = ["normal", "back_edge", "negative"]

    completed = sum(1 for result in results if result.completed)
    total = len(results)

    category_summary: dict[str, dict[str, Any]] = {}
    for category in all_categories:
        ids = {task_id for task_id, value in categories_by_task.items() if value == category}
        bucket = [result for result in results if result.task_id in ids]
        bucket_completed = sum(1 for result in bucket if result.completed)
        category_summary[category] = {
            "total": len(bucket),
            "completed": bucket_completed,
            "success_rate": (bucket_completed / len(bucket)) if bucket else 0.0,
        }
    unknown = [
        result
        for result in results
        if result.task_id not in categories_by_task
    ]
    if unknown:
        bucket_completed = sum(1 for result in unknown if result.completed)
        category_summary["unknown"] = {
            "total": len(unknown),
            "completed": bucket_completed,
            "success_rate": bucket_completed / len(unknown),
        }

    numeric = _numeric_values(results)
    costs = [
        (result.total_tokens / 1000.0) * cost_per_1k_tokens for result in results
    ]
    metric_summary = {
        field: _metric_stats(values) for field, values in numeric.items()
    }
    metric_summary["estimated_cost"] = _metric_stats(costs, integer=False)

    error_layer_distribution: dict[str, int] = {
        layer.value: 0 for layer in ErrorLayer
    }
    for result in results:
        if result.error_layer is not None:
            error_layer_distribution[result.error_layer.value] += 1

    return {
        "total": total,
        "completed": completed,
        "success_rate": (completed / total) if total else 0.0,
        "by_category": category_summary,
        "metrics": metric_summary,
        "estimated_cost_total": round(sum(costs), 6),
        "error_layer_distribution": error_layer_distribution,
    }


def build_report(
    results: Sequence[EvalResultModel],
    *,
    mode: str = "multi_agent",
    tasks: Sequence[EvalTaskModel] | None = None,
    tasks_path: str | Path | None = None,
    model_name: str = MODEL_NAME,
    model_version: str = MODEL_VERSION,
    prompt_version: str = PROMPT_VERSION,
    tool_version: str = TOOL_VERSION,
    run_at: str | None = None,
    cost_per_1k_tokens: float = 0.0,
) -> dict[str, Any]:
    """Build a complete, JSON-serializable evaluation report."""

    if mode not in ORCHESTRATION_BY_MODE:
        raise ValueError(f"unsupported evaluation mode: {mode}")
    if tasks is None:
        tasks = load_tasks(tasks_path)
    dataset_ver = dataset_version(tasks_path)
    generated_at = run_at or datetime.now(UTC).isoformat()
    orchestration = ORCHESTRATION_BY_MODE[mode]
    summary = aggregate_results(
        results,
        tasks=tasks,
        cost_per_1k_tokens=cost_per_1k_tokens,
    )
    metadata: dict[str, Any] = {
        "mode": mode,
        "orchestration": orchestration,
        "model": model_name,
        "model_version": model_version,
        "prompt_version": prompt_version,
        "tool_version": tool_version,
        "dataset_version": dataset_ver,
        "conditions": {
            "dataset": "evaluation/tasks.json",
            "task_count": len(tasks),
            "data_source": "fake_tools",
            "fake_tools": True,
            "network_access": False,
            "real_api_keys": False,
            "write_handler": "fake_write_handler",
            "llm_mode": "deterministic_no_llm_calls",
            "deterministic_services": [
                "PlannerAgent",
                "budget_validation",
                "schedule_validation",
                "deterministic_validator",
            ],
            "cache_policy": "per-task isolated TTL cache; tool spec TTLs unchanged",
            "concurrency": 1,
            "runs": 1,
            "cost_per_1k_tokens": cost_per_1k_tokens,
        },
        "run_at": generated_at,
    }
    return {
        "mode": mode,
        "orchestration": orchestration,
        "metadata": metadata,
        "summary": summary,
        "results": [result.model_dump(mode="json") for result in results],
    }


def _format_number(value: float, *, digits: int = 2) -> str:
    if float(value).is_integer():
        return str(int(value))
    return f"{value:.{digits}f}"


def render_markdown(report: Mapping[str, Any]) -> str:
    """Render an evaluation report as a Markdown result table and analysis."""

    metadata = report.get("metadata", {})
    summary = report.get("summary", {})
    results = report.get("results", [])
    conditions = metadata.get("conditions", {})
    lines: list[str] = [
        "# 旅游 Agent 评估结果",
        "",
        "## 实验条件",
        "",
        f"- 模式：`{report.get('mode', metadata.get('mode', ''))}`",
        f"- 编排方式：`{report.get('orchestration', metadata.get('orchestration', ''))}`",
        f"- 模型：`{metadata.get('model', '')}` ({metadata.get('model_version', '')})",
        f"- 提示词版本：`{metadata.get('prompt_version', '')}`",
        f"- 工具版本：`{metadata.get('tool_version', '')}`",
        f"- 评估集版本：`{metadata.get('dataset_version', '')}`",
        f"- 运行时间：`{metadata.get('run_at', '')}`",
        f"- 数据源：`{conditions.get('data_source', '')}`"
        f"（Fake Tools={conditions.get('fake_tools', '')}，"
        f"网络={conditions.get('network_access', '')}，"
        f"真实 Key={conditions.get('real_api_keys', '')}）",
        f"- 写工具：`{conditions.get('write_handler', '')}`，"
        f"LLM 模式：`{conditions.get('llm_mode', '')}`",
        f"- 缓存策略：{conditions.get('cache_policy', '')}",
        f"- 并发：{conditions.get('concurrency', '')}，"
        f"重复轮次：{conditions.get('runs', '')}",
        "",
        "## 总体汇总",
        "",
        "| 指标 | 数值 |",
        "|---|---:|",
        f"| 任务数 | {summary.get('total', 0)} |",
        f"| 完成数 | {summary.get('completed', 0)} |",
        f"| 完成率 | {summary.get('success_rate', 0.0):.1%} |",
        "",
        "### 分类完成情况",
        "",
        "| 类别 | 完成/总数 | 完成率 |",
        "|---|---:|---:|",
    ]
    by_category = summary.get("by_category", {})
    for category in ("normal", "back_edge", "negative", "unknown"):
        if category not in by_category:
            continue
        item = by_category[category]
        lines.append(
            f"| {category} | {item.get('completed', 0)}/{item.get('total', 0)} | "
            f"{item.get('success_rate', 0.0):.1%} |"
        )

    lines.extend(
        [
            "",
            "### 指标统计（均值 / 中位数）",
            "",
            "| 指标 | 平均值 | 中位数 | 合计 |",
            "|---|---:|---:|---:|",
        ]
    )
    metrics = summary.get("metrics", {})
    for field, label in METRIC_FIELDS:
        stats = metrics.get(field, {})
        lines.append(
            f"| {label} (`{field}`) | "
            f"{_format_number(float(stats.get('mean', 0.0)))} | "
            f"{_format_number(float(stats.get('median', 0.0)))} | "
            f"{_format_number(float(stats.get('total', 0.0)))} |"
        )

    lines.extend(
        [
            "",
            "### 错误层分布",
            "",
            "| 错误层 | 数量 |",
            "|---|---:|",
        ]
    )
    distribution = summary.get("error_layer_distribution", {})
    for layer in ErrorLayer:
        lines.append(f"| {layer.value} | {distribution.get(layer.value, 0)} |")

    lines.extend(
        [
            "",
            "## 逐题结果",
            "",
            "| 任务 | 完成 | 轮数 | 工具调用 | 耗时(ms) | token | 修复 | 审批 | "
            "重复调用 | 错误层 | 失败原因 |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---|",
        ]
    )
    for item in results:
        failure = item.get("failure_reason") or ""
        failure = str(failure).replace("|", "\\|").replace("\n", " ")
        lines.append(
            f"| {item.get('task_id', '')} | "
            f"{'是' if item.get('completed') else '否'} | "
            f"{item.get('agent_rounds', 0)} | {item.get('tool_calls', 0)} | "
            f"{item.get('duration_ms', 0)} | {item.get('total_tokens', 0)} | "
            f"{item.get('repair_count', 0)} | {item.get('approval_rounds', 0)} | "
            f"{item.get('duplicate_tool_calls', 0)} | "
            f"{item.get('error_layer') or '-'} | {failure} |"
        )

    lines.extend(
        [
            "",
            "## 说明",
            "",
            "- 评估集固定为 `evaluation/tasks.json` 的 12 题；基线（`single_agent`）"
            "与改进版（`multi_agent`）使用同一评估集、同一 Fake Tools、同一确定性服务，"
            "唯一控制变量为编排方式。",
            "- 错误层采用统一六层：解析 / 路由 / 参数 / 语义 / 执行 / 结果；"
            "成功且未触发任何错误层时记录为 `null`。",
            "- 当前运行不调用真实 LLM 或网络，token 与估算成本为 0；"
            "指标口径仍按 DESIGN.md 第 18–19 节输出，便于替换真实模型后对比。",
            "",
        ]
    )
    return "\n".join(lines)


def to_markdown(report: Mapping[str, Any]) -> str:
    """Alias for :func:`render_markdown`."""

    return render_markdown(report)


def to_json(report: Mapping[str, Any]) -> str:
    """Serialize a report as pretty UTF-8 JSON."""

    return json.dumps(report, ensure_ascii=False, indent=2, sort_keys=False)


def write_report(
    report: Mapping[str, Any],
    output_path: str | Path,
    *,
    format: ReportFormat | None = None,
) -> Path:
    """Write a JSON or Markdown result table to disk."""

    path = Path(output_path)
    resolved_format = format
    if resolved_format is None:
        resolved_format = "markdown" if path.suffix.lower() in {".md", ".markdown"} else "json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if resolved_format == "markdown":
        path.write_text(render_markdown(report), encoding="utf-8")
    else:
        path.write_text(to_json(report) + "\n", encoding="utf-8")
    return path


def render_comparison_markdown(
    baseline: Mapping[str, Any],
    improved: Mapping[str, Any],
) -> str:
    """Render a side-by-side baseline vs improved comparison table."""

    baseline_summary = baseline.get("summary", {})
    improved_summary = improved.get("summary", {})
    baseline_metrics = baseline_summary.get("metrics", {})
    improved_metrics = improved_summary.get("metrics", {})
    baseline_meta = baseline.get("metadata", {})
    improved_meta = improved.get("metadata", {})

    lines: list[str] = [
        "# 基线 vs 改进版评估对照",
        "",
        "| 控制变量 | 基线 | 改进版 |",
        "|---|---|---|",
        f"| 评估集版本 | {baseline_meta.get('dataset_version', '')} | "
        f"{improved_meta.get('dataset_version', '')} |",
        f"| 模型 | {baseline_meta.get('model', '')} | {improved_meta.get('model', '')} |",
        f"| 提示词版本 | {baseline_meta.get('prompt_version', '')} | "
        f"{improved_meta.get('prompt_version', '')} |",
        f"| 工具版本 | {baseline_meta.get('tool_version', '')} | "
        f"{improved_meta.get('tool_version', '')} |",
        f"| 编排方式 | {baseline.get('orchestration', '')} | "
        f"{improved.get('orchestration', '')} |",
        "",
        "| 指标 | 基线 | 改进版 |",
        "|---|---:|---:|",
        f"| 完成率 | {baseline_summary.get('success_rate', 0.0):.1%} | "
        f"{improved_summary.get('success_rate', 0.0):.1%} |",
    ]
    for field, label in METRIC_FIELDS:
        left = baseline_metrics.get(field, {})
        right = improved_metrics.get(field, {})
        lines.append(
            f"| {label} 平均值 | {_format_number(float(left.get('mean', 0.0)))} | "
            f"{_format_number(float(right.get('mean', 0.0)))} |"
        )
    lines.extend(
        [
            "",
            "| 错误层 | 基线 | 改进版 |",
            "|---|---:|---:|",
        ]
    )
    left_dist = baseline_summary.get("error_layer_distribution", {})
    right_dist = improved_summary.get("error_layer_distribution", {})
    for layer in ErrorLayer:
        lines.append(
            f"| {layer.value} | {left_dist.get(layer.value, 0)} | "
            f"{right_dist.get(layer.value, 0)} |"
        )
    lines.append("")
    return "\n".join(lines)


__all__ = [
    "MODEL_NAME",
    "MODEL_VERSION",
    "PROMPT_VERSION",
    "TOOL_VERSION",
    "aggregate_results",
    "build_report",
    "render_comparison_markdown",
    "render_markdown",
    "to_json",
    "to_markdown",
    "write_report",
]
