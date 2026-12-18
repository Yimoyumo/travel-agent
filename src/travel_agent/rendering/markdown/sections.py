"""Reusable Markdown sections and Markdown-only formatting helpers."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from travel_agent.core.links import amap_web_url, is_amap_deeplink
from travel_agent.core.time import date_with_weekday
from travel_agent.domain.models import Evidence, Itinerary, ItineraryDay, ItineraryItem
from travel_agent.rendering.common import (
    BOOKABLE_KINDS,
    clean,
    distance_text,
    duration_text,
    is_free_item,
)
from travel_agent.rendering.labels import (
    FREE_ITEM_NOTE,
    booking_label,
    capability_label,
    display_day_title,
    evidence_status_label,
    link_type_label,
    mode_label,
)
from travel_agent.services.transport import ReturnBufferInfo


def md_cell(value: object) -> str:
    """Escape a value for a Markdown table cell."""

    return clean(value).replace("|", "\\|")


def markdown_link(label: str, url: str | None, *, amap_name: str | None = None) -> str:
    """Render a Markdown link, converting Amap app links to HTTPS web links."""

    if url is None or not url.strip():
        return "无"
    raw = url.strip()
    if is_amap_deeplink(raw):
        converted = amap_web_url(raw, name=amap_name)
        if converted is None:
            return "无"
        raw = converted
    return f"[{clean(label)}]({raw})"


def evidence_index(evidence: Sequence[Evidence]) -> dict[str, Evidence]:
    """Index evidence records by evidence ID."""

    return {item.evidence_id: item for item in evidence}


def bullet_items(values: Sequence[str]) -> list[str]:
    """Render a list of values as Markdown bullets with a ``无`` fallback."""

    if not values:
        return ["- 无"]
    return [f"- {clean(value)}" for value in values]


def item_link_lines(
    item: ItineraryItem,
    evidence_by_id: Mapping[str, Evidence] | None = None,
) -> list[str]:
    """Return Markdown lines for an item's links and linked evidence URLs."""

    lines = [
        f"  - 来源链接: {markdown_link(item.provider or '来源', item.source_url)}",
        f"  - 跳转链接: {markdown_link(item.action_url or '跳转', item.action_url)}",
        f"  - 链接类型: {link_type_label(item.link_type)}",
    ]
    if item.map_url:
        lines.append(f"  - 导航链接: {markdown_link('高德导航', item.map_url)}")
    if evidence_by_id is not None:
        for evidence_id in item.evidence_ids:
            evidence = evidence_by_id.get(evidence_id)
            if evidence is None:
                continue
            if evidence.source_url or evidence.action_url:
                lines.append(
                    "  - 证据链接 "
                    f"`{evidence_id}`: "
                    f"来源={markdown_link(evidence.provider, evidence.source_url)}; "
                    f"跳转={markdown_link(evidence.action_url or '跳转', evidence.action_url)}"
                )
    return lines


def item_booking_line_markdown(item: ItineraryItem) -> str:
    """Return the Markdown booking line for an item or free-item note."""

    if is_free_item(item) and item.kind in BOOKABLE_KINDS:
        return f"- 预订说明: {FREE_ITEM_NOTE}"
    return f"- 预订状态: {booking_label(item.booking_status)}"


def point_text(value: object) -> str | None:
    """Convert nested mapping/sequence coordinate payloads into display text."""

    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        cleaned = clean(value)
        if not cleaned:
            return None
        if cleaned.startswith(("{", "[")):
            try:
                parsed = json.loads(cleaned)
            except (json.JSONDecodeError, TypeError):
                return cleaned
            return point_text(parsed) or cleaned
        return cleaned
    if isinstance(value, Mapping):
        name: str | None = None
        for key in ("name", "title", "address", "keyword"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                name = clean(candidate)
                break
        location: str | None = None
        for key in ("location", "coordinate", "coordinates", "coords"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                location = clean(candidate)
                break
        if location is None:
            lon = value.get("lon", value.get("lng", value.get("longitude")))
            lat = value.get("lat", value.get("latitude"))
            if (
                isinstance(lon, (str, int, float))
                and not isinstance(lon, bool)
                and isinstance(lat, (str, int, float))
                and not isinstance(lat, bool)
            ):
                location = f"{clean(lon)},{clean(lat)}"
        if name and location:
            return f"{name}（{location}）"
        return name or location
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        if len(value) == 2 and all(
            isinstance(entry, (int, float)) and not isinstance(entry, bool)
            for entry in value
        ):
            return f"{clean(value[0])},{clean(value[1])}"
        parts = [part for entry in value if (part := point_text(entry))]
        return "、".join(parts) or None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return clean(value)
    return None


def route_endpoints_text(*sources: Mapping[str, Any]) -> str | None:
    """Return ``origin → destination`` text from nested route query mappings."""

    origin: str | None = None
    destination: str | None = None
    for source in sources:
        if origin is None:
            for key in ("origin", "from", "start"):
                candidate = point_text(source.get(key))
                if candidate:
                    origin = candidate
                    break
        if destination is None:
            for key in ("destination", "to", "end"):
                candidate = point_text(source.get(key))
                if candidate:
                    destination = candidate
                    break
    if origin and destination:
        return f"{origin} → {destination}"
    return None


def query_scalar_parts(source: Mapping[str, Any]) -> list[str]:
    """Extract deduplicated readable scalar fields from an Amap query mapping."""

    parts: list[str] = []
    for key in (
        "keyword",
        "city",
        "name",
        "address",
        "location",
        "date",
        "start_date",
        "end_date",
        "mode",
        "type",
    ):
        value = _amap_scalar_text(source.get(key))
        if value and value not in parts:
            parts.append(value)
    return parts


def _amap_scalar_text(value: object) -> str | None:
    """Return cleaned scalar text for an Amap query field."""

    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (str, int, float)):
        cleaned = clean(value)
        return cleaned or None
    return None


def readable_query(item: Evidence) -> str:
    """Turn JSON evidence queries into concise display text or a truncation."""

    raw = item.query.strip()
    if not raw:
        return ""
    if not raw.startswith(("{", "[")):
        return raw if len(raw) <= 120 else f"{raw[:117]}…"
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return clean(item.title) if item.title else "已提供查询参数"
    if isinstance(parsed, Mapping):
        endpoints = route_endpoints_text(parsed, item.data)
        if endpoints:
            return endpoints
        parts = query_scalar_parts(parsed)
        if parts:
            joined = " · ".join(parts)
            return joined if len(joined) <= 120 else f"{joined[:117]}…"
        if item.title:
            return clean(item.title)
        return "已提供查询参数"
    if isinstance(parsed, Sequence) and not isinstance(parsed, (str, bytes)):
        coordinates = point_text(parsed)
        if coordinates:
            return coordinates
    return clean(item.title) if item.title else "已提供查询参数"


def associated_evidence_ids(itinerary: Itinerary) -> list[str]:
    """List evidence IDs linked from items and transit legs in first-seen order."""

    ordered: list[str] = []
    seen: set[str] = set()
    for day in itinerary.days:
        for item in day.items:
            for evidence_id in item.evidence_ids:
                if evidence_id not in seen:
                    seen.add(evidence_id)
                    ordered.append(evidence_id)
        for leg in day.transit_legs:
            for evidence_id in leg.evidence_ids:
                if evidence_id not in seen:
                    seen.add(evidence_id)
                    ordered.append(evidence_id)
    return ordered


def render_day_transit_markdown(
    day: ItineraryDay,
    *,
    is_last_day: bool,
    buffer_info: ReturnBufferInfo | None,
) -> list[str]:
    """Render a day's transit legs and return-buffer reminder compactly."""

    if not day.transit_legs:
        if is_last_day and buffer_info is not None and buffer_info.is_tight:
            return [f"> {clean(buffer_info.message)}", ""]
        return []
    lines = ["**交通衔接**", ""]
    for leg in day.transit_legs:
        parts = [
            f"{clean(leg.from_name)} → {clean(leg.to_name)}",
            mode_label(leg.mode),
        ]
        if leg.distance_meters is not None:
            parts.append(distance_text(leg.distance_meters))
        if leg.duration_minutes is not None:
            parts.append(duration_text(leg.duration_minutes))
        line = "- " + " · ".join(parts)
        if leg.taxi_url:
            route_link = markdown_link("高德路线", leg.taxi_url)
            if route_link != "无":
                line += f" · {route_link}"
        lines.append(line)
    if is_last_day and buffer_info is not None:
        lines.append(f"- {clean(buffer_info.message)}")
    lines.append("")
    return lines


def render_evidence_block(evidence: Sequence[Evidence]) -> list[str]:
    """Render compact Markdown evidence bullets with provenance and queries."""

    if not evidence:
        return ["- 无"]
    lines: list[str] = []
    for item in evidence:
        parts: list[str] = [
            f"`{clean(item.evidence_id)}`",
            f"来源: {clean(item.provider)}",
            f"能力: {clean(capability_label(item.capability))}",
            f"状态: {clean(evidence_status_label(item.status))}",
        ]
        if item.title:
            parts.append(f"标题: {clean(item.title)}")
        query_text = readable_query(item)
        if query_text:
            parts.append(f"查询: {query_text}")
        if item.source_url:
            parts.append(
                f"来源链接: {markdown_link(item.provider or '来源', item.source_url)}"
            )
        if item.action_url:
            parts.append(f"跳转链接: {markdown_link('跳转', item.action_url)}")
        lines.append("- " + " · ".join(parts))
    return lines


def render_weather_backups_markdown(itinerary: Itinerary) -> list[str]:
    """Render every day's weather backup records as a Markdown section."""

    days = [day for day in itinerary.days if day.weather_backups]
    if not days:
        return []
    lines: list[str] = ["## 雨天备选", ""]
    for day in days:
        for backup in day.weather_backups:
            heading = f"### 第 {backup.day} 天 · {date_with_weekday(backup.date)}"
            title = display_day_title(day)
            if title:
                heading += f" · {title}"
            lines.append(heading)
            lines.append("")
            lines.append(f"- 日期: {date_with_weekday(backup.date)}")
            weather_text = clean(backup.weather) if backup.weather else "未提供"
            lines.append(f"- 天气: {weather_text}")
            missing = backup.is_fallback_missing or not backup.backup_name.strip()
            if missing:
                lines.append("- 备选: 暂无合适室内备选")
                if backup.reason:
                    lines.append(f"- 提醒: {clean(backup.reason)}")
            else:
                lines.append(f"- 备选: {clean(backup.backup_name)}")
                if backup.address:
                    lines.append(f"- 地址: {clean(backup.address)}")
                if backup.reason:
                    lines.append(f"- 原因: {clean(backup.reason)}")
                lines.append(
                    f"- 来源链接: {markdown_link('查看来源', backup.source_url)}"
                )
            lines.append("")
    return lines

