"""Model factory for the OpenAI-compatible DeepSeek chat model."""

from __future__ import annotations

from langchain.chat_models import init_chat_model
from langchain_core.language_models.chat_models import BaseChatModel

from travel_agent.config import Settings, settings


def create_chat_model(config: Settings | None = None) -> BaseChatModel:
    """Create the configured chat model without performing any network request."""

    cfg = config if config is not None else settings
    model = init_chat_model(
        model=cfg.llm_model,
        model_provider="openai",
        api_key=cfg.llm_api_key,
        base_url=cfg.llm_base_url,
        temperature=cfg.llm_temperature,
        timeout=cfg.llm_timeout_seconds,
    )
    if not isinstance(model, BaseChatModel):
        raise TypeError("init_chat_model did not return a BaseChatModel")
    return model


__all__ = ["create_chat_model"]
