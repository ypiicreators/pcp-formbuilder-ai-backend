"""Reject dummy / non-form uploads so extract never invents a fake field list."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.core.doc_spec_parser import ParsedFieldSpec

NOT_A_FORM_MESSAGE = (
    "This document does not look like a form or field specification. "
    "Upload an application form or a Field Name | Type spec table."
)

_LOREM = re.compile(
    r"lorem ipsum|dolor sit amet|consectetur adipiscing|nunc ac faucibus",
    re.I,
)
_JUNK_FIELD = re.compile(
    r"^(lorem|ipsum|dolor|sit|amet|column\s*\d+|row\s*\d+|n/?a)$",
    re.I,
)
_FORM_HINT = re.compile(
    r"applicant|beneficiary|aadhaar|aadhar|declaration|date of birth|"
    r"field\s*name|mandatory|dropdown|textbox|pincode|pin code|mobile|"
    r"gender|father|mother|address|document|photograph|live.?capture|"
    r"आवेदक|लाभार्थी|घोषणा|जन्म|आधार|"
    r"ਅਰਜ਼ੀ|ਲਾਭਪਾਤਰੀ|ਘੋਸ਼ਣਾ",
    re.I,
)
_INDIC = re.compile(r"[\u0900-\u097F\u0A00-\u0A7F]")


def document_is_not_a_form(text: str | None) -> str | None:
    """
    Return an error message when extracted text is dummy/prose, else None.

    Typed spec tables and real applications (including Indic script) pass.
    """
    raw = (text or "").strip()
    if not raw:
        return None
    if _LOREM.search(raw):
        return NOT_A_FORM_MESSAGE
    if _FORM_HINT.search(raw):
        return None
    if _INDIC.search(raw):
        return None
    letters = sum(1 for c in raw if c.isalpha())
    if letters >= 200:
        return NOT_A_FORM_MESSAGE
    return None


def spec_looks_like_junk(parsed: ParsedFieldSpec | None) -> bool:
    """True when extract invented placeholder names (Column 1, Lorem, …)."""
    if parsed is None or not parsed.sections:
        return False
    names = [f.name.strip() for s in parsed.sections for f in s.fields]
    if not names:
        return True
    junk = sum(1 for n in names if _JUNK_FIELD.match(n) or _LOREM.search(n))
    return junk * 2 >= len(names)
