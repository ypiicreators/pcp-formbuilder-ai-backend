"""Label-based field types for citizen application PDFs (values are sample data, not types)."""

from __future__ import annotations

import re

from app.prompts.constants import ALLOWED_FIELD_TYPES

_ALLOWED_LOWER = {t.lower() for t in ALLOWED_FIELD_TYPES}
_TYPE_ALIASES = frozenset(
    {
        "dropdown",
        "drop down",
        "textbox",
        "text box",
        "textbox",
        "calender",
        "calendar",
        "mobile",
        "mobile_number",
        "string",
    }
)

# Displayed answers / placeholders on filled forms — not builder types.
_SAMPLE_VALUE_RE = re.compile(
    r"^("
    r"male|female|other|transgender|"
    r"married|unmarried|widow|widower|divorced|"
    r"urban|rural|"
    r"yes|no|"
    r"punjab|haryana|delhi|"
    r"\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|"
    r"\d{6}|"
    r"\d{10}|"
    r"[\w\s.'()-]{1,48}"
    r")$",
    re.IGNORECASE,
)


def is_known_field_type(raw: str) -> bool:
    key = (raw or "").strip().lower()
    if not key:
        return False
    if key in _ALLOWED_LOWER or key in _TYPE_ALIASES:
        return True
    from app.core.spec_skeleton import normalize_field_type

    if normalize_field_type(raw) != "text":
        return True
    return key in {"text", "textarea"}


def looks_like_sample_field_value(value: str) -> bool:
    """True when text after a label colon looks like filled-in data, not a control type."""
    text = (value or "").strip()
    if not text or len(text) > 120:
        return False
    if is_known_field_type(text):
        return False
    low = text.lower()
    if any(
        tok in low
        for tok in (
            "mandatory",
            "optional",
            "depends on",
            "dropdown",
            "textbox",
            "checkbox",
        )
    ):
        return False
    return bool(_SAMPLE_VALUE_RE.match(text))


_DOB_LABEL_RE = re.compile(
    r"\b(date\s+of\s+birth|\bdob\b|ਜਨਮ\s*ਦੀ\s*ਤਾਰੀਖ|ਜਨਮ\s*ਤਾਰੀਖ)",
    re.IGNORECASE,
)


def looks_like_date_of_birth_label(name: str) -> bool:
    """True when the printed label is Date of Birth / DOB, not a photo box."""
    return bool(_DOB_LABEL_RE.search(name or ""))


def canonical_type_for_label(name: str, section_title: str = "") -> str:
    """Best-effort control type from label (+ section) before KB identity runs."""
    sec = (section_title or "").lower()
    n = (name or "").strip().lower()
    n = re.sub(r"\s*\((english|punjabi|ਪੰਜਾਬੀ)\)\s*", "", n, flags=re.IGNORECASE).strip()
    if looks_like_date_of_birth_label(n):
        return "date"
    if "document" in sec or any(
        h in n
        for h in (
            "application form",
            "copy of",
            "proof",
            "letter",
            "site plan",
            "photograph",
            "document",
        )
    ):
        return "file"
    if "email" in n:
        return "email"
    if "mobile" in n or "phone" in n or n.endswith(" contact number"):
        return "phone"
    if "pincode" in n or "pin code" in n or n == "pin":
        return "pincode"
    if "date of birth" in n or n in {"dob", "date of birth"} or (
        "date" in n and "update" not in n
    ):
        return "date"
    if n in {
        "gender",
        "marital status",
        "nomenclature",
        "state",
        "district",
        "tehsil",
        "region",
        "village",
        "police station",
        "relation",
        "relationship",
        "category",
        "caste",
        "nationality",
    }:
        return "select"
    if "region" in n:
        return "radio"
    if "address" in n and "email" not in n:
        return "textarea"
    return "text"