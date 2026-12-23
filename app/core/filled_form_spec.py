"""
Parse filled citizen forms (label: value) and normalize mistaken value-as-type specs.

Document uploads often show sample answers (Gender: Male, State: Punjab). Field types
must come from label heuristics and the Knowledge Base — not from displayed values.
"""

from __future__ import annotations

import re
from typing import Any

from app.core.canonical_field_labels import (
    canonical_type_for_label,
    is_known_field_type,
    looks_like_date_of_birth_label,
    looks_like_sample_field_value,
)
from app.core.doc_spec_parser import ParsedFieldSpec, SpecField, SpecSection

_LABEL_VALUE_RE = re.compile(r"^(?P<label>.+?)\s*:\s*(?P<value>.+)$")
_SECTION_NUMBERED = re.compile(r"^(\d+)\.\s+(.+)$")
_SERVICE_NAME_RE = re.compile(r"^service\s*name\s*:\s*(.+)$", re.IGNORECASE)

_TITLE_LAST_WORDS = frozenset(
    {"details", "documents", "document", "information", "declaration", "upload"}
)


def looks_like_filled_form_layout(text: str) -> bool:
    if not (text or "").strip():
        return False
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(lines) < 4:
        return False
    pipe_type_rows = sum(
        1
        for ln in lines
        if "|" in ln and re.search(r"\b(type|field\s*name)\b", ln, re.I)
    )
    if pipe_type_rows >= 1:
        return False
    label_value = 0
    for ln in lines:
        if _SECTION_NUMBERED.match(ln):
            continue
        m = _LABEL_VALUE_RE.match(ln)
        if not m:
            continue
        label = m.group("label").strip()
        value = m.group("value").strip()
        if len(label) < 2 or len(label) > 100:
            continue
        if _field_declares_control_type(ln):
            continue
        if looks_like_sample_field_value(value) or not is_known_field_type(value):
            label_value += 1
    return label_value >= 4 and label_value >= max(3, int(len(lines) * 0.2))


def _field_declares_control_type(line: str) -> bool:
    return bool(
        re.search(
            r":\s*(dropdown|select|textbox|text\s*box|textarea|checkbox|file|"
            r"date|phone|email|radio|pincode|calender|calendar)\b",
            line or "",
            re.I,
        )
    )


def _is_section_title_line(line: str) -> bool:
    if "|" in line or len(line) < 2 or len(line) > 90:
        return False
    if _LABEL_VALUE_RE.match(line) and looks_like_sample_field_value(
        _LABEL_VALUE_RE.match(line).group("value")  # type: ignore[union-attr]
    ):
        return False
    if _SECTION_NUMBERED.match(line):
        title = _SECTION_NUMBERED.match(line).group(2)  # type: ignore[union-attr]
        if _field_declares_control_type(title) or ":" in title:
            return False
        return True
    if _LABEL_VALUE_RE.match(line):
        return False
    words = re.sub(r"[^a-z0-9\s']", " ", line.lower()).split()
    if not words:
        return False
    if words[0] == "section":
        return True
    if words[-1] in _TITLE_LAST_WORDS:
        return True
    if "applicant" in line.lower() and "detail" in line.lower():
        return True
    if "beneficiary" in line.lower() and "detail" in line.lower():
        return True
    if "address" in line.lower() and any(w in words for w in ("permanent", "correspondence", "location")):
        return True
    return False


def parse_filled_form_document(text: str) -> ParsedFieldSpec | None:
    """Build a spec from label:value lines (sample values ignored for typing)."""
    if not looks_like_filled_form_layout(text):
        return None

    service_name: str | None = None
    sections: list[SpecSection] = []
    current: SpecSection | None = None
    section_num = 0

    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue

        svc = _SERVICE_NAME_RE.match(line)
        if svc:
            service_name = svc.group(1).strip()
            continue

        sec_num = _SECTION_NUMBERED.match(line)
        if sec_num and not _field_declares_control_type(line):
            title = sec_num.group(2).strip()
            if not _LABEL_VALUE_RE.match(line) or _is_section_title_line(line):
                if current is not None:
                    sections.append(current)
                section_num += 1
                current = SpecSection(number=section_num, title=title)
                continue

        if _is_section_title_line(line):
            if current is not None:
                sections.append(current)
            section_num += 1
            current = SpecSection(number=section_num, title=line)
            continue

        m = _LABEL_VALUE_RE.match(line)
        if not m:
            continue

        label = m.group("label").strip()
        value = m.group("value").strip()
        if _field_declares_control_type(line):
            ftype = value if is_known_field_type(value) else canonical_type_for_label(label)
        elif looks_like_sample_field_value(value) or not is_known_field_type(value):
            ftype = canonical_type_for_label(label, (current.title if current else "") or "")
        else:
            ftype = value

        if current is None:
            section_num += 1
            current = SpecSection(number=section_num, title="Application Details")

        current.fields.append(
            SpecField(
                name=label,
                field_type=ftype,
                raw_line=line,
            )
        )

    if current is not None:
        sections.append(current)

    sections = [s for s in sections if s.fields]
    total = sum(len(s.fields) for s in sections)
    if total < 3:
        return None
    return ParsedFieldSpec(sections=sections, service_name=service_name)


def normalize_filled_form_spec(
    parsed: ParsedFieldSpec | None,
    kb_entries: list[dict[str, Any]] | None = None,
) -> ParsedFieldSpec | None:
    """Rewrite mistaken value-as-type rows (e.g. type Male → select via label/KB)."""
    if parsed is None:
        return None

    from app.kb.identity import resolve_identity

    new_sections: list[SpecSection] = []
    changed = False
    for sec in parsed.sections:
        new_fields: list[SpecField] = []
        for fld in sec.fields:
            raw_type = (fld.field_type or "").strip()
            if looks_like_date_of_birth_label(fld.name) and raw_type.lower() not in {
                "date",
                "",
            }:
                changed = True
                new_fields.append(
                    SpecField(
                        name=fld.name,
                        field_type="date",
                        dependency=fld.dependency,
                        mandatory=fld.mandatory,
                        raw_line=fld.raw_line,
                    )
                )
                continue
            if is_known_field_type(raw_type):
                new_fields.append(fld)
                continue
            if not looks_like_sample_field_value(raw_type) and is_known_field_type(
                canonical_type_for_label(fld.name, sec.title)
            ):
                hinted = canonical_type_for_label(fld.name, sec.title)
                if raw_type.lower() == hinted.lower():
                    new_fields.append(fld)
                    continue
            hinted = canonical_type_for_label(fld.name, sec.title)
            if kb_entries:
                pin = resolve_identity(kb_entries, fld.name, hinted)
                if pin and pin.get("type"):
                    hinted = str(pin["type"])
            if hinted != raw_type:
                changed = True
            new_fields.append(
                SpecField(
                    name=fld.name,
                    field_type=hinted,
                    dependency=fld.dependency,
                    mandatory=fld.mandatory,
                    raw_line=fld.raw_line,
                )
            )
        new_sections.append(
            SpecSection(number=sec.number, title=sec.title, fields=new_fields)
        )
    if not changed:
        return parsed
    return ParsedFieldSpec(
        sections=new_sections,
        service_name=parsed.service_name,
        cross_field_validators=list(parsed.cross_field_validators or []),
    )


def try_parse_or_normalize_filled_spec(
    text: str | None,
    parsed: ParsedFieldSpec | None,
    kb_entries: list[dict[str, Any]] | None = None,
) -> ParsedFieldSpec | None:
    """Prefer deterministic filled-form parse; otherwise normalize value-as-type specs."""
    if parsed is None and text:
        filled = parse_filled_form_document(text)
        if filled is not None:
            from app.core.doc_spec_parser import _gated_spec

            parsed = _gated_spec(filled, source="filled_form")
    if parsed is not None:
        parsed = normalize_filled_form_spec(parsed, kb_entries)
    return parsed