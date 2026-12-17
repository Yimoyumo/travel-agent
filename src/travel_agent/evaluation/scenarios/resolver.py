"""Scenario resolution across normal, back-edge and negative task groups."""

from __future__ import annotations

from travel_agent.domain.models import TravelRequest
from travel_agent.evaluation.dataset import EvalTask
from travel_agent.evaluation.runner_models import ScenarioData
from travel_agent.evaluation.scenarios import back_edge, negative, normal


def _scenario_for(task: EvalTask, request: TravelRequest) -> ScenarioData:
    """Dispatch a task to its category-specific scripted scenario."""

    for resolver in (normal.scenario_for, back_edge.scenario_for, negative.scenario_for):
        scenario = resolver(task, request)
        if scenario is not None:
            return scenario
    return negative.fallback_scenario(request)
