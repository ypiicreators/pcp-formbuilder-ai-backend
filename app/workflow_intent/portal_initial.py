"""Reuse the portal's default initial status card instead of creating another."""

from __future__ import annotations

import re
from typing import Any

from app.workflow_intent.compiler import (
    classify_action,
    is_citizen_return_stage,
    is_terminal_stage,
    move_action,
    move_from,
    move_to,
    role_token,
    slug,
)
from app.workflow_intent import policy

_PORTAL = policy.PORTAL_INITIAL_KEY


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (name or "").lower()).strip()


def find_portal_initial_node(graph: Any) -> dict[str, Any] | None:
    nodes = []
    if graph is not None:
        if hasattr(graph, "nodes"):
            nodes = list(graph.nodes or [])
        elif isinstance(graph, dict):
            nodes = list(graph.get("nodes") or [])
    initials = []
    for n in nodes:
        if hasattr(n, "model_dump"):
            raw = n.model_dump(by_alias=True)
        elif hasattr(n, "dict"):
            raw = n.dict(by_alias=True)
        elif isinstance(n, dict):
            raw = n
        else:
            continue
        if raw.get("isInitial") or raw.get("is_initial"):
            initials.append(raw)
    if len(initials) == 1:
        return initials[0]
    return initials[0] if len(initials) > 1 else None


def parse_first_processing_officer(source_text: str) -> str | None:
    """First desk after citizen submit, e.g. 'assigned to the Dealing Assistant for …'."""
    if not source_text:
        return None
    text = (source_text or "").replace("*", "")
    patterns = (
        r"assigned to the\s+([^.\n]+?)\s+for\s+",
        r"is assigned to the\s+([^.\n]+?)\s+for\s+",
        r"which is assigned to the\s+([^.\n]+?)\s+for\s+",
    )
    for pattern in patterns:
        m = re.search(pattern, text, re.I)
        if not m:
            continue
        name = m.group(1).strip()
        if name and len(name) < 120:
            return name
    return None


def _stage_matches_officer_name(stage: dict[str, Any], officer_name: str) -> bool:
    name = str(stage.get("stepName") or stage.get("step_name") or "")
    if not name:
        return False
    if _norm(name) == _norm(officer_name):
        return True
    ot = role_token(officer_name)
    st = role_token(name)
    return bool(ot and st and (ot == st or ot in st or st in ot))


def _sla_near_officer(source_text: str, officer_name: str) -> int | None:
    if not source_text or not officer_name:
        return None
    idx = source_text.lower().find(officer_name.lower())
    window = source_text[max(0, idx - 30) : idx + 400] if idx >= 0 else source_text[:500]
    m = re.search(r"SLA:\s*(\d+)\s*working days", window, re.I)
    return int(m.group(1)) if m else None


def _officer_stage_keys(stages: list[dict[str, Any]]) -> set[str]:
    keys: set[str] = set()
    for stage in stages:
        if is_terminal_stage(stage) or is_citizen_return_stage(stage):
            continue
        key = str(stage.get("key") or "")
        if key:
            keys.add(key)
    return keys


def ensure_first_processing_officer(
    data: dict[str, Any],
    source_text: str,
) -> dict[str, Any]:
    """Ensure the first named processing desk exists and is not skipped on the graph."""
    officer_name = parse_first_processing_officer(source_text)
    if not officer_name:
        return data

    stages = [dict(s) for s in (data.get("stages") or [])]
    moves = [dict(m) for m in (data.get("moves") or [])]
    officer_keys = _officer_stage_keys(stages)

    entry_match = next(
        (s for s in stages if _stage_matches_officer_name(s, officer_name)),
        None,
    )

    if not entry_match:
        key = slug(officer_name)
        used = {str(s.get("key")) for s in stages}
        if key in used:
            key = f"{key}_desk"
        entry_match = {
            "key": key,
            "stepName": officer_name,
            "slaWorkingDays": _sla_near_officer(source_text, officer_name),
            "phaseLabel": None,
            "officerStatusLabel": None,
            "citizenStatusLabel": None,
            "isInitial": False,
            "isFinal": False,
            "kind": "officer",
        }
        insert_at = 0
        for i, stage in enumerate(stages):
            if not is_terminal_stage(stage) and not is_citizen_return_stage(stage):
                insert_at = i
                break
            insert_at = i + 1
        stages.insert(insert_at, entry_match)
        officer_keys.add(key)

        downstream = [
            move_to(m)
            for m in moves
            if move_from(m) not in officer_keys
            and move_from(m) != policy.PORTAL_INITIAL_KEY
            and move_to(m) in officer_keys
        ]
        if not downstream:
            downstream = [
                sk
                for sk in officer_keys
                if sk != entry_match["key"]
                and any(
                    move_from(m) == sk
                    for m in moves
                    if classify_action(move_action(m)) != "send_back_officer"
                )
            ]
        for to_key in downstream:
            if to_key == entry_match["key"]:
                continue
            to_stage = next(
                (s for s in stages if str(s.get("key")) == to_key), None
            )
            to_name = str(
                (to_stage or {}).get("stepName")
                or (to_stage or {}).get("step_name")
                or "Next officer"
            )
            if not any(
                move_from(m) == entry_match["key"] and move_to(m) == to_key
                for m in moves
            ):
                moves.append(
                    {
                        "from": str(entry_match["key"]),
                        "to": to_key,
                        "actionLabel": f"Forward to {to_name}",
                        "roleLabel": officer_name,
                    }
                )

    entry_key = str(entry_match.get("key"))
    for move in moves:
        if move_from(move) != policy.PORTAL_INITIAL_KEY:
            continue
        if move_to(move) != entry_key:
            move["to"] = entry_key
            move["to_key"] = entry_key

    return {**data, "stages": stages, "moves": moves}


def _entry_stage(
    stages: list[dict[str, Any]],
    moves: list[dict[str, Any]],
    source_text: str = "",
) -> dict[str, Any] | None:
    officer_name = parse_first_processing_officer(source_text)
    if officer_name:
        for stage in stages:
            if is_terminal_stage(stage) or is_citizen_return_stage(stage):
                continue
            if stage.get("kind") == "send_back_clone":
                continue
            if _stage_matches_officer_name(stage, officer_name):
                return stage

    officer_keys = _officer_stage_keys(stages)
    incoming: set[str] = set()
    for move in moves:
        frm = move_from(move)
        to = move_to(move)
        if frm == policy.PORTAL_INITIAL_KEY or frm not in officer_keys:
            continue
        if classify_action(move_action(move)) == "send_back_officer":
            continue
        if to in officer_keys:
            incoming.add(to)

    roots = [
        s
        for s in stages
        if not is_terminal_stage(s)
        and not is_citizen_return_stage(s)
        and s.get("kind") != "send_back_clone"
        and str(s.get("key") or "") in officer_keys
        and str(s.get("key") or "") not in incoming
    ]
    if len(roots) == 1:
        return roots[0]
    if roots:
        return roots[0]

    for stage in stages:
        if is_terminal_stage(stage) or is_citizen_return_stage(stage):
            continue
        if stage.get("kind") == "send_back_clone":
            continue
        return stage
    return None


def apply_portal_initial(
    data: dict[str, Any],
    graph: Any,
    source_text: str = "",
) -> tuple[dict[str, Any], int | None]:
    """Drop duplicate initial stages and wire moves from the canvas initial card."""
    node = find_portal_initial_node(graph)
    if not node:
        return data, None

    step_id = node.get("stepId") or node.get("step_id")
    if not isinstance(step_id, int) or step_id <= 0:
        return data, None

    portal_name = str(node.get("name") or "").strip()
    stages = [dict(s) for s in (data.get("stages") or [])]
    moves = [dict(m) for m in (data.get("moves") or [])]

    filtered: list[dict[str, Any]] = []
    portal_norm = _norm(portal_name) if portal_name else ""
    for stage in stages:
        stage["isInitial"] = False
        stage["is_initial"] = False
        name = str(stage.get("stepName") or stage.get("step_name") or "").strip()
        if portal_norm and _norm(name) == portal_norm:
            continue
        filtered.append(stage)

    stages = filtered

    entry = _entry_stage(stages, moves, source_text)
    if entry and not any(move_from(m) == _PORTAL for m in moves):
        entry_name = str(entry.get("stepName") or "Officer")
        entry_key = str(entry.get("key"))
        action_label = f"Forward to {entry_name}"
        moves.insert(
            0,
            {
                "from": _PORTAL,
                "to": entry_key,
                "actionLabel": action_label,
                "roleLabel": entry_name,
            },
        )
    elif entry and any(move_from(m) == _PORTAL for m in moves):
        entry_key = str(entry.get("key"))
        entry_name = str(entry.get("stepName") or "Officer")
        for move in moves:
            if move_from(move) != _PORTAL:
                continue
            move["to"] = entry_key
            move["to_key"] = entry_key
            move["roleLabel"] = entry_name

    out = {**data, "stages": stages, "moves": moves}
    return out, step_id