"""Shared text normalization, deduplication and number formatting helpers."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any


def normalize_whitespace(value: object) -> str:
    """Collapse line breaks and whitespace into single-space display text."""

    text = str(value).replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    return " ".join(text.split())


def clean_text(value: object) -> str | None:
    """Return stripped, whitespace-collapsed text for strings, else None."""

    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.split())
    return cleaned or None


def scalar_text(value: Any) -> str | None:
    """Return cleaned text for a string or number scalar, otherwise None."""

    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return None


def dedupe(values: Iterable[str]) -> list[str]:
    """Return values in first-seen order without duplicates."""

    unique: list[str] = []
    seen: set[str] = set()
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        unique.append(value)
    return unique


def format_number(value: float) -> str:
    """Format a number with at most one decimal, dropping near-integer suffixes."""

    rounded = round(float(value), 1)
    if abs(rounded - round(rounded)) < 0.05:
        return str(int(round(rounded)))
    return f"{rounded:.1f}"
