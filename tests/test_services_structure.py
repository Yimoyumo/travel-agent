"""Structural compatibility tests for split validation and scheduling services."""

from __future__ import annotations

from pathlib import Path

import travel_agent.services.scheduler as scheduler_facade
import travel_agent.services.scheduling as scheduling_package
import travel_agent.services.validation as validation_package
import travel_agent.services.validator as validator_facade
from travel_agent.domain.enums import ErrorLayer
from travel_agent.services.scheduling import checks as scheduling_checks
from travel_agent.services.scheduling import models as scheduling_models
from travel_agent.services.scheduling import opening_hours as scheduling_opening_hours
from travel_agent.services.scheduling import repair as scheduling_repair
from travel_agent.services.validation import budget as validation_budget
from travel_agent.services.validation import evidence as validation_evidence
from travel_agent.services.validation import helpers as validation_helpers
from travel_agent.services.validation import links as validation_links
from travel_agent.services.validation import options as validation_options
from travel_agent.services.validation import service as validation_service
from travel_agent.services.validation import weather as validation_weather


def test_validator_facade_preserves_public_exports() -> None:
    expected = {
        "DEFAULT_ALLOWED_LINK_DOMAINS",
        "ValidationOptions",
        "validate",
        "validate_itinerary",
        "validate_link",
    }
    assert set(validator_facade.__all__) == expected
    for name in expected:
        assert hasattr(validator_facade, name)
    assert validator_facade.validate is validator_facade.validate_itinerary
    assert validator_facade.validate_itinerary is validation_package.validate_itinerary
    assert validator_facade.validate_link is validation_package.validate_link
    assert (
        validator_facade.ValidationOptions is validation_options.ValidationOptions
    )


def test_validation_submodules_expose_rules_and_helpers() -> None:
    assert validation_package.validate_itinerary is validation_service.validate_itinerary
    assert validation_package.validate_link is validation_links.validate_link
    assert (
        validator_facade.DEFAULT_ALLOWED_LINK_DOMAINS
        is validation_options.DEFAULT_ALLOWED_LINK_DOMAINS
    )
    options = validator_facade.ValidationOptions()
    assert options.allowed_link_domains == set(
        validator_facade.DEFAULT_ALLOWED_LINK_DOMAINS
    )
    assert validator_facade.validate_link(
        "https://www.amap.com/place/B123", options=options
    ) is None
    issue = validator_facade.validate_link("http://example.com", options=options)
    assert issue is not None
    assert issue.code == "invalid_link_protocol"
    assert issue.layer is ErrorLayer.RESULT
    for helper in (
        validation_helpers._issue,
        validation_helpers._dedupe_issues,
        validation_helpers._dedupe_gaps,
        validation_helpers._collect_actions,
        validation_helpers._status_matches_evidence,
        validation_budget._check_budget,
        validation_weather._check_weather,
        validation_evidence._check_evidence_and_status,
        validation_evidence._check_booking_claims,
        validation_evidence._used_candidates,
        validation_links._link_problem,
        validation_links._check_links,
    ):
        assert callable(helper)


def test_scheduler_facade_preserves_public_exports() -> None:
    expected = {
        "CHINA_TZ",
        "OpeningWindow",
        "ScheduleOptions",
        "ScheduleReport",
        "build_daily_schedule",
        "build_schedule",
        "check_daily_intensity",
        "check_dates",
        "check_opening_hours",
        "check_overlaps",
        "check_schedule",
        "check_transport_buffers",
        "normalize_datetime",
        "parse_opening_hours",
        "repair_schedule",
        "resolve_timezone",
        "sort_itinerary_items",
        "suggest_fixes",
        "suggest_schedule_fixes",
        "validate_schedule",
    }
    assert set(scheduler_facade.__all__) == expected
    for name in expected:
        assert hasattr(scheduler_facade, name)
    assert scheduler_facade.validate_schedule is scheduler_facade.check_schedule
    assert scheduler_facade.suggest_fixes is scheduler_facade.suggest_schedule_fixes
    assert scheduler_facade.check_schedule is scheduling_checks.check_schedule
    assert scheduler_facade.CHINA_TZ is scheduling_models.CHINA_TZ
    assert (
        scheduler_facade.parse_opening_hours
        is scheduling_opening_hours.parse_opening_hours
    )
    assert scheduler_facade.repair_schedule is scheduling_repair.repair_schedule
    assert scheduler_facade.ScheduleOptions is scheduling_models.ScheduleOptions
    assert scheduler_facade.ScheduleReport is scheduling_models.ScheduleReport
    assert scheduler_facade.OpeningWindow is scheduling_models.OpeningWindow
    assert (
        scheduler_facade.resolve_timezone is scheduling_models.resolve_timezone
    )
    assert (
        scheduler_facade.normalize_datetime is scheduling_models.normalize_datetime
    )


def test_scheduling_submodules_expose_checks_and_construction() -> None:
    for symbol in (
        "check_dates",
        "check_overlaps",
        "check_opening_hours",
        "check_transport_buffers",
        "check_daily_intensity",
        "suggest_schedule_fixes",
        "check_schedule",
    ):
        assert getattr(scheduling_checks, symbol) is getattr(scheduler_facade, symbol)
    for symbol in (
        "sort_itinerary_items",
        "repair_schedule",
        "build_daily_schedule",
        "build_schedule",
    ):
        assert getattr(scheduling_repair, symbol) is getattr(scheduler_facade, symbol)
    assert (
        scheduling_package.check_schedule is scheduler_facade.check_schedule
    )
    assert scheduling_package.repair_schedule is scheduler_facade.repair_schedule


def test_split_service_modules_stay_within_line_budgets() -> None:
    modules = (
        validator_facade,
        scheduler_facade,
        validation_options,
        validation_helpers,
        validation_links,
        validation_budget,
        validation_weather,
        validation_evidence,
        validation_service,
        scheduling_models,
        scheduling_opening_hours,
        scheduling_checks,
        scheduling_repair,
    )
    for module in modules:
        assert module.__file__ is not None
        line_count = len(
            Path(module.__file__).read_text(encoding="utf-8").splitlines()
        )
        limit = 80 if module in {validator_facade, scheduler_facade} else 450
        assert line_count <= limit, f"{module.__name__} has {line_count} lines"
