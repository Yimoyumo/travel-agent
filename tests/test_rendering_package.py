"""Package, format, manifest, JSON and basic markdown rendering tests."""

from __future__ import annotations

import hashlib
import json
from datetime import timedelta, timezone
from typing import Any

import pytest
from rendering_helpers import (
    make_evidence,
    make_itinerary,
)

from travel_agent.rendering import (
    CORE_PACKAGE_FILES,
    DEFAULT_PACKAGE_FORMATS,
    normalize_formats,
    render_booking_checklist_markdown,
    render_budget_markdown,
    render_evidence_json,
    render_itinerary_ics,
    render_itinerary_markdown,
    render_manifest_json,
    render_package,
    render_trip_json,
)

CST = timezone(timedelta(hours=8))


def test_render_package_creates_core_files() -> None:
    itinerary = make_itinerary()
    evidence = make_evidence()

    files = render_package(itinerary, evidence)

    assert DEFAULT_PACKAGE_FORMATS == ("md", "json", "html", "ics")
    assert len(CORE_PACKAGE_FILES) == 8
    assert set(files) == set(CORE_PACKAGE_FILES)
    assert all(content.endswith("\n") for content in files.values())
    assert files["itinerary.md"].startswith("# 杭州 2 日行程")
    assert files["budget.md"].startswith("# 预算汇总")
    assert files["booking-checklist.md"].startswith("# 待预订清单")
    html_output = files["itinerary.html"]
    assert html_output.startswith("<!DOCTYPE html>")
    assert "localStorage" in html_output
    assert 'role="tablist"' in html_output
    ics_output = files["itinerary.ics"]
    assert ics_output.startswith("BEGIN:VCALENDAR\r\n")
    assert ics_output.endswith("END:VCALENDAR\r\n")
    assert "BEGIN:VEVENT" in ics_output
    assert "END:VEVENT" in ics_output
    assert "\n" not in ics_output.replace("\r\n", "")
    assert ics_output == render_itinerary_ics(itinerary)


def test_normalize_formats_supports_ics_aliases_and_deduplicates() -> None:
    assert normalize_formats(["HTML", "ical", "ics", "icalendar", "md"]) == [
        "html",
        "ics",
        "md",
    ]
    with pytest.raises(ValueError, match="unsupported format"):
        normalize_formats(["pdf"])


def test_trip_and_evidence_json_are_pure_model_facts() -> None:
    itinerary = make_itinerary()
    evidence = make_evidence()

    trip_payload: Any = json.loads(render_trip_json(itinerary))
    evidence_payload: Any = json.loads(render_evidence_json(evidence))

    assert trip_payload == itinerary.model_dump(mode="json")
    assert evidence_payload == [item.model_dump(mode="json") for item in evidence]
    assert trip_payload["trip_id"] == "trip-render-001"
    assert evidence_payload[0]["evidence_id"] == "ev-train-1"


def test_itinerary_markdown_is_concise_and_keeps_links_and_sections() -> None:
    itinerary = make_itinerary()
    evidence = make_evidence()

    markdown = render_itinerary_markdown(itinerary, evidence)

    for expected in (
        "杭州 2 日行程",
        "**上海 → 杭州**",
        "2026-12-20 ~ 2026-12-21",
        "已知费用 CNY 473.00（人均 CNY 236.50） / 上限 CNY 1000.00",
        "## 第 1 天 · 2026-12-20（周日） · 杭州",
        "## 第 2 天 · 2026-12-21（周一） · 杭州",
        "### 07:30–09:30 · 交通 · G7301 上海→杭州",
        "### 10:30–12:30 · 景点 · 西湖",
        "费用：CNY 73.00",
        "费用：免费",
        "信息状态：缓存有效",
        "信息状态：估算",
        "信息状态：用户提供",
        "住宿：入住日期 2026-12-20 · 离店日期 2026-12-21 · 共 1 晚",
        "二等座查询价",
        "https://example.com/train/g7301",
        "https://example.com/book/g7301",
        "https://example.com/poi/xihu",
        "https://example.com/hotel/hotel-1",
        "预算明细见 `budget.md`",
        "预订清单见 `booking-checklist.md`",
        "完整证据见 `evidence.json`",
        "## 出发前确认",
        "酒店证据为估算，出行前需复核",
        "西湖预约规则待确认",
        "## 默认假设",
        "价格为查询时点展示价",
    ):
        assert expected in markdown
    for internal in (
        "trip-render-001",
        "版本:",
        "修改原因",
        "项目 ID",
        "供应商/外部 ID",
        "证据与来源",
        "高德出行增强",
        "高德唤端链接",
        "ev-train-1",
        "ev-poi-1",
        "transport-1",
        "poi-1",
        "`transport`",
        "`attraction`",
        "`hotel`",
        "`live_verified`",
        "`cached_fresh`",
        "`requires_external_booking`",
        "`not_booked`",
    ):
        assert internal not in markdown
    assert "已确认" not in markdown
    assert "已预订" not in markdown
    assert len(markdown) < 5_000


def test_budget_markdown_renders_lines_and_totals() -> None:
    itinerary = make_itinerary()

    markdown = render_budget_markdown(itinerary)

    assert "已知费用小计: CNY 473.00" in markdown
    assert "人均（已知费用）: CNY 236.50" in markdown
    assert "预算上限: CNY 1000.00" in markdown
    assert "预算判断: 在预算范围内" in markdown
    assert "预算明细" in markdown
    assert "| 交通 | G7301 上海→杭州 | 1 | CNY 73.00 |" in markdown
    assert "| 住宿 | 西湖酒店 | 1 | CNY 400.00 |" in markdown
    assert "按 2 人分摊" in markdown
    assert "trip-render-001" not in markdown
    assert "live_verified" not in markdown
    assert "estimated" not in markdown
    assert "实时核验" not in markdown
    assert "估算" not in markdown


def test_booking_checklist_uses_booking_status_and_links() -> None:
    itinerary = make_itinerary()
    evidence = make_evidence()

    markdown = render_booking_checklist_markdown(itinerary, evidence)

    assert "G7301 上海→杭州" in markdown
    assert "西湖酒店" in markdown
    assert "需外部预订" in markdown
    assert "未预订" in markdown
    assert "https://example.com/book/g7301" in markdown
    assert "https://example.com/hotel/hotel-1" in markdown
    assert "杭州自由活动" not in markdown
    assert "trip-render-001" not in markdown
    assert "项目 ID" not in markdown
    assert "证据:" not in markdown
    assert "requires_external_booking" not in markdown
    assert "not_booked" not in markdown
    assert "已确认" not in markdown
    assert "已预订" not in markdown


def test_manifest_lists_hashes_and_sizes_for_rendered_files() -> None:
    itinerary = make_itinerary()
    evidence = make_evidence()

    files = render_package(itinerary, evidence)
    manifest: Any = json.loads(files["manifest.json"])

    assert manifest["trip_id"] == itinerary.trip_id
    assert manifest["revision"] == itinerary.revision
    assert manifest["content_hash"].startswith("sha256:")
    assert manifest["evidence_count"] == len(evidence)
    entries = {entry["path"]: entry for entry in manifest["files"]}
    assert set(entries) == set(files) - {"manifest.json"}
    assert "manifest.json" not in entries
    assert {"itinerary.html", "itinerary.ics"} <= set(entries)
    assert b"\r\n" in files["itinerary.ics"].encode("utf-8")
    for name, entry in entries.items():
        encoded = files[name].encode("utf-8")
        assert entry["sha256"] == f"sha256:{hashlib.sha256(encoded).hexdigest()}"
        assert entry["size_bytes"] == len(encoded)


def test_manifest_can_be_rendered_standalone() -> None:
    itinerary = make_itinerary()
    evidence = make_evidence()

    manifest: Any = json.loads(render_manifest_json(itinerary, evidence))

    assert manifest["trip_id"] == itinerary.trip_id
    assert {entry["path"] for entry in manifest["files"]} == set(CORE_PACKAGE_FILES) - {
        "manifest.json"
    }


def test_formats_filter_optional_files() -> None:
    itinerary = make_itinerary()
    evidence = make_evidence()

    default_files = render_package(itinerary, evidence)
    assert set(default_files) == set(CORE_PACKAGE_FILES)
    assert "itinerary.html" in default_files
    assert "itinerary.ics" in default_files

    md_only = render_package(itinerary, evidence, formats=["md"])
    assert len(md_only) == 4
    assert set(md_only) == {
        "itinerary.md",
        "budget.md",
        "booking-checklist.md",
        "manifest.json",
    }

    json_only = render_package(itinerary, evidence, formats=["json"])
    assert len(json_only) == 3
    assert set(json_only) == {"trip.json", "evidence.json", "manifest.json"}

    md_json = render_package(itinerary, evidence, formats=["md", "json"])
    assert "itinerary.html" not in md_json
    assert "itinerary.ics" not in md_json

    html_only = render_package(itinerary, evidence, formats=["html"])
    assert set(html_only) == {"itinerary.html", "manifest.json"}
    html_manifest: Any = json.loads(html_only["manifest.json"])
    assert {entry["path"] for entry in html_manifest["files"]} == {"itinerary.html"}

    ics_only = render_package(itinerary, evidence, formats=["ics"])
    assert set(ics_only) == {"itinerary.ics", "manifest.json"}
    ics_manifest: Any = json.loads(ics_only["manifest.json"])
    assert {entry["path"] for entry in ics_manifest["files"]} == {"itinerary.ics"}

    with_html = render_package(itinerary, evidence, formats=["md", "json", "html"])
    assert "itinerary.html" in with_html
    assert "itinerary.ics" not in with_html
    manifest: Any = json.loads(with_html["manifest.json"])
    assert any(entry["path"] == "itinerary.html" for entry in manifest["files"])

    with pytest.raises(ValueError, match="unsupported format"):
        render_package(itinerary, evidence, formats=["pdf"])
