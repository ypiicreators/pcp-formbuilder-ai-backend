"""Mechanical L1 defaults so generate/document skip an LLM repair round-trip."""

from __future__ import annotations

import copy
import re
from typing import Any

from app.core.form_index import COLUMN_BEARING_TYPES
from app.kb.binder import _walk_fields
from app.validation.schema import OPTION_BEARING_TYPES

_SLUG_RE = re.compile(r"[_\-]+")
_FILE_UPLOAD_TYPES = frozenset({"file", "live_capture", "live_capture_general"})
# Controls that do not show an input placeholder in the citizen form.
_SKIP_PLACEHOLDER_TYPES = frozenset(
    {
        "line_break",
        "file",
        "live_capture",
        "live_capture_general",
        "checkbox",
        "toggle",
        "calculated",
        "age_display",
        "date_difference",
        "api_trigger",
        "table",
        "computed_table",
        "verification",
        "description",
        "htmlDescription",
        "declaration",
        "applying_for",
        "applicant_aadhaar_ekyc",
        "beneficiary_aadhaar_ekyc",
        "guardian_aadhaar_ekyc",
        "other_aadhaar_ekyc",
        "mobile_verification",
        "in_form_login",
        "pan_verification",
    }
)
_NESTED_INPUT_KEYS = ("mobileNumberField", "otpField")
_FILL_PLACEHOLDER_RE = re.compile(
    r"\b("
    r"add\s+(?:the\s+)?placeholders?|"
    r"fill\s+(?:(?:the|empty|missing)\s+)?placeholders?|"
    r"placeholders?\s+(?:in|for|on|to)\b|"
    r"missing\s+placeholders?"
    r")\b",
    re.IGNORECASE,
)
_PLACEHOLDER_STRUCTURAL_HINT_RE = re.compile(
    r"\b("
    r"add\s+(?:a\s+)?(?:new\s+)?(?:section|field)|remove\s+|delete\s+|"
    r"rename\s+|split\s+|replace\s+field"
    r")\b",
    re.IGNORECASE,
)
_SELECT_PLACEHOLDER_TYPES = frozenset(
    {"select", "multiselect", "radio", "date", "datetime", "time"}
)
_TYPE_PLACEHOLDER_FALLBACK = {
    "email": "Enter email",
    "phone": "Enter phone",
    "number": "Enter number",
    "textarea": "Enter text",
    "text": "Enter text",
    "select": "Select option",
    "multiselect": "Select option",
    "radio": "Select option",
    "date": "Select date",
    "datetime": "Select date and time",
    "time": "Select time",
    "pincode": "Enter PIN code",
    "aadhaar": "Enter Aadhaar number",
    "otp": "Enter OTP",
    "url": "Enter URL",
    "password": "Enter password",
    "concatenate": "Combined values will appear here",
}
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


_PA_ENTER = "ਦਰਜ ਕਰੋ"
_PA_SELECT = "ਚੁਣੋ"


def _label_locale(node: dict[str, Any], key: str) -> str:
    label = node.get("label")
    if isinstance(label, dict):
        return str(label.get(key) or "").strip()
    if key == "en" and isinstance(label, str):
        return label.strip()
    return ""


def _label_en(node: dict[str, Any]) -> str:
    return _label_locale(node, "en")


def _with_placeholder_prefix(prefix: str, label: str) -> str:
    text = label.strip()
    low = text.lower()
    if low.startswith("enter ") or low.startswith("select "):
        return text
    return f"{prefix} {text}"


def _with_pa_verb(verb: str, label: str) -> str:
    text = label.strip()
    if not text:
        return ""
    if _PA_ENTER in text or _PA_SELECT in text:
        return text
    return f"{text} {verb}"


def _placeholder_text_for(node: dict[str, Any], lang: str = "en") -> str:
    ftype = str(node.get("type") or "")
    is_select = ftype in _SELECT_PLACEHOLDER_TYPES
    if lang == "pa":
        label = _label_locale(node, "pa")
        verb = _PA_SELECT if is_select else _PA_ENTER
        return _with_pa_verb(verb, label)
    label = _label_en(node)
    if is_select:
        if label:
            return _with_placeholder_prefix("Select", label)
        return _TYPE_PLACEHOLDER_FALLBACK.get(ftype, "Select option")
    if label:
        return _with_placeholder_prefix("Enter", label)
    return _TYPE_PLACEHOLDER_FALLBACK.get(ftype, "Enter text")


def _ensure_node_placeholder(node: dict[str, Any]) -> bool:
    """Fill missing placeholder.en / placeholder.pa. Never overwrite existing text."""
    existing = node.get("placeholder")
    extra: dict[str, Any] = {}
    if isinstance(existing, str):
        en = existing.strip()
        pa = ""
    elif isinstance(existing, dict):
        en = str(existing.get("en") or "").strip()
        pa = str(existing.get("pa") or "").strip()
        extra = {k: v for k, v in existing.items() if k not in {"en", "pa"}}
    else:
        en = ""
        pa = ""
    changed = False
    if not en:
        en = _placeholder_text_for(node, "en")
        changed = True
    if not pa:
        pa_text = _placeholder_text_for(node, "pa")
        if pa_text:
            pa = pa_text
            changed = True
    node["placeholder"] = {"en": en, "pa": pa, **extra}
    return changed


def _ensure_placeholders(field: dict[str, Any]) -> int:
    n = 0
    ftype = field.get("type")
    if ftype not in _SKIP_PLACEHOLDER_TYPES:
        if _ensure_node_placeholder(field):
            n += 1
    for key in _NESTED_INPUT_KEYS:
        nested = field.get(key)
        if isinstance(nested, dict) and _ensure_node_placeholder(nested):
            n += 1
    if ftype in COLUMN_BEARING_TYPES:
        for col in field.get("columns") or []:
            if not isinstance(col, dict):
                continue
            if col.get("type") in _SKIP_PLACEHOLDER_TYPES:
                continue
            if _ensure_node_placeholder(col):
                n += 1
    return n


def fill_missing_placeholders(form: dict[str, Any]) -> int:
    """Fill empty placeholders from labels. Does not overwrite existing en text."""
    n = 0
    for field in _walk_fields(form):
        if isinstance(field, dict):
            n += _ensure_placeholders(field)
    return n


def instruction_is_placeholder_fill(instruction: str | None) -> bool:
    text = (instruction or "").strip()
    if not text or not _FILL_PLACEHOLDER_RE.search(text):
        return False
    if _PLACEHOLDER_STRUCTURAL_HINT_RE.search(text):
        return False
    return True


def try_apply_fill_placeholders_edit(
    form: dict[str, Any],
    instruction: str,
) -> tuple[dict[str, Any], list[str]] | None:
    """Fill missing Enter/Select placeholders on the imported form (0 LLM)."""
    if not instruction_is_placeholder_fill(instruction):
        return None
    working = copy.deepcopy(form)
    filled = fill_missing_placeholders(working)
    if filled == 0:
        return working, ["All input fields already have placeholders."]
    return working, [
        f"Added placeholders on {filled} field(s). Existing placeholders were left unchanged."
    ]


def ensure_form_l1_defaults(
    form: dict[str, Any],
    *,
    fill_placeholders: bool = True,
) -> None:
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

        if fill_placeholders:
            _ensure_placeholders(field)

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
    from app.kb.form_coercion import _fix_date_of_birth_fields

    fixed, _ = _fix_date_of_birth_fields(form)
    if fixed is not form:
        form["sections"] = fixed.get("sections")
        if "crossFieldValidators" in fixed:
            form["crossFieldValidators"] = fixed["crossFieldValidators"]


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
