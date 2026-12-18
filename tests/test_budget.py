"""Tests for deterministic budget calculations."""

from datetime import date

import pytest

from travel_agent.domain import (
    Budget,
    BudgetCategory,
    BudgetLine,
    DateRange,
    InformationStatus,
    Itinerary,
    ItineraryDay,
)
from travel_agent.services.budget import (
    apply_budget,
    budget_difference,
    budget_overrun,
    calculate_budget,
    calculate_itinerary_budget,
    is_over_budget,
    recalculate_budget,
)


def _line(
    amount: float,
    *,
    quantity: int = 1,
    category: BudgetCategory = BudgetCategory.TICKETS,
) -> BudgetLine:
    return BudgetLine(
        category=category,
        label=f"item-{amount}",
        amount=amount,
        quantity=quantity,
        information_status=InformationStatus.LIVE_VERIFIED,
    )


def _itinerary(budget: Budget | None = None) -> Itinerary:
    return Itinerary(
        trip_id="trip-1",
        revision=1,
        date_range=DateRange(start_date=date(2026, 12, 20), end_date=date(2026, 12, 21)),
        days=[ItineraryDay(day=1, date=date(2026, 12, 20), items=[])],
        budget=budget or Budget(),
    )


def test_calculate_budget_totals_per_person_and_within_budget() -> None:
    lines = [
        _line(35.0, quantity=2, category=BudgetCategory.TICKETS),
        _line(120.0, category=BudgetCategory.ACCOMMODATION),
        _line(15.5, quantity=4, category=BudgetCategory.FOOD),
    ]

    budget = calculate_budget(lines, travelers=2, limit=500.0)

    assert budget.total == 252.0
    assert budget.per_person == 126.0
    assert budget.limit == 500.0
    assert budget.within_budget is True
    assert budget_difference(budget) == 248.0
    assert budget_overrun(budget) == 0.0
    assert is_over_budget(budget) is False


def test_calculate_budget_rounds_decimal_amounts_and_over_budget() -> None:
    budget = calculate_budget(
        [_line(100.0), _line(1.0)],
        travelers=3,
        limit=50.0,
    )

    assert budget.total == 101.0
    assert budget.per_person == 33.67
    assert budget.limit == 50.0
    assert budget.within_budget is False
    assert budget_difference(budget) == -51.0
    assert budget_overrun(budget) == 51.0
    assert is_over_budget(budget) is True


def test_budget_without_limit_has_unknown_status() -> None:
    budget = calculate_budget([_line(80.0)], travelers=2)

    assert budget.total == 80.0
    assert budget.per_person == 40.0
    assert budget.limit is None
    assert budget.within_budget is None
    assert budget_difference(budget) is None
    assert budget_overrun(budget) == 0.0


def test_recalculate_and_apply_budget_use_itinerary_lines() -> None:
    existing = Budget(
        currency="CNY",
        lines=[_line(60.0, quantity=2), _line(20.0)],
        total=999.0,
        per_person=999.0,
        limit=200.0,
        within_budget=True,
        notes=["旧备注"],
    )
    itinerary = _itinerary(existing)

    computed = calculate_itinerary_budget(itinerary, travelers=2)
    assert computed.total == 140.0
    assert computed.per_person == 70.0
    assert computed.limit == 200.0
    assert computed.within_budget is True
    assert computed.notes == ["旧备注"]

    recalculated = recalculate_budget(existing, travelers=4, limit=100.0)
    assert recalculated.per_person == 35.0
    assert recalculated.limit == 100.0
    assert recalculated.within_budget is False

    updated = apply_budget(itinerary, travelers=2)
    assert updated.budget.total == 140.0
    assert updated.budget.per_person == 70.0
    assert updated is not itinerary


def test_budget_excludes_unconfirmed_cost_lines_and_tracks_labels() -> None:
    lines = [
        _line(50.0, quantity=2),
        BudgetLine(
            category=BudgetCategory.TICKETS,
            label="待确认博物馆",
            amount=0.0,
            quantity=2,
            information_status=InformationStatus.ESTIMATED,
            cost_known=False,
        ),
        BudgetLine(
            category=BudgetCategory.FOOD,
            label="待确认餐厅",
            amount=0.0,
            information_status=InformationStatus.ESTIMATED,
            cost_known=False,
        ),
        BudgetLine(
            category=BudgetCategory.TICKETS,
            label="待确认博物馆",
            amount=0.0,
            information_status=InformationStatus.ESTIMATED,
            cost_known=False,
        ),
        BudgetLine(
            category=BudgetCategory.TICKETS,
            label="免费博物馆",
            amount=0.0,
            cost_known=True,
        ),
    ]

    budget = calculate_budget(lines, travelers=2, limit=150.0)

    assert budget.total == 100.0
    assert budget.per_person == 50.0
    assert budget.within_budget is None
    assert budget.unconfirmed_count == 3
    assert budget.unconfirmed_labels == ["待确认博物馆", "待确认餐厅"]
    assert budget.lines == lines

    recalculated = recalculate_budget(budget, travelers=4)
    assert recalculated.total == 100.0
    assert recalculated.per_person == 25.0
    assert recalculated.within_budget is None
    assert recalculated.unconfirmed_count == 3
    assert recalculated.unconfirmed_labels == ["待确认博物馆", "待确认餐厅"]

    over_limit = calculate_budget(lines, travelers=2, limit=50.0)
    assert over_limit.total == 100.0
    assert over_limit.within_budget is False
    assert over_limit.unconfirmed_count == 3


def test_budget_tracks_estimated_and_reference_totals_without_confirming() -> None:
    lines = [
        _line(100.0, quantity=2),
        BudgetLine(
            category=BudgetCategory.TICKETS,
            label="待确认博物馆",
            amount=400.0,
            quantity=2,
            information_status=InformationStatus.ESTIMATED,
            cost_known=False,
        ),
        BudgetLine(
            category=BudgetCategory.FOOD,
            label="待确认餐厅",
            amount=0.0,
            quantity=2,
            information_status=InformationStatus.ESTIMATED,
            cost_known=False,
        ),
    ]

    budget = calculate_budget(lines, travelers=2, limit=1000.0)

    assert budget.total == 200.0
    assert budget.per_person == 100.0
    assert budget.estimated_total == 800.0
    assert budget.estimated_per_person == 400.0
    assert budget.reference_total == 1000.0
    assert budget.reference_per_person == 500.0
    assert budget.within_budget is None
    assert budget.unconfirmed_count == 2


def test_budget_keeps_known_free_lines_without_counting_them_as_unconfirmed() -> None:
    budget = calculate_budget(
        [
            BudgetLine(
                category=BudgetCategory.TICKETS,
                label="免费景点",
                amount=0.0,
            )
        ],
        travelers=2,
        limit=0.0,
    )

    assert budget.total == 0.0
    assert budget.per_person == 0.0
    assert budget.within_budget is True
    assert budget.unconfirmed_count == 0
    assert budget.unconfirmed_labels == []
    assert len(budget.lines) == 1


def test_budget_validation_does_not_report_overrun_when_unknown_costs_pending() -> None:
    from travel_agent.services.validation.budget import _check_budget

    budget = calculate_budget(
        [
            _line(50.0, quantity=2),
            BudgetLine(
                category=BudgetCategory.ACCOMMODATION,
                label="待确认酒店",
                amount=0.0,
                quantity=1,
                cost_known=False,
            ),
        ],
        travelers=2,
        limit=500.0,
    )
    assert budget.within_budget is None
    issues = _check_budget(
        _itinerary(budget),
        travelers=2,
        limit=500.0,
        tolerance=0.01,
    )
    assert not any(issue.code == "budget_overrun" for issue in issues)
    assert not any(issue.code == "budget_status_mismatch" for issue in issues)


def test_budget_rejects_non_positive_travelers() -> None:
    with pytest.raises(ValueError, match="travelers"):
        calculate_budget([_line(10.0)], travelers=0)
    with pytest.raises(ValueError, match="limit"):
        calculate_budget([_line(10.0)], limit=-1.0)


def test_zero_limit_is_respected_as_a_real_limit() -> None:
    budget = calculate_budget([_line(10.0)], limit=0.0)
    assert budget.limit == 0.0
    assert budget.within_budget is False
    assert budget_overrun(budget) == 10.0
