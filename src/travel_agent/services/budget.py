"""Deterministic budget arithmetic based on BudgetLine records."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal

from travel_agent.domain.enums import BudgetCategory, ItineraryItemType
from travel_agent.domain.models import (
    Budget,
    BudgetLine,
    Itinerary,
)

_CENT = Decimal("0.01")
_ZERO = Decimal("0")

_CATEGORY_BY_ITEM_KIND: dict[ItineraryItemType, BudgetCategory] = {
    ItineraryItemType.TRANSPORT: BudgetCategory.TRANSPORTATION,
    ItineraryItemType.HOTEL: BudgetCategory.ACCOMMODATION,
    ItineraryItemType.TICKET: BudgetCategory.TICKETS,
    ItineraryItemType.ATTRACTION: BudgetCategory.TICKETS,
    ItineraryItemType.MEAL: BudgetCategory.FOOD,
}


def _decimal(value: float | int | Decimal) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _money(value: Decimal) -> float:
    return float(value.quantize(_CENT, rounding=ROUND_HALF_UP))


def _validate_travelers(travelers: int) -> int:
    if travelers < 1:
        raise ValueError("travelers must be at least 1")
    return travelers


def calculate_budget(
    lines: Sequence[BudgetLine],
    *,
    travelers: int = 1,
    limit: float | None = None,
    currency: str = "CNY",
    notes: Sequence[str] = (),
) -> Budget:
    """Compute known, estimated and reference totals plus budget status.

    Only lines whose ``cost_known`` flag is true contribute to ``total`` and
    ``per_person``. Unconfirmed lines still report their reference amounts via
    ``estimated_total``/``estimated_per_person`` when a positive amount exists,
    and ``reference_total``/``reference_per_person`` combine known and estimated
    amounts for display without treating estimates as confirmed facts. Lines
    with unknown cost are reported separately through ``unconfirmed_count`` and
    deduplicated ``unconfirmed_labels``. Known free lines (``cost_known=True``
    and zero amount) remain in ``lines`` but add nothing to the totals.
    ``within_budget`` is ``False`` when known costs already exceed the limit,
    ``None`` when the known total fits but unknown costs prevent confirming the
    limit, and ``True`` only when every cost is known and within the limit. All
    arithmetic uses Decimal and rounds to two decimal places with half-up
    rounding.
    """

    traveler_count = _validate_travelers(travelers)
    total_decimal = _ZERO
    estimated_decimal = _ZERO
    unconfirmed_count = 0
    unconfirmed_labels: list[str] = []
    for line in lines:
        line_subtotal = _decimal(line.amount) * Decimal(line.quantity)
        if not line.cost_known:
            unconfirmed_count += 1
            if line.label not in unconfirmed_labels:
                unconfirmed_labels.append(line.label)
            if line.amount > 0:
                estimated_decimal += line_subtotal
            continue
        total_decimal += line_subtotal
    total_decimal = total_decimal.quantize(_CENT, rounding=ROUND_HALF_UP)
    estimated_decimal = estimated_decimal.quantize(_CENT, rounding=ROUND_HALF_UP)
    reference_decimal = (total_decimal + estimated_decimal).quantize(_CENT, rounding=ROUND_HALF_UP)
    per_person_decimal = (total_decimal / Decimal(traveler_count)).quantize(
        _CENT, rounding=ROUND_HALF_UP
    )
    estimated_per_person_decimal = (estimated_decimal / Decimal(traveler_count)).quantize(
        _CENT, rounding=ROUND_HALF_UP
    )
    reference_per_person_decimal = (reference_decimal / Decimal(traveler_count)).quantize(
        _CENT, rounding=ROUND_HALF_UP
    )
    limit_decimal: Decimal | None = None
    if limit is not None:
        if limit < 0:
            raise ValueError("limit must be non-negative")
        limit_decimal = _decimal(limit).quantize(_CENT, rounding=ROUND_HALF_UP)
    within_budget: bool | None = None
    if limit_decimal is not None:
        if total_decimal > limit_decimal:
            within_budget = False
        elif unconfirmed_count == 0:
            within_budget = True
    return Budget(
        currency=currency,
        lines=list(lines),
        total=_money(total_decimal),
        per_person=_money(per_person_decimal),
        estimated_total=_money(estimated_decimal),
        estimated_per_person=_money(estimated_per_person_decimal),
        reference_total=_money(reference_decimal),
        reference_per_person=_money(reference_per_person_decimal),
        limit=_money(limit_decimal) if limit_decimal is not None else None,
        within_budget=within_budget,
        notes=list(notes),
        unconfirmed_count=unconfirmed_count,
        unconfirmed_labels=unconfirmed_labels,
    )


def recalculate_budget(
    budget: Budget,
    *,
    travelers: int = 1,
    limit: float | None = None,
) -> Budget:
    """Recalculate an existing budget while keeping its lines and metadata."""

    effective_limit = limit if limit is not None else budget.limit
    return calculate_budget(
        budget.lines,
        travelers=travelers,
        limit=effective_limit,
        currency=budget.currency,
        notes=budget.notes,
    )


def calculate_itinerary_budget(
    itinerary: Itinerary,
    *,
    travelers: int = 1,
    limit: float | None = None,
) -> Budget:
    """Calculate a budget from an itinerary's reported budget lines."""

    effective_limit = limit if limit is not None else itinerary.budget.limit
    return calculate_budget(
        itinerary.budget.lines,
        travelers=travelers,
        limit=effective_limit,
        currency=itinerary.budget.currency,
        notes=itinerary.budget.notes,
    )


def apply_budget(
    itinerary: Itinerary,
    *,
    travelers: int = 1,
    limit: float | None = None,
) -> Itinerary:
    """Return a copy of the itinerary with deterministically recalculated budget."""

    computed = calculate_itinerary_budget(itinerary, travelers=travelers, limit=limit)
    return itinerary.model_copy(update={"budget": computed})


def rebuild_itinerary_budget(
    itinerary: Itinerary,
    *,
    travelers: int = 1,
    limit: float | None = None,
) -> Budget:
    """Rebuild budget lines from current itinerary item costs and recalculate."""

    date_range = itinerary.date_range
    nights = date_range.nights if date_range is not None else 0
    lines: list[BudgetLine] = []
    for day in itinerary.days:
        for item in day.items:
            category = _CATEGORY_BY_ITEM_KIND.get(item.kind)
            if category is None:
                continue
            quantity = (
                max(1, nights)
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
            lines.append(
                BudgetLine(
                    category=category,
                    label=item.title,
                    amount=item.cost,
                    quantity=quantity,
                    source_item_id=item.item_id,
                    information_status=item.information_status,
                    cost_known=item.cost_known,
                )
            )
    effective_limit = limit if limit is not None else itinerary.budget.limit
    return calculate_budget(
        lines,
        travelers=travelers,
        limit=effective_limit,
        currency=itinerary.budget.currency,
        notes=itinerary.budget.notes,
    )


def budget_difference(budget: Budget) -> float | None:
    """Return remaining budget (limit - total), or None when no limit exists."""

    if budget.limit is None:
        return None
    difference = _decimal(budget.limit) - _decimal(budget.total)
    return _money(difference)


def budget_overrun(budget: Budget) -> float:
    """Return the positive overrun amount, or 0.0 when within budget."""

    if budget.limit is None:
        return 0.0
    difference = _decimal(budget.total) - _decimal(budget.limit)
    if difference <= _ZERO:
        return 0.0
    return _money(difference)


def is_over_budget(budget: Budget) -> bool:
    """Return whether total exceeds a configured budget limit."""

    return budget_overrun(budget) > 0.0


# Convenience aliases for callers using alternative naming.
compute_budget = calculate_budget
update_itinerary_budget = apply_budget
