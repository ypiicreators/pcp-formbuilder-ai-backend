"""Merge LLM enrich patches onto a Python skeleton (full form stays server-side)."""

from __future__ import annotations

import copy
from typing import Any

from app.core.change_set import _loads_tolerant
from app.kb.binder import _walk_fields


def _close_truncated_json(text: str) -> str | None:
    start = (text or "").find("{")
    if start < 0:
        return None
    s = text[start:]
    stack: list[str] = []
    in_str = False
    escape = False
    i = 0
    while i < len(s):
        c = s[i]
        if in_str:
            if escape:
                escape = False
            elif c == "\\":
                escape = True
            elif c == '"':
                in_str = False
            i += 1
            continue
        if c == '"':
            in_str = True
        elif c == "{":
            stack.append("}")
        elif c == "[":
            stack.append("]")
        elif c in "}]":
            if stack and stack[-1] == c:
                stack.pop()
                if not stack:
                    return s[: i + 1]
            else:
                break
        i += 1
    closed = s[:i].rstrip()
    if in_str:
        closed += '"'
    while closed and closed[-1] in ",:":
        closed = closed[:-1].rstrip()
    if not closed or not stack:
        return None
    return closed + "".join(reversed(stack))

_PASS_THROUGH_TYPES = frozenset(
    {
        "text",
        "textarea",
        "date",
        "phone",
        "email",
        "pincode",
        "number",
        "file",
        "live_capture",
        "live_capture_general",
        "line_break",
        "heading",
        "paragraph",
        "html",
        "checkbox",
    }
)
_OPTION_TYPES = frozenset({"select", "radio", "multiselect", "applying_for"})
_PATCH_KEYS = frozenset(
    {
        "options",
        "visibleWhen",
        "hiddenWhen",
        "dependsOn",
        "dependsOnAny",
        "datasource",
        "kbKey",
        "source",
        "autoFillFormAadharEkyc",
        "lockAfterAutoFill",
        "allowedTypes",
        "minSizeKB",
        "maxSizeMB",
        "required",
        "multiple",
    }
)


def _label_en(field: dict[str, Any]) -> str:
    label = field.get("label")
    if isinstance(label, dict):
        return str(label.get("en") or "").strip()
    return str(label or "").strip()


def _placeholder_options(field: dict[str, Any]) -> bool:
    opts = field.get("options")
    if not isinstance(opts, list) or not opts:
        return True
    if len(opts) == 1:
        lab = opts[0].get("label") if isinstance(opts[0], dict) else None
        en = lab.get("en") if isinstance(lab, dict) else str(lab or "")
        if str(en).strip().lower() in {"option 1", "option1", ""}:
            return True
    return False


def fields_needing_enrich(
    skeleton: dict[str, Any],
    manifest: list[dict[str, str]],
) -> list[str]:
    """Field ids the model should patch. Skip geo/KB-complete and plain inputs."""
    dep_ids = {
        str(row.get("fieldId") or "")
        for row in manifest
        if str(row.get("dependency") or "").strip()
    }
    need: list[str] = []
    for field in _walk_fields(skeleton):
        fid = str(field.get("id") or "")
        if not fid:
            continue
        if field.get("datasource") or field.get("kbKey"):
            continue
        ftype = str(field.get("type") or "")
        if fid in dep_ids:
            need.append(fid)
            continue
        if ftype in _PASS_THROUGH_TYPES:
            continue
        if ftype in _OPTION_TYPES:
            if ftype == "applying_for" and not _placeholder_options(field):
                continue
            if _placeholder_options(field):
                need.append(fid)
            continue
        need.append(fid)
    return need


def compact_fields_for_prompt(
    skeleton: dict[str, Any], need_ids: list[str]
) -> list[dict[str, Any]]:
    want = set(need_ids)
    out: list[dict[str, Any]] = []
    for field in _walk_fields(skeleton):
        fid = str(field.get("id") or "")
        if fid not in want:
            continue
        row: dict[str, Any] = {
            "id": fid,
            "type": field.get("type"),
            "label": _label_en(field),
        }
        if field.get("options"):
            row["options"] = field["options"]
        out.append(row)
    return out


def all_field_ids(skeleton: dict[str, Any]) -> list[str]:
    return [str(f.get("id")) for f in _walk_fields(skeleton) if f.get("id")]


def kb_scope_text(skeleton: dict[str, Any], need_ids: list[str]) -> str:
    want = set(need_ids)
    parts: list[str] = []
    for field in _walk_fields(skeleton):
        if str(field.get("id") or "") not in want:
            continue
        parts.append(f"{_label_en(field)} | {field.get('type')}")
    return " | ".join(parts)


def apply_enrich_patch(
    skeleton: dict[str, Any], fields_map: dict[str, Any]
) -> dict[str, Any]:
    form = copy.deepcopy(skeleton)
    by_id = {str(f.get("id")): f for f in _walk_fields(form) if f.get("id")}
    if not isinstance(fields_map, dict):
        return form
    for fid, patch in fields_map.items():
        if not isinstance(patch, dict):
            continue
        target = by_id.get(str(fid))
        if target is None:
            continue
        for key, val in patch.items():
            if key not in _PATCH_KEYS:
                continue
            target[key] = copy.deepcopy(val)
    return form


def _fields_map_from_obj(obj: dict[str, Any]) -> dict[str, Any] | None:
    fields = obj.get("fields")
    if isinstance(fields, dict):
        return fields
    if isinstance(fields, list):
        mapped: dict[str, Any] = {}
        for row in fields:
            if isinstance(row, dict) and row.get("id"):
                mapped[str(row["id"])] = row
        return mapped or None
    if isinstance(obj.get("sections"), list):
        return None
    if obj and all(isinstance(v, dict) for v in obj.values()):
        return obj
    return None


def materialize_enrich_output(
    raw: str, skeleton: dict[str, Any]
) -> tuple[dict[str, Any] | None, str]:
    """
    Turn model text into a full form: patch merged onto skeleton, or a complete
    form object if the model still reprinted one.
    """
    obj, err = _loads_tolerant(raw)
    if obj is None:
        closed = _close_truncated_json(raw)
        if closed:
            obj, err = _loads_tolerant(closed)
    if not isinstance(obj, dict):
        return None, err or "enrich output was not a JSON object"
    if isinstance(obj.get("sections"), list):
        from app.kb.form_coercion import coerce_document_form_fields

        coerced, _notes = coerce_document_form_fields(obj, skeleton=skeleton)
        return coerced, ""
    mapped = _fields_map_from_obj(obj)
    if mapped is None:
        return None, "enrich output had no field patches"
    patched = apply_enrich_patch(skeleton, mapped)
    from app.kb.form_coercion import coerce_document_form_fields

    coerced, _notes = coerce_document_form_fields(patched, skeleton=skeleton)
    return coerced, ""
