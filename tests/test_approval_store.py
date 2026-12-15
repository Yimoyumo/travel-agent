"""Tests for the persistent SQLite approval store."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from travel_agent.domain.enums import ApprovalStatus
from travel_agent.services.approval_store import ApprovalRecord, ApprovalStore
from travel_agent.services.idempotency import compute_params_hash


def _record(approval_id: str = "approval-store-1", trip_id: str = "trip-store-1") -> ApprovalRecord:
    return ApprovalRecord(
        approval_id=approval_id,
        trip_id=trip_id,
        thread_id=f"thread-{trip_id}",
        tool_name="save-itinerary",
        params_hash=compute_params_hash({"trip_id": trip_id, "revision": 1}),
        status=ApprovalStatus.PENDING,
    )


def test_create_get_update_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "approvals.sqlite"
    with ApprovalStore(path) as store:
        created = store.create(_record())
        assert created.status is ApprovalStatus.PENDING
        assert created.response is None
        assert store.get("missing") is None
        assert store.get("approval-store-1") is not None

        with pytest.raises(ValueError):
            store.create(_record())

        updated = store.update(
            "approval-store-1",
            status=ApprovalStatus.APPROVED,
            response={"decision": "approve", "granted_scopes": ["itinerary:write"]},
        )
        assert updated.status is ApprovalStatus.APPROVED
        assert updated.response == {
            "decision": "approve",
            "granted_scopes": ["itinerary:write"],
        }
        assert updated.updated_at >= created.updated_at
        assert store.is_approved("approval-store-1") is True
        assert len(store.list_for_trip("trip-store-1")) == 1

        with pytest.raises(KeyError):
            store.update("missing", status=ApprovalStatus.APPROVED)


def test_store_persists_across_reopen(tmp_path: Path) -> None:
    path = tmp_path / "approvals.sqlite"
    store_a = ApprovalStore(path)
    store_a.create(_record("approval-restart-1", "trip-restart-1"))
    store_a.update("approval-restart-1", status=ApprovalStatus.APPROVED)
    store_a.close()

    store_b = ApprovalStore(path)
    try:
        loaded = store_b.get("approval-restart-1")
        assert loaded is not None
        assert loaded.status is ApprovalStatus.APPROVED
        assert loaded.trip_id == "trip-restart-1"
        assert loaded.thread_id == "thread-trip-restart-1"
        assert loaded.tool_name == "save-itinerary"
        assert loaded.params_hash.startswith("sha256:")
    finally:
        store_b.close()


def test_cross_process_approval_store_read_and_update(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    store_path = tmp_path / "approvals.sqlite"
    child = tmp_path / "approval_writer.py"
    child.write_text(
        """
import json
import sys
from pathlib import Path

from travel_agent.domain.enums import ApprovalStatus
from travel_agent.services.approval_store import ApprovalRecord, ApprovalStore
from travel_agent.services.idempotency import compute_params_hash

path = Path(sys.argv[1])
params = {"trip_id": "trip-child-1", "revision": 1}
store = ApprovalStore(path)
store.create(
    ApprovalRecord(
        approval_id="approval-child-1",
        trip_id="trip-child-1",
        thread_id="thread-child-1",
        tool_name="save-itinerary",
        params_hash=compute_params_hash(params),
        status=ApprovalStatus.PENDING,
    )
)
store.update(
    "approval-child-1",
    status=ApprovalStatus.APPROVED,
    response={"decision": "approve", "granted_scopes": ["itinerary:write"]},
)
store.close()
print(json.dumps({"ok": True}))
""",
        encoding="utf-8",
    )
    env = dict(os.environ)
    existing = env.get("PYTHONPATH", "")
    parts = [str(root / "src")]
    if existing:
        parts.append(existing)
    env["PYTHONPATH"] = os.pathsep.join(parts)

    completed = subprocess.run(
        [sys.executable, str(child), str(store_path)],
        cwd=str(root),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr + completed.stdout

    with ApprovalStore(store_path) as store:
        loaded = store.get("approval-child-1")
        assert loaded is not None
        assert loaded.status is ApprovalStatus.APPROVED
        assert loaded.response == {
            "decision": "approve",
            "granted_scopes": ["itinerary:write"],
        }
        # The parent process can still mutate the same persisted approval.
        rejected = store.update(
            "approval-child-1",
            status=ApprovalStatus.REJECTED,
            response={"decision": "reject", "feedback": "changed"},
        )
        assert rejected.status is ApprovalStatus.REJECTED
        assert rejected.response == {"decision": "reject", "feedback": "changed"}

    # A third store instance sees the parent's update after the child exited.
    with ApprovalStore(store_path) as store:
        final = store.get("approval-child-1")
        assert final is not None
        assert final.status is ApprovalStatus.REJECTED
