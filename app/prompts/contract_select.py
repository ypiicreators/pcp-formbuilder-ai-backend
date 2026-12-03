"""
Choose which FEATURE_CONTRACTS to attach to the system prompt.

The core schema (types, LocalizedText, hard rules) is always sent. The 29
worked examples are large; sending all of them is required for documents and
open-ended "build this service" generates. Narrow "add a section/field" and
typical edits only get the common bilingual/visibility chapters plus any
chapter the prompt or existing form actually needs.

When unsure, this module returns ALL contracts (correctness over token savings).
"""

from __future__ import annotations

import re
from typing import Any

from app.kb.binder import _walk_fields
from app.prompts.constants import FEATURE_CONTRACTS

# --- Per-contract routing (name must match FEATURE_CONTRACTS[].name exactly) --

#: Always included on slim prompts (Punjab forms: bilingual labels, show/hide).
_COMMON: frozenset[str] = frozenset(
    {
        "Transliteration (script conversion, e.g. English -> Punjabi)",
        "Translation (Bhashini NMT -- meaning-based, DIFFERENT from transliteration)",
        "Default value / pre-fill on form load",
        "Conditional auto-fill (fill a field based on another field's value)",
        "Conditional visibility / enable-disable",
        "Field dependencies",
        "Text hygiene (trim / capitalize)",
        "Required-when expression",
    }
)

#: Extra chapters keyed by prompt / form signals.
_KEYWORD_CHAPTERS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"\b(concatenat|join fields|full name from)\b", re.I),
        "Concatenate fields",
    ),
    (
        re.compile(r"\b(formula|calculated field|compute(?:d)? field)\b", re.I),
        "Calculated field (formula)",
    ),
    (
        re.compile(r"\b(age|date[- ]difference|calculateage)\b", re.I),
        "Age / date-difference display",
    ),
    (
        re.compile(
            r"\b(table|rows?|columns?|showtotal|show total|repeating)\b", re.I
        ),
        "Table field configuration (row actions, keys, validators, columns)",
    ),
    (
        re.compile(r"\b(date|datetime|time field|calendar|dob|date of birth)\b", re.I),
        "Date / datetime / time field settings",
    ),
    (
        re.compile(
            r"\b(minage|maxage|futureonly|pastonly|working days|weekend)\b", re.I
        ),
        "Date / time validators",
    ),
    (
        re.compile(
            r"\b(datasource|geo|district|tehsil|block|village|dropdown api|"
            r"api options)\b",
            re.I,
        ),
        "Select options from an API (datasource)",
    ),
    (
        re.compile(r"\b(html content|htmldescription|rich text note)\b", re.I),
        "HTML description",
    ),
    (
        re.compile(
            r"\b(file|upload|scan|ocr|live capture|photo|document upload)\b", re.I
        ),
        "File upload / live capture",
    ),
    (
        re.compile(r"\b(profile autofill|autofill from profile)\b", re.I),
        "Autofill from citizen profile",
    ),
    (
        re.compile(r"\b(aadhaar|aadhar|ekyc|e-kyc)\b", re.I),
        "Autofill from Aadhaar eKYC",
    ),
    (
        re.compile(r"\b(pan verification|autofill from pan|\bpan\b)\b", re.I),
        "Autofill from PAN verification",
    ),
    (
        re.compile(r"\bhighlight\b", re.I),
        "Highlight rules",
    ),
    (
        re.compile(r"\b(api_trigger|lookup button|verify button|fetch from api)\b", re.I),
        "API trigger (button / auto / form_load)",
    ),
    (
        re.compile(r"\b(computed_table|computed table)\b", re.I),
        "Computed table",
    ),
    (
        re.compile(r"\b(form_field|options from (another |the )?table)\b", re.I),
        "Select options from another table (form_field datasource)",
    ),
    (
        re.compile(r"\b(configuration column|configoptions)\b", re.I),
        "Configuration column",
    ),
    (
        re.compile(r"\b(otp|one[- ]time password|mobile verification)\b", re.I),
        "OTP field",
    ),
    (
        re.compile(r"\b(declaration|verify_declaration|constants)\b", re.I),
        "Form-level extras (constants, declaration, cross-field table target)",
    ),
]

_NARROW_ADD = re.compile(
    r"\b(add|create|insert|include|put|make|new)\b.{0,120}\b"
    r"(section|sub[- ]?section|field|fields|column)\b",
    re.I | re.S,
)

_OPEN_ENDED_GENERATE = re.compile(
    r"\b(form for|application for|scheme|certificate|service)\b",
    re.I,
)


def all_contract_names() -> list[str]:
    return [str(f["name"]) for f in FEATURE_CONTRACTS]


def select_contract_names(
    user_text: str = "",
    *,
    mode: str = "generate",
    form: dict[str, Any] | None = None,
) -> list[str]:
    """
    Names of FEATURE_CONTRACTS to render. Order matches FEATURE_CONTRACTS.

    document  -> all
    generate  -> all unless the ask is a clearly scoped add-section/add-field
    edit      -> common + prompt hits + features already on the form
    """
    names = all_contract_names()
    mode_key = (mode or "generate").lower()

    if mode_key in {"document", "full", "spec"}:
        return names

    text = user_text or ""

    if mode_key == "generate":
        if _OPEN_ENDED_GENERATE.search(text) or not _NARROW_ADD.search(text):
            return names
        return _ordered(_slim_names(text, form=None))

    # edit
    return _ordered(_slim_names(text, form=form))


def _slim_names(text: str, form: dict[str, Any] | None) -> set[str]:
    picked: set[str] = set(_COMMON)
    hay = text
    if form:
        hay = f"{text}\n{_form_feature_haystack(form)}"
    for pattern, name in _KEYWORD_CHAPTERS:
        if pattern.search(hay):
            picked.add(name)
    known = set(all_contract_names())
    return {n for n in picked if n in known}


def _ordered(picked: set[str]) -> list[str]:
    return [n for n in all_contract_names() if n in picked]


def _form_feature_haystack(form: dict[str, Any]) -> str:
    """Keywords derived from what the existing form already uses."""
    bits: list[str] = []
    for field in _walk_fields(form):
        bits.extend(_node_signals(field))
        for col in field.get("columns") or []:
            if isinstance(col, dict):
                bits.extend(_node_signals(col))
    return " ".join(bits)


def _node_signals(node: dict[str, Any]) -> list[str]:
    out: list[str] = []
    t = str(node.get("type") or "")
    if t:
        out.append(t)
    if t in {"table", "computed_table", "verification"}:
        out.append("table")
    if t == "computed_table":
        out.append("computed_table")
    if t in {"file", "live_capture"}:
        out.append("file upload")
    if node.get("OCR") or node.get("autofillFromOCR"):
        out.append("ocr")
    if node.get("transliteration"):
        out.append("transliteration punjabi")
    if node.get("translation"):
        out.append("translation")
    if node.get("datasource"):
        ds = node["datasource"]
        if isinstance(ds, dict) and ds.get("type") == "form_field":
            out.append("form_field")
        else:
            out.append("datasource")
    if node.get("api_config") or t in {"api_trigger", "_api_trigger", "button"}:
        out.append("api_trigger lookup button")
    if node.get("autoFillFormAadharEkyc") or "aadhaar" in t or "ekyc" in t:
        out.append("aadhaar ekyc")
    if node.get("autoFillFormPan") or t == "pan_verification":
        out.append("pan")
    if node.get("autofillFromProfile"):
        out.append("profile autofill")
    if node.get("htmlContent") or t == "htmlDescription":
        out.append("html content")
    if node.get("highlightRules"):
        out.append("highlight")
    if t == "otp" or "otp" in t or t in {"mobile_verification", "in_form_login"}:
        out.append("otp mobile verification")
    if t in {"date", "datetime", "time"}:
        out.append("date")
    if node.get("formula"):
        out.append("formula")
    if node.get("concatenateFields"):
        out.append("concatenate")
    if node.get("computation"):
        out.append("computed_table")
    return out
