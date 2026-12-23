"""
Repair common LLM mistakes on document-generated forms before KB bind.

The enrich step sometimes returns a full `sections` array that downgrades
select/geo fields to text or assigns the wrong control (e.g. live_capture for DOB).
"""

from __future__ import annotations

import copy
import re
from typing import Any

from app.core.canonical_field_labels import (
    canonical_type_for_label,
    looks_like_date_of_birth_label,
)
from app.kb.binder import OPTION_FIELD_TYPES, _walk_fields
from app.kb.identity import form_field_ids, rename_field_id, resolve_identity

_CANONICAL_TYPE_BY_ID: dict[str, str] = {
    "gender": "select",
    "beneficiary_salutation": "select",
    "state": "select",
    "district": "select",
    "tehsil": "select",
    "village": "select",
    "correspondance_state": "select",
    "correspondance_district": "select",
    "marital_status": "select",
    "relation_with_beneficiary": "select",
    "date_of_birth": "date",
    "age": "calculated",
    "region_type": "radio",
    "pin_code": "pincode",
    "pincode": "pincode",
    "mobile": "phone",
    "mobile_number": "phone",
}

_WRONG_DOB_IDS = frozenset(
    {
        "beneficiary_photo",
        "beneficiary_salutation",
        "beneficiary_salutation_2",
    }
)

_LABEL_GEO_TYPES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^\s*state\s*$", re.I), "select"),
    (re.compile(r"^\s*district\s*$", re.I), "select"),
    (re.compile(r"^\s*tehsil\s*$", re.I), "select"),
    (re.compile(r"^\s*village\s*$", re.I), "select"),
    (re.compile(r"^\s*region\s*$", re.I), "radio"),
    (re.compile(r"^\s*gender\s*$", re.I), "select"),
)


def _label_en(field: dict[str, Any]) -> str:
    label = field.get("label")
    if isinstance(label, dict):
        return str(label.get("en") or "").strip()
    return str(label or "").strip()


def _clear_wrong_capture_attrs(field: dict[str, Any]) -> None:
    for key in (
        "allowedTypes",
        "minSizeKB",
        "maxSizeMB",
        "maxFiles",
        "datasource",
        "options",
        "dependsOn",
        "dependsOnAny",
        "kbKey",
    ):
        field.pop(key, None)


def _set_type(field: dict[str, Any], new_type: str) -> bool:
    if str(field.get("type") or "") == new_type:
        return False
    field["type"] = new_type
    if new_type in ("date", "calculated", "phone", "pincode", "text", "textarea"):
        _clear_wrong_capture_attrs(field)
    if new_type == "date" and not field.get("format"):
        field["format"] = "DD/MM/YYYY"
    return True


def _reconcile_types_from_skeleton(
    form: dict[str, Any], skeleton: dict[str, Any]
) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    sk_by_id = {
        str(f.get("id")): f for f in _walk_fields(skeleton) if f.get("id")
    }
    option_types = OPTION_FIELD_TYPES | {"calculated"}
    for field in _walk_fields(form):
        fid = str(field.get("id") or "")
        sk = sk_by_id.get(fid)
        if not sk:
            continue
        sk_type = str(sk.get("type") or "")
        en_type = str(field.get("type") or "")
        if looks_like_date_of_birth_label(_label_en(field)):
            continue
        if sk_type in option_types and en_type in ("text", "textarea", "number"):
            if _set_type(field, sk_type):
                warnings.append(f"Restored skeleton type {sk_type!r} on field {fid!r}.")
        elif sk_type and en_type != sk_type and sk_type in option_types | {
            "date",
            "phone",
            "pincode",
            "calculated",
            "live_capture",
        }:
            if en_type == "text" and sk_type != "text":
                if _set_type(field, sk_type):
                    warnings.append(
                        f"Restored skeleton type {sk_type!r} on field {fid!r}."
                    )
    return form, warnings


def _fix_date_of_birth_fields(form: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    taken = form_field_ids(form)
    for field in list(_walk_fields(form)):
        label = _label_en(field)
        if not label or not looks_like_date_of_birth_label(label):
            continue
        fid = str(field.get("id") or "")
        ftype = str(field.get("type") or "")
        _set_type(field, "date")
        if not field.get("format"):
            field["format"] = "DD/MM/YYYY"
        if ftype == "date" and fid == "date_of_birth":
            continue
        if fid in _WRONG_DOB_IDS or "salutation" in fid.lower():
            if "date_of_birth" not in taken:
                form = rename_field_id(form, fid, "date_of_birth")
                taken.discard(fid)
                taken.add("date_of_birth")
                warnings.append(
                    f"Renamed field {fid!r} to date_of_birth (label is date of birth)."
                )
            else:
                warnings.append(
                    f"Field {fid!r} labeled as date of birth — set type date."
                )
        elif fid != "date_of_birth":
            warnings.append(f"Set type date on {fid!r} ({label!r}).")
    return form, warnings


def _apply_canonical_types_by_id(form: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    for field in _walk_fields(form):
        fid = str(field.get("id") or "")
        stem = re.sub(r"_\d+$", "", fid)
        want = _CANONICAL_TYPE_BY_ID.get(fid) or _CANONICAL_TYPE_BY_ID.get(stem)
        if not want:
            continue
        if _set_type(field, want):
            warnings.append(f"Canonical type {want!r} applied to field {fid!r}.")
    return form, warnings


def _apply_label_geo_types(form: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    for field in _walk_fields(form):
        if str(field.get("type") or "") in OPTION_FIELD_TYPES | {"date", "phone", "pincode"}:
            continue
        label = _label_en(field)
        if not label:
            continue
        for pat, want in _LABEL_GEO_TYPES:
            if pat.match(label.strip()):
                if _set_type(field, want):
                    warnings.append(f"Label {label!r} -> type {want!r}.")
                break
        else:
            hinted = canonical_type_for_label(label)
            if hinted != "text" and str(field.get("type") or "text") == "text":
                if _set_type(field, hinted):
                    warnings.append(
                        f"Label heuristic set {field.get('id')!r} to {hinted!r}."
                    )
    return form, warnings


def _apply_identity_types(
    form: dict[str, Any], entries: list[dict[str, Any]]
) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    for field in _walk_fields(form):
        label = _label_en(field)
        if not label:
            continue
        pin = resolve_identity(entries, label, str(field.get("type") or ""))
        if not pin or not pin.get("type"):
            continue
        want = str(pin["type"])
        if looks_like_date_of_birth_label(label) and want in {
            "live_capture",
            "live_capture_general",
            "file",
        }:
            want = "date"
        if _set_type(field, want):
            warnings.append(
                f"KB identity set type {want!r} on {field.get('id')!r} ({label!r})."
            )
    return form, warnings


def coerce_document_form_fields(
    form: dict[str, Any],
    *,
    kb_entries: list[dict[str, Any]] | None = None,
    skeleton: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Return a form with canonical control types restored (shallow copy of sections)."""
    out = copy.deepcopy(form)
    warnings: list[str] = []
    steps = [
        lambda f: _reconcile_types_from_skeleton(f, skeleton) if skeleton else (f, []),
        _apply_canonical_types_by_id,
        _apply_label_geo_types,
        lambda f: _apply_identity_types(f, kb_entries or []),
        _fix_date_of_birth_fields,
    ]
    current = out
    for step in steps:
        current, notes = step(current)
        warnings.extend(notes)
    return current, warnings


_DOB_EDIT_RE = re.compile(
    r"\b(date\s+of\s+birth|\bdob\b|ਜਨਮ\s*(ਦੀ\s*)?(ਤਾਰੀਖ|ਮਿਤੀ))\b",
    re.IGNORECASE,
)
_DOB_TO_DATE_RE = re.compile(
    r"\b("
    r"date\s+format|type\s+[\"']?date[\"']?|as\s+(an?\s+)?date|"
    r"instead\s+of|live[\s_-]?(pic|photo|capture)|"
    r"beneficiar\w*[_\s-]?photo|live\s+pic"
    r")\b",
    re.IGNORECASE,
)


def instruction_is_dob_to_date(instruction: str | None) -> bool:
    text = (instruction or "").strip()
    if not text:
        return False
    return bool(_DOB_EDIT_RE.search(text) and _DOB_TO_DATE_RE.search(text))


def try_apply_dob_live_capture_edit(
    form: dict[str, Any],
    instruction: str,
) -> tuple[dict[str, Any], list[str]] | None:
    """Turn a Date of Birth live_capture into a date field (0 LLM)."""
    if not instruction_is_dob_to_date(instruction):
        return None
    updated, notes = _fix_date_of_birth_fields(copy.deepcopy(form))
    if not notes:
        return None
    return updated, notes