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
import re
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
    _looks_like_placement,
    select_context,
    select_context_for_ids,
)
from app.core.additive_sections import try_apply_additive_sections_via_generate
from app.core.fast_edit import try_apply_fast_edit, try_apply_section_move
from app.core.form_autofix import try_apply_fill_placeholders_edit
from app.kb.form_coercion import try_apply_dob_live_capture_edit
from app.core.paste_section import try_apply_pasted_section_update
from app.core.add_calculated_age import try_apply_add_calculated_age_field
from app.core.cross_field_validators import try_apply_cross_field_validators_edit
from app.core.pa_translation import try_apply_pa_labels_edit
from app.core.split_field_groups import try_apply_split_field_groups
from app.core.table_api_payload import try_apply_table_api_payload_update
from app.kb.address_blocks import (
    address_bundle_key_from_kb,
    instruction_asks_for_address_sections,
    requested_address_section_ids,
)
from app.kb.beneficiary_blocks import (
    beneficiary_bundle_key_from_kb,
    instruction_asks_for_beneficiary_sections,
    requested_beneficiary_section_ids,
)
from app.kb.recommendations import apply_bundle
from app.core.form_index import build_index
from app.core.target_resolver import (
    MIN_SCORE,
    Outcome,
    _content_tokens,
    _exact_id_hits,
    _score_field_parts,
    extract_target_clause,
    resolve_target,
)
from app.kb.binder import _walk_fields, bind_kb_to_form
from app.kb.loader import fetch_live_kb
from app.kb.prompt import build_kb_prompt_block
from app.prompts.contract_select import get_system_prompt_for_request
from app.prompts.system_prompt import get_system_prompt
from app.prompts.user_prompts import build_edit_prompt, build_repair_prompt
from app.providers.base import LLMError, LLMProvider
from app.validation.validator import validate_form

import logging

logger = logging.getLogger("app.orchestration.edit_flow")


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
    clarification_question: str = ""
    # Telemetry: which context level was used, for logs/tuning.
    context_level: str = ""
    # Already-loaded KB snapshot so routes can reuse it for follow-ups.
    kb_snapshot: list[dict[str, Any]] | None = None


async def run_edit_flow(
    form: dict[str, Any],
    instruction: str,
    provider: LLMProvider,
    *,
    target_field_ids: list[str] | None = None,
    max_repair_attempts: int | None = None,
    fast_provider: LLMProvider | None = None,
    _disable_multi_step: bool = False,
) -> EditResult:
    """
    Run the edit pipeline for `instruction` against `form` using `provider`.

    `provider` is injected so tests can supply a fake. Production passes the
    factory-built provider.

    `target_field_ids` (the "reference chip" flow): when the admin has attached
    specific fields, we edit exactly those — bypassing NL target resolution and
    the clarification step entirely (they already told us the targets).
    """
    settings = get_settings()
    if max_repair_attempts is None:
        max_repair_attempts = settings.max_repair_attempts

    if not _disable_multi_step:
        from app.orchestration.multi_step_edit import try_run_multi_step_edit

        multi = await try_run_multi_step_edit(
            form,
            instruction,
            provider,
            fast_provider,
            target_field_ids=target_field_ids,
        )
        if multi is not None:
            return multi

    # "add the placeholders" must run before paste-section: the prompt often
    # includes the full form JSON, which would otherwise replace only the
    # first matching section.
    if settings.edit_deterministic_fast_path and not target_field_ids:
        dob_out = try_apply_dob_live_capture_edit(form, instruction)
        if dob_out is not None:
            updated_form, dob_warnings = dob_out
            logger.info("edit_flow: date of birth live_capture -> date (0 LLM tokens)")
            return _finalize(
                form,
                updated_form,
                dob_warnings,
                "compact_full_form:dob_date",
            )

    if settings.edit_deterministic_fast_path and not target_field_ids:
        ph_out = try_apply_fill_placeholders_edit(form, instruction)
        if ph_out is not None:
            updated_form, ph_warnings = ph_out
            logger.info("edit_flow: filled missing placeholders (0 LLM tokens)")
            return _finalize(
                form,
                updated_form,
                ph_warnings,
                "compact_full_form:placeholders",
            )

    # Reorder / pasted-section updates must run before KB bundle insertion.
    # Prompts that mention "Applicant eKYC" otherwise match the eKYC KB policy and
    # never reach the zero-LLM moveSection path.
    if settings.edit_deterministic_fast_path:
        pasted = try_apply_pasted_section_update(form, instruction)
        if pasted is not None:
            updated_form, paste_warnings = pasted
            logger.info("edit_flow: replaced pasted section (0 LLM tokens)")
            return _finalize(
                form,
                updated_form,
                paste_warnings,
                "compact_full_form:paste_section",
            )

    if settings.edit_deterministic_fast_path and not target_field_ids:
        section_out = try_apply_section_move(form, instruction)
        if section_out is not None:
            updated_form, section_warnings = section_out
            logger.info("edit_flow: moved whole section (0 LLM tokens)")
            return _finalize(
                form,
                updated_form,
                section_warnings,
                "compact_full_form:section_move",
            )

    if settings.edit_deterministic_fast_path:
        split_out = try_apply_split_field_groups(form, instruction)
        if split_out is not None:
            updated_form, split_warnings = split_out
            logger.info("edit_flow: split field groups into sections (0 LLM tokens)")
            return _finalize(
                form,
                updated_form,
                split_warnings,
                "compact_full_form:split_field_groups",
            )

    if settings.edit_deterministic_fast_path:
        payload_out = try_apply_table_api_payload_update(form, instruction)
        if payload_out is not None:
            updated_form, payload_warnings = payload_out
            logger.info("edit_flow: table API trigger payload updated (0 LLM tokens)")
            return _finalize(
                form,
                updated_form,
                payload_warnings,
                "compact_full_form:table_api_payload",
            )

    if settings.edit_deterministic_fast_path and not target_field_ids:
        cfv_out = try_apply_cross_field_validators_edit(form, instruction)
        if cfv_out is not None:
            updated_form, cfv_warnings = cfv_out
            logger.info("edit_flow: crossFieldValidators updated (0 LLM tokens)")
            return _finalize(
                form,
                updated_form,
                cfv_warnings,
                "compact_full_form:cross_field_validators",
            )

    if settings.edit_deterministic_fast_path and not target_field_ids:
        age_out = try_apply_add_calculated_age_field(form, instruction)
        if age_out is not None:
            updated_form, age_warnings = age_out
            logger.info("edit_flow: calculated age field added (0 LLM tokens)")
            return _finalize(
                form,
                updated_form,
                age_warnings,
                "compact_full_form:calculated_age",
            )

    if settings.edit_deterministic_fast_path and not target_field_ids:
        pa_out = await try_apply_pa_labels_edit(form, instruction, fast_provider)
        if pa_out is not None:
            updated_form, pa_warnings = pa_out
            logger.info("edit_flow: punjabi labels fill (fast path, Haiku only)")
            return _finalize(
                form,
                updated_form,
                pa_warnings,
                "compact_full_form:pa_labels",
            )

    if settings.edit_deterministic_fast_path and not target_field_ids:
        add_out = await try_apply_additive_sections_via_generate(
            form,
            instruction,
            provider,
            fast_provider,
        )
        if add_out is not None:
            updated_form, add_warnings = add_out
            logger.info("edit_flow: additive sections via generate (large form)")
            return _finalize(
                form,
                updated_form,
                add_warnings,
                "compact_full_form:additive_generate",
                kb_snapshot=await fetch_live_kb(),
            )

    # Canonical address / beneficiary sections come from published KB bundles —
    # never wait on a change-set LLM call (those payloads truncate at max_tokens).
    want_address = instruction_asks_for_address_sections(instruction)
    want_beneficiary = instruction_asks_for_beneficiary_sections(instruction)
    if want_address or want_beneficiary:
        kb_snapshot = await fetch_live_kb()
        updated_form = form
        kb_warnings: list[str] = []
        level = "kb_bundle"
        if want_address:
            bundle_key = address_bundle_key_from_kb(kb_snapshot)
            if not bundle_key:
                return EditResult(
                    status=EditStatus.FAILED,
                    errors=[
                        "Permanent/correspondence address sections come from the "
                        "Knowledge Base. Publish policy.address_permanent_correspondence "
                        "(with payload.bundleKey) and bundle.address_permanent_correspondence, "
                        "then try again."
                    ],
                    context_level="kb_address_bundle",
                )
            updated_form, addr_warnings = apply_bundle(
                updated_form,
                kb_snapshot,
                bundle_key,
                only_section_ids=requested_address_section_ids(instruction),
            )
            kb_warnings.extend(addr_warnings)
            level = "kb_address_bundle"
            logger.info(
                "edit_flow: inserted address sections from KB bundle %s (0 LLM tokens)",
                bundle_key,
            )
        if want_beneficiary:
            bundle_key = beneficiary_bundle_key_from_kb(kb_snapshot)
            if not bundle_key:
                return EditResult(
                    status=EditStatus.FAILED,
                    errors=[
                        "Applicant / Beneficiary Details come from the Knowledge Base. "
                        "Publish policy.beneficiary_details (with payload.bundleKey) "
                        "and bundle.beneficiary_details, then try again."
                    ],
                    context_level="kb_beneficiary_bundle",
                )
            updated_form, ben_warnings = apply_bundle(
                updated_form,
                kb_snapshot,
                bundle_key,
                only_section_ids=requested_beneficiary_section_ids(instruction),
            )
            kb_warnings.extend(ben_warnings)
            level = (
                "kb_address_beneficiary_bundle"
                if want_address
                else "kb_beneficiary_bundle"
            )
            logger.info(
                "edit_flow: inserted beneficiary sections from KB bundle %s (0 LLM tokens)",
                bundle_key,
            )
        missing = [
            w
            for w in kb_warnings
            if "not in the published knowledge base" in w or "has no payload" in w
        ]
        if missing:
            return EditResult(
                status=EditStatus.FAILED,
                errors=missing,
                context_level=level,
            )
        return _finalize(
            form,
            updated_form,
            kb_warnings,
            level,
            kb_snapshot=kb_snapshot,
        )

    # --- 1. Context selection (deterministic) -----------------------------
    if target_field_ids:
        # Explicit targets attached from the canvas -> no resolution/clarify.
        selection = select_context_for_ids(form, target_field_ids)
    else:
        selection = select_context(form, instruction)

        if selection.level is ContextLevel.CLARIFY:
            q = (
                "Which field would you like to update?"
                if re.search(
                    r"\b(rename|relabel|change\s+(?:the\s+)?(?:field\s+)?label)\b",
                    instruction or "",
                    re.I,
                )
                else "Which field did you mean?"
            )
            return EditResult(
                status=EditStatus.NEEDS_CLARIFICATION,
                clarification=selection.clarification,
                clarification_question=q,
                context_level=selection.level.value,
            )

    # --- 1b. Strict zero-LLM fast path for trivial unambiguous edits ------
    resolved_ids = list(target_field_ids) if target_field_ids else list(selection.target_ids)
    if settings.edit_deterministic_fast_path and resolved_ids:
        fast_out = try_apply_fast_edit(form, instruction, resolved_ids)
        if fast_out is not None:
            updated_form, fast_warnings = fast_out
            logger.info(
                "edit_flow: deterministic fast-path applied (targets=%s, 0 LLM tokens)",
                resolved_ids,
            )
            return _finalize(
                form,
                updated_form,
                fast_warnings,
                f"{selection.level.value}:fast_path",
            )

    keep_field_ids = _keep_field_ids_for_edit(
        form, instruction, target_field_ids, selection.target_ids
    )

    kb_snapshot = await fetch_live_kb()
    kb_block = build_kb_prompt_block(kb_snapshot, instruction, mode="edit")

    # --- 2. First LLM call ------------------------------------------------
    # Scope contract selection to the selected context (not unrelated sections)
    # so targeted text edits hit Tier 0/1 instead of pulling table/OCR manuals.
    system_prompt, prompt_tier = get_system_prompt_for_request(
        instruction, mode="edit", form=selection.context or form
    )
    active_provider = (
        fast_provider
        if fast_provider is not None and prompt_tier in ("core_only", "standard")
        else provider
    )
    user_prompt = build_edit_prompt(
        selection.context or {}, instruction, target_field_ids=target_field_ids
    )
    if kb_block:
        user_prompt = f"{user_prompt}\n\n{kb_block}"

    logger.info(
        "edit_flow: context=%s tier=%s sys_chars=%d user_chars=%d",
        selection.level.value,
        prompt_tier,
        len(system_prompt),
        len(user_prompt),
    )

    try:
        raw = await active_provider.generate(system_prompt, user_prompt)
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
        return _finalize(
            form,
            outcome.updated,
            outcome.warnings,
            selection.level.value,
            kb_snapshot=kb_snapshot,
        )

    # --- 4. Bounded repair (always uses full primary provider) ------------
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
                form,
                outcome.updated,
                outcome.warnings,
                selection.level.value,
                kb_snapshot=kb_snapshot,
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


def _ops_for_targets(
    ops: list[Op],
    keep_field_ids: set[str] | None,
    *,
    allow_moves: bool = False,
) -> list[Op]:
    """Drop ops that touch existing fields outside `keep_field_ids`.

    None = do not restrict. Empty set = existing fields cannot change (add* only),
    except moveField/moveColumn when `allow_moves` (placement prompts).
    """
    if keep_field_ids is None:
        return ops
    kept: list[Op] = []
    for op in ops:
        if op.type in (OpType.ADD_FIELD, OpType.ADD_SECTION, OpType.MOVE_SECTION):
            kept.append(op)
            continue
        if op.type is OpType.ADD_COLUMN:
            if op.table_id in keep_field_ids or op.field_id in keep_field_ids:
                kept.append(op)
            continue
        if op.type in (OpType.MOVE_FIELD, OpType.MOVE_COLUMN):
            if _move_op_allowed(op, keep_field_ids, allow_moves=allow_moves):
                kept.append(op)
            continue
        if op.field_id:
            if op.field_id in keep_field_ids:
                kept.append(op)
            continue
        if op.table_id and op.table_id in keep_field_ids:
            kept.append(op)
    return kept


def _move_op_allowed(
    op: Op, keep_field_ids: set[str], *, allow_moves: bool
) -> bool:
    """Keep a reorder of a scoped field; placement also keeps moves by anchor."""
    if op.field_id and op.field_id in keep_field_ids:
        return True
    if op.table_id and op.table_id in keep_field_ids:
        return True
    if not allow_moves:
        return False
    anchors = {i for i in (op.after_field_id, op.before_field_id) if i}
    if anchors & keep_field_ids:
        return True
    return bool(op.field_id)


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
    target_clause = extract_target_clause(instruction) or instruction
    named = _prompt_named_field_ids(form, target_clause) | _prompt_named_field_ids(
        form, instruction
    )
    terms = _content_tokens(target_clause) or _content_tokens(instruction)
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


def _move_anchor_ids(ops: list[Op], keep: set[str]) -> set[str]:
    """Include the moved field and its after/before anchors when either is in keep."""
    extra: set[str] = set()
    for op in ops:
        if op.type not in (OpType.MOVE_FIELD, OpType.MOVE_COLUMN):
            continue
        anchors = {i for i in (op.after_field_id, op.before_field_id) if i}
        if op.field_id and (op.field_id in keep or (anchors & keep) or not keep):
            extra.add(op.field_id)
            extra.update(anchors)
    return extra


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


#: Bind-API intent, not "api trigger" config edits.
_BIND_API_INTENT_RE = re.compile(
    r"(?:"
    r"\b(?:bind|attach|add|use|apply|connect)\b[\s\S]{0,48}\b(?:api|datasource)s?\b"
    r"|"
    r"\b(?:api|datasource)s?\b[\s\S]{0,48}\b(?:in|on|to|for|onto)\b"
    r"|"
    r"\b(?:options|dropdown)\b[\s\S]{0,24}\b(?:from|via|using)\b[\s\S]{0,24}\bapi\b"
    r"|"
    r"\bdatasource\b"
    r")",
    re.IGNORECASE,
)
_API_TRIGGER_RE = re.compile(r"\bapi[_\s-]?trigger\b", re.IGNORECASE)
_BIND_API_NOISE_RE = re.compile(
    r"\b("
    r"api|apis|datasource|datasources|kb|already|existing|published|"
    r"json|form|endpoint|endpoints|bind|binding|attach|attached|"
    r"kindly|please|using|from|via|onto|into|dropdown"
    r")\b",
    re.IGNORECASE,
)


def _instruction_asks_to_bind_api(instruction: str) -> bool:
    """True when the admin asked to attach a KB/API datasource to a field."""
    text = instruction or ""
    if _API_TRIGGER_RE.search(text):
        return False
    return bool(_BIND_API_INTENT_RE.search(text))


def _strip_bind_api_noise(instruction: str) -> str:
    text = _BIND_API_INTENT_RE.sub(" ", instruction or "")
    return _BIND_API_NOISE_RE.sub(" ", text)


_SECTION_ORDINAL = {
    "first": 0,
    "1": 0,
    "one": 0,
    "second": 1,
    "2": 1,
    "two": 1,
    "third": 2,
    "3": 2,
    "three": 2,
}
_SECTION_HINT_RE = re.compile(
    r"\bsection\s+(first|second|third|one|two|three|\d+)\b",
    re.IGNORECASE,
)


def _section_slice_for_prompt(
    form: dict[str, Any], instruction: str
) -> dict[str, Any]:
    """If the prompt names 'section one/1', return a form with only that section."""
    match = _SECTION_HINT_RE.search(instruction or "")
    if not match:
        return form
    sections = [s for s in (form.get("sections") or []) if isinstance(s, dict)]
    token = match.group(1).lower()
    idx = _SECTION_ORDINAL.get(token)
    if idx is None:
        try:
            idx = int(token) - 1
        except ValueError:
            return form
    if idx < 0 or idx >= len(sections):
        return form
    return {"sections": [sections[idx]]}


def _ids_from_resolution(resolution) -> set[str]:
    if resolution.outcome is Outcome.UNIQUE and resolution.target:
        return {resolution.target.id}
    if resolution.outcome is Outcome.ALL:
        return {c.entry.id for c in resolution.candidates}
    return set()


_BIND_TERM_NOISE = frozenset(
    {
        "section",
        "sections",
        "there",
        "here",
        "first",
        "second",
        "third",
        "one",
        "two",
        "three",
    }
)


def _unique_overlap_field_ids(index, instruction: str) -> set[str]:
    terms = _content_tokens(instruction) - _BIND_TERM_NOISE
    if not terms:
        return set()
    scored: list[tuple[int, str]] = []
    for entry in index.fields.values():
        parts = _score_field_parts(entry, terms)
        if parts.covered_count:
            scored.append((parts.covered_count, entry.id))
    if not scored:
        return set()
    top = max(c for c, _ in scored)
    winners = {fid for c, fid in scored if c == top}
    return winners if len(winners) == 1 else set()


def _glued_field_ids(index, instruction: str) -> set[str]:
    blob = re.sub(r"[^a-z0-9]", "", (instruction or "").lower())
    blob = blob.replace("martial", "marital").replace("staus", "status")
    hits: set[str] = set()
    for entry in index.fields.values():
        glued_id = re.sub(r"[^a-z0-9]", "", entry.id.lower())
        if len(glued_id) >= 6 and glued_id in blob:
            hits.add(entry.id)
            continue
        label = entry.node.get("label") or {}
        en = label.get("en") if isinstance(label, dict) else str(label or "")
        glued_label = re.sub(r"[^a-z0-9]", "", (en or "").lower())
        glued_label = glued_label.replace("martial", "marital")
        if len(glued_label) >= 6 and glued_label in blob:
            hits.add(entry.id)
    return hits if len(hits) == 1 else set()


def _existing_ids_for_kb_api_bind(
    form: dict[str, Any],
    instruction: str,
    target_field_ids: list[str] | None,
) -> set[str]:
    """Existing field ids that may receive a KB api_endpoint this edit.

    Empty unless the prompt is a bind-API request and the field is identified
    (chip, verbatim id, or unique label). Ambiguous labels bind nothing.
    """
    if not _instruction_asks_to_bind_api(instruction):
        return set()
    if target_field_ids:
        return {t for t in target_field_ids if t}
    scoped = _section_slice_for_prompt(form, instruction)
    index = build_index(scoped)
    named = _exact_id_hits(index, instruction)
    if named:
        return {e.id for e in named}
    cleaned = _strip_bind_api_noise(instruction)
    for candidate in (
        _ids_from_resolution(resolve_target(index, cleaned)),
        _unique_overlap_field_ids(index, cleaned),
        _glued_field_ids(index, instruction),
        _ids_from_resolution(resolve_target(index, instruction)),
    ):
        if candidate:
            return candidate
    return set()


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

    KB templates/APIs bind onto fields this change-set *created*. Existing
    imported fields get an API bind only when the instruction asks to attach
    an API and names that field (chip, id, or unique label).
    """
    existing_api_ids = _existing_ids_for_kb_api_bind(
        form, user_text, target_field_ids
    )
    parsed = parse_change_set(raw)
    if not parsed.ok:
        empty_cs = parsed.errors and all(
            "change-set is empty" in e for e in parsed.errors
        )
        if empty_cs and kb_snapshot and existing_api_ids:
            bound = copy.deepcopy(form)
            apis = [e for e in kb_snapshot if e.get("kind") == "api_endpoint"]
            bound, kb_warnings = bind_kb_to_form(
                bound, apis, user_text, only_field_ids=existing_api_ids
            )
            result = validate_form(bound)
            if not result.ok:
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
                warnings=kb_warnings + result.warning_messages(),
            )
        return _StepOutcome(ok=False, errors=[f"change-set: {e}" for e in parsed.errors])

    keep = set(keep_field_ids or ())
    if target_field_ids:
        keep.update(t for t in target_field_ids if t)
    keep.update(_unique_type_field_ids(form, user_text))
    keep.update(_prompt_named_field_ids(form, user_text))
    keep.update(_best_matching_op_ids(form, user_text, parsed.ops))
    place = _looks_like_placement(user_text)
    if place:
        keep.update(_move_anchor_ids(parsed.ops, keep))
    restrict: set[str] | None = keep
    ops = _ops_for_targets(parsed.ops, restrict, allow_moves=place)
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
    existing_api_ids = existing_api_ids - new_ids
    if kb_snapshot and existing_api_ids:
        apis = [e for e in kb_snapshot if e.get("kind") == "api_endpoint"]
        bound, api_warnings = bind_kb_to_form(
            bound, apis, user_text, only_field_ids=existing_api_ids
        )
        kb_warnings.extend(api_warnings)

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
    *,
    kb_snapshot: list[dict[str, Any]] | None = None,
) -> EditResult:
    """Build the diff and package a PROPOSAL result."""
    from app.core.form_autofix import ensure_form_l1_defaults
    from app.core.form_merge import ensure_unique_field_ids
    from app.kb.form_coercion import _fix_date_of_birth_fields

    updated, dob_notes = _fix_date_of_birth_fields(updated)
    warnings = warnings + dob_notes
    ensure_form_l1_defaults(updated, fill_placeholders=False)
    updated, dedupe_warnings = ensure_unique_field_ids(updated)
    warnings = warnings + dedupe_warnings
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
        kb_snapshot=kb_snapshot,
    )
