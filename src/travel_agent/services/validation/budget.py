"""Budget consistency validation rules."""

from __future__ import annotations

from travel_agent.domain.enums import ErrorLayer
from travel_agent.domain.models import Itinerary, ValidationIssue
from travel_agent.services.budget import budget_overrun, calculate_itinerary_budget
from travel_agent.services.validation.helpers import _issue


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
        if computed.within_budget is False:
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
