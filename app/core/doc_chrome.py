"""Drop document chrome so it never becomes Form Builder fields."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.core.doc_spec_parser import ParsedFieldSpec, SpecField, SpecSection

_EXACT = frozenset(
    {
        "or",
        "and",
        "dd",
        "mm",
        "yy",
        "yyyy",
        "20yy",
        "20yyyy",
        "d",
        "m",
        "y",
    }
)

_PHOTO_PATTERNS = (
    re.compile(r"^size\s*[–\-]", re.I),
    re.compile(r"^\d+(\.\d+)?\s*x\s*\d+", re.I),
    re.compile(r"passport\s*size", re.I),
    re.compile(r"beneficiary\s+colou?r", re.I),
    re.compile(r"colou?r\s+photo", re.I),
    re.compile(r"affix.{0,24}photo", re.I),
    re.compile(r"paste.{0,24}photo", re.I),
)

_SOURCE_PHOTO = re.compile(
    r"passport\s*size|colou?r\s+photo|\bphotograph\b|affix.{0,20}photo|"
    r"size\s*[–\-]\s*\d",
    re.I,
)

_PATTERNS = (
    re.compile(r"^(dd|mm|yy|yyyy)(\s*[/\-\s]\s*(dd|mm|yy|yyyy))+$", re.I),
    re.compile(r"please\s+tick", re.I),
    re.compile(r"^i\s+hereby\b", re.I),
    re.compile(r"^_{3,}$"),
    re.compile(r"^[\W_]+$"),
    re.compile(r"^application\s+form\s*[–\-]", re.I),
    re.compile(r"^\(?\s*in case of minor", re.I),
    re.compile(r"^year of$", re.I),
    re.compile(r"^no\.?\s+and attach", re.I),
)


def is_photo_instruction(name: str) -> bool:
    """Printed photo-box chrome (size, affix photo) — not a typed field."""
    text = " ".join((name or "").split()).strip(" :-")
    return any(p.search(text) for p in _PHOTO_PATTERNS)


def is_photo_slot_name(name: str) -> bool:
    """A real photo field (Photograph) — not a photocopy/proof upload."""
    n = (name or "").lower()
    if "copy of" in n or "proof" in n or "photocop" in n:
        return False
    return bool(re.search(r"\b(photo|photograph)\b", n))


def is_chrome_field_name(name: str) -> bool:
    """True when `name` is layout chrome, not a citizen input."""
    text = " ".join((name or "").split()).strip(" :-")
    if len(text) <= 1:
        return True
    if text.lower() in _EXACT:
        return True
    tokens = text.lower().split()
    if tokens and all(t in _EXACT for t in tokens):
        return True
    if is_photo_instruction(text):
        return True
    return any(p.search(text) for p in _PATTERNS)


def _photo_label(section_title: str) -> str:
    title = (section_title or "").strip() or "Applicant"
    low = title.lower()
    if "beneficiar" in low:
        return "Beneficiary Photo"
    if "applicant" in low:
        return "Applicant Photo"
    first = title.replace("_", " ").split()[0].title()
    return f"{first} Photo"


def _live_capture_field(label: str):
    from app.core.doc_spec_parser import SpecField

    return SpecField(name=label, field_type="live_capture", raw_line=label)


def _promote_photo_field(field):
    from app.core.doc_spec_parser import SpecField

    if field.field_type in {"live_capture", "live_capture_general"}:
        return field
    guessed = (field.field_type or "text").strip().lower()
    if is_photo_slot_name(field.name) and guessed in {"text", "textarea", ""}:
        return SpecField(
            name=field.name.strip() or "Photo",
            field_type="live_capture",
            mandatory=field.mandatory,
            dependency=field.dependency,
            raw_line=field.raw_line or field.name,
        )
    return field


def filter_spec_chrome(parsed: ParsedFieldSpec) -> ParsedFieldSpec | None:
    """Remove chrome; turn photo-size boxes into one live_capture per section."""
    from app.core.doc_spec_parser import ParsedFieldSpec, SpecSection

    sections: list[SpecSection] = []
    for sec in parsed.sections:
        saw_photo = False
        kept: list[SpecField] = []
        for field in sec.fields:
            if is_photo_instruction(field.name):
                saw_photo = True
                continue
            if is_chrome_field_name(field.name):
                continue
            promoted = _promote_photo_field(field)
            if promoted.field_type in {"live_capture", "live_capture_general"}:
                saw_photo = True
            kept.append(promoted)
        has_capture = any(
            f.field_type in {"live_capture", "live_capture_general"} for f in kept
        )
        if saw_photo and not has_capture:
            kept.insert(0, _live_capture_field(_photo_label(sec.title)))
        if kept:
            sections.append(
                SpecSection(number=sec.number, title=sec.title, fields=kept)
            )
    if len(sections) < 1:
        return None
    total = sum(len(s.fields) for s in sections)
    if total < 1:
        return None
    return ParsedFieldSpec(
        sections=sections,
        service_name=parsed.service_name,
        cross_field_validators=parsed.cross_field_validators,
    )


def ensure_live_capture_photos(
    parsed: ParsedFieldSpec | None,
    source_text: str | None = None,
) -> ParsedFieldSpec | None:
    """If the source shows a photo box and extract omitted it, add live_capture."""
    if parsed is None:
        return None
    cleaned = filter_spec_chrome(parsed)
    if cleaned is None:
        return None
    if any(
        f.field_type in {"live_capture", "live_capture_general"}
        for s in cleaned.sections
        for f in s.fields
    ):
        return cleaned
    if not _SOURCE_PHOTO.search(source_text or ""):
        return cleaned
    from app.core.doc_spec_parser import ParsedFieldSpec, SpecSection

    target_i = 0
    for i, sec in enumerate(cleaned.sections):
        if "beneficiar" in sec.title.lower() or "applicant" in sec.title.lower():
            target_i = i
            break
    sections = []
    for i, sec in enumerate(cleaned.sections):
        fields = list(sec.fields)
        if i == target_i:
            fields.insert(0, _live_capture_field(_photo_label(sec.title)))
        sections.append(SpecSection(number=sec.number, title=sec.title, fields=fields))
    return ParsedFieldSpec(
        sections=sections,
        service_name=cleaned.service_name,
        cross_field_validators=cleaned.cross_field_validators,
    )
