"""Deterministic itinerary validation producing a structured ValidationReport."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, datetime
from urllib.parse import ParseResult, urlparse

from pydantic import Field

from travel_agent.domain.enums import (
    Capability,
    ErrorLayer,
    EvidenceStatus,
    InformationStatus,
    ItineraryItemType,
    Pace,
    ValidationStatus,
)
from travel_agent.domain.models import (
    Candidate,
    Constraints,
    DateRange,
    DomainModel,
    Evidence,
    EvidenceGap,
    Itinerary,
    ItineraryItem,
    TravelRequest,
    ValidationIssue,
    ValidationReport,
    utc_now,
)
from travel_agent.services.budget import (
    budget_overrun,
    calculate_itinerary_budget,
)
from travel_agent.services.evidence import (
    check_candidate_evidence,
    detect_conflicts,
    index_evidence,
    is_evidence_fresh,
    is_stale,
)
from travel_agent.services.scheduler import (
    ScheduleOptions,
    check_schedule,
)

DEFAULT_ALLOWED_LINK_DOMAINS: frozenset[str] = frozenset(
    {
        "12306.cn",
        "mcp.pianam.cn",
        "amap.com",
        "gaode.com",
        "fliggy.com",
        "feizhu.com",
        "alitrip.com",
        "taobao.com",
        "trip.com",
        "trip.cn",
        "ctrip.com",
        "qunar.com",
        "tuniu.com",
        "meituan.com",
        "dianping.com",
        "mafengwo.cn",
        "tavily.com",
    }
)

_BOOKING_CLAIM_RE = re.compile(
    r"(已预订|已确认|已支付|已出票|预订成功|出票成功|\bconfirmed\b|\bbooked\b|\bpaid\b)",
    re.IGNORECASE,
)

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

_EVIDENCE_REQUIRED_KINDS: frozenset[ItineraryItemType] = frozenset(
    {
        ItineraryItemType.ATTRACTION,
        ItineraryItemType.HOTEL,
        ItineraryItemType.TICKET,
        ItineraryItemType.TRANSPORT,
    }
)


class ValidationOptions(DomainModel):
    """Configuration for deterministic validation checks."""

    allowed_link_domains: set[str] = Field(
        default_factory=lambda: set(DEFAULT_ALLOWED_LINK_DOMAINS)
    )
    allowed_link_schemes: set[str] = Field(default_factory=lambda: {"https"})
    schedule_options: ScheduleOptions = Field(default_factory=ScheduleOptions)
    check_weather: bool = True
    default_evidence_max_age_seconds: int | None = None
    budget_tolerance: float = Field(default=0.01, ge=0)


def _resolved_now(now: datetime | None) -> datetime:
    current = now if now is not None else utc_now()
    if current.tzinfo is None or current.utcoffset() is None:
        return current.replace(tzinfo=UTC)
    return current


def _issue(
    code: str,
    message: str,
    layer: ErrorLayer,
    *,
    item_id: str | None = None,
    evidence_ids: Sequence[str] = (),
    suggested_fix: str | None = None,
) -> ValidationIssue:
    return ValidationIssue(
        code=code,
        message=message,
        layer=layer,
        item_id=item_id,
        evidence_ids=list(evidence_ids),
        suggested_fix=suggested_fix,
    )


def _capability_for_item(item: ItineraryItem) -> Capability | None:
    mapping = {
        ItineraryItemType.ATTRACTION: Capability.POI,
        ItineraryItemType.TRANSPORT: Capability.TRAIN,
        ItineraryItemType.HOTEL: Capability.HOTEL,
        ItineraryItemType.TICKET: Capability.TICKET,
    }
    return mapping.get(item.kind)


def _status_requires_evidence(status: InformationStatus) -> bool:
    return status in {
        InformationStatus.LIVE_VERIFIED,
        InformationStatus.CACHED_FRESH,
    }


def _status_matches_evidence(
    status: InformationStatus,
    linked: Sequence[tuple[Evidence, bool]],
) -> bool:
    if status is InformationStatus.LIVE_VERIFIED:
        return any(
            fresh and evidence.status is EvidenceStatus.LIVE for evidence, fresh in linked
        )
    if status is InformationStatus.CACHED_FRESH:
        return any(
            fresh and evidence.status is EvidenceStatus.CACHED for evidence, fresh in linked
        )
    if status is InformationStatus.STALE:
        return any(not fresh for _, fresh in linked)
    if status is InformationStatus.CONFLICTING:
        return any(
            evidence.status is EvidenceStatus.CONFLICTING for evidence, _ in linked
        )
    return True


def _used_candidates(
    itinerary: Itinerary,
    candidates: Sequence[Candidate],
) -> list[Candidate]:
    """Return candidates actually referenced by an itinerary item."""

    referenced_keys = {
        (item.provider, item.external_id)
        for day in itinerary.days
        for item in day.items
        if item.provider is not None and item.external_id is not None
    }
    return [
        candidate
        for candidate in candidates
        if (candidate.provider, candidate.external_id) in referenced_keys
    ]


_ALLOWED_AMAP_DEEPLINKS: tuple[tuple[str, str], ...] = (
    ("navi", ""),
    ("navi", "/"),
    ("drive", "/taketaxi"),
    ("workinamap", "/createwithtoken"),
)


def _is_allowed_amap_deep_link(parsed: ParseResult) -> bool:
    host = (parsed.hostname or "").casefold()
    path = (parsed.path or "").casefold()
    return (host, path) in _ALLOWED_AMAP_DEEPLINKS


def _link_problem(
    url: str,
    options: ValidationOptions,
    *,
    enforce_domain: bool = True,
) -> tuple[str, str] | None:
    stripped = url.strip()
    if not stripped or any(character.isspace() for character in stripped):
        return ("invalid_link_protocol", f"链接格式非法: {url!r}")
    try:
        parsed = urlparse(stripped)
    except ValueError as exc:
        return ("invalid_link_protocol", f"链接无法解析: {url!r} ({exc})")
    scheme = parsed.scheme.lower()
    if scheme == "amapuri":
        try:
            has_credentials = parsed.username is not None or parsed.password is not None
            has_port = parsed.port is not None
        except ValueError:
            return ("invalid_link_domain", f"高德深链格式非法: {url}")
        if not has_credentials and not has_port and _is_allowed_amap_deep_link(parsed):
            return None
        return (
            "invalid_link_domain",
            f"不支持的 amapuri 深链（仅允许高德导航/打车/个性化地图白名单前缀）: {url}",
        )
    allowed_schemes = {item.casefold() for item in options.allowed_link_schemes}
    if scheme not in allowed_schemes:
        return (
            "invalid_link_protocol",
            f"链接协议 {scheme or '空'} 不在允许列表 {sorted(allowed_schemes)} 中: {url}",
        )
    hostname = parsed.hostname
    if not hostname:
        return ("invalid_link_protocol", f"链接缺少域名: {url}")
    host = hostname.casefold().rstrip(".")
    if not enforce_domain:
        return None
    allowed_domains = [
        domain.strip().casefold().lstrip(".").rstrip(".")
        for domain in options.allowed_link_domains
        if domain.strip()
    ]
    if not any(host == domain or host.endswith(f".{domain}") for domain in allowed_domains):
        return ("invalid_link_domain", f"链接域名 {host} 不在白名单中: {url}")
    return None


def validate_link(
    url: str,
    *,
    options: ValidationOptions | None = None,
    item_id: str | None = None,
    evidence_ids: Sequence[str] = (),
    enforce_domain: bool = True,
) -> ValidationIssue | None:
    """Check a URL protocol and, when requested, its booking-domain whitelist."""

    opts = options or ValidationOptions()
    problem = _link_problem(url, opts, enforce_domain=enforce_domain)
    if problem is None:
        return None
    code, message = problem
    return _issue(
        code,
        message,
        ErrorLayer.RESULT,
        item_id=item_id,
        evidence_ids=evidence_ids,
        suggested_fix="替换为白名单域名的 HTTPS 官方链接",
    )


def _check_budget(
    itinerary: Itinerary,
    *,
    travelers: int,
    limit: float | None,
    tolerance: float,
) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    computed = calculate_itinerary_budget(itinerary, travelers=travelers, limit=limit)
    reported = itinerary.budget
    if abs(reported.total - computed.total) > tolerance:
        issues.append(
            _issue(
                "budget_total_mismatch",
                (
                    f"预算总额不一致：报告为 {reported.total:.2f}，"
                    f"确定性计算为 {computed.total:.2f}"
                ),
                ErrorLayer.RESULT,
                suggested_fix="根据预算行重新计算预算总额并更新行程预算",
            )
        )
    if abs(reported.per_person - computed.per_person) > tolerance:
        issues.append(
            _issue(
                "budget_per_person_mismatch",
                (
                    f"人均金额不一致：报告为 {reported.per_person:.2f}，"
                    f"按 {travelers} 人计算应为 {computed.per_person:.2f}"
                ),
                ErrorLayer.RESULT,
                suggested_fix="按出行人数和确定性总额重新计算人均金额",
            )
        )
    if computed.limit is not None:
        if reported.within_budget is not None and reported.within_budget != computed.within_budget:
            issues.append(
                _issue(
                    "budget_status_mismatch",
                    (
                        f"预算状态不一致：报告 within_budget={reported.within_budget}，"
                        f"确定性计算结果为 {computed.within_budget}"
                    ),
                    ErrorLayer.RESULT,
                    suggested_fix="重新计算预算并更新 within_budget 字段",
                )
            )
        if not computed.within_budget:
            overrun = budget_overrun(computed)
            issues.append(
                _issue(
                    "budget_overrun",
                    (
                        f"预算超支 {overrun:.2f} {computed.currency}："
                        f"总额 {computed.total:.2f} 超过上限 {computed.limit:.2f}"
                    ),
                    ErrorLayer.RESULT,
                    suggested_fix=(
                        f"替换酒店、交通或付费项目以降低至少 {overrun:.2f} {computed.currency}"
                    ),
                )
            )
    return issues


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


def _check_booking_claims(itinerary: Itinerary) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    texts: list[tuple[str | None, str, str]] = []
    if itinerary.title:
        texts.append((None, "行程标题", itinerary.title))
    for day in itinerary.days:
        if day.title:
            texts.append((f"day:{day.day}", f"第 {day.day} 天标题", day.title))
        for note in day.notes:
            texts.append((f"day:{day.day}", f"第 {day.day} 天备注", note))
        for item in day.items:
            texts.append((item.item_id, f"行程项 {item.title}", item.title))
            for note in item.notes:
                texts.append((item.item_id, f"行程项 {item.title} 备注", note))
    for item_id, label, text in texts:
        match = _BOOKING_CLAIM_RE.search(text)
        if match is None:
            continue
        issues.append(
            _issue(
                "unsupported_booking_claim",
                f"{label} 出现未经供应商确认的预订表述“{match.group(1)}”：{text}",
                ErrorLayer.SEMANTIC,
                item_id=item_id,
                suggested_fix="改为“待预订/需外部预订/待确认”，并保持 booking_status 为未预订",
            )
        )
    return issues


def _check_evidence_and_status(
    itinerary: Itinerary,
    evidence: Sequence[Evidence],
    candidates: Sequence[Candidate],
    *,
    now: datetime,
    options: ValidationOptions,
) -> tuple[list[ValidationIssue], list[ValidationIssue], list[EvidenceGap]]:
    hard_errors: list[ValidationIssue] = []
    warnings: list[ValidationIssue] = []
    gaps: list[EvidenceGap] = []
    evidence_by_id = index_evidence(evidence)
    max_age = options.default_evidence_max_age_seconds

    for day in itinerary.days:
        for item in day.items:
            item_id = item.item_id
            capability = _capability_for_item(item)
            requires_evidence = (
                item.kind in _EVIDENCE_REQUIRED_KINDS
                and item.information_status
                not in {
                    InformationStatus.USER_PROVIDED,
                    InformationStatus.ESTIMATED,
                    InformationStatus.UNAVAILABLE,
                }
            ) or _status_requires_evidence(item.information_status)

            linked: list[tuple[Evidence, bool]] = []
            missing_ids: list[str] = []
            for evidence_id in item.evidence_ids:
                referenced = evidence_by_id.get(evidence_id)
                if referenced is None:
                    missing_ids.append(evidence_id)
                    continue
                fresh = is_evidence_fresh(referenced, now=now, max_age_seconds=max_age)
                linked.append((referenced, fresh))
                if is_stale(referenced, now=now, max_age_seconds=max_age):
                    hard_errors.append(
                        _issue(
                            "stale_evidence",
                            f"行程项 {item.title} 引用的证据 {evidence_id} 已过期",
                            ErrorLayer.RESULT,
                            item_id=item_id,
                            evidence_ids=[evidence_id],
                            suggested_fix=f"重新查询 {item.title} 的最新证据",
                        )
                    )
                    gaps.append(
                        EvidenceGap(
                            code="stale_evidence",
                            item_id=item_id,
                            capability=referenced.capability,
                            description=f"行程项 {item.title} 的证据 {evidence_id} 已过期",
                            suggested_action=f"重新查询 {item.title} 的最新信息",
                        )
                    )
                elif referenced.status is EvidenceStatus.UNAVAILABLE:
                    hard_errors.append(
                        _issue(
                            "evidence_unavailable",
                            f"行程项 {item.title} 引用的证据 {evidence_id} 不可用",
                            ErrorLayer.RESULT,
                            item_id=item_id,
                            evidence_ids=[evidence_id],
                            suggested_fix=f"补查或降级处理 {item.title}",
                        )
                    )
                    gaps.append(
                        EvidenceGap(
                            code="evidence_unavailable",
                            item_id=item_id,
                            capability=referenced.capability,
                            description=f"行程项 {item.title} 的证据 {evidence_id} 不可用",
                            suggested_action=f"补查或标记为待确认：{item.title}",
                        )
                    )
                elif referenced.status is EvidenceStatus.CONFLICTING:
                    warnings.append(
                        _issue(
                            "source_conflict",
                            f"行程项 {item.title} 引用的证据 {evidence_id} 标记为冲突",
                            ErrorLayer.SEMANTIC,
                            item_id=item_id,
                            evidence_ids=[evidence_id],
                            suggested_fix="核对冲突证据并采用权威来源",
                        )
                    )

            if not item.evidence_ids:
                if requires_evidence:
                    hard_errors.append(
                        _issue(
                            "missing_evidence",
                            f"行程项 {item.title} 缺少证据引用",
                            ErrorLayer.RESULT,
                            item_id=item_id,
                            suggested_fix=f"补查 {item.title} 的供应商证据",
                        )
                    )
                    gaps.append(
                        EvidenceGap(
                            code="missing_evidence",
                            item_id=item_id,
                            capability=capability,
                            description=f"行程项 {item.title} 缺少证据引用",
                            suggested_action=(
                                f"补查 {item.title} 的 {capability.value} 证据"
                                if capability is not None
                                else f"补查 {item.title} 的证据"
                            ),
                        )
                    )
            elif missing_ids:
                hard_errors.append(
                    _issue(
                        "missing_evidence",
                        (
                            f"行程项 {item.title} 引用了不存在的证据: "
                            f"{', '.join(missing_ids)}"
                        ),
                        ErrorLayer.RESULT,
                        item_id=item_id,
                        evidence_ids=missing_ids,
                        suggested_fix=f"补查并补齐 {item.title} 的证据 {', '.join(missing_ids)}",
                    )
                )
                gaps.append(
                    EvidenceGap(
                        code="missing_evidence",
                        item_id=item_id,
                        capability=capability,
                        description=(
                            f"行程项 {item.title} 引用了不存在的证据 "
                            f"{', '.join(missing_ids)}"
                        ),
                        suggested_action=f"补查并补齐证据 {', '.join(missing_ids)}",
                    )
                )

            if item.evidence_ids and not _status_matches_evidence(
                item.information_status, linked
            ):
                hard_errors.append(
                    _issue(
                        "status_evidence_mismatch",
                        (
                            f"行程项 {item.title} 的信息状态 "
                            f"{item.information_status.value} 与引用证据不一致"
                        ),
                        ErrorLayer.SEMANTIC,
                        item_id=item_id,
                        evidence_ids=list(item.evidence_ids),
                        suggested_fix="根据证据状态修正信息状态（live_verified/cached_fresh 等）",
                    )
                )

    for gap in check_candidate_evidence(
        candidates,
        evidence,
        now=now,
        max_age_seconds=max_age,
    ):
        gaps.append(gap)
        hard_errors.append(
            _issue(
                gap.code,
                gap.description,
                ErrorLayer.RESULT,
                item_id=gap.item_id,
                suggested_fix=gap.suggested_action,
            )
        )

    for candidate in candidates:
        candidate_key = f"{candidate.provider}:{candidate.external_id}"
        linked_candidate: list[tuple[Evidence, bool]] = []
        for evidence_id in candidate.evidence_ids:
            referenced = evidence_by_id.get(evidence_id)
            if referenced is None:
                continue
            linked_candidate.append(
                (
                    referenced,
                    is_evidence_fresh(referenced, now=now, max_age_seconds=max_age),
                )
            )
        if candidate.evidence_ids and not _status_matches_evidence(
            candidate.information_status, linked_candidate
        ):
            hard_errors.append(
                _issue(
                    "status_evidence_mismatch",
                    (
                        f"候选 {candidate.name} 的信息状态 "
                        f"{candidate.information_status.value} 与引用证据不一致"
                    ),
                    ErrorLayer.SEMANTIC,
                    item_id=candidate_key,
                    evidence_ids=list(candidate.evidence_ids),
                    suggested_fix="根据证据状态修正候选的信息状态",
                )
            )

    conflicts = detect_conflicts(evidence)
    for conflict in conflicts:
        warnings.append(
            _issue(
                "source_conflict",
                conflict.message,
                ErrorLayer.SEMANTIC,
                evidence_ids=conflict.evidence_ids,
                suggested_fix=conflict.suggested_action,
            )
        )
    conflict_ids = {
        evidence_id
        for conflict in conflicts
        for evidence_id in conflict.evidence_ids
    }
    for evidence_item in evidence:
        if (
            evidence_item.status is EvidenceStatus.CONFLICTING
            and evidence_item.evidence_id not in conflict_ids
        ):
            warnings.append(
                _issue(
                    "source_conflict",
                    f"证据 {evidence_item.evidence_id} 标记为冲突状态",
                    ErrorLayer.SEMANTIC,
                    evidence_ids=[evidence_item.evidence_id],
                    suggested_fix="核对冲突来源并优先采用高优先级来源",
                )
            )
    return hard_errors, warnings, gaps


def _check_links(
    itinerary: Itinerary,
    evidence: Sequence[Evidence],
    candidates: Sequence[Candidate],
    *,
    options: ValidationOptions,
) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    seen: set[tuple[str, str | None, tuple[str, ...]]] = set()

    def _add(issue: ValidationIssue | None) -> None:
        if issue is None:
            return
        key = (issue.code, issue.item_id, tuple(issue.evidence_ids))
        if key not in seen:
            seen.add(key)
            issues.append(issue)

    for evidence_item in evidence:
        if evidence_item.source_url is not None:
            _add(
                validate_link(
                    evidence_item.source_url,
                    options=options,
                    evidence_ids=[evidence_item.evidence_id],
                    enforce_domain=False,
                )
            )
        if evidence_item.action_url is not None:
            _add(
                validate_link(
                    evidence_item.action_url,
                    options=options,
                    evidence_ids=[evidence_item.evidence_id],
                )
            )
    for candidate in candidates:
        candidate_key = f"{candidate.provider}:{candidate.external_id}"
        if candidate.source_url is not None:
            _add(
                validate_link(
                    candidate.source_url,
                    options=options,
                    item_id=candidate_key,
                    enforce_domain=False,
                )
            )
        if candidate.action_url is not None:
            _add(validate_link(candidate.action_url, options=options, item_id=candidate_key))
    for day in itinerary.days:
        for itinerary_item in day.items:
            if itinerary_item.source_url is not None:
                _add(
                    validate_link(
                        itinerary_item.source_url,
                        options=options,
                        item_id=itinerary_item.item_id,
                        enforce_domain=False,
                    )
                )
            if itinerary_item.action_url is not None:
                _add(
                    validate_link(
                        itinerary_item.action_url,
                        options=options,
                        item_id=itinerary_item.item_id,
                    )
                )
    return issues


def _dedupe_issues(issues: Sequence[ValidationIssue]) -> list[ValidationIssue]:
    seen: set[tuple[str, str | None, tuple[str, ...]]] = set()
    result: list[ValidationIssue] = []
    for issue in issues:
        key = (issue.code, issue.item_id, tuple(issue.evidence_ids))
        if key not in seen:
            seen.add(key)
            result.append(issue)
    return result


def _dedupe_gaps(gaps: Sequence[EvidenceGap]) -> list[EvidenceGap]:
    seen: set[tuple[str, str | None, str]] = set()
    result: list[EvidenceGap] = []
    for gap in gaps:
        key = (gap.code, gap.item_id, gap.description)
        if key not in seen:
            seen.add(key)
            result.append(gap)
    return result


def _collect_actions(
    hard_errors: Sequence[ValidationIssue],
    warnings: Sequence[ValidationIssue],
    gaps: Sequence[EvidenceGap],
) -> list[str]:
    actions: list[str] = []
    for issue in [*hard_errors, *warnings]:
        if issue.suggested_fix and issue.suggested_fix not in actions:
            actions.append(issue.suggested_fix)
    for gap in gaps:
        if gap.suggested_action and gap.suggested_action not in actions:
            actions.append(gap.suggested_action)
    return actions


def validate_itinerary(
    itinerary: Itinerary,
    *,
    evidence: Sequence[Evidence] = (),
    candidates: Sequence[Candidate] = (),
    constraints: Constraints | None = None,
    request: TravelRequest | None = None,
    pace: Pace | None = None,
    now: datetime | None = None,
    options: ValidationOptions | None = None,
) -> ValidationReport:
    """Run all deterministic hard-constraint and soft-warning checks."""

    opts = options or ValidationOptions()
    resolved_now = _resolved_now(now)
    effective_constraints = constraints
    if effective_constraints is None and request is not None:
        effective_constraints = request.constraints

    travelers = 1
    effective_limit = itinerary.budget.limit
    effective_pace = pace or Pace.BALANCED
    effective_date_range: DateRange | None = itinerary.date_range
    if effective_constraints is not None:
        if effective_constraints.travelers is not None:
            travelers = effective_constraints.travelers
        if effective_constraints.budget_range is not None:
            effective_limit = effective_constraints.budget_range.max_amount
        effective_pace = pace or effective_constraints.pace or Pace.BALANCED
        if effective_constraints.date_range is not None:
            effective_date_range = effective_constraints.date_range

    hard_errors: list[ValidationIssue] = []
    warnings: list[ValidationIssue] = []
    gaps: list[EvidenceGap] = []
    active_candidates = _used_candidates(itinerary, candidates)

    if (
        effective_constraints is not None
        and effective_constraints.date_range is not None
        and itinerary.date_range is not None
        and itinerary.date_range != effective_constraints.date_range
    ):
        hard_errors.append(
            _issue(
                "date_range_mismatch",
                (
                    f"行程日期范围 {itinerary.date_range.start_date.isoformat()} 至 "
                    f"{itinerary.date_range.end_date.isoformat()} 与用户约束 "
                    f"{effective_constraints.date_range.start_date.isoformat()} 至 "
                    f"{effective_constraints.date_range.end_date.isoformat()} 不一致"
                ),
                ErrorLayer.PARAMETER,
                suggested_fix="按用户确认的出行日期范围调整行程日期",
            )
        )

    hard_errors.extend(
        _check_budget(
            itinerary,
            travelers=travelers,
            limit=effective_limit,
            tolerance=opts.budget_tolerance,
        )
    )

    schedule_report = check_schedule(
        itinerary,
        evidence=evidence,
        pace=effective_pace,
        date_range=effective_date_range,
        options=opts.schedule_options,
    )
    hard_errors.extend(schedule_report.hard_errors)
    warnings.extend(schedule_report.warnings)

    evidence_errors, evidence_warnings, evidence_gaps = _check_evidence_and_status(
        itinerary,
        evidence,
        active_candidates,
        now=resolved_now,
        options=opts,
    )
    hard_errors.extend(evidence_errors)
    warnings.extend(evidence_warnings)
    gaps.extend(evidence_gaps)

    hard_errors.extend(_check_booking_claims(itinerary))
    hard_errors.extend(
        _check_links(itinerary, evidence, active_candidates, options=opts)
    )
    warnings.extend(
        _check_weather(
            itinerary,
            evidence,
            now=resolved_now,
            options=opts,
        )
    )

    deduped_errors = _dedupe_issues(hard_errors)
    deduped_warnings = _dedupe_issues(warnings)
    error_keys = {(issue.code, issue.item_id) for issue in deduped_errors}
    deduped_warnings = [
        issue
        for issue in deduped_warnings
        if (issue.code, issue.item_id) not in error_keys
    ]
    deduped_gaps = _dedupe_gaps(gaps)

    if deduped_errors:
        blocked = any(issue.code == "empty_itinerary" for issue in deduped_errors)
        status = ValidationStatus.BLOCKED if blocked else ValidationStatus.NEEDS_REPAIR
    else:
        status = ValidationStatus.PASS

    return ValidationReport(
        status=status,
        revision=itinerary.revision,
        hard_errors=deduped_errors,
        warnings=deduped_warnings,
        evidence_gaps=deduped_gaps,
        suggested_actions=_collect_actions(
            deduped_errors,
            deduped_warnings,
            deduped_gaps,
        ),
        reviewed_at=resolved_now,
    )


validate = validate_itinerary

__all__ = [
    "DEFAULT_ALLOWED_LINK_DOMAINS",
    "ValidationOptions",
    "validate",
    "validate_itinerary",
    "validate_link",
]
