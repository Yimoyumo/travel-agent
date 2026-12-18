"""Delivery-package formats, content hashing, manifest and packaging."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence

from travel_agent.core.hashing import compute_value_hash, sha256_prefixed
from travel_agent.domain.models import Evidence, Itinerary
from travel_agent.rendering.calendar import render_itinerary_ics
from travel_agent.rendering.html import render_itinerary_html
from travel_agent.rendering.markdown import (
    render_booking_checklist_markdown,
    render_budget_markdown,
    render_itinerary_markdown,
)

DEFAULT_PACKAGE_FORMATS: tuple[str, ...] = ("md", "json", "html", "ics")
CORE_PACKAGE_FILES: tuple[str, ...] = (
    "itinerary.md",
    "itinerary.html",
    "itinerary.ics",
    "trip.json",
    "evidence.json",
    "budget.md",
    "booking-checklist.md",
    "manifest.json",
)
SUPPORTED_FORMATS: tuple[str, ...] = ("md", "json", "html", "ics")
_FORMAT_ALIASES: dict[str, str] = {
    "md": "md",
    "markdown": "md",
    "json": "json",
    "html": "html",
    "ics": "ics",
    "ical": "ics",
    "icalendar": "ics",
}


def normalize_formats(formats: Iterable[str]) -> list[str]:
    """Validate and normalize requested output formats, preserving order."""

    normalized: list[str] = []
    for raw in formats:
        key = str(raw).strip().casefold()
        mapped = _FORMAT_ALIASES.get(key)
        if mapped is None:
            supported = ", ".join(SUPPORTED_FORMATS)
            raise ValueError(f"unsupported format {raw!r}; supported: {supported}")
        if mapped not in normalized:
            normalized.append(mapped)
    if not normalized:
        raise ValueError("at least one output format is required")
    return normalized


def compute_render_content_hash(itinerary: Itinerary) -> str:
    """Return the stable ``sha256:...`` digest used for approved content."""

    return compute_value_hash(itinerary.model_dump(mode="json"))


def render_trip_json(itinerary: Itinerary) -> str:
    """Render the itinerary as deterministic JSON without invented fields."""

    payload = itinerary.model_dump(mode="json")
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def render_evidence_json(evidence: Sequence[Evidence]) -> str:
    """Render all evidence records as deterministic JSON."""

    payload = [item.model_dump(mode="json") for item in evidence]
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def render_manifest_json(
    itinerary: Itinerary,
    evidence: Sequence[Evidence] = (),
    files: Mapping[str, str] | None = None,
    *,
    content_hash: str | None = None,
) -> str:
    """Render the package manifest with per-file hashes and byte sizes."""

    if files is None:
        files = {
            name: content
            for name, content in _render_content_files(
                itinerary,
                evidence,
                formats=DEFAULT_PACKAGE_FORMATS,
            ).items()
        }
    resolved_hash = (
        content_hash
        if content_hash is not None
        else compute_render_content_hash(itinerary)
    )
    file_entries: list[dict[str, object]] = []
    for name in sorted(files):
        if name == "manifest.json":
            continue
        content = files[name]
        encoded = content.encode("utf-8")
        file_entries.append(
            {
                "path": name,
                "sha256": sha256_prefixed(content),
                "size_bytes": len(encoded),
            }
        )
    payload: dict[str, object] = {
        "schema_version": "1.0",
        "trip_id": itinerary.trip_id,
        "revision": itinerary.revision,
        "content_hash": resolved_hash,
        "generated_at": itinerary.generated_at.isoformat(),
        "evidence_count": len(evidence),
        "evidence_ids": [item.evidence_id for item in evidence],
        "files": file_entries,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def render_content_files(
    itinerary: Itinerary,
    evidence: Sequence[Evidence],
    *,
    formats: Sequence[str],
) -> dict[str, str]:
    """Render the requested itinerary delivery files in deterministic order."""

    normalized = normalize_formats(formats)
    files: dict[str, str] = {}
    if "md" in normalized:
        files["itinerary.md"] = render_itinerary_markdown(itinerary, evidence)
    if "json" in normalized:
        files["trip.json"] = render_trip_json(itinerary)
        files["evidence.json"] = render_evidence_json(evidence)
    if "md" in normalized:
        files["budget.md"] = render_budget_markdown(itinerary, evidence)
        files["booking-checklist.md"] = render_booking_checklist_markdown(
            itinerary,
            evidence,
        )
    if "html" in normalized:
        files["itinerary.html"] = render_itinerary_html(itinerary, evidence)
    if "ics" in normalized:
        files["itinerary.ics"] = render_itinerary_ics(itinerary)
    return files


def _render_content_files(
    itinerary: Itinerary,
    evidence: Sequence[Evidence],
    *,
    formats: Sequence[str],
) -> dict[str, str]:
    """Compatibility alias for the public content-file renderer."""

    return render_content_files(itinerary, evidence, formats=formats)


def render_package(
    itinerary: Itinerary,
    evidence: Sequence[Evidence] = (),
    *,
    formats: Sequence[str] = DEFAULT_PACKAGE_FORMATS,
    content_hash: str | None = None,
) -> dict[str, str]:
    """Render all requested package files plus ``manifest.json``.

    The returned mapping preserves a deterministic file order and maps file
    names relative to the package directory to UTF-8 text content.
    """

    files = render_content_files(itinerary, evidence, formats=formats)
    files["manifest.json"] = render_manifest_json(
        itinerary,
        evidence,
        files,
        content_hash=content_hash,
    )
    return files
