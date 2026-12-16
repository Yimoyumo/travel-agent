"""Tests for deterministic weather-evidence date coverage parsing."""

from __future__ import annotations

from datetime import UTC, date, datetime

from travel_agent.domain.enums import Capability, EvidenceStatus
from travel_agent.domain.models import DateRange, Evidence
from travel_agent.services.weather import (
    extract_weather_dates,
    extract_weather_forecasts,
    is_rainy_weather,
    summarize_weather_dates,
    weather_evidence_exists,
)


def _weather(data: dict[str, object]) -> Evidence:
    return Evidence(
        evidence_id="ev-weather-test",
        provider="amap",
        capability=Capability.WEATHER,
        fetched_at=datetime(2026, 12, 15, 9, 0, tzinfo=UTC),
        ttl=3600,
        status=EvidenceStatus.LIVE,
        data=data,
    )


def test_extract_weather_dates_supports_simple_date_variants() -> None:
    evidence = [
        _weather({"date": "2026-12-16", "dayweather": "晴"}),
        _weather({"forecast_date": "2026-12-17"}),
        _weather({"start_date": "2026-12-18", "days": 2}),
        _weather({"days": [{"date": "2026-12-20"}, {"forecast_date": "2026-12-21"}]}),
    ]

    dates = extract_weather_dates(evidence)

    assert dates == tuple(date(2026, 12, day) for day in range(16, 22))


def test_weather_date_coverage_detects_overlap_and_missing_dates() -> None:
    trip = DateRange(start_date=date(2026, 12, 20), end_date=date(2026, 12, 22))
    out_of_range = summarize_weather_dates(
        [_weather({"start_date": "2026-12-16", "days": 4})]
    )
    overlapping = summarize_weather_dates([_weather({"date": "2026-12-21"})])
    missing = summarize_weather_dates([_weather({"condition": "晴"})])

    assert out_of_range.has_dates is True
    assert out_of_range.range_text == "2026-12-16 ~ 2026-12-19"
    assert out_of_range.overlaps(trip) is False
    assert overlapping.overlaps(trip) is True
    assert missing.has_dates is False
    assert missing.overlaps(trip) is False
    assert weather_evidence_exists([_weather({"condition": "晴"})]) is True
    assert weather_evidence_exists([]) is False


def test_extract_weather_forecasts_parses_amap_and_nested_fields() -> None:
    evidence = [
        _weather(
            {
                "date": "2026-12-20",
                "dayweather": "小雨",
                "nightweather": "中雨",
            }
        ),
        _weather({"date": "2026-12-21", "weather": "多云"}),
        _weather(
            {
                "forecasts": [
                    {"date": "2026-12-22", "condition": "雷阵雨"},
                    {"date": "2026-12-23", "text": "阴"},
                ]
            }
        ),
        _weather({"start_date": "2026-12-24", "days": 2, "condition": "阵雨"}),
    ]

    forecasts = extract_weather_forecasts(evidence)

    assert forecasts[date(2026, 12, 20)] == "小雨/中雨"
    assert forecasts[date(2026, 12, 21)] == "多云"
    assert forecasts[date(2026, 12, 22)] == "雷阵雨"
    assert forecasts[date(2026, 12, 23)] == "阴"
    assert forecasts[date(2026, 12, 24)] == "阵雨"
    assert forecasts[date(2026, 12, 25)] == "阵雨"


def test_is_rainy_weather_flags_rain_snow_thunder_and_ignores_dry_conditions() -> None:
    for rainy in ("小雨", "中雨", "暴雨", "阵雨", "雷雨", "雨夹雪", "小雪", "雷暴", "冰雹"):
        assert is_rainy_weather(rainy) is True
    for dry in ("晴", "多云", "阴", "晴转多云", ""):
        assert is_rainy_weather(dry) is False
