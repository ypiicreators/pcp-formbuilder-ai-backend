"""
Lift screenshot/caption visibility rules onto SpecField.dependency.

Word screenshot packs often spell conditions in prose:

  If the selected payment mode is Challan, three additional fields should be
  displayed: Challan No., Challan Date, and Bank Name.

Spec extract historically only emitted [name, type], so those rules never reached
enrich (plain text/date fields are skipped unless they have a dependency). This
module copies the rules onto matching fields before the skeleton is built.
"""

from __future__ import annotations

import re
from dataclasses import replace

from app.core.doc_spec_parser import ParsedFieldSpec, SpecField, SpecSection

_EMPTY = frozenset({"—", "-", "–", "", "n/a", "na", "none"})

# "If the selected payment mode is Challan, ... displayed: A, B, and C."
_IF_DISPLAYED = re.compile(
    r"if(?:\s+the)?(?:\s+selected)?\s+(?P<ctrl>.+?)\s+is\s+(?P<val>[^,:\n]+)\s*,\s*"
    r"(?:[^\n]*?(?:additional\s+)?fields?\s+should\s+be\s+displayed:?\s*)"
    r"(?P<fields>.+)",
    re.IGNORECASE,
)
# "If Payment Mode is Challan: Challan No., Challan Date, Bank Name"
_IF_COLON = re.compile(
    r"if(?:\s+the)?(?:\s+selected)?\s+(?P<ctrl>.+?)\s+is\s+(?P<val>[^:\n]+):\s*"
    r"(?P<fields>.+)",
    re.IGNORECASE,
)
# "Challan No. | visible when Payment Mode is Challan"
_VISIBLE_PIPE = re.compile(
    r"(?P<fields>.+?)\s*\|\s*visible\s+when\s+(?P<ctrl>.+?)\s+is\s+(?P<val>.+)",
    re.IGNORECASE,
)


def apply_caption_conditions(
    parsed: ParsedFieldSpec | None, text: str | None
) -> ParsedFieldSpec | None:
    """Return a copy of `parsed` with caption/transcript If-rules on field.dependency."""
    if parsed is None or not (text or "").strip():
        return parsed
    rules = _parse_condition_rules(text or "")
    if not rules:
        return parsed

    fields = [f for s in parsed.sections for f in s.fields]
    extras: dict[int, list[str]] = {}
    for ctrl_name, value, field_names in rules:
        controller = _match_field(ctrl_name, fields)
        if controller is None:
            continue
        note = f"Visible when {controller.name} is {value.strip()}"
        for raw_name in field_names:
            target = _match_field(raw_name, fields, exclude=controller)
            if target is None:
                continue
            idx = id(target)
            extras.setdefault(idx, [])
            if note not in extras[idx]:
                extras[idx].append(note)

    if not extras:
        return parsed

    new_sections: list[SpecSection] = []
    for sec in parsed.sections:
        new_fields: list[SpecField] = []
        for fld in sec.fields:
            notes = extras.get(id(fld))
            if not notes:
                new_fields.append(fld)
                continue
            existing = (fld.dependency or "").strip()
            if existing and existing.lower() not in _EMPTY:
                merged = existing
                for n in notes:
                    if n.lower() not in merged.lower():
                        merged = f"{merged}; {n}"
            else:
                merged = "; ".join(notes)
            new_fields.append(replace(fld, dependency=merged))
        new_sections.append(replace(sec, fields=new_fields))
    return replace(parsed, sections=new_sections)


def _parse_condition_rules(text: str) -> list[tuple[str, str, list[str]]]:
    out: list[tuple[str, str, list[str]]] = []
    for raw in text.splitlines():
        line = " ".join(raw.split()).strip().strip("-•*")
        if not line:
            continue
        m = (
            _IF_DISPLAYED.search(line)
            or _IF_COLON.search(line)
            or _VISIBLE_PIPE.search(line)
        )
        if not m:
            continue
        ctrl = _clean_controller(m.group("ctrl"))
        val = m.group("val").strip().strip(".")
        names = _split_field_names(m.group("fields"))
        if ctrl and val and names:
            out.append((ctrl, val, names))
    return out


def _clean_controller(raw: str) -> str:
    text = (raw or "").strip()
    text = re.sub(r"^(the\s+)?selected\s+", "", text, flags=re.I)
    return text.strip()


def _split_field_names(blob: str) -> list[str]:
    text = (blob or "").strip().rstrip(".")
    text = re.sub(r"\b(three|two|one|additional)\s+fields?\b", "", text, flags=re.I)
    text = re.sub(r"\ban?\s+additional\s+field\s+should\s+be\s+displayed:?\s*", "", text, flags=re.I)
    parts = re.split(r"\s*(?:,|&| and )\s*", text)
    names: list[str] = []
    for p in parts:
        n = re.sub(r"^(and|or)\s+", "", p.strip(" .;:"), flags=re.I).strip()
        if n and n.lower() not in {"displayed", "fields", "field"}:
            names.append(n)
    return names


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (name or "").lower())


def _match_field(
    needle: str, fields: list[SpecField], *, exclude: SpecField | None = None
) -> SpecField | None:
    want = _norm(needle)
    if not want:
        return None
    scored: list[tuple[int, SpecField]] = []
    for fld in fields:
        if exclude is not None and fld is exclude:
            continue
        have = _norm(fld.name)
        if not have:
            continue
        if want == have:
            scored.append((0, fld))
        elif want in have or have in want:
            scored.append((1, fld))
    if not scored:
        return None
    scored.sort(key=lambda pair: (pair[0], abs(len(_norm(pair[1].name)) - len(want))))
    return scored[0][1]
