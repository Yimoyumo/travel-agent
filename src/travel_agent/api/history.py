"""History listing helpers for persisted trips."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from travel_agent.api.errors import TravelServiceError
from travel_agent.api.schemas import PackageView, TripSummary, TripView
from travel_agent.api.views import build_trip_summary


def summarize_trips(
    trip_ids: Sequence[str],
    *,
    get_trip: Callable[[str], TripView],
    get_package: Callable[[str], PackageView],
) -> list[TripSummary]:
    """Build sorted trip history summaries from registered trip ids."""

    summaries: list[TripSummary] = []
    for trip_id in trip_ids:
        try:
            view = get_trip(trip_id)
        except TravelServiceError:
            continue
        package_available = False
        try:
            get_package(view.trip_id)
            package_available = True
        except TravelServiceError:
            package_available = False
        summaries.append(build_trip_summary(view, package_available=package_available))
    summaries.sort(
        key=lambda item: item.updated_at.timestamp() if item.updated_at else 0.0,
        reverse=True,
    )
    return summaries


__all__ = ["summarize_trips"]
