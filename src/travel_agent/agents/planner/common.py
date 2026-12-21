"""Shared Planner definitions: scratch state, hashing, identifiers and feedback mapping."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import time

from pydantic import Field

from travel_agent.core.hashing import compute_value_hash
from travel_agent.core.text import clean_text
from travel_agent.domain.enums import Capability, OverwritePolicy
from travel_agent.domain.models import (
    Candidate,
    ClarificationQuestion,
    DomainModel,
    Itinerary,
    SaveItineraryParams,
    TravelRequest,
)
from travel_agent.rendering import DEFAULT_PACKAGE_FORMATS

_FOOD_KEYWORDS: tuple[str, ...] = ("美食", "小吃", "餐厅", "火锅", "餐饮", "菜")
_INTERNAL_REFERENCE_RE = re.compile(
    r"(?:amap|fliggy|trip\.com|tavily|12306):[^\s，,。；;、（）()]+"
)
_MAX_AGENT_NOTE_LENGTH = 220


def sanitize_agent_note(note: str, *, limit: int = _MAX_AGENT_NOTE_LENGTH) -> str:
    """Clean a model-written note: strip provider refs and clip long prose."""

    text = clean_text(note) or ""
    if not text:
        return ""
    text = _INTERNAL_REFERENCE_RE.sub("", text)
    text = re.sub(r"（\s*[，,、]\s*", "（", text)
    text = re.sub(r"\s*[，,、]\s*[）)]", "）", text)
    text = re.sub(r"[（(]\s*[）)]", "", text)
    text = re.sub(r"\s+([，。；：、])", r"\1", text)
    text = re.sub(r"\s{2,}", " ", text).strip()
    if limit > 0 and len(text) > limit:
        head = text[:limit]
        boundary = max(head.rfind(mark) for mark in "。！？；")
        if boundary >= limit // 2:
            text = head[: boundary + 1]
        else:
            comma = max(head.rfind(mark) for mark in "，、")
            if comma >= limit // 2:
                text = head[:comma].rstrip() + "…"
            else:
                text = head.rstrip() + "…"
    return text

_FEEDBACK_CAPABILITY_KEYWORDS: tuple[tuple[Capability, tuple[str, ...]], ...] = (
    (Capability.HOTEL, ("酒店", "住宿", "住", "房", "经济", "预算")),
    (
        Capability.POI,
        (
            "景点",
            "景区",
            "游览",
            "博物院",
            "博物馆",
            "胡同",
            "行程",
            "门票",
            "票价",
            "付费",
            "购票",
        ),
    ),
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

    draft_itinerary: Itinerary | None = None
    repair_notes: list[str] = Field(default_factory=list)
    clarification_questions: list[ClarificationQuestion] = Field(default_factory=list)



def compute_itinerary_content_hash(itinerary: Itinerary) -> str:
    """Return a stable ``sha256:...`` digest for the itinerary content."""

    return compute_value_hash(itinerary.model_dump(mode="json"))


def build_save_itinerary_params(
    itinerary: Itinerary,
    *,
    output_dir: str,
    formats: Sequence[str] = DEFAULT_PACKAGE_FORMATS,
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
