"""Idempotent approval replay helpers used when resuming an interrupted run."""

from __future__ import annotations

from typing import Any

from travel_agent.api.schemas import ResumeRequest
from travel_agent.domain.enums import ApprovalDecision, ApprovalStatus
from travel_agent.services.approval_store import ApprovalRecord


def approval_replay_payload(
    record: ApprovalRecord,
    decision: ApprovalDecision,
    request: ResumeRequest,
    approval_id: str,
) -> dict[str, Any] | None:
    """Return the resume payload when a prior identical decision was applied."""

    if record.status is ApprovalStatus.PENDING:
        return None
    response = record.response or {}
    if str(response.get("decision", "")) != decision.value:
        return None
    if decision is ApprovalDecision.APPROVE and record.status is ApprovalStatus.APPROVED:
        scopes = list(request.granted_scopes)
        existing_scopes = response.get("granted_scopes")
        if isinstance(existing_scopes, list) and existing_scopes:
            scopes = [str(scope) for scope in existing_scopes]
        if not scopes:
            scopes = ["itinerary:write"]
        if "itinerary:write" not in scopes:
            scopes.append("itinerary:write")
        return {
            "approval_id": approval_id,
            "decision": decision.value,
            "feedback": request.feedback,
            "granted_scopes": scopes,
        }
    if decision is ApprovalDecision.REJECT and record.status is ApprovalStatus.REJECTED:
        existing_feedback = str(response.get("feedback") or "").strip()
        if existing_feedback != (request.feedback or "").strip():
            return None
        return {
            "approval_id": approval_id,
            "decision": decision.value,
            "feedback": request.feedback,
            "granted_scopes": [],
        }
    if decision is ApprovalDecision.CANCEL and record.status is ApprovalStatus.CANCELLED:
        return {
            "approval_id": approval_id,
            "decision": decision.value,
            "feedback": request.feedback,
            "granted_scopes": [],
        }
    return None


__all__ = ["approval_replay_payload"]
