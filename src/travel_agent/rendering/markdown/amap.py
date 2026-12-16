"""Markdown rendering for Amap evidence enhancement sections."""

from __future__ import annotations

from collections.abc import Sequence

from travel_agent.core.links import is_amap_deeplink
from travel_agent.domain.models import Evidence, Itinerary
from travel_agent.rendering.common import (
    AMAP_DISCLAIMER,
    amap_evidence_groups,
    amap_fact_pairs,
    clean,
    limit_amap_group_items,
    weather_notice,
)
from travel_agent.rendering.markdown.sections import markdown_link, readable_query


def render_amap_evidence_markdown(
    itinerary: Itinerary,
    evidence: Sequence[Evidence],
) -> list[str]:
    """Render grouped Amap evidence facts, queries and safe links as Markdown."""

    groups = amap_evidence_groups(evidence)
    if not groups:
        return []
    notice = weather_notice(itinerary, evidence)
    lines: list[str] = [
        "## 高德出行增强",
        "",
        f"> 提示：{AMAP_DISCLAIMER}",
        "",
    ]
    for title, items in groups:
        lines.append(f"### {title}")
        lines.append("")
        if title == "天气" and notice:
            lines.append(f"> {clean(notice)}")
            lines.append("")
        if title == "高德唤端链接":
            lines.append(f"- 提示：{AMAP_DISCLAIMER}")
        visible_items, hidden_nearby = limit_amap_group_items(items)
        for item in visible_items:
            heading = (
                f"- 证据 `{clean(item.evidence_id)}` · 供应商 `{clean(item.provider)}` · "
                f"能力 `{item.capability.value}` · 状态 `{item.status.value}`"
            )
            if item.title:
                heading += f" · 标题: {clean(item.title)}"
            lines.append(heading)
            query_text = readable_query(item)
            if query_text:
                lines.append(f"  - 查询: {query_text}")
            facts = amap_fact_pairs(item.data)
            if facts:
                lines.append(
                    "  - 关键事实: " + "；".join(f"{label}: {value}" for label, value in facts)
                )
            lines.append(
                "  - 来源链接: "
                + markdown_link(item.provider or "来源", item.source_url)
            )
            action_label = "唤起高德" if is_amap_deeplink(item.action_url) else "跳转"
            lines.append(
                f"  - 跳转链接: {markdown_link(action_label, item.action_url)}"
            )
        if hidden_nearby > 0:
            lines.append(f"- 其余 {hidden_nearby} 条见 evidence.json")
        lines.append("")
    return lines
