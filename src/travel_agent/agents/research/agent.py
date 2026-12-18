"""ResearchAgent entry point composing pipeline and enrichment mixins."""

from __future__ import annotations

from langchain_core.language_models.chat_models import BaseChatModel

from travel_agent.agents.react.models import ReactPolicy
from travel_agent.agents.research.enrichment import EnrichmentMixin
from travel_agent.agents.research.enrichment_legs import EnrichmentLegsMixin
from travel_agent.agents.research.gap_loop import GapLoopMixin
from travel_agent.agents.research.pipeline import PipelineMixin
from travel_agent.domain.protocols import ResearchResult, ResearchTask
from travel_agent.services.metrics import MetricsRecorder
from travel_agent.tools.base import ToolContext
from travel_agent.tools.gateway import ToolGateway


class ResearchAgent(
    EnrichmentMixin,
    EnrichmentLegsMixin,
    GapLoopMixin,
    PipelineMixin,
):
    """Execute a ResearchTask with deterministic calls plus bounded ReAct gaps."""

    def __init__(
        self,
        gateway: ToolGateway,
        *,
        model: BaseChatModel | None = None,
        metrics: MetricsRecorder | None = None,
        policy: ReactPolicy | None = None,
    ) -> None:
        self.gateway = gateway
        self.model = model
        self.metrics = metrics
        self.policy = policy

    async def run(
        self,
        task: ResearchTask,
        context: ToolContext | None = None,
    ) -> ResearchResult:
        """Run deterministic research, then fill remaining gaps with ReAct."""

        base_result = await PipelineMixin.run(self, task, context)
        return await self._fill_research_gaps(task, base_result, context)
