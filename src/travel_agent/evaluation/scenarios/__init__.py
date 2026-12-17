"""Fixed evaluation scenarios and fake tool wiring."""

from __future__ import annotations

from travel_agent.evaluation.runner_models import ScenarioData as ScenarioData
from travel_agent.evaluation.runner_models import TaskToolkit as TaskToolkit
from travel_agent.evaluation.scenarios.common import (
    _collect_poi_records as _collect_poi_records,
)
from travel_agent.evaluation.scenarios.common import _fail_302 as _fail_302
from travel_agent.evaluation.scenarios.common import _geocode_response as _geocode_response
from travel_agent.evaluation.scenarios.common import _hotel as _hotel
from travel_agent.evaluation.scenarios.common import (
    _make_poi_detail_response as _make_poi_detail_response,
)
from travel_agent.evaluation.scenarios.common import (
    _nav_link_response as _nav_link_response,
)
from travel_agent.evaluation.scenarios.common import (
    _normalize_poi_response as _normalize_poi_response,
)
from travel_agent.evaluation.scenarios.common import (
    _personal_map_response as _personal_map_response,
)
from travel_agent.evaluation.scenarios.common import _poi as _poi
from travel_agent.evaluation.scenarios.common import _route_response as _route_response
from travel_agent.evaluation.scenarios.common import (
    _taxi_link_response as _taxi_link_response,
)
from travel_agent.evaluation.scenarios.common import _train as _train
from travel_agent.evaluation.scenarios.common import _wrap_poi_response as _wrap_poi_response
from travel_agent.evaluation.scenarios.resolver import _scenario_for as _scenario_for
from travel_agent.evaluation.scenarios.toolkit import (
    _duplicate_tool_calls as _duplicate_tool_calls,
)
from travel_agent.evaluation.scenarios.toolkit import (
    _tool_error_layers as _tool_error_layers,
)
from travel_agent.evaluation.scenarios.toolkit import (
    build_task_toolkit as build_task_toolkit,
)

__all__ = [
    "ScenarioData",
    "TaskToolkit",
    "build_task_toolkit",
]
