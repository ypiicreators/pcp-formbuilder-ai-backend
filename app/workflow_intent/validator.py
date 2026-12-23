"""Graph invariants. Errors block save; warnings do not."""

from __future__ import annotations

from typing import Any

from app.workflow_intent.compiler import (
    classify_action,
    is_citizen_return_stage,
    is_terminal_stage,
    move_action,
    move_from,
    move_to,
    stage_role_token,
)
from app.workflow_intent import policy


def validate_intent(
    data: dict[str, Any],
    source_text: str = "",
    portal_initial_step_id: int | None = None,
) -> list[dict[str, str]]:
    stages: list[dict[str, Any]] = list(data.get("stages") or [])
    moves: list[dict[str, Any]] = list(data.get("moves") or [])
    policies: dict[str, Any] = dict(data.get("policies") or {})
    issues: list[dict[str, str]] = []

    if not stages:
        issues.append(
            {
                "severity": "error",
                "code": "no_stages",
                "message": "No status cards were produced from that description.",
            }
        )
        return issues

    portal_key = policy.PORTAL_INITIAL_KEY
    keys = {str(s.get("key")) for s in stages}
    if portal_initial_step_id:
        keys.add(portal_key)

    initials = [s for s in stages if s.get("isInitial") or s.get("is_initial")]
    if portal_initial_step_id:
        if len(initials) != 0:
            issues.append(
                {
                    "severity": "error",
                    "code": "initial_count",
                    "message": "Officer status cards must not be marked initial when the canvas already has an initial card.",
                }
            )
    elif len(initials) != 1:
        issues.append(
            {
                "severity": "error",
                "code": "initial_count",
                "message": "The graph must have exactly one initial status card.",
            }
        )

    for move in moves:
        frm, to = move_from(move), move_to(move)
        if frm not in keys or to not in keys:
            issues.append(
                {
                    "severity": "error",
                    "code": "unknown_endpoint",
                    "message": f"Connection “{move_action(move) or frm}” points at an unknown card.",
                }
            )

    citizen_keys = {str(s.get("key")) for s in stages if is_citizen_return_stage(s)}
    for move in moves:
        if move_from(move) in citizen_keys:
            issues.append(
                {
                    "severity": "error",
                    "code": "citizen_outgoing",
                    "message": "Returned to Citizen cannot have outgoing connections. Resubmit restarts the live workflow.",
                }
            )
            break

    for stage in stages:
        if is_citizen_return_stage(stage) and not (
            stage.get("isFinal") or stage.get("is_final")
        ):
            issues.append(
                {
                    "severity": "error",
                    "code": "citizen_not_final",
                    "message": "Returned to Citizen must be a last step.",
                }
            )
            break

    allowed = {str(k) for k in (policies.get("sendBackToCitizenOnlyFor") or [])}
    for move in moves:
        if classify_action(move_action(move)) != "send_back_citizen":
            continue
        frm = move_from(move)
        if allowed and frm not in allowed:
            token = ""
            stage = next((s for s in stages if str(s.get("key")) == frm), None)
            if stage:
                token = stage_role_token(stage, moves)
            issues.append(
                {
                    "severity": "error",
                    "code": "citizen_send_back_role",
                    "message": (
                        f"Send Back to Citizen is not allowed from “{frm}”"
                        + (f" ({token})" if token else "")
                        + "."
                    ),
                }
            )

    if policy.OFFICER_SEND_BACK_MODE == "new_card":
        for move in moves:
            if classify_action(move_action(move)) != "send_back_officer":
                continue
            if move_from(move) == move_to(move):
                issues.append(
                    {
                        "severity": "error",
                        "code": "send_back_loop",
                        "message": f"“{move_action(move)}” loops onto the same card. Send-backs must land on a new card.",
                    }
                )
    else:
        for move in moves:
            if classify_action(move_action(move)) != "send_back_officer":
                continue
            if move_from(move) == move_to(move):
                issues.append(
                    {
                        "severity": "error",
                        "code": "send_back_self_loop",
                        "message": f"“{move_action(move)}” cannot start and end on the same status card.",
                    }
                )

    incoming = {move_to(m) for m in moves}
    outgoing = {move_from(m) for m in moves}
    for stage in stages:
        key = str(stage.get("key") or "")
        initial = bool(stage.get("isInitial") or stage.get("is_initial"))
        if initial or key in incoming or key in outgoing:
            continue
        issues.append(
            {
                "severity": "error",
                "code": "orphan_stage",
                "message": f"Status “{stage.get('stepName') or key}” is not connected to the process.",
            }
        )

    officer_non_final = [
        s
        for s in stages
        if not is_terminal_stage(s) and not (s.get("isFinal") or s.get("is_final"))
    ]
    for stage in officer_non_final:
        key = str(stage.get("key") or "")
        if key not in outgoing:
            issues.append(
                {
                    "severity": "warning",
                    "code": "no_outgoing",
                    "message": f"“{stage.get('stepName') or key}” has no outgoing actions.",
                }
            )

    text = (source_text or "").lower()
    if "approve" in text and not any(classify_action(move_action(m)) == "approve" for m in moves):
        issues.append(
            {
                "severity": "warning",
                "code": "missing_approve",
                "message": "The description mentions Approve, but no Approve connection was built.",
            }
        )

    return issues
