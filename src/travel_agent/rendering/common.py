"""Shared formatting, cost, status and Amap data helpers for rendering."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from travel_agent.core.links import sanitize_public_url
from travel_agent.core.text import dedupe, format_number, normalize_whitespace
from travel_agent.core.time import format_time_text
from travel_agent.domain.enums import (
    BookingStatus,
    Capability,
    InformationStatus,
    ItineraryItemType,
)
from travel_agent.domain.models import (
    Budget,
    BudgetLine,
    Evidence,
    Itinerary,
    ItineraryItem,
)
from travel_agent.rendering.labels import (
    FREE_ITEM_NOTE,
    HOTEL_PRICE_NOTE,
    INFORMATION_LABELS,
    TICKET_NOTE,
    TRANSPORT_NOTE,
)
from travel_agent.services.user_messages import is_internal_diagnostic
from travel_agent.services.weather import (
    extract_weather_forecasts,
    is_rainy_weather,
    parse_date_value,
    summarize_weather_dates,
)


@dataclass(frozen=True)
class GuideEntry:
    """One concise traveler-facing excerpt from a web guide source."""

    title: str
    excerpt: str
    url: str
    content: str = ""


@dataclass(frozen=True)
class ItemInsight:
    """Useful description, price/availability reference and guide mention."""

    description: str = ""
    opening_hours: str = ""
    price_reference: str = ""
    availability: str = ""
    guide_excerpt: str = ""
    guide_title: str = ""
    guide_url: str = ""


BOOKABLE_KINDS: frozenset[ItineraryItemType] = frozenset(
    {
        ItineraryItemType.TRANSPORT,
        ItineraryItemType.ATTRACTION,
        ItineraryItemType.HOTEL,
        ItineraryItemType.TICKET,
        ItineraryItemType.OTHER,
    }
)
AMAP_EVIDENCE_GROUPS: tuple[tuple[str, frozenset[Capability]], ...] = (
    (
        "路线/距离",
        frozenset({Capability.ROUTE, Capability.DISTANCE}),
    ),
    (
        "地理与地点",
        frozenset(
            {
                Capability.GEOCODE,
                Capability.REVERSE_GEOCODE,
                Capability.POI_DETAIL,
                Capability.NEARBY,
            }
        ),
    ),
    ("天气", frozenset({Capability.WEATHER})),
    (
        "高德唤端链接",
        frozenset(
            {
                Capability.NAV_LINK,
                Capability.TAXI_LINK,
                Capability.PERSONAL_MAP,
            }
        ),
    ),
)
AMAP_FACT_FIELDS: tuple[tuple[str, str], ...] = (
    ("name", "名称"),
    ("address", "地址"),
    ("formatted_address", "格式化地址"),
    ("location", "位置"),
    ("city", "城市"),
    ("province", "省份"),
    ("district", "区县"),
    ("distance", "距离"),
    ("duration", "耗时"),
    ("mode", "方式"),
    ("keyword", "关键词"),
    ("radius", "半径"),
    ("date", "日期"),
    ("week", "星期"),
    ("dayweather", "白天天气"),
    ("nightweather", "夜间天气"),
    ("condition", "天气"),
    ("weather", "天气"),
    ("daytemp", "最高温"),
    ("nighttemp", "最低温"),
    ("temperature", "温度"),
    ("daywind", "白天风向"),
    ("nightwind", "夜间风向"),
    ("daypower", "白天风力"),
    ("nightpower", "夜间风力"),
    ("origin", "起点"),
    ("destination", "终点"),
    ("summary", "摘要"),
    ("poi_id", "地点 ID"),
    ("org_name", "地图名称"),
)
AMAP_DISCLAIMER = "仅用于跳转/唤起高德，不自动下单或支付。"
MAX_NEARBY_IN_VIEW = 5


def clean(value: object) -> str:
    """Collapse whitespace in a display value into a single-line string."""

    return normalize_whitespace(value)


def money(amount: float, currency: str) -> str:
    """Format an amount with its currency code and two decimal places."""

    return f"{currency} {amount:.2f}"


def item_cost_text(item: ItineraryItem) -> str:
    """Format one item's known cost, estimate hint or confirmation label."""

    if not item.cost_known:
        if item.cost > 0:
            return f"估算 {money(item.cost, item.currency)}"
        return "费用待确认"
    if item.cost <= 0:
        return "免费"
    return money(item.cost, item.currency)


def budget_line_cost_text(
    line: BudgetLine,
    currency: str,
    *,
    subtotal: bool = False,
) -> str:
    """Format one budget line's known, estimated or pending cost text."""

    if not line.cost_known:
        if line.amount <= 0:
            return "待确认"
        amount = line.amount * line.quantity if subtotal else line.amount
        return f"估算 {money(amount, currency)}"
    if line.amount <= 0:
        return "免费"
    amount = line.amount * line.quantity if subtotal else line.amount
    return money(amount, currency)


def dedupe_labels(labels: Iterable[str]) -> list[str]:
    """Clean and deduplicate display labels while preserving order."""

    return dedupe(cleaned for label in labels if (cleaned := clean(label)))


def budget_unconfirmed(budget: Budget) -> tuple[int, list[str]]:
    """Return the unconfirmed-item count and display labels for a budget."""

    line_labels = dedupe_labels(line.label for line in budget.lines if not line.cost_known)
    line_count = sum(1 for line in budget.lines if not line.cost_known)
    labels = dedupe_labels(budget.unconfirmed_labels)
    if not labels:
        labels = line_labels
    count = budget.unconfirmed_count if budget.unconfirmed_count > 0 else line_count
    if count == 0 and labels:
        count = len(labels)
    return count, labels


def budget_status_text(budget: Budget, unconfirmed_count: int) -> str:
    """Return the rendered budget judgment text including pending caveats."""

    if unconfirmed_count > 0:
        if budget.limit is None:
            return f"未设置预算上限（仍有 {unconfirmed_count} 项待确认）"
        if budget.within_budget is None:
            return f"预算是否足够待确认（仍有 {unconfirmed_count} 项待确认）"
        if budget.within_budget:
            return f"已知费用在预算范围内（仍有 {unconfirmed_count} 项待确认）"
        return f"已知费用超出预算（仍有 {unconfirmed_count} 项待确认）"
    if budget.within_budget is None:
        return "未设置预算上限"
    if budget.within_budget:
        return "在预算范围内"
    return "超出预算"


_GENERIC_BUDGET_REMINDER_RE = re.compile(r"^以下\s+\d+\s*项费用待确认")
_GENERIC_BACKUP_REMINDER_RE = re.compile(
    r"^第\s+(\d+)\s+天有雨，已提供室内备选，请确认开放时间与预约。$"
)
_INTERNAL_REFERENCE_RE = re.compile(
    r"(?:amap|fliggy|trip\.com|tavily|12306):[^\s，,。；;、（）()]+"
)


def humanize_text(value: object) -> str:
    """Clean display text and strip internal provider reference tokens."""

    text = clean(value)
    if not text:
        return ""
    cleaned = _INTERNAL_REFERENCE_RE.sub("", text)
    cleaned = re.sub(r"[（(]\s*[，,、]\s*", "（", cleaned)
    cleaned = re.sub(r"\s*[，,、]\s*[）)]", "）", cleaned)
    cleaned = re.sub(r"[（(]\s*[）)]", "", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    cleaned = re.sub(r"\s+([，。；：、])", r"\1", cleaned)
    return cleaned.strip()


def unique_clean(
    values: Iterable[str],
    *,
    limit: int | None = None,
) -> list[str]:
    """Clean, humanize and dedupe display strings preserving first-seen order."""

    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        cleaned = humanize_text(value)
        if limit is not None:
            cleaned = _clip_text(cleaned, limit)
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        result.append(cleaned)
    return result


def format_weather_summary(value: object) -> str:
    """Normalize slash-separated weather descriptions without mangling markup."""

    text = clean(value)
    return re.sub(r"(?<=[^\s<>/])/(?=[^\s<>/])", " / ", text)


def _clean_temperature(value: object) -> str:
    """Normalize a forecast temperature value into a compact ``XX℃`` string."""

    if value is None or isinstance(value, bool):
        return ""
    text = str(value).strip().rstrip("℃").strip()
    if not text:
        return ""
    try:
        number = float(text)
    except ValueError:
        return f"{text}℃" if "℃" not in text else text
    rendered = f"{number:g}"
    return f"{rendered}℃"


def _weather_icon(summary: str, *, rainy: bool, snowy: bool) -> str:
    """Choose a simple monochrome weather glyph for the compact UI."""

    if snowy:
        return "❄"
    if rainy:
        return "☂"
    if any(token in summary for token in ("云", "阴", "雾", "霾")):
        return "⛅"
    if "晴" in summary:
        return "☀"
    return "◌"


def weather_details_by_day(evidence: Sequence[Evidence]) -> dict[date, dict[str, Any]]:
    """Return structured per-day weather details (condition, temps and wind)."""

    forecasts = extract_weather_forecasts(evidence)
    records: dict[date, dict[str, str]] = {}
    fallback_temperature = ""
    for item in evidence:
        if item.capability is not Capability.WEATHER:
            continue
        data = item.data
        if not fallback_temperature:
            fallback_temperature = _clean_temperature(
                data.get("temperature") or data.get("daytemp")
            )
        day_date = parse_date_value(data.get("date"))
        if day_date is None:
            continue
        record = records.setdefault(day_date, {})
        day_condition = clean(
            data.get("dayweather") or data.get("condition") or data.get("weather") or ""
        )
        night_condition = clean(data.get("nightweather") or data.get("night_weather") or "")
        high = _clean_temperature(data.get("daytemp") or data.get("daytemp_float"))
        low = _clean_temperature(data.get("nighttemp") or data.get("nighttemp_float"))
        wind_name = clean(data.get("daywind") or data.get("nightwind") or "")
        wind_power = clean(data.get("daypower") or data.get("nightpower") or "")
        if day_condition:
            record["day"] = day_condition
        if night_condition:
            record["night"] = night_condition
        if high:
            record["high"] = high
        if low:
            record["low"] = low
        if wind_name:
            record["wind_name"] = wind_name if wind_name.endswith("风") else f"{wind_name}风"
        if wind_power:
            record["wind_power"] = wind_power

    details: dict[date, dict[str, Any]] = {}
    for forecast_date in sorted(forecasts):
        record = records.get(forecast_date, {})
        summary_raw = clean(forecasts[forecast_date] or record.get("day", ""))
        if not summary_raw:
            continue
        summary = format_weather_summary(summary_raw)
        high = record.get("high", "")
        low = record.get("low", "")
        temp_text = ""
        if high and low and high != low:
            temp_text = f"{high} / {low}"
        elif high:
            temp_text = high
        elif low:
            temp_text = low
        elif fallback_temperature and len(forecasts) == 1:
            temp_text = fallback_temperature
        wind_name = record.get("wind_name", "")
        wind_power = record.get("wind_power", "")
        wind_text = " ".join(part for part in (wind_name, wind_power) if part)
        rainy = is_rainy_weather(summary_raw)
        snowy = "雪" in summary_raw
        if snowy:
            css_class = "is-snow"
        elif rainy:
            css_class = "is-rain"
        elif any(token in summary_raw for token in ("云", "阴", "雾", "霾")):
            css_class = "is-cloudy"
        elif "晴" in summary_raw:
            css_class = "is-sunny"
        else:
            css_class = "is-cloudy"
        details[forecast_date] = {
            "summary": summary,
            "high": high,
            "low": low,
            "temp_text": temp_text,
            "wind_text": wind_text,
            "icon": _weather_icon(summary_raw, rainy=rainy, snowy=snowy),
            "css_class": css_class,
            "rainy": rainy,
            "snowy": snowy,
        }
    return details


def weather_display_by_day(evidence: Sequence[Evidence]) -> dict[date, str]:
    """Return concise per-day forecast text (condition plus temperature)."""

    display: dict[date, str] = {}
    for forecast_date, details in weather_details_by_day(evidence).items():
        display[forecast_date] = " ".join(
            part
            for part in (
                clean(details.get("summary", "")),
                clean(details.get("temp_text", "")),
            )
            if part
        )
    return display


def _clean_guide_text(content: str) -> str:
    """Strip lightweight Markdown noise from guide content."""

    text = content.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\[\.\.\.\]|\[…\]", " ", text)
    text = re.sub(r"^\s{0,3}#{1,6}\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"^\s*[*\-+>]\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"[`*_~]+", "", text)
    text = re.sub(r"开始探索", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip(" -|")


def _clip_text(text: str, limit: int) -> str:
    """Clip prose at a nearby Chinese sentence boundary."""

    if len(text) <= limit:
        return text
    head = text[:limit]
    boundary = max(head.rfind(mark) for mark in "。！？；")
    if boundary >= limit // 2:
        return head[: boundary + 1]
    comma = max(head.rfind(mark) for mark in "，、")
    if comma >= limit // 2:
        return head[:comma].rstrip() + "…"
    return head.rstrip() + "…"


def build_guide_entries(
    evidence: Sequence[Evidence],
    *,
    limit: int | None = 3,
) -> list[GuideEntry]:
    """Extract concise, linked guide excerpts from WEB evidence."""

    entries: list[GuideEntry] = []
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    for item in evidence:
        if item.capability is not Capability.WEB:
            continue
        data = item.data
        raw_content = (
            data.get("content")
            or data.get("raw_content")
            or data.get("snippet")
            or data.get("description")
            or data.get("text")
            or ""
        )
        if not isinstance(raw_content, str) or len(raw_content.strip()) < 30:
            continue
        cleaned = _clean_guide_text(raw_content)
        if len(cleaned) < 25:
            continue
        title = clean(item.title) or clean(data.get("title")) or "旅行攻略"
        if title in seen_titles:
            continue
        if cleaned.startswith(title):
            cleaned = cleaned[len(title) :].lstrip(" ：:|-")
        url = sanitize_public_url(item.source_url or item.action_url or data.get("url") or "")
        if url is None or not url.casefold().startswith(("https://", "http://")):
            continue
        if url in seen_urls:
            continue
        seen_urls.add(url)
        seen_titles.add(title)
        entries.append(
            GuideEntry(
                title=title,
                excerpt=_clip_text(cleaned, 180),
                url=url,
                content=cleaned,
            )
        )
        if limit is not None and len(entries) >= limit:
            break
    return entries


_ITEM_TITLE_SUFFIXES: tuple[str, ...] = (
    "遗址博物馆",
    "风景名胜区",
    "湿地公园",
    "历史街区",
    "博物馆",
    "纪念馆",
    "博物院",
    "风景区",
    "植物园",
    "步行街",
    "景区",
    "公园",
    "古镇",
    "广场",
    "寺庙",
    "老街",
    "乐园",
)


_GENERIC_TITLE_ALIASES: frozenset[str] = frozenset(
    {
        "博物馆",
        "纪念馆",
        "博物院",
        "公园",
        "景区",
        "风景区",
        "风景名胜区",
        "广场",
        "古镇",
        "寺庙",
        "乐园",
        "步行街",
        "老街",
        "历史街区",
        "植物园",
        "湿地公园",
    }
)


def _item_title_aliases(title: str, *, city: str | None = None) -> list[str]:
    """Generate conservative aliases for matching attraction names in guides."""

    cleaned = clean(title)
    if not cleaned:
        return []
    aliases: list[str] = [cleaned]
    for separator in ("-", "—", "·"):
        if separator in cleaned:
            aliases.extend(
                part.strip() for part in cleaned.split(separator) if len(part.strip()) >= 2
            )
    for base in list(aliases):
        for suffix in _ITEM_TITLE_SUFFIXES:
            if base.endswith(suffix) and len(base) > len(suffix) + 1:
                stem = base[: -len(suffix)].strip()
                if len(stem) >= 2:
                    aliases.append(stem)
    city_text = clean(city)
    if len(city_text) >= 2:
        for base in list(aliases):
            if base.startswith(city_text) and len(base) > len(city_text):
                stripped = base[len(city_text) :].strip(" -·")
                if stripped:
                    aliases.append(stripped)
    return [
        alias
        for alias in dict.fromkeys(aliases)
        if len(alias) >= 2 and alias not in _GENERIC_TITLE_ALIASES
    ]


def _guide_sentence(
    content: str,
    index: int,
    needle_length: int,
    *,
    max_chars: int = 170,
) -> str:
    """Extract the sentence around a title mention with a reliable fallback."""

    spans = [
        (match.start(), match.end())
        for match in re.finditer(r"[^。！？!?；;\n]+[。！？!?；;\n]*", content)
        if match.group().strip()
    ]
    text = ""
    for position, (start, end) in enumerate(spans):
        if start <= index < end:
            text = content[start:end].strip()
            if len(text) < 24 and position + 1 < len(spans):
                next_start, next_end = spans[position + 1]
                text = (text + content[next_start:next_end]).strip()
            break
    if not text:
        start = max(0, index - 36)
        end = min(len(content), index + needle_length + 96)
        text = content[start:end].strip()
        if start > 0:
            text = "…" + text
        if end < len(content):
            text += "…"
    return _clip_text(text, max_chars)


def _guide_mention(
    title: str,
    guides: Sequence[GuideEntry],
    *,
    city: str | None = None,
) -> tuple[str, GuideEntry] | None:
    """Find a short guide excerpt mentioning an itinerary item title."""

    aliases = _item_title_aliases(title, city=city)
    if not aliases:
        return None
    for alias in aliases:
        for entry in guides:
            index = entry.content.find(alias)
            if index < 0:
                continue
            snippet = _guide_sentence(entry.content, index, len(alias))
            return snippet, entry
    return None


def _format_duration(raw: object) -> str:
    """Format ``HH:MM`` or Chinese duration strings compactly."""

    if raw is None or isinstance(raw, bool):
        return ""
    text = clean(raw)
    if not text:
        return ""
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", text)
    if match is not None:
        hours = int(match.group(1))
        minutes = int(match.group(2))
        if hours and minutes:
            return f"{hours} 小时 {minutes} 分"
        if hours:
            return f"{hours} 小时"
        return f"{minutes} 分"
    return text


def _format_price_value(raw: object) -> str:
    """Normalize provider price text like ``¥48`` or ``48``."""

    if raw is None or isinstance(raw, bool):
        return ""
    text = clean(raw)
    if not text:
        return ""
    if text.startswith(("¥", "￥", "CNY", "RMB")) or "元" in text:
        return text
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return f"¥{text}"
    return text


def build_item_insight(
    item: ItineraryItem,
    evidence_by_id: Mapping[str, Evidence],
    *,
    guides: Sequence[GuideEntry] = (),
) -> ItemInsight:
    """Derive description, opening hours, price/availability and guide mention."""

    linked_entries = [
        evidence_by_id[evidence_id]
        for evidence_id in item.evidence_ids
        if evidence_id in evidence_by_id
    ]
    if item.kind is ItineraryItemType.HOTEL:
        description_caps = {Capability.HOTEL}
        price_caps = {Capability.HOTEL, Capability.TICKET}
    elif item.kind in {ItineraryItemType.ATTRACTION, ItineraryItemType.TICKET}:
        description_caps = {Capability.POI_DETAIL, Capability.POI, Capability.TICKET}
        price_caps = description_caps
    elif item.kind is ItineraryItemType.TRANSPORT:
        description_caps = set()
        price_caps = {Capability.TRAIN, Capability.TICKET}
    else:
        description_caps = {
            Capability.POI_DETAIL,
            Capability.POI,
            Capability.TICKET,
            Capability.HOTEL,
        }
        price_caps = description_caps
    description_data = list(
        reversed([entry.data for entry in linked_entries if entry.capability in description_caps])
    )
    price_data = list(
        reversed([entry.data for entry in linked_entries if entry.capability in price_caps])
    )
    transport_data = list(
        reversed(
            [
                entry.data
                for entry in linked_entries
                if entry.capability in {Capability.TRAIN, Capability.TICKET}
            ]
        )
    )

    def first_value(keys: Sequence[str], *, data_items: Sequence[Mapping[str, Any]]) -> str:
        for data in data_items:
            for key in keys:
                value = data.get(key)
                if isinstance(value, (str, int, float)) and not isinstance(value, bool):
                    text = clean(value)
                    if text:
                        return text
        return ""

    type_raw = first_value(("type", "typecode_name"), data_items=description_data)
    category = ""
    if type_raw:
        tokens = [token.strip() for token in re.split(r"[;,；，]", type_raw) if token.strip()]
        if tokens:
            category = tokens[-1]
    rating = first_value(("rating", "rate"), data_items=description_data)
    business = first_value(("business_area",), data_items=description_data)
    star = first_value(("star", "hotel_star"), data_items=description_data)
    level = first_value(("level",), data_items=description_data)
    description_parts: list[str] = []
    if category:
        description_parts.append(category)
    elif star:
        description_parts.append(star)
    if business:
        description_parts.append(business)
    if rating:
        description_parts.append(f"评分 {rating}/5")
    if level and not level.endswith("级"):
        description_parts.append(f"{level}级")
    elif level:
        description_parts.append(level)
    if star and category:
        description_parts.append(star)
    description = " · ".join(description_parts)

    opening_hours = ""
    if item.kind in {ItineraryItemType.ATTRACTION, ItineraryItemType.TICKET}:
        for data in description_data:
            opening = clean(
                data.get("opentime2") or data.get("open_time") or data.get("opening_hours") or ""
            )
            if opening:
                opening_hours = opening
                break

    price_reference = ""
    if not item.cost_known:
        if item.cost > 0:
            price_reference = f"¥{item.cost:g}（估算）"
        else:
            for data in price_data:
                raw_price = data.get("price")
                if raw_price not in (None, ""):
                    price_text = _format_price_value(raw_price)
                    if price_text:
                        basis = clean(data.get("price_basis") or "")
                        if basis == "lowest_room_type_price":
                            price_reference = f"{price_text} 起（最低价房型起价）"
                        elif basis:
                            price_reference = f"{price_text}（{basis}）"
                        else:
                            price_reference = f"{price_text}（待确认）"
                        break
                raw_cost = data.get("cost")
                if raw_cost not in (None, ""):
                    cost_text = _format_price_value(raw_cost)
                    if cost_text and (
                        "免费" in cost_text or any(char.isdigit() for char in cost_text)
                    ):
                        price_reference = cost_text
                        break

    availability = ""
    if item.kind is ItineraryItemType.TRANSPORT:
        for data in transport_data:
            seat_info = data.get("余票")
            duration = _format_duration(data.get("历时") or data.get("duration"))
            seat_parts: list[str] = []
            if isinstance(seat_info, Mapping):
                preferred = (
                    "二等座",
                    "一等座",
                    "商务/特等座",
                    "硬卧",
                    "软卧",
                    "硬座",
                    "软座",
                    "无座",
                )
                keys = [key for key in preferred if key in seat_info]
                keys.extend(key for key in seat_info if key not in keys)
                for seat in keys:
                    value = seat_info.get(seat)
                    if value in (None, "", "无", "0", 0, "--"):
                        continue
                    text = clean(value)
                    if text in {"有", "充足"}:
                        seat_parts.append(f"{seat}有票")
                    elif text.isdigit():
                        seat_parts.append(f"{seat} {text} 张")
                    else:
                        seat_parts.append(f"{seat} {text}")
                    if len(seat_parts) >= 3:
                        break
            parts: list[str] = []
            if seat_parts:
                parts.append("、".join(seat_parts))
            if duration:
                parts.append(f"历时 {duration}")
            if parts:
                availability = " · ".join(parts)
                break

    guide_excerpt = ""
    guide_title = ""
    guide_url = ""
    mention = _guide_mention(item.title, guides, city=item.city)
    if mention is not None and item.kind in {
        ItineraryItemType.ATTRACTION,
        ItineraryItemType.TICKET,
        ItineraryItemType.HOTEL,
    }:
        guide_excerpt, guide_entry = mention
        guide_title = guide_entry.title
        guide_url = guide_entry.url

    return ItemInsight(
        description=description,
        opening_hours=opening_hours,
        price_reference=price_reference,
        availability=availability,
        guide_excerpt=guide_excerpt,
        guide_title=guide_title,
        guide_url=guide_url,
    )


def actionable_reminders(itinerary: Itinerary) -> list[str]:
    """Merge risk and pending messages, removing duplicates and boilerplate.

    The model keeps both ``risks`` and ``pending_confirmations`` and often fills
    them with the same deterministic reminders. Human-facing package files show
    one deduplicated list and drop reminders already presented in the budget
    summary or inline weather-backup section.
    """

    backup_days = {
        day.day
        for day in itinerary.days
        if any(
            not backup.is_fallback_missing and backup.backup_name.strip()
            for backup in day.weather_backups
        )
    }
    seen: set[str] = set()
    reminders: list[str] = []
    for raw in [*itinerary.risks, *itinerary.pending_confirmations]:
        text = humanize_text(raw)
        if not text or text in seen or is_internal_diagnostic(text):
            continue
        if _GENERIC_BUDGET_REMINDER_RE.match(text):
            continue
        if text.startswith("预算口径说明"):
            continue
        backup_match = _GENERIC_BACKUP_REMINDER_RE.match(text)
        if backup_match and int(backup_match.group(1)) in backup_days:
            continue
        seen.add(text)
        reminders.append(text)
    return reminders


def short_time_range(item: ItineraryItem) -> str:
    """Format an item's clock times compactly as ``HH:MM–HH:MM``."""

    start = item.start_at.strftime("%H:%M")
    if item.end_at is None:
        return start
    return f"{start}–{item.end_at.strftime('%H:%M')}"


def weather_notice(itinerary: Itinerary, evidence: Sequence[Evidence]) -> str | None:
    """Return a weather-coverage warning when forecast dates miss the trip."""

    weather_items = [item for item in evidence if item.capability is Capability.WEATHER]
    if not weather_items:
        return None
    coverage = summarize_weather_dates(weather_items)
    if not coverage.has_dates:
        return "天气日期未提供，请确认是否覆盖行程日期。"
    if itinerary.date_range is None:
        return "行程日期未提供，无法确认天气是否覆盖行程日期，请确认。"
    if coverage.overlaps(itinerary.date_range):
        return None
    trip_range = (
        f"{itinerary.date_range.start_date.isoformat()} ~ "
        f"{itinerary.date_range.end_date.isoformat()}"
    )
    return (
        f"注意：以下为近期天气预报（{coverage.range_text}），"
        f"不覆盖本次行程日期（{trip_range}），请出行前重新确认。"
    )


def is_free_item(item: ItineraryItem) -> bool:
    """Return whether an item has a known zero cost."""

    return item.cost_known and item.cost <= 0


def hotel_stay_text(itinerary: Itinerary) -> str:
    """Describe stay dates and nights from the itinerary date range only."""

    date_range = itinerary.date_range
    if date_range is None:
        return "入住日期/离店日期/晚数未提供"
    return (
        f"入住日期 {date_range.start_date.isoformat()} · "
        f"离店日期 {date_range.end_date.isoformat()} · "
        f"共 {date_range.nights} 晚"
    )


def item_guidance_lines(itinerary: Itinerary, item: ItineraryItem) -> list[str]:
    """Return Markdown guidance lines derived from an item's kind."""

    lines: list[str] = []
    if item.kind is ItineraryItemType.HOTEL:
        lines.append(f"- 住宿信息: {hotel_stay_text(itinerary)}")
        lines.append(f"- 预订提示: {HOTEL_PRICE_NOTE}")
    elif item.kind is ItineraryItemType.TRANSPORT:
        lines.append(f"- 预订提示: {TRANSPORT_NOTE}")
    elif item.kind is ItineraryItemType.TICKET:
        lines.append(f"- 预订提示: {TICKET_NOTE}")
    return lines


def item_guidance_pairs(
    itinerary: Itinerary,
    item: ItineraryItem,
) -> list[tuple[str, str]]:
    """Return label/value guidance pairs shared by Markdown and HTML."""

    pairs: list[tuple[str, str]] = []
    if is_free_item(item) and item.kind in BOOKABLE_KINDS:
        pairs.append(("预订说明", FREE_ITEM_NOTE))
    if item.kind is ItineraryItemType.HOTEL:
        pairs.append(("住宿信息", hotel_stay_text(itinerary)))
        pairs.append(("酒店提示", HOTEL_PRICE_NOTE))
    elif item.kind is ItineraryItemType.TRANSPORT:
        pairs.append(("交通提示", TRANSPORT_NOTE))
    elif item.kind is ItineraryItemType.TICKET:
        pairs.append(("门票提示", TICKET_NOTE))
    return pairs


def time_range(item: ItineraryItem) -> str:
    """Format an item's start and optional end timestamps as ISO text."""

    start = format_time_text(item.start_at)
    if item.end_at is None:
        return start
    return f"{start} → {format_time_text(item.end_at)}"


def distance_text(value: float | None) -> str:
    """Format a distance in meters or a pending-confirmation fallback."""

    if value is None:
        return "待确认"
    return f"{format_number(value)} 米"


def duration_text(value: float | None) -> str:
    """Format a duration in minutes or a pending-confirmation fallback."""

    if value is None:
        return "待确认"
    return f"{format_number(value)} 分钟"


def booking_relevant_items(
    itinerary: Itinerary,
) -> list[tuple[int, str, ItineraryItem]]:
    """List items that are bookable-kinds or require external booking."""

    rows: list[tuple[int, str, ItineraryItem]] = []
    for day in itinerary.days:
        for item in day.items:
            if item.kind in BOOKABLE_KINDS or (
                item.booking_status is BookingStatus.REQUIRES_EXTERNAL_BOOKING
            ):
                rows.append((day.day, day.date.isoformat(), item))
    return rows


def amap_evidence_groups(
    evidence: Sequence[Evidence],
) -> list[tuple[str, list[Evidence]]]:
    """Group Amap evidence into the display sections shared by both formats."""

    groups: list[tuple[str, list[Evidence]]] = []
    for title, capabilities in AMAP_EVIDENCE_GROUPS:
        items = [item for item in evidence if item.capability in capabilities]
        if items:
            groups.append((title, items))
    return groups


def amap_scalar_text(value: object) -> str | None:
    """Return cleaned scalar text for an Amap fact value."""

    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (str, int, float)):
        cleaned = clean(value)
        return cleaned or None
    return None


def amap_fact_pairs(data: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Return ordered, de-duplicated Chinese label/value Amap facts."""

    pairs: list[tuple[str, str]] = []
    seen_labels: set[str] = set()
    for key, label in AMAP_FACT_FIELDS:
        if key not in data or label in seen_labels:
            continue
        value = amap_scalar_text(data.get(key))
        if value is None:
            continue
        seen_labels.add(label)
        pairs.append((label, value))
    return pairs


def limit_amap_group_items(
    items: Sequence[Evidence],
) -> tuple[list[Evidence], int]:
    """Limit nearby items shown in a group and return (visible, hidden count)."""

    visible: list[Evidence] = []
    nearby_shown = 0
    hidden = 0
    for item in items:
        if item.capability is Capability.NEARBY:
            if nearby_shown >= MAX_NEARBY_IN_VIEW:
                hidden += 1
                continue
            nearby_shown += 1
        visible.append(item)
    return visible, hidden


def info_label_for_line(status: InformationStatus | None) -> str:
    """Return an information-status label or the explicit not-provided text."""

    if status is None:
        return "未提供"
    return INFORMATION_LABELS.get(status, status.value)


def quantized_percentage(numerator: Decimal, denominator: Decimal) -> Decimal:
    """Return a non-negative two-decimal percentage rounded half up."""

    if denominator <= 0:
        return Decimal("0.00")
    pct = (numerator / denominator * Decimal("100")).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    if pct < 0:
        return Decimal("0.00")
    return pct
