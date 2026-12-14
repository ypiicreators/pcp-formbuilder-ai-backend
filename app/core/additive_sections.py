"""Fast path: add new sections on a large form without sending the whole JSON to the edit LLM."""

from __future__ import annotations

import copy
import re
from typing import Any

from app.core.form_autofix import ensure_form_l1_defaults
from app.core.form_merge import ensure_unique_field_ids
from app.core.target_resolver import looks_like_structural_add
from app.providers.base import LLMProvider
from app.validation.validator import validate_form

_LARGE_FORM_MIN_SECTIONS = 5
_LARGE_FORM_MIN_FIELDS = 80

_SKIP_ADDITIVE_RE = re.compile(
    r"\b("
    r"remove|delete|update|change|modify|rename|hide|show|move|reorder|"
    r"replace|make\s+.+\s+(required|mandatory|optional)"
    r")\b",
    re.IGNORECASE,
)


def instruction_is_additive_section_create(instruction: str | None) -> bool:
    """Create/insert new section(s) without editing existing fields."""
    text = (instruction or "").strip()
    if not text or not looks_like_structural_add(text):
        return False
    if not re.search(r"\bsections?\b", text, re.IGNORECASE):
        return False
    if _SKIP_ADDITIVE_RE.search(text):
        return False
    return True


def merge_new_sections_at_start(
    base_form: dict[str, Any],
    generated_form: dict[str, Any],
) -> tuple[dict[str, Any] | None, int]:
    """Prepend sections from `generated_form` whose ids are not already on `base_form`."""
    if not isinstance(base_form, dict) or not isinstance(generated_form, dict):
        return None, 0
    existing_ids = {
        str(s.get("id"))
        for s in base_form.get("sections") or []
        if isinstance(s, dict) and s.get("id")
    }
    new_sections: list[dict[str, Any]] = []
    for sec in generated_form.get("sections") or []:
        if not isinstance(sec, dict):
            continue
        sid = sec.get("id")
        if not sid or str(sid) in existing_ids:
            continue
        new_sections.append(copy.deepcopy(sec))
    if not new_sections:
        return None, 0

    merged = copy.deepcopy(base_form)
    merged["sections"] = new_sections + list(merged.get("sections") or [])
    ensure_form_l1_defaults(merged)
    merged, _ = ensure_unique_field_ids(merged)
    result = validate_form(merged)
    if not result.ok:
        return None, 0
    return merged, len(new_sections)


async def try_apply_additive_sections_via_generate(
    form: dict[str, Any],
    instruction: str | None,
    provider: LLMProvider,
    fast_provider: LLMProvider | None,
) -> tuple[dict[str, Any], list[str]] | None:
    """
    On large forms, run Generate for the instruction and prepend new sections only.
    """
    if not instruction_is_additive_section_create(instruction):
        return None
    sections = form.get("sections") or []
    field_count = sum(
        len(s.get("fields") or []) for s in sections if isinstance(s, dict)
    )
    if len(sections) < _LARGE_FORM_MIN_SECTIONS and field_count < _LARGE_FORM_MIN_FIELDS:
        return None

    from app.orchestration.generate_flow import GenerateStatus, run_generate_flow

    gen = await run_generate_flow(
        (instruction or "").strip(),
        provider,
        fast_provider=fast_provider,
    )
    if gen.status is not GenerateStatus.PROPOSAL or not gen.form:
        return None

    merged, count = merge_new_sections_at_start(form, gen.form)
    if merged is None or count < 1:
        return None

    warnings = list(gen.warnings or [])
    warnings.insert(
        0,
        f"Added {count} new section(s) using the generate fast path "
        "(the full imported form was not sent to the edit model).",
    )
    return merged, warnings