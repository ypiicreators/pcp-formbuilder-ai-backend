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
