"""Deterministic compiler: LLM labels → stages + moves that obey policy."""

from __future__ import annotations

import re
from typing import Any

from app.workflow_intent import policy

_CITIZEN_ACTIONS = ("send back to citizen", "return to citizen")


def move_from(move: dict[str, Any]) -> str:
    return str(move.get("from") or move.get("from_key") or "")


def move_to(move: dict[str, Any]) -> str:
    return str(move.get("to") or move.get("to_key") or "")


def move_action(move: dict[str, Any]) -> str:
    return str(move.get("actionLabel") or move.get("action_label") or "").strip()


def slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", (name or "").lower()).strip("_")
    return s or "stage"


def role_token(name: str) -> str:
    s = (name or "").lower()
    s = re.sub(r"\(.*?\)", " ", s)
    s = re.sub(
        r"\b(after|before|review|field report|document scrutiny|"
        r"approving authority|verification|examination|correction|"
        r"send back)\b",
        " ",
        s,
    )
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())


def is_send_back_action(action: str) -> bool:
    a = (action or "").lower()
    return "send back" in a or "return to" in a or "returned to" in a


def is_citizen_send_back(action: str) -> bool:
    a = (action or "").lower()
    return any(p in a for p in _CITIZEN_ACTIONS)


def is_approve(action: str) -> bool:
    a = (action or "").lower()
    return "approve" in a and "not" not in a


def is_reject(action: str) -> bool:
    return "reject" in (action or "").lower()


def classify_action(action: str) -> str:
    if is_citizen_send_back(action):
        return "send_back_citizen"
    if is_send_back_action(action):
        return "send_back_officer"
    if is_approve(action):
        return "approve"
    if is_reject(action):
        return "reject"
    return "forward"


def is_terminal_stage(stage: dict[str, Any]) -> bool:
    key = str(stage.get("key") or "").lower()
    name = str(stage.get("stepName") or stage.get("step_name") or "").lower()
    kind = str(stage.get("kind") or "")
    if stage.get("isFinal") or stage.get("is_final"):
        return True
    if kind in ("terminal", "citizen_return"):
        return True
    return any(
        part in key or part in name
        for part in ("approved", "rejected", "citizen_return", "returned to citizen")
    )


def is_citizen_return_stage(stage: dict[str, Any]) -> bool:
    key = str(stage.get("key") or "").lower()
    name = str(stage.get("stepName") or stage.get("step_name") or "").lower()
    return (
        key == "citizen_return"
        or "returned to citizen" in name
        or stage.get("kind") == "citizen_return"
    )


def is_resubmit_noise(stage: dict[str, Any]) -> bool:
    key = str(stage.get("key") or "").lower()
    name = str(stage.get("stepName") or stage.get("step_name") or "").lower()
    return any(
        p in key or p in name
        for p in ("resubmit", "after citizen", "restart", "after_resubmit")
    )


def stage_role_token(stage: dict[str, Any], moves: list[dict[str, Any]]) -> str:
    key = str(stage.get("key") or "")
    for move in moves:
        if move_from(move) == key and move.get("roleLabel"):
            token = role_token(str(move.get("roleLabel")))
            if token:
                return token
    return role_token(str(stage.get("stepName") or stage.get("step_name") or ""))


def outgoing_actions(key: str, moves: list[dict[str, Any]]) -> frozenset[str]:
    return frozenset(
        move_action(m).lower()
        for m in moves
        if move_from(m) == key and move_action(m)
    )


def target_role_from_send_back(action: str) -> str:
    a = (action or "").strip()
    m = re.search(r"(?:send back|return(?:ed)? to)\s+(?:the\s+)?(.+)$", a, re.I)
    if not m:
        return ""
    target = m.group(1).strip(" .")
    target = re.sub(r"^(for\s+)?clarification$", "", target, flags=re.I).strip()
    if "citizen" in target.lower():
        return "citizen"
    return role_token(target)


def unique_key(base: str, stages: list[dict[str, Any]]) -> str:
    used = {str(s.get("key")) for s in stages}
    key = f"{base}_return"
    n = 2
    while key in used:
        key = f"{base}_return_{n}"
        n += 1
    return key


def _ensure_stage(
    stages: list[dict[str, Any]],
    key: str,
    name: str,
    *,
    is_final: bool = False,
    kind: str = "officer",
) -> dict[str, Any]:
    for stage in stages:
        if str(stage.get("key")) == key:
            if is_final:
                stage["isFinal"] = True
                stage["is_final"] = True
            if kind and not stage.get("kind"):
                stage["kind"] = kind
            return stage
    stage = {
        "key": key,
        "stepName": name,
        "slaWorkingDays": None,
        "phaseLabel": None,
        "officerStatusLabel": None,
        "citizenStatusLabel": None,
        "isInitial": False,
        "isFinal": is_final,
        "kind": kind,
    }
    stages.append(stage)
    return stage


def _dedupe_keys(stages: list[dict[str, Any]]) -> None:
    used: set[str] = set()
    for stage in stages:
        key = str(stage.get("key") or slug(str(stage.get("stepName") or "stage")))
        base = key
        n = 2
        while key in used:
            key = f"{base}_{n}"
            n += 1
        used.add(key)
        stage["key"] = key


def _ensure_terminals(
    stages: list[dict[str, Any]],
    moves: list[dict[str, Any]],
    source_text: str,
) -> None:
    keys = {str(s.get("key")) for s in stages}
    for move in moves:
        action = move_action(move)
        kind = classify_action(action)
        to_key = move_to(move)
        if kind == "approve" and policy.ENSURE_APPROVE_TERMINAL:
            if to_key not in keys:
                _ensure_stage(
                    stages,
                    "approved",
                    "Approved / Certificate Issued",
                    is_final=True,
                    kind="terminal",
                )
                move["to"] = "approved"
                keys.add("approved")
            if "certificate" in (source_text or "").lower():
                move["sideEffect"] = move.get("sideEffect") or "generate_certificate"
        elif kind == "reject" and policy.ENSURE_REJECT_TERMINAL:
            if to_key not in keys:
                _ensure_stage(
                    stages, "rejected", "Rejected", is_final=True, kind="terminal"
                )
                move["to"] = "rejected"
                keys.add("rejected")
        elif kind == "send_back_citizen" and policy.ENSURE_CITIZEN_RETURN_TERMINAL:
            if to_key not in keys or to_key not in {
                str(s.get("key")) for s in stages if is_citizen_return_stage(s)
            }:
                _ensure_stage(
                    stages,
                    "citizen_return",
                    "Returned to Citizen",
                    is_final=True,
                    kind="citizen_return",
                )
                move["to"] = "citizen_return"
                keys.add("citizen_return")
            for stage in stages:
                if is_citizen_return_stage(stage):
                    stage["isFinal"] = True
                    stage["is_final"] = True
                    stage["kind"] = "citizen_return"


def _citizen_allowed_keys(
    stages: list[dict[str, Any]],
    moves: list[dict[str, Any]],
    policies: dict[str, Any],
) -> set[str]:
    named = [
        str(k)
        for k in (policies.get("sendBackToCitizenOnlyFor") or [])
        if k
    ]
    if named:
        keys = {str(s.get("key")) for s in stages}
        return {k for k in named if k in keys}
    blocked = {str(k) for k in (policies.get("noSendBackToCitizenOn") or [])}
    allowed: set[str] = set()
    for stage in stages:
        if is_terminal_stage(stage):
            continue
        key = str(stage.get("key") or "")
        if key in blocked:
            continue
        token = stage_role_token(stage, moves)
        blob = f"{key} {token} {stage.get('stepName') or ''}".lower()
        if any(
            t == token or t in token.split() or t in blob
            for t in policy.DEFAULT_CITIZEN_SEND_BACK_ROLE_TOKENS
        ):
            allowed.add(key)
    return allowed


def _apply_citizen_policy(
    stages: list[dict[str, Any]],
    moves: list[dict[str, Any]],
    policies: dict[str, Any],
) -> list[dict[str, Any]]:
    if not policy.CITIZEN_RETURN_IS_TERMINAL:
        return moves
    citizen_moves = [m for m in moves if classify_action(move_action(m)) == "send_back_citizen"]
    if not citizen_moves:
        return moves
    _ensure_stage(
        stages,
        "citizen_return",
        "Returned to Citizen",
        is_final=True,
        kind="citizen_return",
    )
    allowed = _citizen_allowed_keys(stages, moves, policies)
    if not allowed:
        # Fall back to whoever already has the action (SOP named a desk).
        allowed = {move_from(m) for m in citizen_moves if move_from(m)}
    cleaned: list[dict[str, Any]] = []
    seen_citizen_from: set[str] = set()
    for move in moves:
        if classify_action(move_action(move)) != "send_back_citizen":
            cleaned.append(move)
            continue
        frm = move_from(move)
        if frm not in allowed:
            continue
        if frm in seen_citizen_from:
            continue
        seen_citizen_from.add(frm)
        move["to"] = "citizen_return"
        move["to_key"] = "citizen_return"
        cleaned.append(move)
    for key in allowed:
        if key in seen_citizen_from:
            continue
        template = next((m for m in citizen_moves), None)
        if not template:
            continue
        role = next(
            (
                str(m.get("roleLabel") or "")
                for m in moves
                if move_from(m) == key and m.get("roleLabel")
            ),
            None,
        )
        cleaned.append(
            {
                **{k: v for k, v in template.items() if k not in ("from", "from_key", "to", "to_key")},
                "from": key,
                "from_key": key,
                "to": "citizen_return",
                "to_key": "citizen_return",
                "roleLabel": role or template.get("roleLabel"),
                "actionLabel": template.get("actionLabel") or "Send Back to Citizen",
            }
        )
        seen_citizen_from.add(key)
    policies["sendBackToCitizenOnlyFor"] = sorted(allowed)
    policies["noSendBackToCitizenOn"] = sorted(
        {
            str(s.get("key"))
            for s in stages
            if not is_terminal_stage(s) and str(s.get("key")) not in allowed
        }
    )
    return cleaned


def _strip_citizen_outgoing(
    stages: list[dict[str, Any]], moves: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    citizen_keys = {
        str(s.get("key")) for s in stages if is_citizen_return_stage(s)
    }
    citizen_keys.add("citizen_return")
    return [m for m in moves if move_from(m) not in citizen_keys]


def _split_mixed_role_jobs(
    stages: list[dict[str, Any]], moves: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    extra_stages: list[dict[str, Any]] = []
    for stage in list(stages):
        if is_terminal_stage(stage):
            continue
        key = str(stage.get("key") or "")
        actions = outgoing_actions(key, moves)
        has_forward_field = any(
            "field verification" in a and "send back" not in a for a in actions
        )
        has_back_to_field = any("send back" in a and "field" in a for a in actions)
        if not (has_forward_field and has_back_to_field):
            continue
        new_key = f"{key}_after_field"
        if any(s.get("key") == new_key for s in stages + extra_stages):
            continue
        name = str(stage.get("stepName") or stage.get("step_name") or "Officer")
        extra_stages.append(
            {
                **stage,
                "key": new_key,
                "stepName": f"{name} – Field Report Review",
                "isInitial": False,
                "is_initial": False,
                "kind": "officer",
            }
        )
        if " – " not in name and "field report" not in name.lower():
            stage["stepName"] = f"{name} – Document Review"
        recommend_clones: list[dict[str, Any]] = []
        for move in list(moves):
            action = move_action(move).lower()
            if move_from(move) == key and "send back" in action and "field" in action:
                move["from"] = new_key
                move["from_key"] = new_key
            if (
                move_to(move) == key
                and "submit" in action
                and "verification" in action
            ):
                move["to"] = new_key
                move["to_key"] = new_key
            if move_from(move) == key and "recommend" in action:
                clone = dict(move)
                clone["from"] = new_key
                clone["from_key"] = new_key
                recommend_clones.append(clone)
        moves.extend(recommend_clones)
    stages.extend(extra_stages)
    return stages, moves


def _role_tokens_match(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    return a in b or b in a


def _stages_for_role(
    stages: list[dict[str, Any]],
    moves: list[dict[str, Any]],
    role: str,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for stage in stages:
        if is_terminal_stage(stage):
            continue
        token = stage_role_token(stage, moves)
        if _role_tokens_match(token, role):
            out.append(stage)
    return out


def _merge_duplicate_role_stages(
    stages: list[dict[str, Any]], moves: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Collapse two stages for the same role when their outgoing action sets match."""
    if policy.SAME_ROLE_DIFFERENT_ACTIONS != "new_card":
        return stages, moves
    by_role: dict[str, list[dict[str, Any]]] = {}
    for stage in stages:
        if is_terminal_stage(stage):
            continue
        if str(stage.get("kind") or "") == "send_back_clone":
            continue
        key = str(stage.get("key") or "")
        if key.endswith("_return") or "_return_" in key:
            continue
        role = stage_role_token(stage, moves)
        if not role:
            continue
        by_role.setdefault(role, []).append(stage)

    drop_keys: set[str] = set()
    for group in by_role.values():
        if len(group) < 2:
            continue
        keep = min(group, key=lambda s: str(s.get("key") or ""))
        keep_key = str(keep.get("key"))
        keep_actions = outgoing_actions(keep_key, moves)
        for stage in group:
            sk = str(stage.get("key"))
            if sk == keep_key:
                continue
            if outgoing_actions(sk, moves) == keep_actions:
                drop_keys.add(sk)
                for move in moves:
                    if move_from(move) == sk:
                        move["from"] = keep_key
                        move["from_key"] = keep_key
                    if move_to(move) == sk:
                        move["to"] = keep_key
                        move["to_key"] = keep_key

    if not drop_keys:
        return stages, moves
    stages = [s for s in stages if str(s.get("key")) not in drop_keys]
    return stages, moves


def _officer_send_back_target(
    stages: list[dict[str, Any]],
    moves: list[dict[str, Any]],
    move: dict[str, Any],
    template: dict[str, Any],
    template_key: str,
) -> tuple[str, bool]:
    """Return (target_stage_key, should_clone).

    should_clone True only for legacy ``new_card`` mode or when a distinct
    revisit desk already exists and the move explicitly targets the template
    while policy requires materializing another clone (legacy).
    """
    if policy.OFFICER_SEND_BACK_MODE == "new_card":
        return template_key, True

    role = stage_role_token(template, moves)
    explicit_to = move_to(move)
    keys = {str(s.get("key")) for s in stages}
    template_actions = outgoing_actions(template_key, moves)

    if explicit_to in keys and explicit_to != template_key:
        alt = next((s for s in stages if str(s.get("key")) == explicit_to), None)
        if alt and not is_terminal_stage(alt):
            alt_role = stage_role_token(alt, moves)
            if _role_tokens_match(alt_role, role):
                alt_actions = outgoing_actions(explicit_to, moves)
                if alt_actions and alt_actions != template_actions:
                    return explicit_to, False
                if alt_actions == template_actions:
                    return explicit_to, False

    distinct: list[tuple[str, frozenset[str]]] = []
    for stage in _stages_for_role(stages, moves, role):
        sk = str(stage.get("key"))
        if sk == template_key:
            continue
        acts = outgoing_actions(sk, moves)
        if acts and acts != template_actions:
            distinct.append((sk, acts))

    if distinct:
        # Send-backs name the role, not a specific revisit desk — land on canonical card.
        return template_key, False

    return template_key, False


def _find_template_stage(
    stages: list[dict[str, Any]],
    moves: list[dict[str, Any]],
    role: str,
    fallback_key: str | None = None,
) -> dict[str, Any] | None:
    if fallback_key:
        for stage in stages:
            if str(stage.get("key")) == fallback_key and not is_terminal_stage(stage):
                return stage
    originals = [
        s
        for s in stages
        if not is_terminal_stage(s)
        and not str(s.get("key") or "").endswith("_return")
        and "_return_" not in str(s.get("key") or "")
    ]
    for stage in originals:
        token = stage_role_token(stage, moves)
        if token == role or (role and token and (role in token or token in role)):
            return stage
    for stage in stages:
        if is_terminal_stage(stage):
            continue
        token = stage_role_token(stage, moves)
        if token == role or (role and token and (role in token or token in role)):
            return stage
    return None


def _unroll_send_backs(
    stages: list[dict[str, Any]], moves: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    extra_moves: list[dict[str, Any]] = []
    for move in list(moves):
        action = move_action(move)
        if classify_action(action) != "send_back_officer":
            continue
        frm = move_from(move)
        to = move_to(move)
        target_role = target_role_from_send_back(action)
        template_key = to
        if not target_role and "clarification" in action.lower():
            previous = [
                move_from(m)
                for m in moves
                if move_to(m) == frm and classify_action(move_action(m)) == "forward"
            ]
            template_key = previous[0] if previous else to
            target_role = role_token(template_key)
        if target_role == "citizen":
            continue
        template = _find_template_stage(stages, moves, target_role, template_key)
        if not template:
            continue
        template_key = str(template.get("key"))
        already_clone = (
            template.get("kind") == "send_back_clone"
            or template_key.endswith("_return")
            or "_return_" in template_key
        )
        if already_clone and to == template_key:
            continue

        target_key, should_clone = _officer_send_back_target(
            stages, moves, move, template, template_key
        )
        if not should_clone:
            move["to"] = target_key
            move["to_key"] = target_key
            continue

        new_key = unique_key(template_key, stages)
        name = str(template.get("stepName") or template.get("step_name") or "Officer")
        base_name = re.sub(
            r"\s*\(after send back(?: from [^)]+)?\)\s*$", "", name, flags=re.I
        )
        from_stage = next(
            (s for s in stages if str(s.get("key")) == frm), None
        )
        from_label = str(
            (from_stage or {}).get("stepName")
            or (from_stage or {}).get("step_name")
            or frm
        )
        from_label = re.sub(
            r"\s*\(after send back(?: from [^)]+)?\)\s*$",
            "",
            from_label,
            flags=re.I,
        )
        clone_name = f"{base_name} (after send back from {from_label})"
        stages.append(
            {
                **{
                    k: v
                    for k, v in template.items()
                    if k
                    not in (
                        "key",
                        "stepName",
                        "isInitial",
                        "is_initial",
                        "kind",
                        "originKey",
                    )
                },
                "key": new_key,
                "stepName": clone_name,
                "isInitial": False,
                "is_initial": False,
                "isFinal": False,
                "is_final": False,
                "kind": "send_back_clone",
                "originKey": template_key,
            }
        )
        move["to"] = new_key
        move["to_key"] = new_key
        for out in list(moves):
            if move_from(out) != template_key:
                continue
            if classify_action(move_action(out)) == "send_back_officer":
                continue
            if move_to(out) == frm:
                continue
            extra_moves.append(
                {
                    **out,
                    "from": new_key,
                    "from_key": new_key,
                }
            )
    moves.extend(extra_moves)
    return stages, moves


def _drop_noise_and_orphans(
    stages: list[dict[str, Any]], moves: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    stages = [s for s in stages if not is_resubmit_noise(s)]
    keys = {str(s.get("key")) for s in stages}
    moves = [
        m
        for m in moves
        if move_from(m) in keys and (not move_to(m) or move_to(m) in keys)
    ]
    incoming: set[str] = {move_to(m) for m in moves if move_to(m)}
    outgoing: set[str] = {move_from(m) for m in moves if move_from(m)}
    kept: list[dict[str, Any]] = []
    for stage in stages:
        key = str(stage.get("key") or "")
        initial = bool(stage.get("isInitial") or stage.get("is_initial"))
        if initial or key in incoming or key in outgoing:
            kept.append(stage)
            continue
        if is_terminal_stage(stage) and key in incoming:
            kept.append(stage)
    kept_keys = {str(s.get("key")) for s in kept}
    moves = [
        m for m in moves if move_from(m) in kept_keys and move_to(m) in kept_keys
    ]
    return kept, moves


def _tag_kinds(stages: list[dict[str, Any]]) -> None:
    for stage in stages:
        if is_citizen_return_stage(stage):
            stage["kind"] = "citizen_return"
            stage["isFinal"] = True
            continue
        key = str(stage.get("key") or "").lower()
        name = str(stage.get("stepName") or "").lower()
        if key in ("approved", "rejected") or "approved" in name or "rejected" in name:
            if stage.get("isFinal") or stage.get("is_final"):
                stage["kind"] = stage.get("kind") or "terminal"
        elif (
            stage.get("kind") != "send_back_clone"
            and (key.endswith("_return") or "_return_" in key)
        ):
            stage["kind"] = "send_back_clone"
        elif not stage.get("kind"):
            stage["kind"] = "officer"


def _mark_initial(stages: list[dict[str, Any]]) -> None:
    if any(s.get("isInitial") or s.get("is_initial") for s in stages):
        return
    for stage in stages:
        if not is_terminal_stage(stage) and stage.get("kind") != "send_back_clone":
            stage["isInitial"] = True
            return


def _ensure_unique_step_names(stages: list[dict[str, Any]]) -> None:
    """Workflow API rejects two cards with the same StepName."""
    used: set[str] = set()
    for stage in stages:
        raw = str(stage.get("stepName") or stage.get("step_name") or "Untitled").strip()
        name = raw or "Untitled"
        n = 2
        while name.lower() in used:
            name = f"{raw} ({n})"
            n += 1
        used.add(name.lower())
        stage["stepName"] = name


def compile_intent(
    data: dict[str, Any], source_text: str = ""
) -> dict[str, Any]:
    stages = [dict(s) for s in (data.get("stages") or [])]
    moves = [dict(m) for m in (data.get("moves") or [])]
    policies = dict(data.get("policies") or {})
    questions = list(data.get("questions") or [])

    _dedupe_keys(stages)
    _ensure_terminals(stages, moves, source_text)
    stages, moves = _split_mixed_role_jobs(stages, moves)
    stages, moves = _merge_duplicate_role_stages(stages, moves)
    moves = _apply_citizen_policy(stages, moves, policies)
    stages, moves = _unroll_send_backs(stages, moves)
    moves = _strip_citizen_outgoing(stages, moves)
    stages, moves = _drop_noise_and_orphans(stages, moves)
    _tag_kinds(stages)
    _mark_initial(stages)
    _ensure_unique_step_names(stages)

    policies["onCitizenResubmit"] = policy.ON_CITIZEN_RESUBMIT
    questions = [
        q
        for q in questions
        if not (isinstance(q, dict) and q.get("key") == "resubmit_route")
    ]

    return {
        "stages": stages,
        "moves": moves,
        "policies": policies,
        "questions": questions,
    }
