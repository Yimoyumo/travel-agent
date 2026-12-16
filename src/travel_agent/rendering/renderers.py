"""Compatibility facade re-exporting the split rendering modules."""

from __future__ import annotations

from travel_agent.rendering.calendar import render_itinerary_ics
from travel_agent.rendering.html import render_itinerary_html
from travel_agent.rendering.markdown import (
    render_booking_checklist_markdown,
    render_budget_markdown,
    render_itinerary_markdown,
)
from travel_agent.rendering.package import (
    CORE_PACKAGE_FILES,
    DEFAULT_PACKAGE_FORMATS,
    SUPPORTED_FORMATS,
    compute_render_content_hash,
    normalize_formats,
    render_evidence_json,
    render_manifest_json,
    render_package,
    render_trip_json,
)

__all__ = [
    "CORE_PACKAGE_FILES",
    "DEFAULT_PACKAGE_FORMATS",
    "SUPPORTED_FORMATS",
    "compute_render_content_hash",
    "normalize_formats",
    "render_booking_checklist_markdown",
    "render_budget_markdown",
    "render_evidence_json",
    "render_itinerary_html",
    "render_itinerary_ics",
    "render_itinerary_markdown",
    "render_manifest_json",
    "render_package",
    "render_trip_json",
]
