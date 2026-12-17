"""ResearchAgent entry point composing pipeline and enrichment mixins."""

from __future__ import annotations

from travel_agent.agents.research.enrichment import EnrichmentMixin
from travel_agent.agents.research.enrichment_legs import EnrichmentLegsMixin
from travel_agent.agents.research.pipeline import PipelineMixin
from travel_agent.tools.gateway import ToolGateway


class ResearchAgent(EnrichmentMixin, EnrichmentLegsMixin, PipelineMixin):
    """Execute a ResearchTask with two-phase parallel gateway calls."""

    def __init__(self, gateway: ToolGateway) -> None:
        self.gateway = gateway
