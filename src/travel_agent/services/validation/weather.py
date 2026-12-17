"""Weather evidence freshness and alert validation rules."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from travel_agent.domain.enums import Capability, ErrorLayer, EvidenceStatus
from travel_agent.domain.models import Evidence, Itinerary, ValidationIssue
from travel_agent.services.evidence import is_evidence_fresh
from travel_agent.services.validation.helpers import _issue
from travel_agent.services.validation.options import ValidationOptions

_SEVERE_WEATHER_KEYWORDS = (
    "暴雨",
    "大雨",
    "大雪",
    "暴雪",
    "台风",
    "雷暴",
    "冰雹",
    "大雾",
    "寒潮",
    "高温",
    "橙色预警",
    "红色预警",
    "rainstorm",
    "typhoon",
    "storm",
    "snowstorm",
)


def _check_weather(
    itinerary: Itinerary,
    evidence: Sequence[Evidence],
    *,
    now: datetime,
    options: ValidationOptions,
) -> list[ValidationIssue]:
    if not options.check_weather or not itinerary.days:
        return []
    weather_evidence = [item for item in evidence if item.capability is Capability.WEATHER]
    if not weather_evidence:
        return [
            _issue(
                "weather_missing",
                "缺少天气证据，无法提示出行期间天气风险",
                ErrorLayer.RESULT,
                suggested_fix="补查目的地未来天气并保留来源和抓取时间",
            )
        ]
    issues: list[ValidationIssue] = []
    freshness = [
        (
            item,
            is_evidence_fresh(
                item,
                now=now,
                max_age_seconds=options.default_evidence_max_age_seconds,
            ),
        )
        for item in weather_evidence
    ]
    if not any(fresh for _, fresh in freshness):
        if all(item.status is EvidenceStatus.UNAVAILABLE for item in weather_evidence):
            code = "weather_unavailable"
            message = "天气证据不可用，无法输出天气结论"
        else:
            code = "weather_stale"
            message = "天气证据已过期，需要重新查询后再给出天气结论"
        issues.append(
            _issue(
                code,
                message,
                ErrorLayer.RESULT,
                evidence_ids=[item.evidence_id for item in weather_evidence],
                suggested_fix="重新查询目的地天气",
            )
        )
    for item in weather_evidence:
        alert_text = ""
        for key in ("alerts", "alert", "warning", "weather_alert"):
            value = item.data.get(key)
            if isinstance(value, str) and value.strip():
                alert_text = value.strip()
                break
            if isinstance(value, (list, tuple)) and value:
                alert_text = "; ".join(str(entry) for entry in value)
                break
        condition_text = " ".join(
            str(item.data.get(key, ""))
            for key in ("condition", "weather", "text", "description")
        )
        combined = f"{alert_text} {condition_text}".casefold()
        has_keyword = any(
            keyword.casefold() in combined for keyword in _SEVERE_WEATHER_KEYWORDS
        )
        if alert_text or has_keyword:
            issues.append(
                _issue(
                    "weather_alert",
                    f"天气证据提示风险：{alert_text or condition_text.strip()}",
                    ErrorLayer.SEMANTIC,
                    evidence_ids=[item.evidence_id],
                    suggested_fix="在行程中增加备选室内安排并保留天气风险提示",
                )
            )
    return issues
