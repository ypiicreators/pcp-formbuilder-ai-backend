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

_SECTION_MOVE_REL_RE = re.compile(
    r"^\s*(?:please\s+|kindly\s+)?"
    r"(?:move|put|place|shift)\s+"
    r"(?:the\s+)?(?:entire\s+)?(?:whole\s+)?"
    r"(?:section\s+)?"
    r"(?P<src>.+?)\s+"
    r"(?:to\s+(?:be\s+)?)?"
    r"(?P<rel>below|under|after|above|before)\s+"
    r"(?:the\s+)?(?:entire\s+)?(?:whole\s+)?"
    r"(?:section\s+)?"
    r"(?P<dst>.+?)\s*[.!?]?\s*$",
    re.IGNORECASE,
)

_SECTION_MOVE_END_RE = re.compile(
    r"^\s*(?:please\s+|kindly\s+)?"
    r"(?:move|put|place|shift)\s+"
    r"(?:the\s+)?(?:entire\s+)?(?:whole\s+)?"
    r"(?:section\s+)?"
    r"(?P<src>.+?)\s+"
    r"(?:to|at)\s+(?:the\s+)?"
    r"(?P<end>top|start|beginning|bottom|end)\s*[.!?]?\s*$",
    re.IGNORECASE,
)

# "Applicant’s eKYC (...) section should be placed at top"
_SECTION_MOVE_SHOULD_RE = re.compile(
    r"^\s*(?:please\s+|kindly\s+)?"
    r"(?:the\s+)?"
    r"(?P<src>.+?)\s+"
    r"(?:section\s+)?"
    r"(?:should|must|needs?\s+to|has\s+to)\s+(?:be\s+)?"
    r"(?:placed|moved|put|shifted)\s+"
    r"(?:at|to)\s+(?:the\s+)?"
    r"(?P<end>top|start|beginning|bottom|end)\s*[.!?]?\s*$",
    re.IGNORECASE,
)


def looks_like_section_reorder(instruction: str) -> bool:
    cleaned = _clean_instruction(instruction)
    if not cleaned:
        return False
    if (
        _SECTION_MOVE_REL_RE.match(cleaned)
        or _SECTION_MOVE_END_RE.match(cleaned)
        or _SECTION_MOVE_SHOULD_RE.match(cleaned)
    ):
        return True
    return bool(
        re.search(
            r"\b(move|put|place|placed|shift)\b[\s\S]{0,120}\b"
            r"(below|under|after|above|before|top|bottom)\b",
            cleaned,
            re.I,
        )
    )


def _norm_section_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()


def _section_title_en(section: dict[str, Any]) -> str:
    title = section.get("title")
    if isinstance(title, dict):
        return str(title.get("en") or "")
    return str(title or "")


def _resolve_section_id(form: dict[str, Any], name: str) -> str | None:
    raw = _strip_quotes(name or "")
    raw = re.sub(
        r"^\s*(?:the\s+)?(?:entire\s+)?(?:whole\s+)?(?:section\s+)?",
        "",
        raw,
        flags=re.I,
    )
    raw = re.sub(r"\s+section\s*$", "", raw, flags=re.I).strip()
    if not raw:
        return None
    sections = [s for s in (form.get("sections") or []) if isinstance(s, dict) and s.get("id")]
    if not sections:
        return None
    token = _norm_section_key(raw)
    if token in _SECTION_ORDINAL:
        idx = _SECTION_ORDINAL[token]
        if 0 <= idx < len(sections):
            return str(sections[idx]["id"])
    if token.isdigit():
        idx = int(token) - 1
        if 0 <= idx < len(sections):
            return str(sections[idx]["id"])
    exact: list[str] = []
    partial: list[str] = []
    for sec in sections:
        sid = str(sec["id"])
        title = _norm_section_key(_section_title_en(sec))
        sid_key = _norm_section_key(sid.replace("_", " "))
        if token in {sid.lower(), sid_key, title}:
            exact.append(sid)
        elif token and (token in title or token in sid_key or title in token or sid_key in token):
            partial.append(sid)
    if len(exact) == 1:
        return exact[0]
    unique_partial = list(dict.fromkeys(partial))
    if not exact and len(unique_partial) == 1:
        return unique_partial[0]
    return None


def try_build_section_move_ops(
    form: dict[str, Any],
    instruction: str,
) -> list[Op] | None:
    cleaned = _clean_instruction(instruction)
    if not cleaned or len(cleaned) > 220:
        return None
    if ";" in cleaned or "\n" in cleaned:
        return None

    rel = _SECTION_MOVE_REL_RE.match(cleaned)
    if rel:
        src = _resolve_section_id(form, rel.group("src"))
        dst = _resolve_section_id(form, rel.group("dst"))
        if not src or not dst or src == dst:
            return None
        where = rel.group("rel").lower()
        if where in ("below", "under", "after"):
            return [
                Op(
                    type=OpType.MOVE_SECTION,
                    section_id=src,
                    after_section_id=dst,
                )
            ]
        return [
            Op(
                type=OpType.MOVE_SECTION,
                section_id=src,
                before_section_id=dst,
            )
        ]

    end = _SECTION_MOVE_END_RE.match(cleaned) or _SECTION_MOVE_SHOULD_RE.match(
        cleaned
    )
    if not end:
        return None
    src = _resolve_section_id(form, end.group("src"))
    sections = [
        str(s["id"])
        for s in (form.get("sections") or [])
        if isinstance(s, dict) and s.get("id")
    ]
    if not src or src not in sections or len(sections) < 2:
        return None
    others = [sid for sid in sections if sid != src]
    place = end.group("end").lower()
    if place in ("top", "start", "beginning"):
        return [
            Op(
                type=OpType.MOVE_SECTION,
                section_id=src,
                before_section_id=others[0],
            )
        ]
    return [
        Op(
            type=OpType.MOVE_SECTION,
            section_id=src,
            after_section_id=others[-1],
        )
    ]


def try_apply_section_move(
    form: dict[str, Any],
    instruction: str,
) -> tuple[dict[str, Any], list[str]] | None:
    """Zero-LLM whole-section reorder when the prompt names two sections clearly."""
    from app.validation.validator import validate_form

    ops = try_build_section_move_ops(form, instruction)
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
