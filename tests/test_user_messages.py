"""Tests for filtering internal diagnostics out of user-facing reminders."""

from __future__ import annotations

from rendering_helpers import make_itinerary, visible_html_text

from travel_agent.domain.enums import ErrorLayer, ValidationStatus
from travel_agent.domain.models import ValidationIssue, ValidationReport
from travel_agent.rendering import render_itinerary_html, render_itinerary_markdown
from travel_agent.services.user_messages import (
    filter_user_facing_messages,
    is_internal_diagnostic,
    sanitize_itinerary_reminders,
    sanitize_validation_report,
)

TECHNICAL_MESSAGES = [
    "MCP 工具 amap/maps_direction_driving 不支持参数 origin_city, destination_city，已忽略",
    "search_poi 调用失败 [mcp_execution_error]: unhandled errors in a TaskGroup (1 sub-exception)",
    (
        "ReAct 模型调用失败，回退确定性流程: 1 validation error for ReactAction "
        "Invalid JSON: trailing characters at line 1 column 486"
    ),
]


def test_internal_diagnostics_are_detected_but_user_reminders_are_kept() -> None:
    for message in TECHNICAL_MESSAGES:
        assert is_internal_diagnostic(message)
    assert is_internal_diagnostic(
        "risks 中直接暴露了内部技术报错：“MCP 工具 amap/maps_direction_driving 不支持参数”"
    )
    assert not is_internal_diagnostic("以下 7 项费用待确认，当前预算仅统计已知费用与已知免费项目。")
    assert not is_internal_diagnostic("部分证据来自缓存或估算，请以出行前实时查询为准。")
    assert filter_user_facing_messages([*TECHNICAL_MESSAGES, "正常提醒"]) == ["正常提醒"]


def test_sanitizers_remove_internal_diagnostics_from_models() -> None:
    itinerary = make_itinerary().model_copy(
        update={
            "risks": ["正常风险", TECHNICAL_MESSAGES[0]],
            "pending_confirmations": [TECHNICAL_MESSAGES[1]],
        }
    )
    sanitized = sanitize_itinerary_reminders(itinerary)
    assert sanitized.risks == ["正常风险"]
    assert sanitized.pending_confirmations == []
    assert itinerary.risks == ["正常风险", TECHNICAL_MESSAGES[0]]

    report = ValidationReport(
        status=ValidationStatus.PASS,
        revision=1,
        warnings=[
            ValidationIssue(code="normal", message="行程偏紧", layer=ErrorLayer.SEMANTIC),
            ValidationIssue(
                code="semantic_internal_tool_errors_in_user_facing_alerts",
                message=TECHNICAL_MESSAGES[2],
                layer=ErrorLayer.SEMANTIC,
            ),
        ],
    )
    cleaned_report = sanitize_validation_report(report)
    assert [warning.code for warning in cleaned_report.warnings] == ["normal"]
    assert len(report.warnings) == 2


def test_rendered_outputs_hide_internal_diagnostics() -> None:
    itinerary = make_itinerary().model_copy(
        update={
            "risks": ["正常风险提示", *TECHNICAL_MESSAGES],
            "pending_confirmations": [*TECHNICAL_MESSAGES, "正常待确认"],
        }
    )
    markdown = render_itinerary_markdown(itinerary)
    html_output = render_itinerary_html(itinerary)
    visible = visible_html_text(html_output)
    for output in (markdown, visible):
        assert "正常风险提示" in output
        assert "正常待确认" in output
        for message in TECHNICAL_MESSAGES:
            assert message[:20] not in output
    assert "MCP 工具 amap" not in html_output
    assert "TaskGroup" not in markdown
