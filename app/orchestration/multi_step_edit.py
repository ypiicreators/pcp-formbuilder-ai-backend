"""
Run a single admin prompt as ordered steps on the same form (0 LLM where possible).

Splits on cues like "and update the full Section", "and Please add ... Custom Object",
and "and add the below fields ... lock_filled_fields_conditional". Each segment is
handled with paste_section helpers; unmatched segments fall back to one edit-flow LLM call.
"""

from __future__ import annotations

import copy
import logging
import re
from typing import Any

from app.core.paste_section import (
    try_apply_api_mapping_and_lock,
    try_apply_field_merge_into_section,
    try_apply_pasted_section_update,
)
from app.orchestration.edit_flow import EditResult, EditStatus, _finalize, run_edit_flow
from app.providers.base import LLMProvider

logger = logging.getLogger("app.orchestration.multi_step_edit")

_SEGMENT_SPLIT_RE = re.compile(
    r"(?=\s+and\s+(?:"
    r"update\s+the\s+full\s+Section|"
    r"Please\s+add\s+the\s+Below\s+list\s+in\s+the\s+Custom\s+Object|"
    r"add\s+the\s+below\s+fields\s+in\s+the\s+\"?lock_filled_fields_conditional\"?"
    r"))",
    re.IGNORECASE,
)

_MULTI_ACTION_RE = re.compile(
    r"\b(add|update|replace|merge)\b",
    re.IGNORECASE,
)


def split_instruction_segments(instruction: str) -> list[str]:
    text = (instruction or "").strip()
    if not text:
        return []
    parts = _SEGMENT_SPLIT_RE.split(text)
    return [p.strip() for p in parts if p and p.strip()]


def should_run_multi_step_edit(
    instruction: str,
    *,
    target_field_ids: list[str] | None,
) -> bool:
    if target_field_ids:
        return False
    segments = split_instruction_segments(instruction)
    if len(segments) >= 2:
        return True
    return False


def _apply_segment_deterministic(
    form: dict[str, Any],
    segment: str,
) -> tuple[dict[str, Any], list[str]] | None:
    field_merge = try_apply_field_merge_into_section(form, segment)
    if field_merge is not None:
        return field_merge

    section_replace = try_apply_pasted_section_update(form, segment)
    if section_replace is not None:
        return section_replace

    maps_lock = try_apply_api_mapping_and_lock(form, segment)
    if maps_lock is not None:
        return maps_lock

    return None


async def try_run_multi_step_edit(
    form: dict[str, Any],
    instruction: str,
    provider: LLMProvider,
    fast_provider: LLMProvider | None,
    *,
    target_field_ids: list[str] | None = None,
) -> EditResult | None:
    """
    Execute a multi-clause edit prompt stepwise. None if this path does not apply.
    """
    if not should_run_multi_step_edit(instruction, target_field_ids=target_field_ids):
        return None

    segments = split_instruction_segments(instruction)
    original = copy.deepcopy(form)
    working = copy.deepcopy(form)
    all_warnings: list[str] = []
    steps_ok = 0

    logger.info(
        "multi_step_edit: %d segment(s) on form with %d section(s)",
        len(segments),
        len(working.get("sections") or []),
    )

    for i, segment in enumerate(segments):
        det = _apply_segment_deterministic(working, segment)
        if det is not None:
            working, step_warnings = det
            all_warnings.append(f"Step {i + 1} of {len(segments)} applied (deterministic).")
            all_warnings.extend(step_warnings)
            steps_ok += 1
            continue

        if not _MULTI_ACTION_RE.search(segment):
            all_warnings.append(
                f"Step {i + 1} of {len(segments)} skipped (no recognized action)."
            )
            continue

        llm_out = await run_edit_flow(
            working,
            segment,
            provider,
            fast_provider=fast_provider,
            target_field_ids=None,
            _disable_multi_step=True,
        )
        if llm_out.status is EditStatus.FAILED:
            return EditResult(
                status=EditStatus.FAILED,
                errors=[
                    f"Multi-step edit failed at step {i + 1}: "
                    + "; ".join(llm_out.errors or ["unknown error"])
                ],
                warnings=all_warnings,
                context_level="multi_step_edit",
            )
        if llm_out.status is EditStatus.NEEDS_CLARIFICATION:
            return llm_out
        if llm_out.form:
            working = llm_out.form
        if llm_out.warnings:
            all_warnings.extend(llm_out.warnings)
        all_warnings.append(f"Step {i + 1} of {len(segments)} applied (AI edit).")
        steps_ok += 1

    if steps_ok == 0:
        return None

    all_warnings.insert(
        0,
        f"Completed {steps_ok} of {len(segments)} step(s) from your combined prompt.",
    )
    return _finalize(
        original,
        working,
        all_warnings,
        "multi_step_edit",
    )