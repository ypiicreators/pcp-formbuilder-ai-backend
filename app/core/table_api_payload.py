"""Zero-LLM update of a table API-trigger column payload from a pasted JSON envelope.

Must stay narrowly scoped: pasted sections, section moves, geo datasource JSON,
and ordinary field edits must fall through (`None`).
"""

from __future__ import annotations

import json
import re
from typing import Any

from app.core.change_set import Op, OpType, apply_change_set
from app.core.fast_edit import looks_like_section_reorder
from app.core.form_index import build_index
from app.core.paste_section import extract_pasted_section

_API_TRIGGER_TYPES = frozenset({"_api_trigger", "api_trigger", "button"})

_TABLE_RE = re.compile(
    r"(?:in\s+(?:a|the)\s+)?(?P<id>[A-Za-z][A-Za-z0-9_-]*)\s+table\b"
    r"|\btable\s+(?:id\s+)?['\"]?(?P<id2>[A-Za-z][A-Za-z0-9_-]*)['\"]?",
    re.IGNORECASE,
)
_TRIGGER_RE = re.compile(
    r"(?:api\s*[- ]?trigger|column)\s+['\"]?(?P<id>[A-Za-z][A-Za-z0-9_-]*)['\"]?"
    r"|\b(?P<id2>[A-Za-z][A-Za-z0-9_-]*[Tt]rigger[A-Za-z0-9_-]*)\b",
)
_INTENT_RE = re.compile(
    r"\b(payload|payload_mapping|api[_ ]?params)\b"
    r"|(?:update|set|replace|change)\s+(?:the\s+)?(?:below\s+)?payload",
    re.IGNORECASE,
)


def _iter_json_objects(text: str) -> list[dict[str, Any]]:
    decoder = json.JSONDecoder()
    found: list[dict[str, Any]] = []
    i = 0
    n = len(text or "")
    while i < n:
        if text[i] == "{":
            try:
                val, end = decoder.raw_decode(text, i)
            except json.JSONDecodeError:
                i += 1
                continue
            if isinstance(val, dict):
                found.append(val)
            i = max(end, i + 1)
            continue
        i += 1
    return found


def _looks_like_api_payload(obj: dict[str, Any]) -> bool:
    if "sections" in obj or "fields" in obj or "columns" in obj:
        return False
    params = obj.get("ApiParams")
    if not isinstance(params, dict) or not params:
        return False
    # GeoUnit / Config datasources share ApiKey+OrgId+ApiParams; those are
    # not table verify-stamp envelopes.
    if "ParentId" in params or "GeoTypeId" in params or "RefType" in params:
        return False
    return True


def extract_api_payload(instruction: str) -> dict[str, Any] | None:
    for obj in _iter_json_objects(instruction or ""):
        if _looks_like_api_payload(obj):
            return obj
    return None


def _table_field(form: dict[str, Any], table_id: str) -> dict[str, Any] | None:
    index = build_index(form)
    entry = index.get_field(table_id)
    if entry is None:
        return None
    node = entry.node
    if node.get("type") != "table":
        return None
    return node


def _column_list(table: dict[str, Any]) -> list[dict[str, Any]]:
    cols = table.get("columns")
    return [c for c in cols if isinstance(c, dict) and c.get("id")] if isinstance(cols, list) else []


def _resolve_column_id(table: dict[str, Any], raw: str) -> str | None:
    needle = (raw or "").strip()
    if not needle:
        return None
    cols = _column_list(table)
    ids = [str(c["id"]) for c in cols]
    if needle in ids:
        return needle
    for cid in ids:
        if cid.strip() == needle:
            return cid
    low = needle.lower()
    for col in cols:
        cid = str(col["id"])
        label = col.get("label")
        en = label.get("en") if isinstance(label, dict) else label
        if isinstance(en, str) and en.strip().lower() == low:
            return cid
        if cid.strip().lower() == low:
            return cid
    return None


def _rewrite_column_refs(payload: dict[str, Any], table: dict[str, Any]) -> dict[str, Any]:
    out = json.loads(json.dumps(payload))

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            return {k: walk(v) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(v) for v in node]
        if isinstance(node, str):
            resolved = _resolve_column_id(table, node)
            return resolved if resolved is not None else node
        return node

    params = out.get("ApiParams")
    if isinstance(params, dict):
        out["ApiParams"] = {k: walk(v) for k, v in params.items()}
    return out


def _pick_table_id(form: dict[str, Any], instruction: str) -> str | None:
    index = build_index(form)
    for m in _TABLE_RE.finditer(instruction or ""):
        cand = m.group("id") or m.group("id2")
        if cand and index.get_field(cand) and index.get_field(cand).node.get("type") == "table":
            return cand
    return None


def _pick_trigger_column(table: dict[str, Any], instruction: str) -> dict[str, Any] | None:
    cols = _column_list(table)
    triggers = [c for c in cols if str(c.get("type") or "") in _API_TRIGGER_TYPES]
    if not triggers:
        return None
    text = instruction or ""
    for m in _TRIGGER_RE.finditer(text):
        cand = m.group("id") or m.group("id2")
        if not cand:
            continue
        for col in triggers:
            if str(col["id"]) == cand or str(col["id"]).strip() == cand.strip():
                return col
    return None


def try_apply_table_api_payload_update(
    form: dict[str, Any],
    instruction: str,
) -> tuple[dict[str, Any], list[str]] | None:
    """
    If the prompt names a table + API-trigger column and pastes an API envelope,
    set that column's api_config.payload_mapping. Returns None when unmatched.
    """
    if looks_like_section_reorder(instruction):
        return None
    if extract_pasted_section(instruction) is not None:
        return None
    if not _INTENT_RE.search(instruction or ""):
        return None
    payload = extract_api_payload(instruction)
    if payload is None:
        return None
    table_id = _pick_table_id(form, instruction)
    if not table_id:
        return None
    table = _table_field(form, table_id)
    if table is None:
        return None
    column = _pick_trigger_column(table, instruction)
    if column is None:
        return None

    mapping = _rewrite_column_refs(payload, table)
    ops = [
        Op(
            type=OpType.SET_COLUMN_PROP,
            table_id=table_id,
            field_id=str(column["id"]),
            property="api_config",
            value={"payload_mapping": mapping},
        )
    ]
    applied = apply_change_set(form, ops)
    if not applied.ok:
        return None
    warnings = [
        f"Updated payload_mapping on table '{table_id}' column '{column['id']}' "
        "(API trigger)."
    ]
    return applied.form, warnings
