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


def _fill_locale(value: Any) -> None:
    """Compact generate may omit empty pa/hi; keep LocalizedText shape stable."""
    if isinstance(value, dict) and str(value.get("en") or "").strip():
        value.setdefault("pa", "")


def ensure_form_l1_defaults(form: dict[str, Any]) -> None:
    """
    In-place stubs that satisfy structural checks the model often misses.

    Does not weaken L2 (option integers, unique ids, dangling refs).
    """
    for section in form.get("sections") or []:
        if isinstance(section, dict):
            _fill_locale(section.get("title"))

    for field in _walk_fields(form):
        if not isinstance(field, dict):
            continue
        fid = str(field.get("id") or "").strip()
        ftype = field.get("type")
        if ftype != "line_break":
            label = field.get("label")
            if not isinstance(label, dict):
                field["label"] = {"en": _en_from_id(fid), "pa": ""}
            elif not str(label.get("en") or "").strip():
                label["en"] = _en_from_id(fid)
            _fill_locale(field.get("label"))

        for opt in field.get("options") or []:
            if isinstance(opt, dict):
                _fill_locale(opt.get("label"))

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

    _fix_en_to_pa_transliteration(form)


def _english_twin_id(pa_id: str) -> str | None:
    fid = (pa_id or "").strip()
    if fid.endswith("_pa"):
        return fid[:-3]
    lowered = fid.lower()
    if lowered.endswith("_punjabi"):
        return fid[: -len("_punjabi")] + "_english"
    if "punjabi" in lowered:
        return re.sub(r"punjabi", "english", fid, flags=re.IGNORECASE)
    return None


def _is_punjabi_field(field: dict[str, Any]) -> bool:
    fid = str(field.get("id") or "").lower()
    if fid.endswith("_pa") or "punjabi" in fid:
        return True
    label = field.get("label") if isinstance(field.get("label"), dict) else {}
    en = str(label.get("en") or "").lower()
    return "punjabi" in en or "ਪੰਜਾਬੀ" in en


def _fix_en_to_pa_transliteration(form: dict[str, Any]) -> None:
    """Transliteration is enabled on English; target is the Punjabi field id."""
    for section in form.get("sections") or []:
        if not isinstance(section, dict):
            continue
        fields = [f for f in (section.get("fields") or []) if isinstance(f, dict)]
        by_id = {str(f.get("id") or ""): f for f in fields if f.get("id")}
        for pa in fields:
            if not _is_punjabi_field(pa):
                continue
            pa_id = str(pa.get("id") or "")
            en_id = _english_twin_id(pa_id)
            en = by_id.get(en_id or "")
            if en is None:
                continue
            en["transliteration"] = True
            en["transliterationField"] = pa_id
            pa.pop("transliteration", None)
            pa.pop("transliterationField", None)
            pa.pop("transliterationWhen", None)
