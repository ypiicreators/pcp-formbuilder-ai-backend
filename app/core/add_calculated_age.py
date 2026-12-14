"""Add a calculated field with calculateAge(source) — zero LLM when intent is clear."""

from __future__ import annotations

import copy
import re
from typing import Any

from app.core.change_set import Op, OpType, apply_change_set
from app.core.form_index import build_index

_CALC_AGE_RE = re.compile(r"\b(?:calculate\s*age|calculateage)\b", re.IGNORECASE)
_CALC_COMPONENT_RE = re.compile(
    r"\b(?:calculated|calculate)\s*(?:field|feild)?\b|\bcalculate\s+field\b",
    re.IGNORECASE,
)
_ADD_VERB_RE = re.compile(
    r"\b(?:add|create|insert|use|take|put|include|build)\b",
    re.IGNORECASE,
)
_TYPO_FEILD = re.compile(r"feild", re.IGNORECASE)


def looks_like_add_calculated_age_field(instruction: str | None) -> bool:
    text = (instruction or "").strip()
    if not text:
        return False
    if not _CALC_AGE_RE.search(text):
        return False
    return bool(_CALC_COMPONENT_RE.search(text) or _ADD_VERB_RE.search(text))


def _normalize_field_id_token(token: str) -> str:
    return _TYPO_FEILD.sub("field", token or "")


def _resolve_source_date_field_id(form: dict[str, Any], instruction: str) -> str | None:
    index = build_index(form)
    norm = _normalize_field_id_token(instruction or "")
    tokens = set(re.findall(r"[a-zA-Z][a-zA-Z0-9_]*", norm))
    tokens |= {_normalize_field_id_token(t) for t in tokens}

    exact: list[str] = []
    for fid in sorted(index.all_field_ids()):
        entry = index.get_field(fid)
        if entry is None or entry.node.get("type") != "date":
            continue
        if fid in tokens or fid in norm:
            exact.append(fid)
            continue
        compact = fid.replace("_", "")
        for tok in tokens:
            if tok.replace("_", "") == compact:
                exact.append(fid)
                break

    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        # Prefer the id explicitly named with "date" and a number suffix.
        scored = sorted(
            exact,
            key=lambda f: (
                0 if re.search(r"date.*field.*\d", f, re.I) else 1,
                len(f),
            ),
        )
        if instruction and scored[0] in norm:
            return scored[0]
        return None
    return None


def _pick_output_field_id(source_id: str, used: set[str]) -> str:
    base = f"{source_id}_age"
    if base not in used:
        return base
    n = 2
    while f"{base}_{n}" in used:
        n += 1
    return f"{base}_{n}"


def try_apply_add_calculated_age_field(
    form: dict[str, Any],
    instruction: str,
) -> tuple[dict[str, Any], list[str]] | None:
    if not isinstance(form, dict) or not looks_like_add_calculated_age_field(
        instruction
    ):
        return None

    source_id = _resolve_source_date_field_id(form, instruction)
    if not source_id:
        return None

    index = build_index(form)
    src_entry = index.get_field(source_id)
    if src_entry is None:
        return None
    section_id = src_entry.section_id or ""
    if not section_id:
        return None

    used = set(index.all_field_ids())
    out_id = _pick_output_field_id(source_id, used)
    formula = f"calculateAge({source_id})"
    for fid in used:
        entry = index.get_field(fid)
        if entry and entry.node.get("type") == "calculated":
            if str(entry.node.get("formula") or "").replace(" ", "") == formula.replace(
                " ", ""
            ):
                return None

    new_field: dict[str, Any] = {
        "id": out_id,
        "type": "calculated",
        "label": {"en": "Age (Auto-calculated)", "pa": "ਉਮਰ (ਆਟੋ ਕੈਲਕੁਲੇਟਿਡ)"},
        "readonly": True,
        "formula": formula,
    }

    applied = apply_change_set(
        form,
        [
            Op(
                type=OpType.ADD_FIELD,
                section_id=section_id,
                field_id=out_id,
                value=new_field,
                after_field_id=source_id,
            )
        ],
    )
    if not applied.ok or applied.form is None:
        return None

    warnings = [
        f"Added calculated field '{out_id}' with formula {formula} after '{source_id}'."
    ]
    return applied.form, warnings