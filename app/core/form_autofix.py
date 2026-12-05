"""Mechanical L1 defaults so generate/document skip an LLM repair round-trip."""

from __future__ import annotations

import re
from typing import Any

from app.kb.binder import _walk_fields
from app.validation.schema import OPTION_BEARING_TYPES

_SLUG_RE = re.compile(r"[_\-]+")


def _en_from_id(field_id: str) -> str:
    text = _SLUG_RE.sub(" ", (field_id or "").strip()).strip()
    return text[:1].upper() + text[1:] if text else "Field"


def ensure_form_l1_defaults(form: dict[str, Any]) -> None:
    """
    In-place stubs that satisfy structural checks the model often misses.

    Does not weaken L2 (option integers, unique ids, dangling refs).
    """
    for field in _walk_fields(form):
        if not isinstance(field, dict):
            continue
        fid = str(field.get("id") or "").strip()
        ftype = field.get("type")
        if ftype != "line_break":
            label = field.get("label")
            if not isinstance(label, dict):
                field["label"] = {"en": _en_from_id(fid)}
            elif not str(label.get("en") or "").strip():
                label["en"] = _en_from_id(fid)

        if ftype == "applying_for":
            opts = field.get("options")
            if not isinstance(opts, list) or not opts:
                field["options"] = [
                    {"value": "YES", "label": {"en": "Yes"}},
                    {"value": "NO", "label": {"en": "No"}},
                ]
            continue

        if ftype in OPTION_BEARING_TYPES and not field.get("datasource"):
            opts = field.get("options")
            if not isinstance(opts, list) or not opts:
                field["options"] = [{"value": 1, "label": {"en": "Option 1"}}]
