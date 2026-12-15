"""Mechanical L1 defaults so generate/document skip an LLM repair round-trip."""

from __future__ import annotations

import re
from typing import Any

from app.kb.binder import _walk_fields
from app.validation.schema import OPTION_BEARING_TYPES

_SLUG_RE = re.compile(r"[_\-]+")
_FILE_UPLOAD_TYPES = frozenset({"file", "live_capture", "live_capture_general"})
# Match admin fieldDefaults.ts (file type).
_DEFAULT_ALLOWED_TYPES = ["pdf", "jpg", "jpeg", "png"]
_DEFAULT_MIN_SIZE_KB = 500
_DEFAULT_MAX_SIZE_MB = 3
_DEFAULT_MAX_FILES = 1
# Models often emit maxSizeKB: 5 meaning 5 MB, or maxSizeMB: 5 from older prompts.
_LEGACY_LLM_MAX_MB = 5
_MIN_LEGIT_MAX_SIZE_KB = 1024


def _en_from_id(field_id: str) -> str:
    text = _SLUG_RE.sub(" ", (field_id or "").strip()).strip()
    return text[:1].upper() + text[1:] if text else "Field"


def _coerce_positive_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        n = int(value)
        return n if n > 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        n = int(value.strip())
        return n if n > 0 else None
    return None


def _normalize_file_max_size(field: dict[str, Any]) -> None:
    """Citizen forms use maxSizeMB (builder default 3). LLM often sets maxSizeKB: 5."""
    mkb = _coerce_positive_int(field.get("maxSizeKB"))
    mmb = _coerce_positive_int(field.get("maxSizeMB"))

    misplaced_mb_in_kb = False
    if mkb is not None and mkb < _MIN_LEGIT_MAX_SIZE_KB:
        misplaced_mb_in_kb = True
        field.pop("maxSizeKB", None)
        if mmb is None:
            mmb = mkb

    if misplaced_mb_in_kb and mmb == _LEGACY_LLM_MAX_MB:
        mmb = _DEFAULT_MAX_SIZE_MB

    if mmb == _LEGACY_LLM_MAX_MB:
        mmb = _DEFAULT_MAX_SIZE_MB

    if mmb is None:
        mmb = _DEFAULT_MAX_SIZE_MB

    field["maxSizeMB"] = mmb
    field.pop("maxSizeKB", None)


def _ensure_file_upload_defaults(field: dict[str, Any]) -> None:
    ftype = field.get("type")
    if ftype not in _FILE_UPLOAD_TYPES:
        return
    allowed = field.get("allowedTypes")
    if not isinstance(allowed, list) or not allowed:
        field["allowedTypes"] = list(_DEFAULT_ALLOWED_TYPES)
    _normalize_file_max_size(field)
    if field.get("minSizeKB") is None and field.get("MinsizeInKB") is None:
        field["minSizeKB"] = _DEFAULT_MIN_SIZE_KB
    if field.get("maxFiles") is None:
        field["maxFiles"] = _DEFAULT_MAX_FILES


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

        _ensure_file_upload_defaults(field)
        if ftype == "table":
            for col in field.get("columns") or []:
                if isinstance(col, dict):
                    _ensure_file_upload_defaults(col)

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
