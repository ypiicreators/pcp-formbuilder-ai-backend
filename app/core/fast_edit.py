"""Strict zero-LLM deterministic fast path for unambiguous trivial edits.

Handles ONLY single-intent, completely unambiguous operations on already-resolved
target field(s) where no conditional logic, multi-step edit, or advanced schema
feature is involved:
  1. Pure English label rename ("change label of X to Y" / "rename X to Y")
  2. Pure required / optional toggle ("make X required" / "make X optional")
  3. Pure field removal ("remove/delete field X") when unreferenced elsewhere

Every edit still goes through `apply_change_set` + `validate_form` + `build_diff`
so validation, locale preservation, and undo/revert behave identically to LLM edits,
but in <5ms and 0 LLM tokens. Anything nuanced falls through (`return None`) to
the LLM pipeline.
"""

from __future__ import annotations

import re
from typing import Any

from app.core.change_set import (
    Op,
    OpType,
    apply_change_set,
)
from app.core.dependency_graph import build_dependency_graph
from app.core.form_index import build_index

# Any presence of these signals means the instruction is NOT trivial -> let LLM handle it.
_COMPLEX_GUARD_RE = re.compile(
    r"\b("
    r"when|if|unless|otherwise|only\s+when|based\s+on|depend|condition|"
    r"also|then|and\s+(?:make|set|add|remove|change|rename|move|hide|show|update)|"
    r"column|columns|table|section|sub[- ]?section|after|before|move|reorder|"
    r"visible|hidden|show|hide|disable|enable|readonly|read-only|"
    r"transliterat|translat|punjabi|hindi|pa\b|hi\b|bhashini|"
    r"autofill|auto[- ]?fill|default|pre[- ]?fill|"
    r"api|datasource|ocr|ekyc|e-kyc|pan|validator|regex|min|max|length|option|options|"
    r"type\s+to|change\s+type|placeholder|description|formula|computed"
    r")\b",
    re.IGNORECASE,
)

# Label rename: captures the new English label cleanly.
_RENAME_RE = re.compile(
    r"^\s*(?:please\s+|kindly\s+)?"
    r"(?:change|update|edit|modify|set|rename)\s+"
    r"(?:the\s+)?(?:(?:field\s+)?label\s+(?:of|for)\s+|field\s+)?"
    r".+?\s+(?:label\s+)?(?:to|as|into)\s+"
    r"(?P<new_label>.+?)\s*[.!?]?\s*$",
    re.IGNORECASE,
)

_REQUIRED_TRUE_RE = re.compile(
    r"\b(?:required|mandatory|compulsory)\b",
    re.IGNORECASE,
)
_REQUIRED_FALSE_RE = re.compile(
    r"\b(?:optional|non[- ]?mandatory|not\s+required|not\s+mandatory|unrequired)\b",
    re.IGNORECASE,
)
_REMOVE_RE = re.compile(
    r"^\s*(?:please\s+|kindly\s+)?(?:remove|delete|drop)\b",
    re.IGNORECASE,
)

# Strip trailing "(for field: ...)" / "(field ids: ...)" injected by UI chips.
_UI_REF_SUFFIX_RE = re.compile(r"\s*\((?:for field|field ids?):[^)]*\)\s*$", re.IGNORECASE)


def _clean_instruction(instruction: str) -> str:
    return _UI_REF_SUFFIX_RE.sub("", (instruction or "").strip()).strip()


def _strip_quotes(val: str) -> str:
    s = val.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"', "`", "“", "”"):
        s = s[1:-1].strip()
    return s.strip("“”\"'`").strip()


def try_build_fast_ops(
    form: dict[str, Any],
    instruction: str,
    target_ids: list[str],
) -> list[Op] | None:
    """Return deterministic change-set ops if the edit is strictly trivial, else None."""
    if not target_ids:
        return None
    cleaned = _clean_instruction(instruction)
    if not cleaned or len(cleaned) > 160:
        return None
    # Multi-sentence or semicolon-separated instructions go to the LLM.
    if ";" in cleaned or "\n" in cleaned:
        return None
    if _COMPLEX_GUARD_RE.search(cleaned):
        return None

    index = build_index(form)
    valid_ids = [tid for tid in target_ids if index.has_id(tid)]
    if not valid_ids:
        return None

    # --- 1. Pure label rename (single field only) -------------------------
    if len(valid_ids) == 1 and re.search(r"\b(label|rename|relabel)\b", cleaned, re.I):
        m = _RENAME_RE.match(cleaned)
        if m:
            new_label = _strip_quotes(m.group("new_label"))
            # Guard against suspiciously long or punctuation-heavy values
            if 1 <= len(new_label) <= 100 and not re.search(r"\b(and|also|with|make)\b", new_label, re.I):
                return [
                    Op(
                        type=OpType.SET_PROP,
                        field_id=valid_ids[0],
                        property="label",
                        value={"en": new_label},
                    )
                ]

    # --- 2. Pure required / optional toggle -------------------------------
    wants_false = bool(_REQUIRED_FALSE_RE.search(cleaned))
    wants_true = bool(_REQUIRED_TRUE_RE.search(cleaned)) and not wants_false
    if (wants_true or wants_false) and not re.search(r"\b(label|rename|remove|delete|add)\b", cleaned, re.I):
        # Ensure the prompt isn't asking to change something else too.
        return [
            Op(
                type=OpType.SET_PROP,
                field_id=fid,
                property="required",
                value=True if wants_true else False,
            )
            for fid in valid_ids
        ]

    # --- 3. Pure remove field (only if isolated — no dependents) ----------
    if _REMOVE_RE.match(cleaned) and not re.search(r"\b(option|options|validator|rule|label)\b", cleaned, re.I):
        graph = build_dependency_graph(index)
        for fid in valid_ids:
            if graph.neighbors(fid):
                # Field participates in visibleWhen/dependsOn/etc. -> let LLM
                # clean up or report safely rather than creating dangling refs.
                return None
        return [Op(type=OpType.REMOVE_FIELD, field_id=fid) for fid in valid_ids]

    return None


def try_apply_fast_edit(
    form: dict[str, Any],
    instruction: str,
    target_ids: list[str],
) -> tuple[dict[str, Any], list[str]] | None:
    """Apply deterministic fast ops if eligible and valid; returns (updated_form, warnings) or None."""
    from app.validation.validator import validate_form

    ops = try_build_fast_ops(form, instruction, target_ids)
    if not ops:
        return None

    applied = apply_change_set(form, ops)
    if not applied.ok or applied.form is None:
        return None

    result = validate_form(applied.form)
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
            return None

    return applied.form, result.warning_messages()
