"""Deterministic replace of a pasted Form Builder section (no LLM).

Admins often paste a full section JSON plus CustomObject mappings. A change-set
cannot emit that many addField/setProp ops, so we apply the JSON in Python.
"""

from __future__ import annotations

import copy
import json
import re
from typing import Any

from app.core.change_set import _merge_api_config
from app.core.form_autofix import _ensure_placeholders, fill_missing_placeholders
from app.kb.binder import _walk_fields

_CUSTOM_MAP_RE = re.compile(
    r'["\']?(CustomObject\.formvalues\.[A-Za-z0-9_]+)["\']?\s*:\s*["\']([A-Za-z0-9_]+)["\']'
)
_LOCK_HEADING_RE = re.compile(r"lock_filled_fields_conditional", re.IGNORECASE)
_LOCK_ID_RE = re.compile(r"\b[a-z][a-z0-9_]{1,80}\b", re.IGNORECASE)


def _iter_json_values(text: str) -> list[Any]:
    decoder = json.JSONDecoder()
    found: list[Any] = []
    i = 0
    n = len(text or "")
    while i < n:
        ch = text[i]
        if ch in "{[":
            try:
                val, end = decoder.raw_decode(text, i)
            except json.JSONDecodeError:
                i += 1
                continue
            found.append(val)
            i = max(end, i + 1)
            continue
        i += 1
    return found


def _is_section_object(obj: Any) -> bool:
    if not isinstance(obj, dict) or not obj.get("id"):
        return False
    fields = obj.get("fields")
    if not isinstance(fields, list) or not fields:
        return False
    return any(
        isinstance(f, dict) and f.get("id") and f.get("type") for f in fields
    )


def _is_field_object(obj: Any) -> bool:
    if not isinstance(obj, dict) or not obj.get("id") or not obj.get("type"):
        return False
    fields = obj.get("fields")
    if isinstance(fields, list) and fields:
        return False
    return True


_FIELD_SECTION_RE = re.compile(
    r"add\s+the\s+Below\s+Fields\s+in\s+this\s+Section\s+([A-Za-z0-9_]+)",
    re.IGNORECASE,
)


def extract_field_merge_section_id(instruction: str) -> str | None:
    m = _FIELD_SECTION_RE.search(instruction or "")
    return m.group(1) if m else None


def extract_pasted_fields(instruction: str) -> list[dict[str, Any]]:
    """Field objects pasted in the prompt (not whole sections)."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for val in _iter_json_values(instruction or ""):
        if not _is_field_object(val):
            continue
        fid = str(val.get("id") or "")
        if not fid or fid in seen:
            continue
        seen.add(fid)
        out.append(val)
    return out


def merge_fields_into_section(
    form: dict[str, Any],
    section_id: str,
    fields: list[dict[str, Any]],
) -> int:
    """Upsert fields by id into an existing section. Returns count updated/added."""
    if not fields:
        return 0
    sections = form.get("sections")
    if not isinstance(sections, list):
        return 0
    for sec in sections:
        if not isinstance(sec, dict) or sec.get("id") != section_id:
            continue
        existing = sec.get("fields")
        if not isinstance(existing, list):
            existing = []
            sec["fields"] = existing
        index_by_id: dict[str, int] = {}
        for i, fld in enumerate(existing):
            if isinstance(fld, dict) and fld.get("id"):
                index_by_id[str(fld["id"])] = i
        n = 0
        for fld in fields:
            incoming = copy.deepcopy(fld)
            _ensure_placeholders(incoming)
            fid = str(incoming.get("id") or "")
            if not fid:
                continue
            if fid in index_by_id:
                existing[index_by_id[fid]] = incoming
            else:
                existing.append(incoming)
                index_by_id[fid] = len(existing) - 1
            n += 1
        return n
    return 0


def extract_pasted_section(instruction: str) -> dict[str, Any] | None:
    """Return the first pasted Form Builder section object, if any."""
    for val in _iter_json_values(instruction or ""):
        if _is_section_object(val):
            return val
        if isinstance(val, dict) and isinstance(val.get("sections"), list):
            for sec in val["sections"]:
                if _is_section_object(sec):
                    return sec
    return None


def extract_custom_object_mapping(instruction: str) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for val in _iter_json_values(instruction or ""):
        if not isinstance(val, dict):
            continue
        if _is_section_object(val):
            continue
        for key, item in val.items():
            if (
                isinstance(key, str)
                and key.startswith("CustomObject.formvalues.")
                and isinstance(item, str)
                and item.strip()
            ):
                mapping[key] = item.strip()
    for key, item in _CUSTOM_MAP_RE.findall(instruction or ""):
        mapping[key] = item
    return mapping


def extract_lock_field_ids(instruction: str) -> list[str]:
    text = instruction or ""
    match = None
    for match in _LOCK_HEADING_RE.finditer(text):
        pass
    if not match:
        return []
    tail = text[match.end() :]
    ids: list[str] = []
    seen: set[str] = set()
    skip = {
        "lock",
        "filled",
        "fields",
        "conditional",
        "part",
        "the",
        "and",
        "also",
        "add",
        "below",
        "values",
        "valued",
        "in",
    }
    for token in _LOCK_ID_RE.findall(tail):
        low = token.lower()
        if low in skip or low.startswith("customobject"):
            continue
        if token not in seen:
            ids.append(token)
            seen.add(token)
    return ids


def _replace_section(form: dict[str, Any], section: dict[str, Any]) -> str | None:
    sid = str(section.get("id") or "")
    if not sid:
        return None
    sections = form.setdefault("sections", [])
    incoming = copy.deepcopy(section)
    incoming["id"] = sid
    if not isinstance(incoming.get("fields"), list):
        incoming["fields"] = []
    fill_missing_placeholders({"sections": [incoming]})
    for i, sec in enumerate(sections):
        if isinstance(sec, dict) and sec.get("id") == sid:
            sections[i] = incoming
            return sid
    return None


def _merge_api_trigger_maps(
    form: dict[str, Any],
    mapping: dict[str, str],
    lock_ids: list[str],
) -> int:
    if not mapping and not lock_ids:
        return 0
    touched = 0
    for field in _walk_fields(form):
        if not isinstance(field, dict) or field.get("type") != "api_trigger":
            continue
        cfg = field.get("api_config")
        if not isinstance(cfg, dict):
            continue
        patch: dict[str, Any] = {}
        if mapping:
            patch["auto_fill_mapping"] = mapping
        if lock_ids:
            patch["lock_filled_fields_conditional"] = lock_ids
        field["api_config"] = _merge_api_config(cfg, patch)
        touched += 1
    return touched


def try_apply_api_mapping_and_lock(
    form: dict[str, Any],
    instruction: str,
) -> tuple[dict[str, Any], list[str]] | None:
    """Merge CustomObject mappings and/or lock ids onto api_trigger fields."""
    from app.validation.validator import validate_form

    mapping = extract_custom_object_mapping(instruction)
    lock_ids = extract_lock_field_ids(instruction)
    if not mapping and not lock_ids:
        return None

    working = copy.deepcopy(form)
    warnings: list[str] = []
    n = _merge_api_trigger_maps(working, mapping, lock_ids)
    if mapping:
        warnings.append(f"Added {len(mapping)} CustomObject auto-fill mapping(s).")
    if lock_ids:
        warnings.append(
            f"Added {len(lock_ids)} id(s) to lock_filled_fields_conditional."
        )
    if (mapping or lock_ids) and n == 0:
        warnings.append(
            "No API Fetch button was found to attach CustomObject / lock ids."
        )
    result = validate_form(working)
    if not result.ok:
        warnings.extend(str(e) for e in result.errors)
    warnings.extend(result.warning_messages())
    return working, warnings


def try_apply_field_merge_into_section(
    form: dict[str, Any],
    instruction: str,
) -> tuple[dict[str, Any], list[str]] | None:
    """Merge pasted field JSON into a named section (0 LLM)."""
    from app.validation.validator import validate_form

    section_id = extract_field_merge_section_id(instruction)
    fields = extract_pasted_fields(instruction)
    if not section_id or not fields:
        return None

    working = copy.deepcopy(form)
    n = merge_fields_into_section(working, section_id, fields)
    if n < 1:
        return None
    warnings = [
        f'Merged {n} field(s) into section "{section_id}" from pasted JSON.'
    ]
    result = validate_form(working)
    if not result.ok:
        warnings.extend(str(e) for e in result.errors)
    warnings.extend(result.warning_messages())
    return working, warnings


def try_apply_pasted_section_update(
    form: dict[str, Any],
    instruction: str,
) -> tuple[dict[str, Any], list[str]] | None:
    """Replace a pasted section and merge CustomObject / lock lists. None = not this edit."""
    from app.validation.validator import validate_form

    section = extract_pasted_section(instruction)
    mapping = extract_custom_object_mapping(instruction)
    lock_ids = extract_lock_field_ids(instruction)
    if section is None and not mapping and not lock_ids:
        return None
    if section is None:
        return None

    working = copy.deepcopy(form)
    replaced = _replace_section(working, section)
    if not replaced:
        return None
    warnings = [
        f'Replaced section "{replaced}" with the pasted JSON (all fields in that section).'
    ]
    n = _merge_api_trigger_maps(working, mapping, lock_ids)
    if mapping:
        warnings.append(f"Added {len(mapping)} CustomObject auto-fill mapping(s).")
    if lock_ids:
        warnings.append(
            f"Added {len(lock_ids)} id(s) to lock_filled_fields_conditional."
        )
    if (mapping or lock_ids) and n == 0:
        warnings.append(
            "No API Fetch button was found to attach CustomObject / lock ids."
        )

    result = validate_form(working)
    if not result.ok:
        warnings.extend(str(e) for e in result.errors)
    warnings.extend(result.warning_messages())
    return working, warnings
