"""Render itinerary, evidence, budget and booking facts into delivery files.

Every rendered line comes from an :class:`Itinerary` or :class:`Evidence`
record. Renderers never infer availability, prices, booking confirmations or
other facts that are not present in those models.
"""

from __future__ import annotations

import hashlib
import html
import json
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime

from travel_agent.domain.enums import (
    BookingStatus,
    InformationStatus,
    ItineraryItemType,
)
from travel_agent.domain.models import Evidence, Itinerary, ItineraryItem
from travel_agent.services.idempotency import canonical_json

CORE_PACKAGE_FILES: tuple[str, ...] = (
    "itinerary.md",
    "trip.json",
    "evidence.json",
    "budget.md",
    "booking-checklist.md",
    "manifest.json",
)
SUPPORTED_FORMATS: tuple[str, ...] = ("md", "json", "html")
_FORMAT_ALIASES: dict[str, str] = {
    "md": "md",
    "markdown": "md",
    "json": "json",
    "html": "html",
}
_BOOKABLE_KINDS: frozenset[ItineraryItemType] = frozenset(
    {
        ItineraryItemType.TRANSPORT,
        ItineraryItemType.ATTRACTION,
        ItineraryItemType.HOTEL,
        ItineraryItemType.TICKET,
        ItineraryItemType.OTHER,
    }
)

_INFORMATION_LABELS: dict[InformationStatus, str] = {
    InformationStatus.LIVE_VERIFIED: "实时核验",
    InformationStatus.CACHED_FRESH: "缓存有效",
    InformationStatus.ESTIMATED: "估算",
    InformationStatus.USER_PROVIDED: "用户提供",
    InformationStatus.STALE: "已过期",
    InformationStatus.UNAVAILABLE: "不可用",
    InformationStatus.CONFLICTING: "来源冲突",
}
_BOOKING_LABELS: dict[BookingStatus, str] = {
    BookingStatus.NOT_BOOKED: "未预订",
    BookingStatus.REQUIRES_EXTERNAL_BOOKING: "需外部预订",
    BookingStatus.UNAVAILABLE: "不可预订",
}


def normalize_formats(formats: Iterable[str]) -> list[str]:
    """Validate and normalize requested output formats, preserving order."""

    normalized: list[str] = []
    for raw in formats:
        key = str(raw).strip().casefold()
        mapped = _FORMAT_ALIASES.get(key)
        if mapped is None:
            supported = ", ".join(SUPPORTED_FORMATS)
            raise ValueError(f"unsupported format {raw!r}; supported: {supported}")
        if mapped not in normalized:
            normalized.append(mapped)
    if not normalized:
        raise ValueError("at least one output format is required")
    return normalized


def compute_render_content_hash(itinerary: Itinerary) -> str:
    """Return the stable ``sha256:...`` digest used for approved content."""

    payload = canonical_json(itinerary.model_dump(mode="json"))
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def _clean(value: object) -> str:
    text = str(value).replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    return " ".join(text.split())


def _md_cell(value: object) -> str:
    return _clean(value).replace("|", "\\|")


def _money(amount: float, currency: str) -> str:
    return f"{currency} {amount:.2f}"


def _info_status(status: InformationStatus) -> str:
    label = _INFORMATION_LABELS.get(status, status.value)
    return f"{label} (`{status.value}`)"


def _booking_status(status: BookingStatus) -> str:
    label = _BOOKING_LABELS.get(status, status.value)
    return f"{label} (`{status.value}`)"


def _markdown_link(label: str, url: str | None) -> str:
    if url is None or not url.strip():
        return "无"
    return f"[{_clean(label)}]({url.strip()})"


def _time_text(value: datetime) -> str:
    return value.isoformat()


def _time_range(item: ItineraryItem) -> str:
    start = _time_text(item.start_at)
    if item.end_at is None:
        return start
    return f"{start} → {_time_text(item.end_at)}"


def _evidence_index(evidence: Sequence[Evidence]) -> dict[str, Evidence]:
    return {item.evidence_id: item for item in evidence}


def _bullet_items(values: Sequence[str]) -> list[str]:
    if not values:
        return ["- 无"]
    return [f"- {_clean(value)}" for value in values]


def _item_link_lines(
    item: ItineraryItem,
    evidence_by_id: Mapping[str, Evidence] | None = None,
) -> list[str]:
    lines = [
        f"  - 来源链接: {_markdown_link(item.provider or '来源', item.source_url)}",
        f"  - 跳转链接: {_markdown_link(item.action_url or '跳转', item.action_url)}",
        f"  - 链接类型: `{item.link_type.value}`",
    ]
    if evidence_by_id is not None:
        for evidence_id in item.evidence_ids:
            evidence = evidence_by_id.get(evidence_id)
            if evidence is None:
                continue
            if evidence.source_url or evidence.action_url:
                lines.append(
                    "  - 证据链接 "
                    f"`{evidence_id}`: "
                    f"来源={_markdown_link(evidence.provider, evidence.source_url)}; "
                    f"跳转={_markdown_link(evidence.action_url or '跳转', evidence.action_url)}"
                )
    return lines


def _render_evidence_block(evidence: Sequence[Evidence]) -> list[str]:
    lines: list[str] = []
    if not evidence:
        return ["- 无"]
    for item in evidence:
        heading = f"{item.evidence_id} · {item.provider}"
        if item.title:
            heading += f" · {_clean(item.title)}"
        lines.append(f"### {heading}")
        lines.append(f"- 能力: `{item.capability.value}`")
        lines.append(f"- 证据状态: `{item.status.value}`")
        if item.query:
            lines.append(f"- 查询: {_clean(item.query)}")
        lines.append(f"- 获取时间: {_time_text(item.fetched_at)}")
        if item.ttl is not None:
            lines.append(f"- 有效期: {item.ttl}s")
        lines.append(f"- 链接类型: `{item.link_type.value}`")
        lines.append(f"- 来源链接: {_markdown_link(item.provider, item.source_url)}")
        lines.append(
            f"- 跳转链接: {_markdown_link(item.action_url or '跳转', item.action_url)}"
        )
        lines.append("")
    return lines


def _booking_relevant_items(
    itinerary: Itinerary,
) -> list[tuple[int, str, ItineraryItem]]:
    rows: list[tuple[int, str, ItineraryItem]] = []
    for day in itinerary.days:
        for item in day.items:
            if item.kind in _BOOKABLE_KINDS or (
                item.booking_status is BookingStatus.REQUIRES_EXTERNAL_BOOKING
            ):
                rows.append((day.day, day.date.isoformat(), item))
    return rows


def render_itinerary_markdown(
    itinerary: Itinerary,
    evidence: Sequence[Evidence] = (),
) -> str:
    """Render the full itinerary card as Markdown using only model facts."""

    evidence_by_id = _evidence_index(evidence)
    title = _clean(itinerary.title) if itinerary.title else f"行程 {itinerary.trip_id}"
    date_range = (
        f"{itinerary.date_range.start_date.isoformat()} ~ "
        f"{itinerary.date_range.end_date.isoformat()}"
        if itinerary.date_range is not None
        else "未提供"
    )
    destinations = "、".join(_clean(dest) for dest in itinerary.destinations) or "未提供"

    lines: list[str] = [
        f"# {title}",
        "",
        f"- 行程 ID: `{itinerary.trip_id}`",
        f"- 版本: {itinerary.revision}",
        f"- 出发地: {_clean(itinerary.origin) if itinerary.origin else '未提供'}",
        f"- 目的地: {destinations}",
        f"- 日期范围: {date_range}",
        f"- 生成时间: {_time_text(itinerary.generated_at)}",
    ]
    if itinerary.change_reason:
        lines.append(f"- 修改原因: {_clean(itinerary.change_reason)}")
    lines.extend(
        [
            "",
            "> 说明：信息状态反映查询结果，预订状态以实际为准；本交付包不代表已完成预订或支付。",
            "",
            "## 每日行程",
            "",
        ]
    )

    if not itinerary.days:
        lines.append("- 无每日行程安排")
    for day in itinerary.days:
        day_heading = f"## 第 {day.day} 天 · {day.date.isoformat()}"
        if day.title:
            day_heading += f" · {_clean(day.title)}"
        lines.append(day_heading)
        lines.append("")
        if day.notes:
            lines.extend(_bullet_items(day.notes))
            lines.append("")
        if not day.items:
            lines.append("- 当天无安排")
            lines.append("")
            continue
        for item in day.items:
            start_label = item.start_at.strftime("%H:%M")
            end_label = item.end_at.strftime("%H:%M") if item.end_at is not None else None
            time_label = (
                f"{start_label}–{end_label}" if end_label is not None else start_label
            )
            lines.append(
                f"### {time_label} · `{item.kind.value}` · {_clean(item.title)}"
            )
            lines.append(f"- 项目 ID: `{item.item_id}`")
            lines.append(f"- 时间: {_time_range(item)}")
            lines.append(f"- 信息状态: {_info_status(item.information_status)}")
            lines.append(f"- 预订状态: {_booking_status(item.booking_status)}")
            if item.city:
                lines.append(f"- 城市: {_clean(item.city)}")
            if item.location:
                lines.append(f"- 地点: {_clean(item.location)}")
            if item.provider or item.external_id:
                provider = _clean(item.provider) if item.provider else "未提供"
                external = _clean(item.external_id) if item.external_id else "未提供"
                lines.append(f"- 供应商/外部 ID: {provider} / {external}")
            lines.append(f"- 费用: {_money(item.cost, item.currency)}")
            evidence_text = (
                ", ".join(f"`{eid}`" for eid in item.evidence_ids)
                if item.evidence_ids
                else "无"
            )
            lines.append(f"- 证据: {evidence_text}")
            lines.extend(_item_link_lines(item, evidence_by_id))
            if item.notes:
                lines.append("- 备注: " + "；".join(_clean(note) for note in item.notes))
            lines.append("")

    budget = itinerary.budget
    limit_text = (
        _money(budget.limit, budget.currency) if budget.limit is not None else "未设置"
    )
    if budget.within_budget is None:
        within_text = "未设置预算上限"
    elif budget.within_budget:
        within_text = "在预算范围内"
    else:
        within_text = "超出预算"
    lines.extend(
        [
            "## 预算汇总",
            "",
            f"- 币种: {budget.currency}",
            f"- 总计: {_money(budget.total, budget.currency)}",
            f"- 人均: {_money(budget.per_person, budget.currency)}",
            f"- 预算上限: {limit_text}",
            f"- 预算判断: {within_text}",
            f"- 明细行数: {len(budget.lines)}",
            "",
            "## 假设",
            "",
            *_bullet_items(itinerary.assumptions),
            "",
            "## 风险",
            "",
            *_bullet_items(itinerary.risks),
            "",
            "## 待确认项",
            "",
            *_bullet_items(itinerary.pending_confirmations),
            "",
            "## 待预订清单",
            "",
        ]
    )
    booking_items = _booking_relevant_items(itinerary)
    if not booking_items:
        lines.append("- 无待预订项")
    else:
        for day_number, day_date, item in booking_items:
            lines.append(
                f"- 第 {day_number} 天（{day_date}）`{item.kind.value}` "
                f"{_clean(item.title)} — {_booking_status(item.booking_status)}; "
                f"跳转={_markdown_link(item.action_url or '跳转', item.action_url)}"
            )
    lines.extend(
        [
            "",
            "## 证据与来源",
            "",
            *_render_evidence_block(evidence),
        ]
    )
    return "\n".join(lines).rstrip() + "\n"


def render_trip_json(itinerary: Itinerary) -> str:
    """Render the itinerary as deterministic JSON without invented fields."""

    payload = itinerary.model_dump(mode="json")
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def render_evidence_json(evidence: Sequence[Evidence]) -> str:
    """Render all evidence records as deterministic JSON."""

    payload = [item.model_dump(mode="json") for item in evidence]
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def render_budget_markdown(itinerary: Itinerary) -> str:
    """Render deterministic budget summary and lines as Markdown."""

    budget = itinerary.budget
    limit_text = (
        _money(budget.limit, budget.currency) if budget.limit is not None else "未设置"
    )
    if budget.within_budget is None:
        within_text = "未设置预算上限"
    elif budget.within_budget:
        within_text = "在预算范围内"
    else:
        within_text = "超出预算"
    lines: list[str] = [
        f"# 预算汇总 · {_clean(itinerary.title) if itinerary.title else itinerary.trip_id}",
        "",
        f"- 行程 ID: `{itinerary.trip_id}`",
        f"- 版本: {itinerary.revision}",
        f"- 币种: {budget.currency}",
        f"- 总计: {_money(budget.total, budget.currency)}",
        f"- 人均: {_money(budget.per_person, budget.currency)}",
        f"- 预算上限: {limit_text}",
        f"- 预算判断: {within_text}",
        "",
        "## 预算明细",
        "",
    ]
    if not budget.lines:
        lines.append("- 无预算明细")
    else:
        lines.extend(
            [
                "| 类别 | 项目 | 数量 | 单价 | 小计 | 信息状态 |",
                "|---|---|---:|---:|---:|---|",
            ]
        )
        for line in budget.lines:
            status = (
                _info_status(line.information_status)
                if line.information_status is not None
                else "未提供"
            )
            subtotal = line.amount * line.quantity
            lines.append(
                "| "
                + " | ".join(
                    [
                        f"`{line.category.value}`",
                        _md_cell(line.label),
                        str(line.quantity),
                        _md_cell(_money(line.amount, budget.currency)),
                        _md_cell(_money(subtotal, budget.currency)),
                        _md_cell(status),
                    ]
                )
                + " |"
            )
    lines.extend(["", "## 预算说明", "", *_bullet_items(budget.notes)])
    return "\n".join(lines).rstrip() + "\n"


def render_booking_checklist_markdown(
    itinerary: Itinerary,
    evidence: Sequence[Evidence] = (),
) -> str:
    """Render the booking checklist with explicit booking status and links."""

    evidence_by_id = _evidence_index(evidence)
    lines: list[str] = [
        "# 待预订清单",
        "",
        f"- 行程 ID: `{itinerary.trip_id}`",
        f"- 版本: {itinerary.revision}",
        "",
        "> 说明：查询到的可售信息只代表信息状态，不代表已完成预订；"
        "请通过来源或跳转链接自行完成预订与支付。",
        "",
    ]
    rows = _booking_relevant_items(itinerary)
    if not rows:
        lines.append("- 无待预订项")
        return "\n".join(lines).rstrip() + "\n"

    for day_number, day_date, item in rows:
        lines.append(
            f"## 第 {day_number} 天 · {day_date} · {_clean(item.title)}"
        )
        lines.append(f"- 项目 ID: `{item.item_id}`")
        lines.append(f"- 类型: `{item.kind.value}`")
        lines.append(f"- 时间: {_time_range(item)}")
        lines.append(f"- 预订状态: {_booking_status(item.booking_status)}")
        lines.append(f"- 信息状态: {_info_status(item.information_status)}")
        lines.append(f"- 费用: {_money(item.cost, item.currency)}")
        if item.provider or item.external_id:
            provider = _clean(item.provider) if item.provider else "未提供"
            external = _clean(item.external_id) if item.external_id else "未提供"
            lines.append(f"- 供应商/外部 ID: {provider} / {external}")
        evidence_text = (
            ", ".join(f"`{eid}`" for eid in item.evidence_ids)
            if item.evidence_ids
            else "无"
        )
        lines.append(f"- 证据: {evidence_text}")
        lines.extend(_item_link_lines(item, evidence_by_id))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_manifest_json(
    itinerary: Itinerary,
    evidence: Sequence[Evidence] = (),
    files: Mapping[str, str] | None = None,
    *,
    content_hash: str | None = None,
) -> str:
    """Render the package manifest with per-file hashes and byte sizes."""

    if files is None:
        files = {
            name: content
            for name, content in _render_content_files(
                itinerary,
                evidence,
                formats=("md", "json"),
            ).items()
        }
    resolved_hash = (
        content_hash
        if content_hash is not None
        else compute_render_content_hash(itinerary)
    )
    file_entries: list[dict[str, object]] = []
    for name in sorted(files):
        if name == "manifest.json":
            continue
        content = files[name]
        encoded = content.encode("utf-8")
        file_entries.append(
            {
                "path": name,
                "sha256": f"sha256:{hashlib.sha256(encoded).hexdigest()}",
                "size_bytes": len(encoded),
            }
        )
    payload: dict[str, object] = {
        "schema_version": "1.0",
        "trip_id": itinerary.trip_id,
        "revision": itinerary.revision,
        "content_hash": resolved_hash,
        "generated_at": itinerary.generated_at.isoformat(),
        "evidence_count": len(evidence),
        "evidence_ids": [item.evidence_id for item in evidence],
        "files": file_entries,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _render_content_files(
    itinerary: Itinerary,
    evidence: Sequence[Evidence],
    *,
    formats: Sequence[str],
) -> dict[str, str]:
    normalized = normalize_formats(formats)
    files: dict[str, str] = {}
    if "md" in normalized:
        files["itinerary.md"] = render_itinerary_markdown(itinerary, evidence)
    if "json" in normalized:
        files["trip.json"] = render_trip_json(itinerary)
        files["evidence.json"] = render_evidence_json(evidence)
    if "md" in normalized:
        files["budget.md"] = render_budget_markdown(itinerary)
        files["booking-checklist.md"] = render_booking_checklist_markdown(
            itinerary,
            evidence,
        )
    if "html" in normalized:
        files["itinerary.html"] = render_itinerary_html(itinerary, evidence)
    return files


def render_package(
    itinerary: Itinerary,
    evidence: Sequence[Evidence] = (),
    *,
    formats: Sequence[str] = ("md", "json"),
    content_hash: str | None = None,
) -> dict[str, str]:
    """Render all requested package files plus ``manifest.json``.

    The returned mapping preserves a deterministic file order and maps file
    names relative to the package directory to UTF-8 text content.
    """

    files = _render_content_files(itinerary, evidence, formats=formats)
    files["manifest.json"] = render_manifest_json(
        itinerary,
        evidence,
        files,
        content_hash=content_hash,
    )
    return files


def render_itinerary_html(
    itinerary: Itinerary,
    evidence: Sequence[Evidence] = (),
) -> str:
    """Render an optional standalone HTML version of the itinerary card."""

    escape = html.escape

    def link(label: str, url: str | None) -> str:
        if url is None or not url.strip():
            return "无"
        href = escape(url.strip(), quote=True)
        return f'<a href="{href}" rel="noopener noreferrer">{escape(_clean(label))}</a>'

    title = _clean(itinerary.title) if itinerary.title else f"行程 {itinerary.trip_id}"
    date_range = (
        f"{itinerary.date_range.start_date.isoformat()} ~ "
        f"{itinerary.date_range.end_date.isoformat()}"
        if itinerary.date_range is not None
        else "未提供"
    )
    parts: list[str] = [
        "<!DOCTYPE html>",
        '<html lang="zh-CN">',
        "<head>",
        '<meta charset="utf-8">',
        f"<title>{escape(title)}</title>",
        "</head>",
        "<body>",
        f"<h1>{escape(title)}</h1>",
        "<ul>",
        f"<li>行程 ID: <code>{escape(itinerary.trip_id)}</code></li>",
        f"<li>版本: {itinerary.revision}</li>",
        f"<li>出发地: {escape(itinerary.origin or '未提供')}</li>",
        "<li>目的地: "
        f"{escape('、'.join(itinerary.destinations) or '未提供')}</li>",
        f"<li>日期范围: {escape(date_range)}</li>",
        f"<li>生成时间: {escape(itinerary.generated_at.isoformat())}</li>",
    ]
    if itinerary.change_reason:
        parts.append(f"<li>修改原因: {escape(itinerary.change_reason)}</li>")
    parts.extend(
        [
            "</ul>",
            "<p>说明：信息状态反映查询结果，预订状态以实际为准；"
            "本交付包不代表已完成预订或支付。</p>",
            "<h2>每日行程</h2>",
        ]
    )
    if not itinerary.days:
        parts.append("<p>无每日行程安排</p>")
    for day in itinerary.days:
        parts.append(
            f"<h3>第 {day.day} 天 · {escape(day.date.isoformat())}"
            f" · {escape(day.title)}</h3>"
        )
        if not day.items:
            parts.append("<p>当天无安排</p>")
            continue
        parts.append("<ul>")
        for item in day.items:
            parts.append(
                "<li>"
                f"<strong>{escape(item.title)}</strong> "
                f"[{escape(item.kind.value)}] "
                f"{escape(_time_range(item))} — "
                f"信息状态 {escape(_info_status(item.information_status))}; "
                f"预订状态 {escape(_booking_status(item.booking_status))}; "
                f"费用 {escape(_money(item.cost, item.currency))}; "
                f"证据 {escape(', '.join(item.evidence_ids) or '无')}; "
                f"来源 {link(item.provider or '来源', item.source_url)}; "
                f"跳转 {link(item.action_url or '跳转', item.action_url)}"
                "</li>"
            )
        parts.append("</ul>")
    budget = itinerary.budget
    budget_limit = (
        _money(budget.limit, budget.currency) if budget.limit is not None else "未设置"
    )
    parts.extend(
        [
            "<h2>预算汇总</h2>",
            "<ul>",
            f"<li>币种: {escape(budget.currency)}</li>",
            f"<li>总计: {escape(_money(budget.total, budget.currency))}</li>",
            f"<li>人均: {escape(_money(budget.per_person, budget.currency))}</li>",
            f"<li>预算上限: {escape(budget_limit)}</li>",
            "</ul>",
        ]
    )

    def bullet_section(heading: str, values: Sequence[str]) -> None:
        parts.append(f"<h2>{escape(heading)}</h2>")
        if not values:
            parts.append("<p>无</p>")
            return
        parts.append("<ul>")
        parts.extend(f"<li>{escape(value)}</li>" for value in values)
        parts.append("</ul>")

    bullet_section("假设", itinerary.assumptions)
    bullet_section("风险", itinerary.risks)
    bullet_section("待确认项", itinerary.pending_confirmations)

    parts.append("<h2>待预订清单</h2>")
    booking_rows = _booking_relevant_items(itinerary)
    if not booking_rows:
        parts.append("<p>无待预订项</p>")
    else:
        parts.append("<ul>")
        for day_number, day_date, item in booking_rows:
            parts.append(
                "<li>"
                f"第 {day_number} 天（{escape(day_date)}） "
                f"{escape(item.title)} — "
                f"{escape(_booking_status(item.booking_status))}; "
                f"来源 {link(item.provider or '来源', item.source_url)}; "
                f"跳转 {link(item.action_url or '跳转', item.action_url)}"
                "</li>"
            )
        parts.append("</ul>")

    parts.append("<h2>证据与来源</h2>")
    if not evidence:
        parts.append("<p>无</p>")
    else:
        parts.append("<ul>")
        for evidence_item in evidence:
            heading = f"{evidence_item.evidence_id} · {evidence_item.provider}"
            if evidence_item.title:
                heading += f" · {evidence_item.title}"
            parts.append(
                "<li>"
                f"<strong>{escape(heading)}</strong> "
                f"能力 {escape(evidence_item.capability.value)}; "
                f"状态 {escape(evidence_item.status.value)}; "
                f"来源 {link(evidence_item.provider, evidence_item.source_url)}; "
                "跳转 "
                f"{link(evidence_item.action_url or '跳转', evidence_item.action_url)}"
                "</li>"
            )
        parts.append("</ul>")

    parts.extend(["</body>", "</html>"])
    return "\n".join(parts) + "\n"
