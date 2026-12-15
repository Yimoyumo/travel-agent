"""Planner Agent: clarification, query planning, itinerary generation and repair."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import ConfigDict, Field, model_validator

from travel_agent.agents.structured import invoke_structured_output
from travel_agent.domain.enums import (
    AgentRole,
    AgentStatus,
    ApprovalStatus,
    BudgetCategory,
    CandidateType,
    Capability,
    EvidenceStatus,
    InformationStatus,
    IntercityTransportPreference,
    ItineraryItemType,
    LocalTransportPreference,
    OverwritePolicy,
    Pace,
    ValidationStatus,
)
from travel_agent.domain.models import (
    ApprovalState,
    BudgetLine,
    BudgetRange,
    Candidate,
    ClarificationAnswer,
    ClarificationQuestion,
    Constraints,
    DateRange,
    DomainModel,
    Evidence,
    Itinerary,
    ItineraryDay,
    ItineraryItem,
    SaveItineraryParams,
    TravelRequest,
    ValidationReport,
    utc_now,
)
from travel_agent.domain.protocols import (
    AgentResult,
    FreshnessRequirement,
    ResearchTask,
)
from travel_agent.services.budget import calculate_budget
from travel_agent.services.evidence import is_stale
from travel_agent.services.idempotency import canonical_json
from travel_agent.services.metrics import MetricsRecorder
from travel_agent.services.scheduler import CHINA_TZ, repair_schedule

_ISO_RANGE_RE = re.compile(
    r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})\s*(?:至|到|~|—|–|\.\.)\s*"
    r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})"
)
_CN_RANGE_RE = re.compile(
    r"(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日?\s*(?:至|到|~|—|–|-)\s*"
    r"(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日?"
)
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
_FOOD_KEYWORDS: tuple[str, ...] = ("美食", "小吃", "餐厅", "火锅", "餐饮", "菜")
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
_FEEDBACK_CAPABILITY_KEYWORDS: tuple[tuple[Capability, tuple[str, ...]], ...] = (
    (Capability.HOTEL, ("酒店", "住宿", "住", "房", "经济", "预算")),
    (Capability.POI, ("景点", "景区", "游览", "博物院", "博物馆", "胡同", "行程")),
    (Capability.TICKET, ("门票", "票价", "付费", "购票", "预约")),
    (Capability.TRAIN, ("高铁", "火车", "车次", "12306", "城际", "往返交通")),
    (Capability.ROUTE, ("路线", "市内交通", "交通", "公交", "地铁", "步行", "打车", "换乘")),
)


def _capabilities_for_feedback(feedback: str) -> list[Capability]:
    """Map user rejection feedback to the affected research capabilities."""

    capabilities: list[Capability] = []
    for capability, keywords in _FEEDBACK_CAPABILITY_KEYWORDS:
        if capability in capabilities:
            continue
        if any(keyword in feedback for keyword in keywords):
            capabilities.append(capability)
    return capabilities


class ExtractedConstraints(DomainModel):
    """Structured constraint extraction requested from an optional chat model."""

    model_config = ConfigDict(extra="ignore")

    origin: str | None = None
    destinations: list[str] = Field(default_factory=list)
    date_range: DateRange | None = None
    travelers: int | None = Field(default=None, ge=1)
    trip_days: int | None = Field(default=None, ge=1)
    budget_range: BudgetRange | None = None
    intercity_transport: IntercityTransportPreference | None = None
    local_transport: LocalTransportPreference | None = None
    interests: list[str] = Field(default_factory=list)
    pace: Pace | None = None

    @model_validator(mode="before")
    @classmethod
    def _accept_budget_alias(cls, value: Any) -> Any:
        if isinstance(value, dict) and "budget" in value:
            data = dict(value)
            budget = data.pop("budget")
            data.setdefault("budget_range", budget)
            return data
        return value


def _candidate_clock(candidate: Candidate, key: str) -> time | None:
    value = candidate.data.get(key)
    if not isinstance(value, str):
        return None
    try:
        return time.fromisoformat(value.strip()[:5])
    except ValueError:
        return None


class PlannerPrivateState(DomainModel):
    """Planner-only scratch state; never written into ParentState."""

    extracted_fields: list[str] = Field(default_factory=list)
    draft_itinerary: Itinerary | None = None
    repair_notes: list[str] = Field(default_factory=list)
    clarification_questions: list[ClarificationQuestion] = Field(default_factory=list)


def compute_itinerary_content_hash(itinerary: Itinerary) -> str:
    """Return a stable ``sha256:...`` digest for the itinerary content."""

    payload = canonical_json(itinerary.model_dump(mode="json"))
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def build_save_itinerary_params(
    itinerary: Itinerary,
    *,
    output_dir: str,
    formats: Sequence[str] = ("md", "json"),
    overwrite_policy: OverwritePolicy = OverwritePolicy.REJECT_IF_EXISTS,
) -> SaveItineraryParams:
    """Build the structured write parameters shown to the user for approval."""

    return SaveItineraryParams(
        trip_id=itinerary.trip_id,
        revision=itinerary.revision,
        output_dir=output_dir,
        formats=list(formats),
        content_hash=compute_itinerary_content_hash(itinerary),
        overwrite_policy=overwrite_policy,
    )


def trip_id_for_request(request: TravelRequest) -> str:
    """Derive a stable trip identifier from the request identifier."""

    if request.request_id.startswith("req-"):
        return f"trip-{request.request_id[4:]}"
    return f"trip-{request.request_id}"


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
            part.strip()
            for part in re.split(r"(?:至|到|~|—|–|\.\.|,|，|/)", text)
            if part.strip()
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
            part.strip()
            for part in re.split(r"[,，、;/；\s]+|和|及|与", value)
            if part.strip()
        ]
        return list(dict.fromkeys(parts))
    return _parse_destinations_answer(value)


class PlannerAgent:
    """Deterministic Planner with optional structured-LLM enrichment hooks."""

    def __init__(
        self,
        model: BaseChatModel | None = None,
        *,
        metrics: MetricsRecorder | None = None,
    ) -> None:
        self.model = model
        self.metrics = metrics
        self._extraction_cache: dict[str, ExtractedConstraints | None] = {}

    # ------------------------------------------------------------------
    # Clarification
    # ------------------------------------------------------------------
    def enrich_request(self, request: TravelRequest) -> TravelRequest:
        """Extract missing constraints from the raw user input.

        Deterministic regex parsing runs first and remains authoritative. When a
        chat model is injected it may fill any fields still missing (including
        interests and pace); model failures silently fall back to the regex
        result.
        """

        constraints = request.constraints
        private = PlannerPrivateState()
        updates: dict[str, Any] = {}
        text = request.raw_input

        if not constraints.origin:
            match = _ORIGIN_RE.search(text)
            if match is not None:
                updates["origin"] = match.group(1).strip()
                private.extracted_fields.append("origin")
        if not constraints.destinations:
            match = _DESTINATION_RE.search(text)
            if match is not None:
                destination = match.group(1).strip()
                if destination:
                    updates["destinations"] = [destination]
                    private.extracted_fields.append("destinations")
        if constraints.date_range is None:
            parsed_range = _parse_date_range_from_text(text)
            if parsed_range is not None:
                updates["date_range"] = parsed_range
                private.extracted_fields.append("date_range")
        if constraints.travelers is None:
            match = _TRAVELERS_RE.search(text)
            if match is not None:
                updates["travelers"] = int(match.group(1))
                private.extracted_fields.append("travelers")
            else:
                cn_match = _CN_TRAVELERS_RE.search(text)
                if cn_match is not None:
                    updates["travelers"] = _CN_DIGITS[cn_match.group(1)]
                    private.extracted_fields.append("travelers")
        if constraints.budget_range is None:
            parsed_budget = _parse_budget_range_from_text(text)
            if parsed_budget is not None:
                updates["budget_range"] = parsed_budget
                private.extracted_fields.append("budget_range")
        if constraints.trip_days is None:
            days_match = _TRIP_DAYS_RE.search(text)
            if days_match is not None:
                parsed_days = _parse_cn_number(days_match.group(1))
                if parsed_days is not None and (
                    constraints.date_range is None
                    or constraints.date_range.days == parsed_days
                ):
                    updates["trip_days"] = parsed_days
                    private.extracted_fields.append("trip_days")
        if constraints.intercity_transport is None:
            parsed_intercity = _infer_intercity_from_text(text)
            if parsed_intercity is not None:
                updates["intercity_transport"] = parsed_intercity
                private.extracted_fields.append("intercity_transport")
        if constraints.local_transport is None:
            parsed_local = _infer_local_transport_from_text(text)
            if parsed_local is not None:
                updates["local_transport"] = parsed_local
                private.extracted_fields.append("local_transport")
        if constraints.pace is None:
            parsed_pace = _parse_pace_answer(text)
            if parsed_pace is not None:
                updates["pace"] = parsed_pace
                private.extracted_fields.append("pace")
        if not constraints.interests:
            interest_match = _INTERESTS_RE.search(text)
            if interest_match is not None:
                parsed_interests = _parse_interests_answer(interest_match.group(1))
                if parsed_interests:
                    updates["interests"] = parsed_interests
                    private.extracted_fields.append("interests")

        if self.model is not None:
            extracted = self._extract_constraints_with_model(text)
            if extracted is not None:
                model_updates = self._missing_fields_from_extraction(
                    constraints,
                    updates,
                    extracted,
                )
                updates.update(model_updates)
                private.extracted_fields.extend(
                    field for field in model_updates if field not in private.extracted_fields
                )

        if not updates:
            return request

        merged = {**constraints.model_dump(), **updates}
        new_constraints = Constraints.model_validate(merged)
        return request.model_copy(update={"constraints": new_constraints})

    def _extract_constraints_with_model(self, text: str) -> ExtractedConstraints | None:
        if self.model is None:
            return None
        if text in self._extraction_cache:
            return self._extraction_cache[text]
        prompt = (
            "从用户的中文或英文旅行请求中抽取结构化约束。只返回明确或高置信度信息，"
            "无法确定的字段留空，不要编造。字段包括 origin、destinations、date_range、"
            "travelers、trip_days、budget_range、intercity_transport"
            "（train/flight/car/bus/flexible）、local_transport"
            "（public_transit/walking/cycling/driving/flexible）、interests、"
            "pace（relaxed/balanced/packed）。\n"
            f"用户请求: {text}"
        )
        extracted, _ = invoke_structured_output(
            self.model,
            ExtractedConstraints,
            prompt,
            name="planner.extract_constraints",
            node="planner",
            metrics=self.metrics,
            metadata={"raw_input_length": len(text)},
        )
        self._extraction_cache[text] = extracted
        return extracted

    @staticmethod
    def _missing_fields_from_extraction(
        constraints: Constraints,
        deterministic_updates: dict[str, Any],
        extracted: ExtractedConstraints,
    ) -> dict[str, Any]:
        missing: dict[str, Any] = {}
        if (
            not constraints.origin
            and "origin" not in deterministic_updates
            and extracted.origin
        ):
            origin = extracted.origin.strip()
            if origin:
                missing["origin"] = origin
        if (
            not constraints.destinations
            and "destinations" not in deterministic_updates
            and extracted.destinations
        ):
            destinations = [
                item.strip() for item in extracted.destinations if item and item.strip()
            ]
            if destinations:
                missing["destinations"] = list(dict.fromkeys(destinations))
        if (
            constraints.date_range is None
            and "date_range" not in deterministic_updates
            and extracted.date_range is not None
        ):
            missing["date_range"] = extracted.date_range
        if (
            constraints.travelers is None
            and "travelers" not in deterministic_updates
            and extracted.travelers is not None
        ):
            missing["travelers"] = extracted.travelers
        if (
            constraints.trip_days is None
            and "trip_days" not in deterministic_updates
            and extracted.trip_days is not None
            and (
                constraints.date_range is None
                or constraints.date_range.days == extracted.trip_days
            )
        ):
            missing["trip_days"] = extracted.trip_days
        if (
            constraints.budget_range is None
            and "budget_range" not in deterministic_updates
            and extracted.budget_range is not None
        ):
            missing["budget_range"] = extracted.budget_range
        if (
            constraints.intercity_transport is None
            and "intercity_transport" not in deterministic_updates
            and extracted.intercity_transport is not None
        ):
            missing["intercity_transport"] = extracted.intercity_transport
        if (
            constraints.local_transport is None
            and "local_transport" not in deterministic_updates
            and extracted.local_transport is not None
        ):
            missing["local_transport"] = extracted.local_transport
        if (
            not constraints.interests
            and "interests" not in deterministic_updates
            and extracted.interests
        ):
            interests = [
                item.strip() for item in extracted.interests if item and item.strip()
            ]
            if interests:
                missing["interests"] = list(dict.fromkeys(interests))
        if (
            "pace" not in deterministic_updates
            and constraints.pace is None
            and extracted.pace is not None
        ):
            missing["pace"] = extracted.pace
        return missing

    def clarify(self, request: TravelRequest) -> AgentResult:
        """Return a structured clarification request when constraints are missing."""

        request = self.enrich_request(request)
        constraints = request.constraints
        answered_fields = {
            answer.field for answer in request.clarification_answers
        }
        questions: list[ClarificationQuestion] = []
        if not constraints.origin:
            questions.append(
                ClarificationQuestion(
                    question_id="q-origin",
                    field="origin",
                    prompt="请告诉我出发城市（例如：上海）",
                )
            )
        if not constraints.destinations:
            questions.append(
                ClarificationQuestion(
                    question_id="q-destinations",
                    field="destinations",
                    prompt="请告诉我目的地城市（例如：杭州）",
                )
            )
        if constraints.date_range is None:
            questions.append(
                ClarificationQuestion(
                    question_id="q-date_range",
                    field="date_range",
                    prompt="请告诉我出行日期范围（例如：2026-12-20 至 2026-12-24）",
                )
            )
        if constraints.travelers is None:
            questions.append(
                ClarificationQuestion(
                    question_id="q-travelers",
                    field="travelers",
                    prompt="请告诉我出行人数（例如：2）",
                )
            )
        if (
            constraints.budget_range is None
            and "budget_range" not in answered_fields
        ):
            questions.append(
                ClarificationQuestion(
                    question_id="q-budget_range",
                    field="budget_range",
                    prompt="请告诉我整体预算范围（例如：5000，或回复“跳过”使用默认预算）",
                    options=["5000", "跳过"],
                )
            )
        if (
            constraints.intercity_transport is None
            and "intercity_transport" not in answered_fields
        ):
            questions.append(
                ClarificationQuestion(
                    question_id="q-intercity_transport",
                    field="intercity_transport",
                    prompt="城际交通偏好？（火车/飞机/汽车/大巴/都可以）",
                    options=["train", "flight", "car", "bus", "flexible"],
                )
            )
        if (
            constraints.local_transport is None
            and "local_transport" not in answered_fields
        ):
            questions.append(
                ClarificationQuestion(
                    question_id="q-local_transport",
                    field="local_transport",
                    prompt="市内交通偏好？（公共交通/步行/骑行/自驾/都可以）",
                    options=[
                        "public_transit",
                        "walking",
                        "cycling",
                        "driving",
                        "flexible",
                    ],
                )
            )
        if (
            constraints.trip_days is None
            and constraints.date_range is None
            and "trip_days" not in answered_fields
        ):
            questions.append(
                ClarificationQuestion(
                    question_id="q-trip_days",
                    field="trip_days",
                    prompt="计划出行几天？（例如：3天，或回复“跳过”使用默认天数）",
                    options=["3天", "跳过"],
                )
            )
        if constraints.pace is None and "pace" not in answered_fields:
            questions.append(
                ClarificationQuestion(
                    question_id="q-pace",
                    field="pace",
                    prompt="游玩节奏偏好？（轻松/适中/紧凑，或回复“跳过”使用默认节奏）",
                    options=["relaxed", "balanced", "packed", "跳过"],
                )
            )
        if not constraints.interests and "interests" not in answered_fields:
            questions.append(
                ClarificationQuestion(
                    question_id="q-interests",
                    field="interests",
                    prompt="兴趣偏好？（例如：美食、博物馆、自然风光，或回复“跳过”）",
                    options=["美食", "博物馆", "自然风光", "跳过"],
                )
            )
        if questions:
            return AgentResult(
                agent=AgentRole.PLANNER,
                status=AgentStatus.NEEDS_INPUT,
                clarification_questions=questions,
                next_node="clarify",
            )
        return AgentResult(
            agent=AgentRole.PLANNER,
            status=AgentStatus.SUCCESS,
            next_node="research",
        )

    def apply_clarification_answers(
        self,
        request: TravelRequest,
        payload: object,
        questions: list[ClarificationQuestion] | None = None,
    ) -> TravelRequest:
        """Apply a resumed clarification payload to the request constraints."""

        question_list = questions or []
        by_id = {question.question_id: question for question in question_list}
        by_field = {question.field: question for question in question_list}
        field_answers: dict[str, Any] = {}

        def _ingest(item: object) -> None:
            if isinstance(item, dict):
                if "answers" in item and isinstance(item["answers"], (dict, list)):
                    _ingest(item["answers"])
                    return
                field_value = item.get("field")
                answer_value = item.get("answer")
                question_id = item.get("question_id")
                if isinstance(field_value, str):
                    field_answers[field_value] = answer_value
                    return
                if isinstance(question_id, str):
                    question = by_id.get(question_id)
                    field_name = question.field if question is not None else question_id
                    field_answers[field_name] = answer_value
                    return
                for key, value in item.items():
                    if key in by_field:
                        field_answers[key] = value
                    elif key in by_id:
                        field_answers[by_id[key].field] = value
                    else:
                        field_answers[str(key)] = value
                return
            if isinstance(item, list):
                for entry in item:
                    if isinstance(entry, str):
                        continue
                    _ingest(entry)

        if isinstance(payload, list):
            for index, entry in enumerate(payload):
                if isinstance(entry, str) and index < len(question_list):
                    field_answers[question_list[index].field] = entry
                else:
                    _ingest(entry)
        else:
            _ingest(payload)

        constraints_updates: dict[str, Any] = {}
        answers: list[ClarificationAnswer] = list(request.clarification_answers)
        default_assumptions: list[str] = list(request.default_assumptions)
        skipped_fields: set[str] = set()
        constraints = request.constraints

        for field_name, raw_value in field_answers.items():
            question = by_field.get(field_name) or by_id.get(field_name)
            resolved_field = question.field if question is not None else field_name
            question_id = (
                question.question_id
                if question is not None
                else f"q-{resolved_field}"
            )
            if (
                resolved_field in _OPTIONAL_CLARIFICATION_FIELDS
                and _is_skip_answer(raw_value)
            ):
                default_result = _default_optional_value(resolved_field, constraints)
                if default_result is None:
                    continue
                default_value, assumption = default_result
                constraints_updates[resolved_field] = default_value
                skipped_fields.add(resolved_field)
                if assumption and assumption not in default_assumptions:
                    default_assumptions.append(assumption)
                skip_text = (
                    str(raw_value).strip()
                    if isinstance(raw_value, str) and raw_value.strip()
                    else "跳过"
                )
                answers.append(
                    ClarificationAnswer(
                        question_id=question_id,
                        field=resolved_field,
                        answer=skip_text,
                    )
                )
                continue
            if raw_value is None:
                continue
            normalized: Any
            if resolved_field == "origin":
                normalized = str(raw_value).strip()
                if not normalized:
                    continue
            elif resolved_field == "destinations":
                normalized = _parse_destinations_answer(raw_value)
                if not normalized:
                    continue
            elif resolved_field == "date_range":
                normalized = _parse_date_range_answer(raw_value)
                if normalized is None:
                    continue
            elif resolved_field == "travelers":
                normalized = _parse_travelers_answer(raw_value)
                if normalized is None:
                    continue
            elif resolved_field == "trip_days":
                normalized = _parse_trip_days_answer(raw_value)
                if normalized is None:
                    continue
            elif resolved_field == "budget_range":
                normalized = _parse_budget_answer(raw_value)
                if normalized is None:
                    continue
            elif resolved_field == "intercity_transport":
                normalized = _parse_intercity_answer(raw_value)
                if normalized is None:
                    continue
            elif resolved_field == "local_transport":
                normalized = _parse_local_transport_answer(raw_value)
                if normalized is None:
                    continue
            elif resolved_field == "interests":
                normalized = _parse_interests_answer(raw_value)
                if not normalized:
                    continue
            elif resolved_field == "pace":
                normalized = _parse_pace_answer(raw_value)
                if normalized is None:
                    continue
            else:
                normalized = str(raw_value).strip()
                if not normalized:
                    continue
            constraints_updates[resolved_field] = normalized
            if isinstance(normalized, list):
                answer_text = ",".join(normalized)
            elif isinstance(normalized, DateRange):
                answer_text = (
                    f"{normalized.start_date.isoformat()}..{normalized.end_date.isoformat()}"
                )
            elif isinstance(normalized, BudgetRange):
                answer_text = (
                    f"{normalized.currency}:{normalized.min_amount}-{normalized.max_amount}"
                )
            else:
                answer_text = str(normalized)
            answers.append(
                ClarificationAnswer(
                    question_id=question_id,
                    field=resolved_field,
                    answer=answer_text,
                )
            )

        if "trip_days" in skipped_fields:
            date_range_update = constraints_updates.get(
                "date_range",
                constraints.date_range,
            )
            if isinstance(date_range_update, DateRange):
                constraints_updates["trip_days"] = date_range_update.days
                days_assumption = f"未明确出行天数，默认按 {date_range_update.days} 天规划。"
                default_assumptions = [
                    assumption
                    for assumption in default_assumptions
                    if not assumption.startswith("未明确出行天数")
                ]
                if days_assumption not in default_assumptions:
                    default_assumptions.append(days_assumption)

        if (
            not constraints_updates
            and len(answers) == len(request.clarification_answers)
            and len(default_assumptions) == len(request.default_assumptions)
        ):
            return request
        merged_constraints = {**constraints.model_dump(), **constraints_updates}
        try:
            new_constraints = Constraints.model_validate(merged_constraints)
        except Exception:
            return request.model_copy(
                update={
                    "clarification_answers": answers,
                    "default_assumptions": default_assumptions,
                }
            )
        return request.model_copy(
            update={
                "constraints": new_constraints,
                "clarification_answers": answers,
                "default_assumptions": default_assumptions,
            }
        )

    # ------------------------------------------------------------------
    # Query planning
    # ------------------------------------------------------------------
    def plan_research(self, request: TravelRequest) -> AgentResult:
        """Build the structured ResearchTask for the current request."""

        request = self.enrich_request(request)
        constraints = request.constraints
        if not constraints.is_complete or constraints.date_range is None:
            return AgentResult(
                agent=AgentRole.PLANNER,
                status=AgentStatus.NEEDS_INPUT,
                clarification_questions=self.clarify(request).clarification_questions,
                next_node="clarify",
            )

        capabilities: list[Capability] = []
        if constraints.origin and constraints.origin not in constraints.destinations:
            capabilities.append(Capability.TRAIN)
        capabilities.append(Capability.POI)
        capabilities.append(Capability.WEATHER)
        if constraints.date_range.nights > 0:
            capabilities.append(Capability.HOTEL)
        if constraints.interests:
            capabilities.append(Capability.WEB)
        capabilities.append(Capability.ROUTE)
        capabilities.append(Capability.TICKET)

        freshness = [
            FreshnessRequirement(capability=Capability.TRAIN, max_age_seconds=900),
            FreshnessRequirement(capability=Capability.ROUTE, max_age_seconds=600),
            FreshnessRequirement(capability=Capability.TICKET, max_age_seconds=600),
            FreshnessRequirement(capability=Capability.POI, max_age_seconds=86400),
            FreshnessRequirement(capability=Capability.WEATHER, max_age_seconds=3600),
            FreshnessRequirement(capability=Capability.HOTEL, max_age_seconds=3600),
            FreshnessRequirement(capability=Capability.WEB, max_age_seconds=86400),
        ]
        task = ResearchTask(
            destinations=list(constraints.destinations),
            date_range=constraints.date_range,
            origin=constraints.origin or "",
            travelers=constraints.travelers or 1,
            budget_range=constraints.budget_range,
            intercity_transport=constraints.intercity_transport
            or IntercityTransportPreference.FLEXIBLE,
            local_transport=constraints.local_transport
            or LocalTransportPreference.FLEXIBLE,
            interests=list(constraints.interests),
            required_capabilities=capabilities,
            tool_budget=max(16, len(constraints.destinations) * 6 + 6),
            freshness_requirements=[
                item for item in freshness if item.capability in capabilities
            ],
        )
        return AgentResult(
            agent=AgentRole.PLANNER,
            status=AgentStatus.SUCCESS,
            research_task=task,
            next_node="research",
        )

    # ------------------------------------------------------------------
    # Itinerary generation and repair
    # ------------------------------------------------------------------
    def generate_itinerary(
        self,
        request: TravelRequest,
        task: ResearchTask,
        evidence: list[Evidence],
        candidates: list[Candidate],
        *,
        revision: int = 1,
        change_reason: str | None = None,
        feedback: str | None = None,
        repair_actions: list[str] | None = None,
        previous: Itinerary | None = None,
    ) -> AgentResult:
        """Deterministically assemble an itinerary from evidence and candidates."""

        private = PlannerPrivateState(repair_notes=list(repair_actions or []))
        constraints = request.constraints
        date_range = constraints.date_range or task.date_range
        destinations = constraints.destinations or list(task.destinations)
        existing_now = utc_now()
        evidence_by_id = {item.evidence_id: item for item in evidence}
        usable = self._usable_candidates(candidates, evidence_by_id, now=existing_now)
        previous_keys: set[tuple[str, str]] = set()
        for day in previous.days if previous is not None else []:
            for item in day.items:
                if item.provider is not None and item.external_id is not None:
                    previous_keys.add((item.provider, item.external_id))

        def _price_key(item: Candidate) -> tuple[float, str, str]:
            return (
                item.price if item.price is not None else 0.0,
                item.name,
                item.external_id,
            )

        poi_candidates = [item for item in usable if item.category is CandidateType.ATTRACTION]
        foods = sorted(
            (
                item
                for item in poi_candidates
                if str(item.data.get("keyword") or "") in _FOOD_KEYWORDS
            ),
            key=_price_key,
        )
        preferred_keywords = {
            keyword
            for keyword in task.interests
            if keyword not in _FOOD_KEYWORDS
        }

        def _attraction_key(item: Candidate) -> tuple[object, ...]:
            keyword = str(item.data.get("keyword") or "")
            return (0 if keyword in preferred_keywords else 1, *_price_key(item))

        attractions = sorted(
            (item for item in poi_candidates if item not in foods),
            key=_attraction_key,
        )
        transports = sorted(
            (
                item
                for item in usable
                if item.category
                in {CandidateType.INTERCITY_TRANSPORT, CandidateType.LOCAL_TRANSPORT}
            ),
            key=_price_key,
        )
        outbound_transports = [
            item for item in transports if item.data.get("direction") != "return"
        ]
        return_transports = sorted(
            (item for item in transports if item.data.get("direction") == "return"),
            key=lambda item: (
                0
                if (_candidate_clock(item, "departure_time") or time(0, 0)).hour >= 14
                else 1,
                *_price_key(item),
            ),
        )
        hotels = sorted(
            (item for item in usable if item.category is CandidateType.HOTEL),
            key=_price_key,
        )

        transport = self._select_candidate(
            outbound_transports,
            previous_keys=previous_keys,
            feedback=feedback,
            keywords=("交通", "车次", "火车", "高铁", "换"),
        )
        return_transport = self._select_candidate(
            return_transports,
            previous_keys=previous_keys,
            feedback=feedback,
            keywords=("返程", "回程", "交通", "高铁", "换"),
        )
        hotel = self._select_candidate(
            hotels,
            previous_keys=previous_keys,
            feedback=feedback,
            keywords=("酒店", "住宿", "住", "换"),
        )

        day_dates: list[date] = []
        cursor = date_range.start_date
        while cursor <= date_range.end_date:
            day_dates.append(cursor)
            cursor += timedelta(days=1)

        days: list[ItineraryDay] = []
        shift = 1 if feedback and ("换" in feedback or "调整" in feedback) else 0
        for index, day_date in enumerate(day_dates):
            day_number = index + 1
            city = destinations[min(index, len(destinations) - 1)] if destinations else None
            items: list[ItineraryItem] = []
            if day_number == 1 and transport is not None:
                departure = _candidate_clock(transport, "departure_time") or time(7, 30)
                arrival = _candidate_clock(transport, "arrival_time") or time(9, 30)
                items.append(
                    self._item_from_candidate(
                        transport,
                        item_id=f"transport-{revision}-{transport.external_id}",
                        kind=ItineraryItemType.TRANSPORT,
                        title=transport.name,
                        start_at=datetime.combine(day_date, departure, tzinfo=CHINA_TZ),
                        end_at=datetime.combine(day_date, arrival, tzinfo=CHINA_TZ),
                        city=transport.city or city,
                    )
                )

            attraction: Candidate | None = None
            if attractions:
                offset = (index + shift) % len(attractions)
                ordered_attractions = attractions[offset:] + attractions[:offset]
                attraction = self._select_candidate(
                    ordered_attractions,
                    previous_keys=previous_keys,
                    feedback=feedback,
                    keywords=("景点", "换"),
                )
            if attraction is not None:
                start_hour = 10
                minute = 30 if (day_number == 1 and transport is not None) else 0
                start = datetime.combine(day_date, time(start_hour, minute), tzinfo=CHINA_TZ)
                end = start + timedelta(hours=2)
                items.append(
                    self._item_from_candidate(
                        attraction,
                        item_id=f"attraction-{revision}-{day_number}-{attraction.external_id}",
                        kind=ItineraryItemType.ATTRACTION,
                        title=attraction.name,
                        start_at=start,
                        end_at=end,
                        city=attraction.city or city,
                    )
                )
            else:
                fallback_city = city or (destinations[0] if destinations else "目的地")
                start = datetime.combine(day_date, time(9, 30), tzinfo=CHINA_TZ)
                end = datetime.combine(day_date, time(11, 30), tzinfo=CHINA_TZ)
                items.append(
                    ItineraryItem(
                        item_id=f"free-{revision}-{day_number}",
                        kind=ItineraryItemType.FREE_TIME,
                        title=f"{fallback_city}自由活动",
                        start_at=start,
                        end_at=end,
                        city=fallback_city,
                        information_status=InformationStatus.USER_PROVIDED,
                    )
                )

            if foods:
                food = foods[(index + shift) % len(foods)]
                meal_start = datetime.combine(day_date, time(12, 30), tzinfo=CHINA_TZ)
                items.append(
                    self._item_from_candidate(
                        food,
                        item_id=f"meal-{revision}-{day_number}-{food.external_id}",
                        kind=ItineraryItemType.MEAL,
                        title=food.name,
                        start_at=meal_start,
                        end_at=meal_start + timedelta(hours=1),
                        city=food.city or city,
                    )
                )

            if day_number == 1 and hotel is not None:
                items.append(
                    self._item_from_candidate(
                        hotel,
                        item_id=f"hotel-{revision}-{hotel.external_id}",
                        kind=ItineraryItemType.HOTEL,
                        title=hotel.name,
                        start_at=datetime.combine(day_date, time(15, 0), tzinfo=CHINA_TZ),
                        end_at=datetime.combine(day_date, time(15, 30), tzinfo=CHINA_TZ),
                        city=hotel.city or city,
                    )
                )

            if day_number == len(day_dates) and return_transport is not None:
                departure = _candidate_clock(return_transport, "departure_time") or time(16, 0)
                arrival = _candidate_clock(return_transport, "arrival_time") or time(18, 0)
                items.append(
                    self._item_from_candidate(
                        return_transport,
                        item_id=f"return-transport-{revision}-{return_transport.external_id}",
                        kind=ItineraryItemType.TRANSPORT,
                        title=f"返程 {return_transport.name}",
                        start_at=datetime.combine(day_date, departure, tzinfo=CHINA_TZ),
                        end_at=datetime.combine(day_date, arrival, tzinfo=CHINA_TZ),
                        city=return_transport.city or city,
                    )
                )

            title = f"第 {day_number} 天：{city or '行程'}"
            days.append(
                ItineraryDay(
                    day=day_number,
                    date=day_date,
                    title=title,
                    items=items,
                    notes=[],
                )
            )

        travelers = constraints.travelers or task.travelers or 1
        budget_lines: list[BudgetLine] = []
        category_for_kind = {
            ItineraryItemType.TRANSPORT: BudgetCategory.TRANSPORTATION,
            ItineraryItemType.HOTEL: BudgetCategory.ACCOMMODATION,
            ItineraryItemType.TICKET: BudgetCategory.TICKETS,
            ItineraryItemType.ATTRACTION: BudgetCategory.TICKETS,
            ItineraryItemType.MEAL: BudgetCategory.FOOD,
        }
        for day in days:
            for item in day.items:
                if item.cost <= 0:
                    continue
                category = category_for_kind.get(item.kind, BudgetCategory.OTHER)
                quantity = (
                    max(1, date_range.nights)
                    if item.kind is ItineraryItemType.HOTEL
                    else travelers
                    if item.kind
                    in {
                        ItineraryItemType.TRANSPORT,
                        ItineraryItemType.ATTRACTION,
                        ItineraryItemType.TICKET,
                        ItineraryItemType.MEAL,
                    }
                    else 1
                )
                budget_lines.append(
                    BudgetLine(
                        category=category,
                        label=item.title,
                        amount=item.cost,
                        quantity=quantity,
                        source_item_id=item.item_id,
                        information_status=item.information_status,
                    )
                )

        limit = (
            constraints.budget_range.max_amount
            if constraints.budget_range is not None
            else task.budget_range.max_amount
            if task.budget_range is not None
            else None
        )
        currency = (
            constraints.budget_range.currency
            if constraints.budget_range is not None
            else "CNY"
        )
        budget = calculate_budget(
            budget_lines,
            travelers=travelers,
            limit=limit,
            currency=currency,
        )
        assumptions = list(request.default_assumptions)
        assumptions.append("交通、酒店与门票均未预订，价格为查询结果，出行前需再次确认。")
        risks: list[str] = []
        pending: list[str] = []
        for day in days:
            for item in day.items:
                if item.information_status not in {"live_verified"}:
                    pending.append(f"{item.title} 信息状态为 {item.information_status}，需确认")
        if any(
            item.status in {EvidenceStatus.CACHED, EvidenceStatus.ESTIMATED}
            for item in evidence
        ):
            risks.append("部分证据来自缓存或估算，请以出行前实时查询为准。")

        notes = list(private.repair_notes)
        if feedback:
            notes.append(f"根据用户反馈调整：{feedback}")
        itinerary = Itinerary(
            trip_id=previous.trip_id if previous is not None else trip_id_for_request(request),
            revision=revision,
            title=f"{'、'.join(destinations)} {len(day_dates)} 日行程",
            origin=constraints.origin or task.origin,
            destinations=list(destinations),
            date_range=date_range,
            days=days,
            budget=budget,
            assumptions=assumptions,
            risks=risks,
            pending_confirmations=pending[:10],
            change_reason=change_reason,
        )
        itinerary = repair_schedule(
            itinerary,
            evidence=evidence,
            pace=constraints.pace or Pace.BALANCED,
        )
        if notes:
            itinerary = itinerary.model_copy(update={"risks": [*itinerary.risks, *notes]})
        private.draft_itinerary = itinerary
        return AgentResult(
            agent=AgentRole.PLANNER,
            status=AgentStatus.SUCCESS,
            itinerary=itinerary,
            next_node="validate",
            warnings=list(private.repair_notes),
        )

    def prepare_repair(
        self,
        request: TravelRequest,
        task: ResearchTask | None,
        validation: ValidationReport | None,
        approval: ApprovalState | None,
        evidence: list[Evidence],
        candidates: list[Candidate],
        *,
        next_revision: int,
    ) -> AgentResult:
        """Plan a targeted repair and decide which capabilities need re-querying."""

        del evidence, candidates, next_revision
        base_result = self.plan_research(request)
        base_task = base_result.research_task
        if base_task is None:
            return AgentResult(
                agent=AgentRole.PLANNER,
                status=AgentStatus.NEEDS_INPUT,
                clarification_questions=base_result.clarification_questions,
                next_node="clarify",
            )

        rejection = (
            approval is not None
            and approval.status is ApprovalStatus.REJECTED
            and bool(approval.feedback)
        )
        missing_capabilities: list[Capability] = []
        if (
            not rejection
            and validation is not None
            and validation.status is not ValidationStatus.PASS
        ):
            for gap in validation.evidence_gaps:
                if gap.capability is not None and gap.capability not in missing_capabilities:
                    missing_capabilities.append(gap.capability)
            for issue in validation.hard_errors:
                if issue.code in {"weather_missing", "weather_stale", "weather_unavailable"}:
                    if Capability.WEATHER not in missing_capabilities:
                        missing_capabilities.append(Capability.WEATHER)
        if rejection and approval is not None and approval.feedback:
            for capability in _capabilities_for_feedback(approval.feedback):
                if capability not in missing_capabilities:
                    missing_capabilities.append(capability)

        repair_task = base_task.model_copy(
            update={"required_capabilities": missing_capabilities}
        )
        warnings: list[str] = []
        if rejection and approval is not None and approval.feedback:
            warnings.append(approval.feedback)
        elif validation is not None:
            warnings.extend(validation.suggested_actions)
        if task is not None:
            warnings.append(f"修复基于原查询计划 {task.task_id}")
        return AgentResult(
            agent=AgentRole.PLANNER,
            status=AgentStatus.SUCCESS,
            research_task=repair_task,
            next_node="research" if missing_capabilities else "plan",
            warnings=warnings,
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _usable_candidates(
        self,
        candidates: Sequence[Candidate],
        evidence_by_id: dict[str, Evidence],
        *,
        now: datetime,
    ) -> list[Candidate]:
        usable: list[Candidate] = []
        for candidate in candidates:
            if not candidate.evidence_ids:
                continue
            linked: list[Evidence] = []
            missing = False
            for evidence_id in candidate.evidence_ids:
                referenced = evidence_by_id.get(evidence_id)
                if referenced is None:
                    missing = True
                    break
                linked.append(referenced)
            if missing or not linked:
                continue
            if any(
                item.status in {EvidenceStatus.UNAVAILABLE, EvidenceStatus.CONFLICTING}
                or is_stale(item, now=now)
                or item.data.get("closed") is True
                or item.data.get("open") is False
                for item in linked
            ):
                continue
            usable.append(candidate)
        return usable

    def _select_candidate(
        self,
        ordered: Sequence[Candidate],
        *,
        previous_keys: set[tuple[str, str]],
        feedback: str | None,
        keywords: tuple[str, ...],
    ) -> Candidate | None:
        if not ordered:
            return None
        if feedback and any(keyword in feedback for keyword in keywords):
            for candidate in ordered:
                if (candidate.provider, candidate.external_id) not in previous_keys:
                    return candidate
            if len(ordered) > 1:
                return ordered[1]
        return ordered[0]

    def _item_from_candidate(
        self,
        candidate: Candidate,
        *,
        item_id: str,
        kind: ItineraryItemType,
        title: str,
        start_at: datetime,
        end_at: datetime,
        city: str | None,
    ) -> ItineraryItem:
        return ItineraryItem(
            item_id=item_id,
            kind=kind,
            title=title or candidate.name,
            start_at=start_at,
            end_at=end_at,
            city=city or candidate.city,
            location=candidate.summary or None,
            provider=candidate.provider,
            external_id=candidate.external_id,
            evidence_ids=list(candidate.evidence_ids),
            information_status=candidate.information_status,
            booking_status=candidate.booking_status,
            cost=candidate.price or 0.0,
            currency=candidate.currency,
            source_url=candidate.source_url,
            action_url=candidate.action_url,
            link_type=candidate.link_type,
        )


__all__ = [
    "ExtractedConstraints",
    "PlannerAgent",
    "PlannerPrivateState",
    "build_save_itinerary_params",
    "compute_itinerary_content_hash",
    "trip_id_for_request",
]
