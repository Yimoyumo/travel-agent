"""Render an itinerary as a standards-compliant iCalendar (RFC 5545) file.

The calendar only exposes facts present in the :class:`Itinerary` model. It
never invents confirmations, reminders, prices or locations, and every text
value is escaped and folded according to RFC 5545.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Final

from travel_agent.domain.models import Itinerary, ItineraryItem

__all__ = ["render_itinerary_ics"]

PRODID: Final[str] = "-//Travel Agent//Itinerary//ZH-CN"
_DISCLAIMER: Final[str] = (
    "说明：本日程由 Travel Agent 根据行程数据生成，不代表已完成预订或支付。"
)
_MAX_LINE_OCTETS: Final[int] = 75


def _to_utc(value: datetime) -> datetime:
    """Convert an aware datetime to UTC; treat naive values as UTC."""

    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _format_utc(value: datetime) -> str:
    """Format a datetime as an RFC 5545 UTC DATE-TIME value."""

    return _to_utc(value).strftime("%Y%m%dT%H%M%SZ")


def _sanitize_text(value: str) -> str:
    """Normalize newlines and remove unsafe control characters."""

    normalized = value.replace("\r\n", "\n").replace("\r", "\n")
    chars: list[str] = []
    for char in normalized:
        if char == "\n":
            chars.append(char)
        elif char == "\t":
            chars.append(" ")
        elif ord(char) < 0x20 or ord(char) == 0x7F:
            continue
        else:
            chars.append(char)
    return "".join(chars)


def _escape_text(value: str) -> str:
    """Escape a value as an RFC 5545 TEXT value."""

    sanitized = _sanitize_text(value)
    return (
        sanitized.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\n", "\\n")
    )


def _fold_line(line: str) -> str:
    """Fold a logical content line so every physical line is <= 75 octets."""

    chunks: list[str] = []
    current: list[str] = []
    current_octets = 0
    limit = _MAX_LINE_OCTETS
    for char in line:
        size = len(char.encode("utf-8"))
        if current and current_octets + size > limit:
            chunks.append("".join(current))
            current = [char]
            current_octets = size
            # Continuation lines start with a single space, leaving 74 octets.
            limit = _MAX_LINE_OCTETS - 1
        else:
            current.append(char)
            current_octets += size
    chunks.append("".join(current))
    return "\r\n ".join(chunks)


def _content_line(name: str, value: str) -> str:
    """Build a folded ``NAME:escaped-value`` content line."""

    return _fold_line(f"{name}:{_escape_text(value)}")


def _item_location(item: ItineraryItem) -> str:
    """Combine real city/location fields, returning an empty string if absent."""

    parts: list[str] = []
    for raw in (item.city, item.location):
        if raw is None:
            continue
        cleaned = " ".join(raw.split())
        if cleaned and cleaned not in parts:
            parts.append(cleaned)
    return " · ".join(parts)


def _item_description(item: ItineraryItem) -> str:
    """Build a description that preserves item provenance and statuses."""

    lines: list[str] = [
        _DISCLAIMER,
        f"item_id: {item.item_id}",
        f"kind: {item.kind.value}",
        f"information_status: {item.information_status.value}",
        f"booking_status: {item.booking_status.value}",
        f"cost: {item.currency} {item.cost:.2f}",
    ]
    if item.provider:
        lines.append(f"provider: {item.provider}")
    if item.external_id:
        lines.append(f"external_id: {item.external_id}")
    if item.evidence_ids:
        lines.append(f"evidence_ids: {', '.join(item.evidence_ids)}")
    if item.source_url and item.source_url.strip():
        lines.append(f"source_url: {item.source_url.strip()}")
    if item.action_url and item.action_url.strip():
        lines.append(f"action_url: {item.action_url.strip()}")
    for note in item.notes:
        if note.strip():
            lines.append(f"note: {note}")
    return "\n".join(lines)


def _render_event(itinerary: Itinerary, item: ItineraryItem) -> list[str]:
    """Render one itinerary item as a VEVENT content line list."""

    uid = _escape_text(f"{itinerary.trip_id}-{item.item_id}@travel-agent")
    lines: list[str] = [
        "BEGIN:VEVENT",
        _fold_line(f"UID:{uid}"),
        _fold_line(f"DTSTAMP:{_format_utc(itinerary.generated_at)}"),
        _fold_line(f"DTSTART:{_format_utc(item.start_at)}"),
    ]
    if item.end_at is not None:
        lines.append(_fold_line(f"DTEND:{_format_utc(item.end_at)}"))
    lines.extend(
        [
            _content_line("SUMMARY", item.title),
            _content_line("CATEGORIES", item.kind.value),
        ]
    )
    location = _item_location(item)
    if location:
        lines.append(_content_line("LOCATION", location))
    lines.append(_content_line("DESCRIPTION", _item_description(item)))
    lines.append("END:VEVENT")
    return lines


def render_itinerary_ics(itinerary: Itinerary) -> str:
    """Render an itinerary as an RFC 5545 iCalendar string with CRLF endings."""

    lines: list[str] = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        _fold_line(f"PRODID:{PRODID}"),
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
    ]
    if itinerary.title:
        lines.append(_content_line("X-WR-CALNAME", itinerary.title))
    items = [item for day in itinerary.days for item in day.items]
    items.sort(key=lambda item: (_to_utc(item.start_at), item.item_id))
    for item in items:
        lines.extend(_render_event(itinerary, item))
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"
