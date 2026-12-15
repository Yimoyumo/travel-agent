"""Keep deterministic tests isolated from a developer's local .env file."""

from __future__ import annotations

import pytest

from travel_agent.config import Settings
from travel_agent.config import settings as default_settings


@pytest.fixture(autouse=True)
def isolate_local_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    for field_name in Settings.model_fields:
        monkeypatch.delenv(field_name.upper(), raising=False)

    defaults = Settings(_env_file=None)  # type: ignore[call-arg]
    for field_name in Settings.model_fields:
        monkeypatch.setattr(default_settings, field_name, getattr(defaults, field_name))
