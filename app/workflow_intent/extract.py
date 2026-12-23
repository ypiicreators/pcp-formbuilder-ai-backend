"""Extract workflow intent JSON from a process description, then compile."""

from __future__ import annotations

import json
import logging
import re
import uuid
from typing import Any

from app.providers.base import LLMError
from app.core.llm_errors import user_message_for_llm_error
from app.workflow_intent import policy
from app.workflow_intent.compiler import compile_intent, slug
from app.workflow_intent.models import (
    IntentIssue,
    WorkflowIntent,
    WorkflowIntentExtractRequest,
    WorkflowIntentExtractResponse,
)
from app.workflow_intent.prompts import WORKFLOW_INTENT_SYSTEM_PROMPT
from app.workflow_intent.portal_initial import (
    apply_portal_initial,
    ensure_first_processing_officer,
    find_portal_initial_node,
    parse_first_processing_officer,
)
from app.workflow_intent.validator import validate_intent

logger = logging.getLogger(__name__)

_FENCE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)
_BOLD = re.compile(r"\*\*([^*]+)\*\*")


def looks_like_sop(text: str) -> bool:
    t = (text or "").strip()
    if len(t) < 280:
        return False
    if re.match(r"^(add|update|remove|delete|change|rename|set)\b", t, re.I) and len(t) < 520:
        return False
    lower = t.lower()
    score = 0
    if len(t) > 500:
        score += 2
    if re.search(r"\bsla\b", lower):
        score += 2
    if re.search(r"action buttons?", lower):
        score += 2
    if re.search(r"working days?", lower):
        score += 1
    if "send back" in lower:
        score += 1
    if re.search(r"approv", lower):
        score += 1
    officers = re.findall(
        r"\b(assistant|tehsildar|sdm|officer|authority|clerk|inspector)\b",
        lower,
    )
    if len(set(officers)) >= 2:
        score += 2
    return score >= 4


def _loads_json(text: str) -> dict[str, Any] | None:
    s = (text or "").strip()
    fence = _FENCE.search(s)
    if fence:
        s = fence.group(1).strip()
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, dict) else None
    except (TypeError, ValueError):
        start, end = s.find("{"), s.rfind("}")
        if start >= 0 and end > start:
            try:
                obj = json.loads(s[start : end + 1])
                return obj if isinstance(obj, dict) else None
            except (TypeError, ValueError):
                return None
    return None


def _catalog_lines(req: WorkflowIntentExtractRequest) -> str:
    lines: list[str] = []
    cats = req.catalogs
    if cats.phases:
        lines.append("- Phases: " + ", ".join(f'"{p.label}"' for p in cats.phases[:40]))
    if cats.statuses:
        lines.append(
            "- Statuses: " + ", ".join(f'"{s.label}"' for s in cats.statuses[:60])
        )
    if cats.actions:
        lines.append(
            "- Actions: " + ", ".join(f'"{a.label}"' for a in cats.actions[:80])
        )
    if cats.roles:
        lines.append("- Roles: " + ", ".join(f'"{r.label}"' for r in cats.roles[:80]))
    if not lines:
        return ""
    return (
        "Master catalogs in the portal (copy these labels when they match; "
        "otherwise leave labels null):\n"
        + "\n".join(lines)
        + "\n\n"
    )


def _graph_lines(req: WorkflowIntentExtractRequest) -> str:
    initial = find_portal_initial_node(req.graph)
    nodes = list(req.graph.nodes or []) if req.graph else []
    if not nodes and not initial:
        return ""
    lines = ["Existing workflow graph on the canvas (reuse the initial card):"]
    for n in nodes[:40]:
        name = str(n.name or "").strip()
        sid = n.step_id
        flags = []
        if n.is_initial:
            flags.append("INITIAL — do not create or duplicate this card")
        if n.is_final:
            flags.append("final")
        tag = f" [{', '.join(flags)}]" if flags else ""
        lines.append(f'- stepId {sid}: "{name}"{tag}')
    first = parse_first_processing_officer(req.text)
    lines.append(
        "Build only new officer/terminal status cards and connections. "
        "The first connection in the live workflow starts from the INITIAL card "
        "already on the canvas (the UI will attach it)."
    )
    if first:
        lines.append(
            f"The first NEW status card after INITIAL must be “{first}” "
            f"(not a later officer). The transition from INITIAL must use "
            f"roleLabel “{first}”."
        )
    return "\n".join(lines) + "\n\n"


def _user_prompt(req: WorkflowIntentExtractRequest) -> str:
    return (
        f"WorkflowId: {req.workflow_id}\n"
        f"{_graph_lines(req)}"
        f"{_catalog_lines(req)}"
        f"Process description:\n{req.text}\n"
    )


def _normalize_raw(data: dict[str, Any], source_text: str) -> dict[str, Any]:
    return compile_intent(data, source_text)


def heuristic_intent(text: str) -> dict[str, Any]:
    names = [m.strip() for m in _BOLD.findall(text or "") if m.strip()]
    skip = {
        "approve",
        "reject",
        "send back to citizen",
        "send back to tehsildar",
        "send back to dealing assistant",
        "forward to tehsildar",
        "forward for field verification",
        "recommend to sdm",
        "submit verification report",
        "send back for clarification",
        "send back to field verification officer",
    }
    stages: list[dict[str, Any]] = []
    seen: set[str] = set()
    for name in names:
        if name.lower() in skip:
            continue
        key = slug(name)
        if key in seen:
            key = f"{key}_2"
        if key in seen:
            continue
        seen.add(key)
        days = None
        window = text[max(0, text.lower().find(name.lower()) - 20) :][:400]
        m = re.search(r"SLA:\s*(\d+)\s*working days", window, re.I)
        if m:
            days = int(m.group(1))
        stages.append(
            {
                "key": key,
                "stepName": name,
                "slaWorkingDays": days,
                "phaseLabel": None,
                "officerStatusLabel": None,
                "citizenStatusLabel": None,
                "isInitial": len(stages) == 0,
                "isFinal": False,
            }
        )
    return compile_intent(
        {"stages": stages, "moves": [], "policies": {}, "questions": []},
        text,
    )


async def extract_intent(
    req: WorkflowIntentExtractRequest,
) -> WorkflowIntentExtractResponse:
    sid = req.session_id or str(uuid.uuid4())
    raw_data: dict[str, Any] | None = None
    try:
        from app.providers.factory import get_provider

        provider = get_provider()
        raw = await provider.generate(
            WORKFLOW_INTENT_SYSTEM_PROMPT, _user_prompt(req)
        )
        raw_data = _loads_json(raw)
        if not raw_data:
            logger.warning("Intent LLM returned non-JSON; using heuristic")
    except LLMError as exc:
        logger.warning("Intent LLM unavailable (%s)", exc)
        return WorkflowIntentExtractResponse(
            status="error",
            session_id=sid,
            message=user_message_for_llm_error(exc),
            can_apply=False,
        )
    except Exception:
        logger.exception("Intent extract failed; using heuristic")

    if not raw_data or not (raw_data.get("stages") or raw_data.get("moves")):
        raw_data = heuristic_intent(req.text)

    compiled = compile_intent(raw_data, req.text)
    compiled = ensure_first_processing_officer(compiled, req.text)
    compiled, portal_step_id = apply_portal_initial(
        compiled, req.graph, source_text=req.text
    )
    if portal_step_id:
        compiled["portalInitialStepId"] = portal_step_id
        compiled["portalInitialKey"] = policy.PORTAL_INITIAL_KEY
    issues_raw = validate_intent(
        compiled, req.text, portal_initial_step_id=portal_step_id
    )
    issues = [IntentIssue.model_validate(i) for i in issues_raw]
    can_apply = not any(i.severity == "error" for i in issues)

    try:
        intent = WorkflowIntent.model_validate(compiled)
    except Exception:
        logger.exception("Intent JSON failed validation")
        return WorkflowIntentExtractResponse(
            status="error",
            session_id=sid,
            message="Could not read a workflow from that description. Try again.",
            issues=issues,
            can_apply=False,
        )

    if not intent.stages:
        return WorkflowIntentExtractResponse(
            status="error",
            session_id=sid,
            message="No processing desks were found in that description.",
            issues=issues,
            can_apply=False,
        )

    n = len(intent.stages)
    m = len(intent.moves)
    n_err = sum(1 for i in issues if i.severity == "error")
    n_warn = sum(1 for i in issues if i.severity == "warning")
    extra = ""
    if n_err:
        extra = f" {n_err} problem{'s' if n_err != 1 else ''} must be fixed before save."
    elif n_warn:
        extra = f" {n_warn} warning{'s' if n_warn != 1 else ''} to review."
    return WorkflowIntentExtractResponse(
        status="ok",
        session_id=sid,
        message=(
            f"I found {n} status card{'s' if n != 1 else ''} and "
            f"{m} connection{'s' if m != 1 else ''}."
            f"{extra} "
            "Fill any empty dropdowns, then confirm to save."
        ),
        intent=intent,
        issues=issues,
        can_apply=can_apply,
    )
