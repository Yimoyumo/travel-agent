"""Link protocol and domain-whitelist validation rules."""

from __future__ import annotations

from collections.abc import Sequence
from urllib.parse import ParseResult, urlparse

from travel_agent.core.links import (
    ALLOWED_AMAP_DEEPLINK_ENDPOINTS,
    AMAP_URI_SCHEME,
    is_allowed_amap_deeplink_endpoint,
)
from travel_agent.domain.enums import ErrorLayer
from travel_agent.domain.models import Candidate, Evidence, Itinerary, ValidationIssue
from travel_agent.services.validation.helpers import _issue
from travel_agent.services.validation.options import ValidationOptions

_ALLOWED_AMAP_DEEPLINKS = ALLOWED_AMAP_DEEPLINK_ENDPOINTS


def _is_allowed_amap_deep_link(parsed: ParseResult) -> bool:
    return is_allowed_amap_deeplink_endpoint(parsed.hostname, parsed.path)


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
    if scheme == AMAP_URI_SCHEME:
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
