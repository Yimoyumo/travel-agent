"""Deterministic constraint parsing and clarification-answer normalizers for Planner."""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

from pydantic import ConfigDict, Field, model_validator

from travel_agent.domain.enums import (
    IntercityTransportPreference,
    LocalTransportPreference,
    Pace,
)
from travel_agent.domain.models import (
    BudgetRange,
    Constraints,
    DateRange,
    DomainModel,
    utc_now,
)

_ISO_RANGE_RE = re.compile(
    r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})\s*(?:至|到|~|—|–|\.\.)\s*"
    r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})"
)
_CN_RANGE_RE = re.compile(
    r"(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日?\s*(?:至|到|~|—|–|-)\s*"
    r"(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日?"
)
_SINGLE_ISO_DATE_RE = re.compile(r"(?<!\d)(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?!\d)")
_SINGLE_CN_DATE_RE = re.compile(r"(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日?")
_ORIGIN_RE = re.compile(
    r"(?:从|出发地[:：]?|出发自)\s*([\u4e00-\u9fa5A-Za-z]{2,10}?)(?=出发|到|去|飞|乘|，|,|。|\s|$)"
)
_DESTINATION_RE = re.compile(
    r"(?:去|到|前往|目的地[:：]?|游览)\s*([\u4e00-\u9fa5]{2,8}?)(?=玩|旅游|旅行|度假|度|待|住|\d|[，,。；;\s]|$)"
)
_TRAVELERS_RE = re.compile(r"(\d+)\s*(?:人|位|个人|个成人|成年人)")
_CN_TRAVELERS_RE = re.compile(r"([一两二三四五六七八九十])\s*个?人")
_BUDGET_RE = re.compile(
    r"预算\s*(?:约|大概|在)?\s*(\d+(?:\.\d+)?)(?:\s*[-~至到]\s*(\d+(?:\.\d+)?))?"
)
_TRIP_DAYS_RE = re.compile(r"(\d+|[零一二两三四五六七八九十]+)\s*天")
_INTERESTS_RE = re.compile(
    r"(?:喜欢(?:看|逛|吃)?|偏好|兴趣(?:是|为)?|想看|想逛)[:：\s]*([^，。,；;！!？?\n]+)"
)
_CN_DIGITS: dict[str, int] = {
    "零": 0,
    "一": 1,
    "两": 2,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
}

_SKIP_MARKERS: tuple[str, ...] = (
    "跳过",
    "不确定",
    "不知道",
    "不清楚",
    "都可以",
    "都行",
    "均可",
    "随便",
    "无所谓",
    "不限",
    "你定",
    "默认",
    "灵活",
    "skip",
    "unknown",
    "any",
    "flexible",
    "no preference",
)
_OPTIONAL_CLARIFICATION_FIELDS = frozenset(
    {
        "budget_range",
        "intercity_transport",
        "local_transport",
        "trip_days",
        "pace",
        "interests",
    }
)
_DEFAULT_BUDGET = BudgetRange(min_amount=0.0, max_amount=5000.0)
_DEFAULT_TRIP_DAYS = 3
_DEFAULT_INTERESTS = ["景点"]
_INTERCITY_KEYWORDS: tuple[tuple[IntercityTransportPreference, tuple[str, ...]], ...] = (
    (IntercityTransportPreference.TRAIN, ("高铁", "火车", "动车", "铁路", "train")),
    (IntercityTransportPreference.FLIGHT, ("飞机", "航班", "飞过去", "航空", "flight")),
    (IntercityTransportPreference.BUS, ("大巴", "长途汽车", "客车", "bus")),
    (IntercityTransportPreference.CAR, ("自驾", "开车", "租车", "汽车", "car")),
)
_LOCAL_KEYWORDS: tuple[tuple[LocalTransportPreference, tuple[str, ...]], ...] = (
    (
        LocalTransportPreference.PUBLIC_TRANSIT,
        ("公共交通", "公交", "地铁", "轨交", "public transit"),
    ),
    (LocalTransportPreference.WALKING, ("步行", "走路", "徒步", "walking")),
    (LocalTransportPreference.CYCLING, ("骑行", "自行车", "单车", "骑车", "cycling")),
    (LocalTransportPreference.DRIVING, ("自驾", "打车", "开车", "驾车", "driving")),
)
_PACE_KEYWORDS: tuple[tuple[Pace, tuple[str, ...]], ...] = (
    (Pace.RELAXED, ("轻松", "悠闲", "休闲", "慢节奏", "relaxed")),
    (Pace.PACKED, ("紧凑", "充实", "特种兵", "高强度", "packed")),
    (Pace.BALANCED, ("适中", "均衡", "平衡", "正常节奏", "balanced")),
)


class ExtractedConstraints(DomainModel):
    """Structured constraint extraction requested from an optional chat model."""

    model_config = ConfigDict(extra="ignore")

    origin: str | None = Field(
        default=None,
        description=(
            "Departure city/region explicitly stated by the user; never infer from landmarks."
        ),
    )
    destinations: list[str] = Field(
        default_factory=list,
        description=(
            "Destination cities/regions in user order; exclude attractions, hotels or stations."
        ),
    )
    date_range: DateRange | None = Field(
        default=None,
        description=(
            "Inclusive trip date range. Derive end_date only from explicit start date plus "
            "explicit day count; leave null when ambiguous."
        ),
    )
    travelers: int | None = Field(
        default=None,
        ge=1,
        description="Total number of travelers explicitly stated by the user.",
    )
    trip_days: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Total trip days including both start and end dates; must match date_range.days."
        ),
    )
    budget_range: BudgetRange | None = Field(
        default=None,
        description=(
            "Total trip budget range (not per-person or per-night); CNY unless stated otherwise."
        ),
    )
    intercity_transport: IntercityTransportPreference | None = Field(
        default=None,
        description=(
            "Explicit intercity transport preference: train for 高铁/动车/火车, flight for 飞机, "
            "bus for 大巴, car for 自驾; null when unspecified."
        ),
    )
    local_transport: LocalTransportPreference | None = Field(
        default=None,
        description="Explicit local transport preference; null when unspecified.",
    )
    interests: list[str] = Field(
        default_factory=list,
        description=(
            "Explicit user interests using their original wording (e.g. 自然风光, 博物馆, 美食); "
            "do not generalize to 景点 or include pace words."
        ),
    )
    pace: Pace | None = Field(
        default=None,
        description="Explicit pace preference: relaxed, balanced, packed; null when unspecified.",
    )

    @model_validator(mode="before")
    @classmethod
    def _accept_budget_alias(cls, value: Any) -> Any:
        if isinstance(value, dict) and "budget" in value:
            data = dict(value)
            budget = data.pop("budget")
            data.setdefault("budget_range", budget)
            return data
        return value


def _parse_date_range_from_text(text: str) -> DateRange | None:
    iso_match = _ISO_RANGE_RE.search(text)
    if iso_match is not None:
        year1, month1, day1, year2, month2, day2 = (int(value) for value in iso_match.groups())
        try:
            return DateRange(
                start_date=date(year1, month1, day1),
                end_date=date(year2, month2, day2),
            )
        except ValueError:
            return None
    cn_match = _CN_RANGE_RE.search(text)
    if cn_match is not None:
        year1_raw, cn_month1, cn_day1, year2_raw, cn_month2, cn_day2 = cn_match.groups()
        fallback_year = utc_now().year
        year1 = int(year1_raw) if year1_raw else fallback_year
        year2 = int(year2_raw) if year2_raw else year1
        try:
            return DateRange(
                start_date=date(year1, int(cn_month1), int(cn_day1)),
                end_date=date(year2, int(cn_month2), int(cn_day2)),
            )
        except ValueError:
            return None
    return None


def _parse_single_date_answer(value: Any) -> date | None:
    """Parse a single departure date answer."""

    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    iso_match = _SINGLE_ISO_DATE_RE.search(text)
    if iso_match is not None:
        year, month, day = (int(part) for part in iso_match.groups())
    else:
        cn_match = _SINGLE_CN_DATE_RE.search(text)
        if cn_match is None:
            return None
        year_raw, cn_month, cn_day = cn_match.groups()
        year = int(year_raw) if year_raw else utc_now().year
        month, day = int(cn_month), int(cn_day)
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _parse_budget_range_from_text(text: str) -> BudgetRange | None:
    match = _BUDGET_RE.search(text)
    if match is None:
        return None
    low = float(match.group(1))
    high_raw = match.group(2)
    high = float(high_raw) if high_raw is not None else low
    try:
        return BudgetRange(min_amount=min(low, high), max_amount=max(low, high))
    except ValueError:
        return None


def _parse_cn_number(raw: str) -> int | None:
    text = raw.strip()
    if not text:
        return None
    if text.isdigit():
        value = int(text)
        return value if value >= 1 else None
    if any(char not in _CN_DIGITS for char in text):
        return None
    if "十" not in text:
        if len(text) == 1:
            value = _CN_DIGITS[text]
            return value if value >= 1 else None
        return None
    tens_part, _, ones_part = text.partition("十")
    if "十" in ones_part or len(tens_part) > 1 or len(ones_part) > 1:
        return None
    tens = _CN_DIGITS[tens_part] if tens_part else 1
    ones = _CN_DIGITS[ones_part] if ones_part else 0
    value = tens * 10 + ones
    return value if value >= 1 else None


def _parse_trip_days_answer(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 1 else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        digit_match = re.search(r"\d+", text)
        if digit_match is not None:
            parsed = int(digit_match.group(0))
            return parsed if parsed >= 1 else None
        cn_match = re.search(r"[零一二两三四五六七八九十]+", text)
        if cn_match is not None:
            return _parse_cn_number(cn_match.group(0))
    return None


def _is_skip_answer(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, bool):
        return False
    text = str(value).strip().lower()
    if not text or text in {"无", "none", "null", "-", "—"}:
        return True
    return any(marker in text for marker in _SKIP_MARKERS)


def _parse_pace_answer(value: Any) -> Pace | None:
    if isinstance(value, Pace):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        for pace, keywords in _PACE_KEYWORDS:
            if any(keyword in text for keyword in keywords):
                return pace
        try:
            return Pace(text)
        except ValueError:
            return None
    return None


def _parse_intercity_answer(value: Any) -> IntercityTransportPreference | None:
    if isinstance(value, IntercityTransportPreference):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text == IntercityTransportPreference.FLEXIBLE.value:
            return IntercityTransportPreference.FLEXIBLE
        for preference, keywords in _INTERCITY_KEYWORDS:
            if any(keyword in text for keyword in keywords):
                return preference
        try:
            return IntercityTransportPreference(text)
        except ValueError:
            return None
    return None


def _parse_local_transport_answer(value: Any) -> LocalTransportPreference | None:
    if isinstance(value, LocalTransportPreference):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text == LocalTransportPreference.FLEXIBLE.value:
            return LocalTransportPreference.FLEXIBLE
        for preference, keywords in _LOCAL_KEYWORDS:
            if any(keyword in text for keyword in keywords):
                return preference
        try:
            return LocalTransportPreference(text)
        except ValueError:
            return None
    return None


def _infer_intercity_from_text(text: str) -> IntercityTransportPreference | None:
    lowered = text.lower()
    for preference, keywords in _INTERCITY_KEYWORDS:
        if any(keyword in lowered for keyword in keywords):
            return preference
    return None


def _infer_local_transport_from_text(text: str) -> LocalTransportPreference | None:
    lowered = text.lower()
    for preference, keywords in _LOCAL_KEYWORDS:
        if any(keyword in lowered for keyword in keywords):
            return preference
    return None


def _default_optional_value(
    field_name: str,
    constraints: Constraints,
) -> tuple[Any, str] | None:
    if field_name == "budget_range":
        return _DEFAULT_BUDGET, "未提供预算，默认按 5000 CNY 以内规划。"
    if field_name == "intercity_transport":
        return (
            IntercityTransportPreference.FLEXIBLE,
            "未明确城际交通偏好，默认灵活选择交通方式。",
        )
    if field_name == "local_transport":
        return (
            LocalTransportPreference.FLEXIBLE,
            "未明确市内交通偏好，默认灵活选择市内交通。",
        )
    if field_name == "trip_days":
        days = (
            constraints.date_range.days
            if constraints.date_range is not None
            else _DEFAULT_TRIP_DAYS
        )
        return days, f"未明确出行天数，默认按 {days} 天规划。"
    if field_name == "pace":
        return Pace.BALANCED, "未明确游玩节奏，默认采用适中节奏。"
    if field_name == "interests":
        return list(_DEFAULT_INTERESTS), "未明确兴趣偏好，默认以经典景点为主。"
    return None


def _parse_date_range_answer(value: Any) -> DateRange | None:
    if isinstance(value, DateRange):
        return value
    if isinstance(value, dict):
        try:
            return DateRange.model_validate(value)
        except Exception:
            return None
    if isinstance(value, str):
        parsed = _parse_date_range_from_text(value)
        if parsed is not None:
            return parsed
        text = value.strip()
        parts = [
            part.strip() for part in re.split(r"(?:至|到|~|—|–|\.\.|,|，|/)", text) if part.strip()
        ]
        if len(parts) == 2:
            return _parse_date_range_from_text(f"{parts[0]} 至 {parts[1]}")
    return None


def _parse_travelers_answer(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 1 else None
    if isinstance(value, str):
        match = re.search(r"\d+", value)
        if match is not None:
            parsed = int(match.group(0))
            return parsed if parsed >= 1 else None
        for char, number in _CN_DIGITS.items():
            if char in value:
                return number
    return None


def _parse_budget_answer(value: Any) -> BudgetRange | None:
    if isinstance(value, BudgetRange):
        return value
    if isinstance(value, dict):
        try:
            return BudgetRange.model_validate(value)
        except Exception:
            return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        amount = float(value)
        return BudgetRange(min_amount=0.0, max_amount=amount) if amount >= 0 else None
    if isinstance(value, str):
        return _parse_budget_range_from_text(f"预算 {value}")
    return None


def _parse_destinations_answer(value: Any) -> list[str]:
    if isinstance(value, str):
        parts = [part.strip() for part in re.split(r"[,，、;/；\s]+", value) if part.strip()]
        return parts
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


def _parse_interests_answer(value: Any) -> list[str]:
    if isinstance(value, str):
        parts = [
            part.strip() for part in re.split(r"[,，、;/；\s]+|和|及|与", value) if part.strip()
        ]
        return list(dict.fromkeys(parts))
    return _parse_destinations_answer(value)
