"""Compatibility facade for deterministic itinerary validation.

The implementation is organized under :mod:`travel_agent.services.validation`.
"""

from __future__ import annotations

from travel_agent.services.validation import (
    DEFAULT_ALLOWED_LINK_DOMAINS,
    ValidationOptions,
    validate,
    validate_itinerary,
    validate_link,
)

__all__ = [
    "DEFAULT_ALLOWED_LINK_DOMAINS",
    "ValidationOptions",
    "validate",
    "validate_itinerary",
    "validate_link",
]
