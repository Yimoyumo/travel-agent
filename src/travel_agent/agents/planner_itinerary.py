"""Compatibility facade for the Planner itinerary module."""

from travel_agent.agents.planner.constants import _ADDRESS_KEYS as _ADDRESS_KEYS
from travel_agent.agents.planner.constants import _ATTRACTION_INFO_KEYS as _ATTRACTION_INFO_KEYS
from travel_agent.agents.planner.constants import (
    _INDOOR_CANDIDATE_CATEGORIES as _INDOOR_CANDIDATE_CATEGORIES,
)
from travel_agent.agents.planner.constants import (
    _INDOOR_EVIDENCE_CAPABILITIES as _INDOOR_EVIDENCE_CAPABILITIES,
)
from travel_agent.agents.planner.constants import _INDOOR_KEYWORDS as _INDOOR_KEYWORDS
from travel_agent.agents.planner.constants import _INDOOR_MATCH_KEYS as _INDOOR_MATCH_KEYS
from travel_agent.agents.planner.constants import _MUSEUM_KEYWORDS as _MUSEUM_KEYWORDS
from travel_agent.agents.planner.constants import _PLACE_LIST_KEYS as _PLACE_LIST_KEYS
from travel_agent.agents.planner.constants import _PLANNER_INFO_LABELS as _PLANNER_INFO_LABELS
from travel_agent.agents.planner.itinerary import (
    PlannerItineraryMixin as PlannerItineraryMixin,
)
from travel_agent.agents.planner.weather_backups import _address_from_data as _address_from_data
from travel_agent.agents.planner.weather_backups import _clean_text as _clean_text
from travel_agent.agents.planner.weather_backups import (
    _collect_indoor_options as _collect_indoor_options,
)
from travel_agent.agents.planner.weather_backups import _collect_text_values as _collect_text_values
from travel_agent.agents.planner.weather_backups import (
    _contains_attraction_info as _contains_attraction_info,
)
from travel_agent.agents.planner.weather_backups import (
    _day_has_outdoor_activity as _day_has_outdoor_activity,
)
from travel_agent.agents.planner.weather_backups import (
    _evidence_has_attraction_info as _evidence_has_attraction_info,
)
from travel_agent.agents.planner.weather_backups import (
    _existing_indoor_item as _existing_indoor_item,
)
from travel_agent.agents.planner.weather_backups import _field_texts as _field_texts
from travel_agent.agents.planner.weather_backups import (
    _has_informative_value as _has_informative_value,
)
from travel_agent.agents.planner.weather_backups import (
    _indoor_option_from_candidate as _indoor_option_from_candidate,
)
from travel_agent.agents.planner.weather_backups import _IndoorOption as _IndoorOption
from travel_agent.agents.planner.weather_backups import _item_address as _item_address
from travel_agent.agents.planner.weather_backups import _matches_indoor as _matches_indoor
from travel_agent.agents.planner.weather_backups import _place_mappings as _place_mappings
from travel_agent.agents.planner.weather_backups import _preview_names as _preview_names
from travel_agent.agents.planner.weather_backups import _unique_names as _unique_names
from travel_agent.domain.protocols import AgentResult as AgentResult
from travel_agent.domain.protocols import ResearchTask as ResearchTask
