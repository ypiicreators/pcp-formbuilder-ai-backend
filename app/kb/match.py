"""Select KB entries relevant to a user prompt."""

from __future__ import annotations

import json
import re
from typing import Any

MODE_MAP = {
    "generate": "generate",
    "generate_from_description": "generate",
    "edit": "edit",
    "edit_existing": "edit",
    "document": "document",
}

OPTION_FIELD_TYPES = frozenset({"select", "multiselect", "radio", "checkbox"})

# Natural-language synonyms for field types so prompts like "gender dropdown"
# score higher on select-typed entries without needing keyword spam in the KB.
_FIELD_TYPE_SYNONYMS: dict[str, tuple[str, ...]] = {
    "select": ("dropdown", "drop-down", "drop down", "select", "list"),
    "multiselect": ("multi-select", "multiselect", "multi select"),
    "radio": ("radio", "yes/no", "yes or no"),
    "checkbox": ("checkbox", "check box", "tick"),
    "pincode": ("pincode", "pin code", "postal code"),
    "phone": ("phone", "mobile", "contact number"),
    "file": ("upload", "attachment", "document", "file"),
    "live_capture": ("photo", "photograph", "selfie", "camera", "live capture"),
    "date": ("date", "dob", "date of birth", "calendar"),
}


def _score_entry(
    e: dict[str, Any],
    text_l: str,
    mode_key: str,
) -> tuple[bool, int]:
    """Return (matched, relevance_score) for a single KB entry."""
    # Follow-up questions and insert bundles are consumed by the
    # recommendation engine, not injected into the LLM prompt.
    if e.get("kind") in ("recommendation", "bundle"):
        return False, 0
    # Edit: policies only. API/template payloads in the prompt cause the
    # model to restamp datasources/validators on every matching field.
    # Bind still applies those entries onto *new* fields after addField.
    if mode_key == "edit" and e.get("kind") in ("api_endpoint", "template"):
        return False, 0
    applies = e.get("appliesTo") or {}
    modes = applies.get("modes") or []
    if modes and mode_key not in modes:
        return False, 0

    keywords = [str(k).lower() for k in (applies.get("keywords") or []) if k]
    field_types = [str(ft).lower() for ft in (applies.get("fieldTypes") or []) if ft]
    key_l = str(e.get("key") or "").lower()

    key_hit = bool(key_l and key_l in text_l)
    kw_hits = sum(1 for k in keywords if k in text_l)
    ft_hits = 0
    for ft in field_types:
        syns = _FIELD_TYPE_SYNONYMS.get(ft, (ft,))
        if ft in text_l or any(s in text_l for s in syns):
            ft_hits += 1

    if e.get("kind") == "policy":
        # Policies with only fieldTypes (no keywords) are global rules for those
        # controls — include them on every form AI call (e.g. integer option values),
        # but rank explicit keyword/fieldType hits higher so budgets keep the most
        # relevant rules when the KB grows large.
        if key_hit or kw_hits or ft_hits or not keywords:
            score = (
                (100 if key_hit else 0)
                + kw_hits * 25
                + ft_hits * 12
                + (5 if not keywords and not field_types else 3)
            )
            return True, score
        return False, 0

    if key_hit or kw_hits or ft_hits:
        score = (100 if key_hit else 0) + kw_hits * 25 + ft_hits * 10
        return True, score

    return False, 0


def select_kb_entries(
    entries: list[dict[str, Any]],
    text: str,
    *,
    mode: str = "generate",
) -> list[dict[str, Any]]:
    """Return entries whose appliesTo filters match the prompt (and mode), ranked by relevance."""
    if not entries:
        return []
    text_l = (text or "").lower()
    mode_key = MODE_MAP.get(mode, mode)

    scored: list[tuple[int, int, dict[str, Any]]] = []
    for idx, e in enumerate(entries):
        matched, score = _score_entry(e, text_l, mode_key)
        if matched:
            scored.append((score, -idx, e))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [e for _, _, e in scored]


_PLACEHOLDER_RE = re.compile(r"\{([a-z_]+)\}")


def payload_roles(entry: dict[str, Any]) -> set[str]:
    """Parent-field roles an entry's payload depends on, e.g. {"state"} for {state}."""
    return set(_PLACEHOLDER_RE.findall(json.dumps(entry.get("payload") or {})))


def field_text(field: dict[str, Any]) -> str:
    label = field.get("label") or {}
    en = label.get("en") if isinstance(label, dict) else str(label)
    return f"{field.get('id', '')} {en or ''}".lower()


def field_matches_entry(
    field: dict[str, Any],
    entry: dict[str, Any],
    text_l: str,
) -> bool:
    if field.get("kbKey") == entry.get("key"):
        return True

    applies = entry.get("appliesTo") or {}
    field_types = applies.get("fieldTypes") or []
    ftype = field.get("type")
    if field_types and ftype not in field_types:
        return False
    if not field_types and ftype not in OPTION_FIELD_TYPES and entry.get("kind") == "api_endpoint":
        return False

    hay = field_text(field)
    keywords = [str(k).lower() for k in (applies.get("keywords") or [])]
    key_bits = entry.get("key", "").replace(".", " ").replace("_", " ").lower()

    # api_endpoint / template: bind to a specific field by id, label, or entry key —
    # not merely because the user prompt mentioned the keyword (that would attach
    # e.g. the district API to state + district when the prompt says "district").
    if entry.get("kind") in ("api_endpoint", "template"):
        # A parent role (e.g. "state" in {state}) names the field the list depends on,
        # not the field the list is for. Matching on it binds the district list to the
        # State field itself (and to "State of Origin").
        keywords = [k for k in keywords if k not in payload_roles(entry)]
        if keywords and any(k in hay for k in keywords if k):
            return True
        if key_bits and key_bits in hay:
            return True
        title = (entry.get("title") or "").lower()
        if title and title in hay:
            return True
        return False

    if any(k in hay or k in text_l for k in keywords if k):
        return True
    return key_bits in hay if key_bits else False