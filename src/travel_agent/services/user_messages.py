"""Filter internal tool and model diagnostics out of user-facing messages."""

from __future__ import annotations

import re
from collections.abc import Iterable

from travel_agent.domain.models import Itinerary, ValidationReport

_INTERNAL_TOKENS: tuple[str, ...] = (
    "MCP 工具",
    "TaskGroup",
    "unhandled errors",
    "mcp_execution_error",
    "mcp_internal_error",
    "mcp_protocol_error",
    "validation error for",
    "Invalid JSON",
    "ReAct 模型调用失败",
    "ReAct 模型调用超时",
    "回退确定性流程",
    "DSML",
)
_INTERNAL_FAILURE_PATTERN = re.compile(r"(?:调用失败|补查失败)\s*\[[A-Za-z0-9_.-]+\]")
_TECHNICAL_TOOL_PATTERN = re.compile(
    r"\b(?:search_poi|maps_direction_driving|search-hotels|tavily_search|"
    r"get-poi-detail|search-web|search-trains)\b"
)
_TECHNICAL_FAILURE_WORDS: tuple[str, ...] = (
    "调用失败",
    "执行失败",
    "执行异常",
    "不支持参数",
    "已忽略",
    "超时",
)


def is_internal_diagnostic(message: str) -> bool:
    """Return whether a message is an internal tool or model diagnostic."""

    text = message.strip()
    if not text:
        return False
    if any(token in text for token in _INTERNAL_TOKENS):
        return True
    if _INTERNAL_FAILURE_PATTERN.search(text) is not None:
        return True
    return _TECHNICAL_TOOL_PATTERN.search(text) is not None and any(
        word in text for word in _TECHNICAL_FAILURE_WORDS
    )


def filter_user_facing_messages(messages: Iterable[str]) -> list[str]:
    """Drop internal diagnostics while preserving traveler-facing reminders."""

    return [message for message in messages if not is_internal_diagnostic(message)]


def sanitize_itinerary_reminders(itinerary: Itinerary) -> Itinerary:
    """Return a copy with internal diagnostics removed from reminder lists."""

    risks = filter_user_facing_messages(itinerary.risks)
    pending = filter_user_facing_messages(itinerary.pending_confirmations)
    if len(risks) == len(itinerary.risks) and len(pending) == len(itinerary.pending_confirmations):
        return itinerary
    return itinerary.model_copy(update={"risks": risks, "pending_confirmations": pending})


def sanitize_validation_report(report: ValidationReport) -> ValidationReport:
    """Return a copy without validation warnings that expose internal diagnostics."""

    warnings = [
        warning for warning in report.warnings if not is_internal_diagnostic(warning.message)
    ]
    if len(warnings) == len(report.warnings):
        return report
    return report.model_copy(update={"warnings": warnings})


__all__ = [
    "filter_user_facing_messages",
    "is_internal_diagnostic",
    "sanitize_itinerary_reminders",
    "sanitize_validation_report",
]
