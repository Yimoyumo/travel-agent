"""Domain errors raised by the API service layer."""

from __future__ import annotations


class TravelServiceError(Exception):
    """Base class for API service domain errors."""


class TripNotFoundError(TravelServiceError):
    """Raised when a trip has no persisted graph state."""


class InvalidResumeError(TravelServiceError):
    """Raised when a resume/replan request is invalid for the current state."""


class PackageNotFoundError(TravelServiceError):
    """Raised when no approved delivery package exists for a trip."""


class ReplanNotAllowedError(TravelServiceError):
    """Raised when the current trip state cannot start a new revision."""


__all__ = [
    "InvalidResumeError",
    "PackageNotFoundError",
    "ReplanNotAllowedError",
    "TravelServiceError",
    "TripNotFoundError",
]
