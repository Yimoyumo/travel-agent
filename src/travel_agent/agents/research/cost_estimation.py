"""Estimate unknown itinerary costs from web evidence (estimates only)."""

from __future__ import annotations

import re
from collections.abc import Sequence

from travel_agent.domain.enums import ItineraryItemType
from travel_agent.domain.models import Evidence, Itinerary, ItineraryItem

MAX_COST_ESTIMATE_QUERIES = 8

_PRICE_PATTERN = re.compile(
    r"[¥￥]\s*(\d+(?:\.\d+)?)|(\d+(?:\.\d+)?)\s*(?:元|块|RMB|CNY)",
    re.IGNORECASE,
)
_PRICE_CONTEXT_TOKENS: tuple[str, ...] = (
    "门票",
    "票价",
    "价格",
    "房价",
    "人均",
    "消费",
    "费用",
    "参考价",
    "起价",
    "每晚",
    "每位",
    "二等座",
    "一等座",
    "约",
)
_ESTIMABLE_KINDS: frozenset[ItineraryItemType] = frozenset(
    {
        ItineraryItemType.TRANSPORT,
        ItineraryItemType.HOTEL,
        ItineraryItemType.ATTRACTION,
        ItineraryItemType.TICKET,
        ItineraryItemType.MEAL,
    }
)
_TITLE_STOP_TOKENS: frozenset[str] = frozenset({"返程", "回程", "景点", "门票"})


def _evidence_text(evidence: Evidence) -> str:
    """Collect searchable text from one web evidence record."""

    chunks: list[str] = []
    if evidence.title:
        chunks.append(evidence.title)
    for key in ("title", "content", "raw_content", "snippet", "description", "text"):
        value = evidence.data.get(key)
        if isinstance(value, str) and value.strip():
            chunks.append(value.strip())
    return " ".join(chunks)


def extract_estimated_price(text: str) -> float | None:
    """Extract one plausible reference price from web text, if present."""

    if not text or not text.strip():
        return None
    candidates: list[tuple[float, bool]] = []
    for match in _PRICE_PATTERN.finditer(text):
        raw = match.group(1) or match.group(2)
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        if value < 1 or value > 100000:
            continue
        context_start = max(0, match.start() - 18)
        context_end = min(len(text), match.end() + 4)
        context = text[context_start:context_end]
        preferred = any(token in context for token in _PRICE_CONTEXT_TOKENS)
        candidates.append((value, preferred))
    if not candidates:
        return None
    preferred_values = [value for value, preferred in candidates if preferred]
    if preferred_values:
        return preferred_values[0]
    return candidates[0][0]


def _title_terms(title: str) -> tuple[str, ...]:
    """Build conservative lookup terms for matching one itinerary title."""

    cleaned = title.strip()
    if not cleaned:
        return ()
    terms: list[str] = [cleaned]
    for part in re.split(r"[\s·\-—→/]+", cleaned):
        token = part.strip()
        if len(token) >= 2 and token not in _TITLE_STOP_TOKENS:
            terms.append(token)
    return tuple(dict.fromkeys(terms))


def estimate_price_from_evidence(
    evidence_items: Sequence[Evidence],
    item: ItineraryItem,
) -> tuple[float, Evidence] | None:
    """Find a price hint in web evidence that mentions the item title."""

    terms = _title_terms(item.title)
    if not terms:
        return None
    for evidence in evidence_items:
        text = _evidence_text(evidence)
        if not text:
            continue
        if not any(term in text for term in terms):
            continue
        price = extract_estimated_price(text)
        if price is not None:
            return price, evidence
    return None


def build_cost_estimate_query(item: ItineraryItem, *, city: str | None = None) -> str:
    """Build a targeted web search query for one unknown-cost item."""

    title = item.title.strip()
    city_text = (item.city or city or "").strip()
    if item.kind is ItineraryItemType.TRANSPORT:
        return f"{title} 票价 二等座 参考价".strip()
    if item.kind is ItineraryItemType.HOTEL:
        return f"{city_text} {title} 房价 每晚 参考价".strip()
    if item.kind is ItineraryItemType.MEAL:
        return f"{city_text} {title} 人均消费 参考价".strip()
    return f"{city_text} {title} 门票价格 参考价".strip()


def can_estimate_item_cost(item: ItineraryItem) -> bool:
    """Return whether an item still needs an estimated reference price."""

    return not item.cost_known and item.cost <= 0 and item.kind in _ESTIMABLE_KINDS


def unknown_cost_items(itinerary: Itinerary) -> list[ItineraryItem]:
    """List itinerary items whose cost is still unknown without estimates."""

    seen: set[tuple[ItineraryItemType, str]] = set()
    result: list[ItineraryItem] = []
    for day in itinerary.days:
        for item in day.items:
            if not can_estimate_item_cost(item):
                continue
            key = (item.kind, item.title)
            if key in seen:
                continue
            seen.add(key)
            result.append(item)
    return result


def format_cost_estimate_note(price: float) -> str:
    """Return the user-facing note marking a web price as an estimate only."""

    return f"费用估算：约 ¥{price:g}（来自网页参考，非官方确认价，请以实际为准）"


def cost_estimate_gap_text(items: Sequence[ItineraryItem]) -> str:
    """Describe unknown-cost items as a ReAct gap for web search."""

    names = "、".join(item.title for item in items[:5])
    return (
        "以下行程项费用待确认，可用 Tavily 网页搜索（search-web/tavily_search）"
        "查询公开参考价，只写估算参考并保留来源链接，不得当作已确认价格："
        f"{names}"
    )


def has_estimated_price_note(item: ItineraryItem) -> bool:
    """Return whether an item already carries an estimated-cost note."""

    return any("费用估算" in note for note in item.notes)


__all__ = [
    "MAX_COST_ESTIMATE_QUERIES",
    "build_cost_estimate_query",
    "can_estimate_item_cost",
    "cost_estimate_gap_text",
    "estimate_price_from_evidence",
    "extract_estimated_price",
    "format_cost_estimate_note",
    "has_estimated_price_note",
    "unknown_cost_items",
]
