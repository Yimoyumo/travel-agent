"""Tests for the save-itinerary write tool executed through ToolGateway."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

import travel_agent.tools.write_itinerary as write_module
from travel_agent.agents.planner import compute_itinerary_content_hash
from travel_agent.config import Settings
from travel_agent.domain.enums import (
    BookingStatus,
    BudgetCategory,
    Capability,
    EvidenceStatus,
    InformationStatus,
    ItineraryItemType,
    LinkType,
    OverwritePolicy,
)
from travel_agent.domain.models import (
    Budget,
    BudgetLine,
    DateRange,
    Evidence,
    Itinerary,
    ItineraryDay,
    ItineraryItem,
    SaveItineraryParams,
)
from travel_agent.rendering import CORE_PACKAGE_FILES
from travel_agent.services.audit import AuditLogger
from travel_agent.tools import (
    ApprovalVerifier,
    SideEffectLevel,
    ToolContext,
    ToolGateway,
    ToolRegistry,
)
from travel_agent.tools.write_itinerary import (
    SAVE_ITINERARY_TOOL_NAME,
    create_write_itinerary_handler,
    create_write_tool_spec,
    register_write_tool,
    resolve_output_dir,
)

CST = timezone(timedelta(hours=8))


def make_evidence() -> list[Evidence]:
    return [
        Evidence(
            evidence_id="ev-train-1",
            provider="12306",
            capability=Capability.TRAIN,
            query="上海 到 杭州",
            fetched_at=datetime(2026, 12, 15, 9, 0, tzinfo=UTC),
            ttl=900,
            status=EvidenceStatus.LIVE,
            title="G7301",
            source_url="https://example.com/train/g7301",
            action_url="https://example.com/book/g7301",
            link_type=LinkType.BOOKING,
            data={"train_no": "G7301"},
        )
    ]


def make_itinerary(
    *,
    trip_id: str = "trip-write-001",
    revision: int = 1,
    title: str = "杭州 2 日行程",
) -> Itinerary:
    return Itinerary(
        trip_id=trip_id,
        revision=revision,
        title=title,
        origin="上海",
        destinations=["杭州"],
        date_range=DateRange(start_date=date(2026, 12, 20), end_date=date(2026, 12, 21)),
        days=[
            ItineraryDay(
                day=1,
                date=date(2026, 12, 20),
                title="第 1 天：杭州",
                items=[
                    ItineraryItem(
                        item_id="transport-1",
                        kind=ItineraryItemType.TRANSPORT,
                        title="G7301 上海→杭州",
                        start_at=datetime(2026, 12, 20, 7, 30, tzinfo=CST),
                        end_at=datetime(2026, 12, 20, 9, 30, tzinfo=CST),
                        city="杭州",
                        provider="12306",
                        external_id="g7301",
                        evidence_ids=["ev-train-1"],
                        information_status=InformationStatus.LIVE_VERIFIED,
                        booking_status=BookingStatus.REQUIRES_EXTERNAL_BOOKING,
                        cost=73.0,
                        source_url="https://example.com/train/g7301",
                        action_url="https://example.com/book/g7301",
                        link_type=LinkType.BOOKING,
                    )
                ],
            )
        ],
        budget=Budget(
            currency="CNY",
            lines=[
                BudgetLine(
                    category=BudgetCategory.TRANSPORTATION,
                    label="G7301 上海→杭州",
                    amount=73.0,
                    information_status=InformationStatus.LIVE_VERIFIED,
                )
            ],
            total=73.0,
            per_person=36.5,
            limit=500.0,
            within_budget=True,
        ),
        assumptions=["价格为查询时点展示价"],
        risks=["出行前需复核车次"],
        pending_confirmations=["车票余票需确认"],
        generated_at=datetime(2026, 12, 15, 10, 0, tzinfo=UTC),
    )


def make_params(
    itinerary: Itinerary,
    output_dir: str | Path,
    *,
    overwrite_policy: OverwritePolicy = OverwritePolicy.REJECT_IF_EXISTS,
    content_hash: str | None = None,
    revision: int | None = None,
    trip_id: str | None = None,
    formats: list[str] | None = None,
) -> SaveItineraryParams:
    return SaveItineraryParams(
        trip_id=trip_id if trip_id is not None else itinerary.trip_id,
        revision=revision if revision is not None else itinerary.revision,
        output_dir=str(output_dir),
        formats=formats if formats is not None else ["md", "json", "html", "ics"],
        content_hash=(
            content_hash if content_hash is not None else compute_itinerary_content_hash(itinerary)
        ),
        overwrite_policy=overwrite_policy,
    )


def make_verifier(*, expected_revision: int | None = None) -> ApprovalVerifier:
    def _verify(approval_id: str, tool_name: str, params: dict[str, Any]) -> bool:
        if approval_id != "approval-1" or tool_name != SAVE_ITINERARY_TOOL_NAME:
            return False
        if expected_revision is not None and params.get("revision") != expected_revision:
            return False
        return True

    return _verify


def make_context(
    *,
    scopes: list[str] | None = None,
    approval_id: str | None = "approval-1",
    metadata: dict[str, Any] | None = None,
) -> ToolContext:
    return ToolContext(
        trip_id="trip-write-001",
        node="save_itinerary",
        caller="planner",
        scopes=scopes if scopes is not None else ["travel:read", "itinerary:write"],
        approval_id=approval_id,
        metadata=metadata or {},
    )


def make_gateway(
    output_root: Path,
    *,
    itinerary: Itinerary | None = None,
    evidence: list[Evidence] | None = None,
    handler: Any = None,
    expected_revision: int | None = None,
    audit_path: Path | None = None,
) -> ToolGateway:
    registry = ToolRegistry()
    if handler is not None:
        register_write_tool(
            registry,
            output_root,
            handler,
            itinerary=itinerary,
            evidence=evidence,
        )
    else:
        register_write_tool(
            registry,
            output_root,
            itinerary=itinerary,
            evidence=evidence,
        )
    return ToolGateway(
        registry,
        audit_logger=AuditLogger(audit_path) if audit_path is not None else AuditLogger(),
        approval_verifier=make_verifier(expected_revision=expected_revision),
        max_retries=0,
    )


def test_write_tool_spec_matches_design() -> None:
    spec = create_write_tool_spec()

    assert spec.name == "save-itinerary"
    assert spec.side_effect is SideEffectLevel.WRITE
    assert spec.effective_required_scope == "itinerary:write"
    assert spec.effective_requires_approval is True
    assert spec.required_scope == "itinerary:write"
    assert spec.requires_approval is True
    assert spec.timeout_seconds == 10.0
    assert spec.max_results == 6
    assert spec.max_retries == 0
    schema = spec.parameters_schema
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {
        "trip_id",
        "revision",
        "output_dir",
        "formats",
        "content_hash",
        "overwrite_policy",
    }
    assert schema["properties"]["overwrite_policy"]["enum"] == [
        "reject_if_exists",
        "replace_same_revision",
    ]


async def test_normal_write_through_gateway_writes_package_and_hashes(
    tmp_path: Path,
) -> None:
    output_root = tmp_path / "output"
    target = output_root / "trip-write-001"
    itinerary = make_itinerary()
    evidence = make_evidence()
    audit_path = tmp_path / "audit.jsonl"
    gateway = make_gateway(
        output_root,
        itinerary=itinerary,
        evidence=evidence,
        expected_revision=1,
        audit_path=audit_path,
    )
    params = make_params(itinerary, target)

    result = await gateway.execute(
        "save-itinerary",
        params.model_dump(mode="json"),
        make_context(),
    )

    assert result.success is True
    assert result.error is None
    assert result.idempotent_replay is False
    data: dict[str, Any] = result.data
    assert data["trip_id"] == itinerary.trip_id
    assert data["revision"] == 1
    assert data["output_dir"] == str(target.resolve())
    assert data["replaced"] is False
    assert data["content_hash"] == params.content_hash
    assert len(CORE_PACKAGE_FILES) == 8
    assert set(data["files"]) == set(CORE_PACKAGE_FILES)
    assert set(path.name for path in target.iterdir()) == set(CORE_PACKAGE_FILES)
    assert {"itinerary.html", "itinerary.ics"} <= set(data["files"])

    for name in data["files"]:
        content = (target / name).read_bytes()
        expected_hash = f"sha256:{hashlib.sha256(content).hexdigest()}"
        assert data["hashes"][name] == expected_hash
        if name != "manifest.json":
            manifest_entry = next(
                entry
                for entry in json.loads((target / "manifest.json").read_text("utf-8"))["files"]
                if entry["path"] == name
            )
            assert manifest_entry["sha256"] == expected_hash
            assert manifest_entry["size_bytes"] == len(content)
    assert b"\r\n" in (target / "itinerary.ics").read_bytes()

    manifest = json.loads((target / "manifest.json").read_text("utf-8"))
    assert manifest["content_hash"] == params.content_hash
    assert manifest["trip_id"] == itinerary.trip_id

    events = [event.event for event in gateway.audit.events]
    assert "approval" in events
    assert "execute" in events
    assert audit_path.exists()
    assert len(audit_path.read_text("utf-8").splitlines()) == len(gateway.audit.events)


async def test_gateway_blocks_missing_scope_and_missing_approval(tmp_path: Path) -> None:
    output_root = tmp_path / "output"
    target = output_root / "trip-write-001"
    itinerary = make_itinerary()
    gateway = make_gateway(output_root, itinerary=itinerary, evidence=make_evidence())
    params_payload = make_params(itinerary, target).model_dump(mode="json")

    no_scope = await gateway.execute(
        "save-itinerary",
        params_payload,
        make_context(scopes=["travel:read"]),
    )
    assert no_scope.success is False
    assert no_scope.error is not None
    assert no_scope.error.code == "scope_denied"
    assert not target.exists()

    no_approval = await gateway.execute(
        "save-itinerary",
        params_payload,
        make_context(approval_id=None),
    )
    assert no_approval.success is False
    assert no_approval.error is not None
    assert no_approval.error.code == "approval_required"
    assert not target.exists()

    wrong_approval = await gateway.execute(
        "save-itinerary",
        params_payload,
        make_context(approval_id="approval-other"),
    )
    assert wrong_approval.success is False
    assert wrong_approval.error is not None
    assert wrong_approval.error.code == "approval_required"
    assert not target.exists()
    assert gateway.audit.events[-1].event == "blocked"


def test_resolve_output_dir_supports_relative_and_absolute_paths_inside_root(
    tmp_path: Path,
) -> None:
    root = tmp_path / "output"
    root.mkdir()

    assert resolve_output_dir("trip-a", root) == (root / "trip-a").resolve()
    assert resolve_output_dir("output/trip-b", root) == (root / "trip-b").resolve()
    assert resolve_output_dir(str(root / "trip-c"), root) == (root / "trip-c").resolve()


async def test_path_traversal_and_outside_paths_are_rejected(tmp_path: Path) -> None:
    output_root = tmp_path / "output"
    output_root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (output_root / "link").symlink_to(outside)
    itinerary = make_itinerary()
    gateway = make_gateway(output_root, itinerary=itinerary, evidence=make_evidence())

    bad_dirs = [
        "../escape",
        "trip-write-001/../../escape",
        str(outside / "pkg"),
        "link/pkg",
        ".",
    ]
    for bad_dir in bad_dirs:
        params = make_params(itinerary, bad_dir)
        result = await gateway.execute(
            "save-itinerary",
            params.model_dump(mode="json"),
            make_context(),
        )
        assert result.success is False, bad_dir
        assert result.error is not None
        assert result.error.code == "invalid_output_dir", bad_dir

    assert not (tmp_path / "escape").exists()
    assert not (outside / "pkg").exists()
    assert list(output_root.iterdir()) == [output_root / "link"]


async def test_overwrite_policies_reject_or_replace_same_revision(tmp_path: Path) -> None:
    output_root = tmp_path / "output"
    target = output_root / "trip-write-001"
    itinerary = make_itinerary()
    evidence = make_evidence()

    first_gateway = make_gateway(output_root, itinerary=itinerary, evidence=evidence)
    first = await first_gateway.execute(
        "save-itinerary",
        make_params(itinerary, target).model_dump(mode="json"),
        make_context(),
    )
    assert first.success is True
    original_markdown = (target / "itinerary.md").read_text("utf-8")

    # A fresh gateway/store ensures the second call actually executes the handler.
    reject_gateway = make_gateway(output_root, itinerary=itinerary, evidence=evidence)
    rejected = await reject_gateway.execute(
        "save-itinerary",
        make_params(
            itinerary,
            target,
            overwrite_policy=OverwritePolicy.REJECT_IF_EXISTS,
        ).model_dump(mode="json"),
        make_context(),
    )
    assert rejected.success is False
    assert rejected.error is not None
    assert rejected.error.code == "output_exists"
    assert (target / "itinerary.md").read_text("utf-8") == original_markdown

    replacement = make_itinerary(title="杭州 2 日行程（替换版）")
    replace_gateway = make_gateway(output_root, itinerary=replacement, evidence=evidence)
    replaced = await replace_gateway.execute(
        "save-itinerary",
        make_params(
            replacement,
            target,
            overwrite_policy=OverwritePolicy.REPLACE_SAME_REVISION,
        ).model_dump(mode="json"),
        make_context(),
    )
    assert replaced.success is True
    assert replaced.data["replaced"] is True
    assert "替换版" in (target / "itinerary.md").read_text("utf-8")
    manifest = json.loads((target / "manifest.json").read_text("utf-8"))
    assert manifest["trip_id"] == itinerary.trip_id
    assert manifest["revision"] == 1

    newer = make_itinerary(revision=2)
    revision_gateway = make_gateway(output_root, itinerary=newer, evidence=evidence)
    revision_conflict = await revision_gateway.execute(
        "save-itinerary",
        make_params(
            newer,
            target,
            overwrite_policy=OverwritePolicy.REPLACE_SAME_REVISION,
        ).model_dump(mode="json"),
        make_context(),
    )
    assert revision_conflict.success is False
    assert revision_conflict.error is not None
    assert revision_conflict.error.code == "overwrite_conflict"
    assert revision_conflict.error.details["reason"] == "revision_mismatch"
    assert json.loads((target / "manifest.json").read_text("utf-8"))["revision"] == 1

    unknown_dir = output_root / "unknown"
    unknown_dir.mkdir()
    (unknown_dir / "note.txt").write_text("user data", encoding="utf-8")
    unknown_gateway = make_gateway(output_root, itinerary=itinerary, evidence=evidence)
    unknown = await unknown_gateway.execute(
        "save-itinerary",
        make_params(
            itinerary,
            unknown_dir,
            overwrite_policy=OverwritePolicy.REPLACE_SAME_REVISION,
        ).model_dump(mode="json"),
        make_context(),
    )
    assert unknown.success is False
    assert unknown.error is not None
    assert unknown.error.code == "overwrite_conflict"
    assert unknown.error.details["reason"] == "missing_manifest"
    assert (unknown_dir / "note.txt").read_text("utf-8") == "user data"


async def test_content_hash_revision_and_trip_mismatch_are_rejected(tmp_path: Path) -> None:
    output_root = tmp_path / "output"
    target = output_root / "trip-write-001"
    itinerary = make_itinerary()
    gateway = make_gateway(output_root, itinerary=itinerary, evidence=make_evidence())

    bad_hash = await gateway.execute(
        "save-itinerary",
        make_params(itinerary, target, content_hash="sha256:" + "0" * 64).model_dump(
            mode="json"
        ),
        make_context(),
    )
    assert bad_hash.success is False
    assert bad_hash.error is not None
    assert bad_hash.error.code == "content_hash_mismatch"
    assert not target.exists()

    bad_revision = await gateway.execute(
        "save-itinerary",
        make_params(itinerary, target, revision=2).model_dump(mode="json"),
        make_context(),
    )
    assert bad_revision.success is False
    assert bad_revision.error is not None
    assert bad_revision.error.code == "revision_mismatch"
    assert not target.exists()

    bad_trip = await gateway.execute(
        "save-itinerary",
        make_params(itinerary, target, trip_id="trip-other").model_dump(mode="json"),
        make_context(),
    )
    assert bad_trip.success is False
    assert bad_trip.error is not None
    assert bad_trip.error.code == "trip_id_mismatch"
    assert not target.exists()

    bad_format = await gateway.execute(
        "save-itinerary",
        make_params(itinerary, target, formats=["pdf"]).model_dump(mode="json"),
        make_context(),
    )
    assert bad_format.success is False
    assert bad_format.error is not None
    assert bad_format.error.code == "invalid_formats"
    assert not target.exists()


async def test_atomic_write_failure_leaves_no_partial_package(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output_root = tmp_path / "output"
    target = output_root / "trip-write-001"
    itinerary = make_itinerary()
    gateway = make_gateway(output_root, itinerary=itinerary, evidence=make_evidence())

    real_write = write_module._write_staged_file
    calls = {"count": 0}

    def failing_write(directory: Path, name: str, content: str) -> None:
        calls["count"] += 1
        if calls["count"] == 2:
            raise OSError("simulated disk full")
        real_write(directory, name, content)

    monkeypatch.setattr(write_module, "_write_staged_file", failing_write)

    result = await gateway.execute(
        "save-itinerary",
        make_params(itinerary, target).model_dump(mode="json"),
        make_context(),
    )

    assert result.success is False
    assert result.error is not None
    assert result.error.code == "write_failed"
    assert not target.exists()
    assert not any(path.name.startswith(".") for path in output_root.iterdir())


async def test_atomic_replace_failure_preserves_previous_package(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output_root = tmp_path / "output"
    target = output_root / "trip-write-001"
    itinerary = make_itinerary()
    evidence = make_evidence()
    first_gateway = make_gateway(output_root, itinerary=itinerary, evidence=evidence)
    first = await first_gateway.execute(
        "save-itinerary",
        make_params(itinerary, target).model_dump(mode="json"),
        make_context(),
    )
    assert first.success is True
    original_files = {
        path.name: path.read_bytes() for path in target.iterdir() if path.is_file()
    }

    replacement = make_itinerary(title="不会生效的替换")
    second_gateway = make_gateway(output_root, itinerary=replacement, evidence=evidence)
    real_replace = os.replace
    replace_calls = {"count": 0}

    def flaky_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        replace_calls["count"] += 1
        if replace_calls["count"] == 2:
            raise OSError("simulated swap failure")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", flaky_replace)

    result = await second_gateway.execute(
        "save-itinerary",
        make_params(
            replacement,
            target,
            overwrite_policy=OverwritePolicy.REPLACE_SAME_REVISION,
        ).model_dump(mode="json"),
        make_context(),
    )

    assert result.success is False
    assert result.error is not None
    assert result.error.code == "write_failed"
    assert {
        path.name: path.read_bytes() for path in target.iterdir() if path.is_file()
    } == original_files
    assert not any(path.name.startswith(".") for path in output_root.iterdir())


async def test_idempotent_replay_skips_handler_and_returns_first_result(tmp_path: Path) -> None:
    output_root = tmp_path / "output"
    target = output_root / "trip-write-001"
    itinerary = make_itinerary()
    gateway = make_gateway(output_root, itinerary=itinerary, evidence=make_evidence())
    params_payload = make_params(itinerary, target).model_dump(mode="json")
    context = make_context()

    first = await gateway.execute("save-itinerary", params_payload, context)
    assert first.success is True
    assert first.idempotent_replay is False
    first_data: dict[str, Any] = first.data

    # If the handler runs again it would overwrite this tampered file.
    (target / "itinerary.md").write_text("tampered", encoding="utf-8")

    second = await gateway.execute("save-itinerary", params_payload, context)
    assert second.success is True
    assert second.idempotent_replay is True
    assert second.data == first_data
    assert second.attempts == 0
    assert (target / "itinerary.md").read_text("utf-8") == "tampered"
    assert gateway.audit.events[-1].event == "idempotent_replay"


async def test_documents_can_be_supplied_through_tool_context_metadata(
    tmp_path: Path,
) -> None:
    output_root = tmp_path / "output"
    target = output_root / "trip-write-001"
    itinerary = make_itinerary()
    evidence = make_evidence()
    handler = create_write_itinerary_handler(output_root=output_root)
    gateway = make_gateway(output_root, handler=handler)
    params_payload = make_params(itinerary, target).model_dump(mode="json")

    missing = await gateway.execute(
        "save-itinerary",
        params_payload,
        make_context(),
    )
    assert missing.success is False
    assert missing.error is not None
    assert missing.error.code == "missing_itinerary"

    result = await gateway.execute(
        "save-itinerary",
        params_payload,
        make_context(
            metadata={
                "itinerary": itinerary.model_dump(mode="json"),
                "evidence": [item.model_dump(mode="json") for item in evidence],
            }
        ),
    )
    assert result.success is True
    assert set(result.data["files"]) == set(CORE_PACKAGE_FILES)
    assert (target / "itinerary.md").exists()


async def test_handler_uses_settings_output_root(tmp_path: Path) -> None:
    output_root = tmp_path / "configured-output"
    target = output_root / "trip-write-001"
    itinerary = make_itinerary()
    handler = create_write_itinerary_handler(
        settings=Settings(output_dir=str(output_root)),
        itinerary=itinerary,
        evidence=make_evidence(),
    )
    gateway = make_gateway(output_root, handler=handler)

    result = await gateway.execute(
        "save-itinerary",
        make_params(itinerary, "trip-write-001").model_dump(mode="json"),
        make_context(),
    )

    assert result.success is True
    assert result.data["output_dir"] == str(target.resolve())
    assert set(path.name for path in target.iterdir()) == set(CORE_PACKAGE_FILES)
