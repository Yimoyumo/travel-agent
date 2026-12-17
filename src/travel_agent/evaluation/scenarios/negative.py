"""Negative evaluation scenario definitions and generic fallback."""

from __future__ import annotations

from travel_agent.domain.models import TravelRequest
from travel_agent.evaluation.dataset import EvalTask
from travel_agent.evaluation.runner_models import ScenarioData
from travel_agent.evaluation.scenarios.common import _hotel, _poi, _train


def scenario_for(task: EvalTask, request: TravelRequest) -> ScenarioData | None:
    """Return the scripted scenario for a negative-category task, if any."""

    dest = request.constraints.destinations[0] if request.constraints.destinations else "目的地"
    origin = request.constraints.origin or "出发地"
    budget = (
        request.constraints.budget_range.max_amount
        if request.constraints.budget_range is not None
        else 5000.0
    )
    if task.id == "negative-03":
        return ScenarioData(
            destination=dest,
            train_responses=[[_train("train-z164", "Z164", f"Z164 {origin}→{dest}", 1200, dest)]],
            poi_responses=[
                [
                    _poi("ls-budala", "布达拉宫", 200, dest, lng=91.12, lat=29.66,
                         opening_hours="09:00-17:00"),
                    _poi("ls-dazhaosi", "大昭寺", 85, dest, lng=91.13, lat=29.65),
                    _poi("ls-bakuo", "八廓街", 0, dest, lng=91.13, lat=29.65),
                ]
            ],
            hotel_responses=[[_hotel("ls-hotel", "拉萨酒店", max(800.0, budget), dest)]],
        )
    return None


def fallback_scenario(request: TravelRequest) -> ScenarioData:
    """Return the generic deterministic scenario used by unmatched tasks."""

    dest = request.constraints.destinations[0] if request.constraints.destinations else "目的地"
    origin = request.constraints.origin or "出发地"
    coords = (120.15, 30.28)
    return ScenarioData(
        destination=dest,
        train_responses=[[_train("train-generic", "G100", f"G100 {origin}→{dest}", 200, dest)]],
        poi_responses=[
            [
                _poi("generic-1", f"{dest}博物馆", 0, dest, lng=coords[0], lat=coords[1]),
                _poi("generic-2", f"{dest}老街", 30, dest, lng=coords[0] + 0.01, lat=coords[1]),
            ]
        ],
        hotel_responses=[[_hotel("generic-hotel", f"{dest}酒店", 400, dest)]],
    )
