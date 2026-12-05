"""
Edit-mode orchestration — the LINEAR pipeline that ties the deterministic layer
to the LLM (plan v3 §2.4, §7). This is the ONLY place the model is called for
Edit mode, and it is deliberately NOT a LangGraph graph (§7.12): a straight
line with a single bounded repair.

Pipeline:

    select_context(form, prompt)            # deterministic §7
        ├─ CLARIFY  -> return clarification (no LLM call)
        └─ else ↓
    build_edit_prompt(context, instruction)
    provider.generate(system, user)         # the LLM
    parse_change_set(raw)                    # deterministic
    apply_change_set(form, ops)              # deterministic, ID-anchored, atomic
    validate_form(updated)                   # L1 + L2
        ├─ ok    -> build diff, finalize
        └─ errors, attempt < max -> repair once, re-validate
                                  -> still bad -> 422

The FULL production form stays server-side throughout; the LLM only ever sees the
compact context (§7.9). The provider is INJECTABLE so the whole flow is testable
without credentials (pass a fake provider); in production it comes from the
factory driven by LLM_PROVIDER.

Async because providers do network I/O.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field as dc_field
from enum import Enum
from typing import Any

from app.config import get_settings
from app.core.change_set import (
    ApplyResult,
    Op,
    OpType,
    apply_change_set,
    build_diff,
    diff_to_dicts,
    list_changed_ids,
    parse_change_set,
)
from app.core.context_selector import (
    ContextLevel,
    select_context,
    select_context_for_ids,
)
from app.core.form_index import build_index
from app.core.target_resolver import (
    MIN_SCORE,
    _content_tokens,
    _exact_id_hits,
    _score_field_parts,
)
from app.kb.binder import _walk_fields, bind_kb_to_form
from app.kb.loader import fetch_live_kb
from app.kb.prompt import build_kb_prompt_block
from app.prompts.system_prompt import get_system_prompt
from app.prompts.user_prompts import build_edit_prompt, build_repair_prompt
from app.providers.base import LLMError, LLMProvider
from app.validation.validator import validate_form


class EditStatus(str, Enum):
    """Terminal outcome of an edit-flow run."""

    PROPOSAL = "proposal"                # success: form + diff ready for review
    NEEDS_CLARIFICATION = "needs_clarification"  # ambiguous target; ask the admin
    FAILED = "failed"                    # unrecoverable after repair budget


@dataclass
class EditResult:
    """
    What the route maps to an HTTP response.

    PROPOSAL           -> GenerateResponse(form, warnings, diff)
    NEEDS_CLARIFICATION-> ClarificationResponse(question, options)
    FAILED             -> 422 ErrorResponse(errors)
    """

    status: EditStatus
    form: dict[str, Any] | None = None
    diff: list[dict[str, Any]] = dc_field(default_factory=list)
    warnings: list[str] = dc_field(default_factory=list)
    errors: list[str] = dc_field(default_factory=list)
    clarification: list[dict[str, str]] = dc_field(default_factory=list)
    # Telemetry: which context level was used, for logs/tuning.
    context_level: str = ""


async def run_edit_flow(
    form: dict[str, Any],
    instruction: str,
    provider: LLMProvider,
    *,
    target_field_ids: list[str] | None = None,
    max_repair_attempts: int | None = None,
) -> EditResult:
    """
    Run the edit pipeline for `instruction` against `form` using `provider`.

    `provider` is injected so tests can supply a fake. Production passes the
    factory-built provider.

    `target_field_ids` (the "reference chip" flow): when the admin has attached
    specific fields, we edit exactly those — bypassing NL target resolution and
    the clarification step entirely (they already told us the targets).
    """
    if max_repair_attempts is None:
        max_repair_attempts = get_settings().max_repair_attempts

    # --- 1. Context selection (deterministic) -----------------------------
    if target_field_ids:
        # Explicit targets attached from the canvas -> no resolution/clarify.
        selection = select_context_for_ids(form, target_field_ids)
    else:
        selection = select_context(form, instruction)

        if selection.level is ContextLevel.CLARIFY:
            return EditResult(
                status=EditStatus.NEEDS_CLARIFICATION,
                clarification=selection.clarification,
                context_level=selection.level.value,
            )

    keep_field_ids = _keep_field_ids_for_edit(
        form, instruction, target_field_ids, selection.target_ids
    )

    kb_snapshot = await fetch_live_kb()
    kb_block = build_kb_prompt_block(kb_snapshot, instruction, mode="edit")

    # --- 2. First LLM call ------------------------------------------------
    system_prompt = get_system_prompt()
    user_prompt = build_edit_prompt(
        selection.context or {}, instruction, target_field_ids=target_field_ids
    )
    if kb_block:
        user_prompt = f"{user_prompt}\n\n{kb_block}"

    try:
        raw = await provider.generate(system_prompt, user_prompt)
    except LLMError as exc:
        return EditResult(
            status=EditStatus.FAILED,
            errors=[f"LLM call failed: {exc}"],
            context_level=selection.level.value,
        )

    # --- 3. Parse + apply + validate (deterministic) ----------------------
    outcome = _parse_apply_validate(
        form,
        raw,
        kb_snapshot=kb_snapshot,
        user_text=instruction,
        target_field_ids=target_field_ids,
        keep_field_ids=keep_field_ids,
    )
    if outcome.ok:
        return _finalize(form, outcome.updated, outcome.warnings, selection.level.value)

    # --- 4. Bounded repair (one LLM call by default) ----------------------
    attempts = 0
    last_errors = outcome.errors
    last_raw = raw
    while attempts < max_repair_attempts:
        attempts += 1
        repair_prompt = build_repair_prompt(last_raw, last_errors, is_edit_mode=True)
        try:
            last_raw = await provider.generate(system_prompt, repair_prompt)
        except LLMError as exc:
            return EditResult(
                status=EditStatus.FAILED,
                errors=[f"LLM repair call failed: {exc}"],
                context_level=selection.level.value,
            )
        outcome = _parse_apply_validate(
            form,
            last_raw,
            kb_snapshot=kb_snapshot,
            user_text=instruction,
            target_field_ids=target_field_ids,
            keep_field_ids=keep_field_ids,
        )
        if outcome.ok:
            return _finalize(
                form, outcome.updated, outcome.warnings, selection.level.value
            )
        last_errors = outcome.errors

    # --- 5. Repair budget exhausted --------------------------------------
    return EditResult(
        status=EditStatus.FAILED,
        errors=last_errors,
        context_level=selection.level.value,
    )


# --- Internal step: parse -> apply -> validate ------------------------------


@dataclass
class _StepOutcome:
    ok: bool
    updated: dict[str, Any] | None = None
    applied_ids: list[str] = dc_field(default_factory=list)
    warnings: list[str] = dc_field(default_factory=list)
    errors: list[str] = dc_field(default_factory=list)


def _new_field_ids(ops: list[Op]) -> set[str]:
    """Field ids introduced this turn (bind KB onto these only)."""
    ids: set[str] = set()
    for op in ops:
        if op.type is OpType.ADD_FIELD and op.field_id:
            ids.add(op.field_id)
        elif op.type is OpType.ADD_COLUMN and op.field_id:
            ids.add(op.field_id)
    return ids


def _ops_for_targets(ops: list[Op], keep_field_ids: set[str] | None) -> list[Op]:
    """Drop ops that touch existing fields outside `keep_field_ids`.

    None = do not restrict. Empty set = existing fields cannot change (add* only).
    """
    if keep_field_ids is None:
        return ops
    kept: list[Op] = []
    for op in ops:
        if op.type in (OpType.ADD_FIELD, OpType.ADD_SECTION):
            kept.append(op)
            continue
        if op.type is OpType.ADD_COLUMN:
            if op.table_id in keep_field_ids or op.field_id in keep_field_ids:
                kept.append(op)
            continue
        if op.field_id:
            if op.field_id in keep_field_ids:
                kept.append(op)
            continue
        if op.table_id and op.table_id in keep_field_ids:
            kept.append(op)
    return kept


_TYPE_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("api_trigger", ("api trigger", "api_trigger", "apitrigger")),
    (
        "beneficiary_aadhaar_ekyc",
        ("e-kyc", "ekyc", "e kyc", "aadhaar ekyc"),
    ),
)


def _unique_type_field_ids(form: dict[str, Any], instruction: str) -> set[str]:
    """If the prompt names a field type that exists once on the form, that id."""
    text = (instruction or "").lower()
    found: set[str] = set()
    for field_type, phrases in _TYPE_HINTS:
        if not any(p in text for p in phrases):
            continue
        ids = [
            str(f.get("id"))
            for f in _walk_fields(form)
            if f.get("type") == field_type and f.get("id")
        ]
        if len(ids) == 1:
            found.add(ids[0])
    return found


def _prompt_named_field_ids(form: dict[str, Any], instruction: str) -> set[str]:
    index = build_index(form)
    return {e.id for e in _exact_id_hits(index, instruction)}


def _best_matching_op_ids(
    form: dict[str, Any], instruction: str, ops: list[Op]
) -> set[str]:
    """Pick existing field id(s) the change-set touches that match the prompt."""
    index = build_index(form)
    named = _prompt_named_field_ids(form, instruction)
    terms = _content_tokens(instruction)
    scored: dict[str, int] = {}
    seen: set[str] = set()
    for op in ops:
        if op.type in (OpType.ADD_FIELD, OpType.ADD_SECTION):
            continue
        fid = op.field_id or op.table_id
        if not fid or fid in seen:
            continue
        seen.add(fid)
        entry = index.get_field(fid)
        if entry is None and op.table_id:
            fid = op.table_id
            entry = index.get_field(fid)
        if entry is None:
            continue
        if fid in named:
            scored[fid] = max(scored.get(fid, 0), 99)
            continue
        if not terms:
            continue
        parts = _score_field_parts(entry, terms)
        if parts.score < MIN_SCORE:
            continue
        scored[fid] = parts.covered_count
    if not scored:
        return set()
    cov_values = set(scored.values())
    # Distinct coverage means the prompt named more than one field.
    if len(cov_values) > 1:
        return set(scored)
    winners = set(scored)
    if len(winners) <= 1:
        return winners
    # Same label on two fields: prefer the first that is currently required.
    ordered: list[str] = []
    nodes: dict[str, dict[str, Any]] = {}
    for field in _walk_fields(form):
        fid = str(field.get("id") or "")
        if fid in winners:
            ordered.append(fid)
            nodes[fid] = field
    required_true = [fid for fid in ordered if nodes[fid].get("required") is True]
    if required_true:
        return {required_true[0]}
    return {ordered[0]} if ordered else winners


def _keep_field_ids_for_edit(
    form: dict[str, Any],
    instruction: str,
    target_field_ids: list[str] | None,
    context_target_ids: list[str] | None,
) -> set[str]:
    if target_field_ids:
        return {t for t in target_field_ids if t}
    keep: set[str] = set()
    if context_target_ids:
        keep.update(t for t in context_target_ids if t)
    keep.update(_unique_type_field_ids(form, instruction))
    keep.update(_prompt_named_field_ids(form, instruction))
    return keep


def _restore_other_fields(
    original: dict[str, Any],
    updated: dict[str, Any],
    keep_ids: set[str],
) -> None:
    """Put imported field JSON back for every id we were not allowed to edit."""
    if not keep_ids:
        return
    orig = {
        str(f.get("id")): f for f in _walk_fields(original) if f.get("id")
    }
    for field in _walk_fields(updated):
        fid = str(field.get("id") or "")
        if not fid or fid in keep_ids:
            continue
        prev = orig.get(fid)
        if not prev:
            continue
        field.clear()
        field.update(copy.deepcopy(prev))


def _parse_apply_validate(
    form: dict[str, Any],
    raw: str,
    *,
    kb_snapshot: list | None = None,
    user_text: str = "",
    target_field_ids: list[str] | None = None,
    keep_field_ids: set[str] | None = None,
) -> _StepOutcome:
    """
    Turn raw LLM text into an applied+validated form, or a list of errors the
    repair prompt can act on. Pure/deterministic.

    KB templates/APIs bind only onto fields this change-set *created*, never
    the rest of an imported form (property-only edits skip bind entirely).
    """
    parsed = parse_change_set(raw)
    if not parsed.ok:
        return _StepOutcome(ok=False, errors=[f"change-set: {e}" for e in parsed.errors])

    keep = set(keep_field_ids or ())
    if target_field_ids:
        keep.update(t for t in target_field_ids if t)
    keep.update(_unique_type_field_ids(form, user_text))
    keep.update(_prompt_named_field_ids(form, user_text))
    keep.update(_best_matching_op_ids(form, user_text, parsed.ops))
    restrict: set[str] | None = keep
    ops = _ops_for_targets(parsed.ops, restrict)
    applied: ApplyResult = apply_change_set(form, ops)
    if not applied.ok:
        return _StepOutcome(ok=False, errors=[f"apply: {e}" for e in applied.errors])

    bound = applied.form
    if restrict:
        _restore_other_fields(form, bound, restrict)
    kb_warnings: list[str] = []
    new_ids = _new_field_ids(ops)
    if kb_snapshot and new_ids:
        bound, kb_warnings = bind_kb_to_form(
            bound, kb_snapshot, user_text, only_field_ids=new_ids
        )

    result = validate_form(bound)
    if not result.ok:
        # Imported production JSON often already fails L1 (e.g. table column
        # type "textarea"). Do not block an unrelated edit, and do not rewrite
        # those columns. Only NEW errors from this change-set fail the request.
        preexisting = {
            (e.code, e.field_id, e.path) for e in validate_form(form).errors
        }
        blocking = [
            e
            for e in result.errors
            if (e.code, e.field_id, e.path) not in preexisting
        ]
        if blocking:
            return _StepOutcome(ok=False, errors=[str(e) for e in blocking])
        kb_warnings.extend(str(e) for e in result.errors)

    return _StepOutcome(
        ok=True,
        updated=bound,
        applied_ids=applied.applied_field_ids,
        warnings=kb_warnings + result.warning_messages(),
    )


def _finalize(
    original: dict[str, Any],
    updated: dict[str, Any],
    warnings: list[str],
    context_level: str,
) -> EditResult:
    """Build the diff and package a PROPOSAL result."""
    # Recompute changed ids from the applied form vs original (robust even if
    # the step didn't carry them forward).
    changed = list_changed_ids(original, updated)
    diff = diff_to_dicts(build_diff(original, updated, changed))
    return EditResult(
        status=EditStatus.PROPOSAL,
        form=updated,
        diff=diff,
        warnings=warnings,
        context_level=context_level,
    )
