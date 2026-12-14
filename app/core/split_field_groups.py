"""Move existing field groups into their own sections (no KB insert).

Works for any named groups on the form (address, bank, income, …). Field ids
are preserved. Add/create/insert prompts fall through so KB bundles still run.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.core.change_set import Op, OpType, apply_change_set

PERM_SECTION_ID = "permanent_address_details"
CORR_SECTION_ID = "correspondence_address_details"

_SPLIT_EXISTING_RE = re.compile(
    r"\b("
    r"split|separate|separately|"
    r"own\s+sections?|different\s+sections?|two\s+sections?|"
    r"in\s+separate\s+sections?|"
    r"take\b[\s\S]{0,120}\b(?:in|into)\s+separate|"
    r"take\b[\s\S]{0,200}\bsection\s+for\b|"
    r"take\b[\s\S]{0,200}\bfor\b[\s\S]{0,160}\band\b"
    r")\b",
    re.IGNORECASE,
)
_ADD_NEW_RE = re.compile(
    r"\b(add|insert|create|include|new|build)\b",
    re.IGNORECASE,
)

_TAKE_BODY_RE = re.compile(
    r"\b(?:please\s+|kindly\s+)?(?:take|put|move|place|keep|shift|split)\b\s+"
    r"(?:the\s+)?(?P<body>.+?)\s+"
    r"(?:in|into|to)\s+(?:their\s+|its\s+)?(?:own\s+|separate\s+|different\s+)sections?",
    re.IGNORECASE | re.DOTALL,
)
_ONE_ANOTHER_RE = re.compile(
    r"one\s+section\s+(?:of|for)\s+(?:the\s+)?(?P<a>.+?)\s+and\s+"
    r"another\s+section\s+(?:of|for)\s+(?:the\s+)?(?P<b>.+?)(?:\s*$|[.,;])",
    re.IGNORECASE | re.DOTALL,
)
_SPLIT_INTO_RE = re.compile(
    r"\bsplit\s+(?:the\s+)?(?P<body>.+?)\s+(?:in|into)\s+",
    re.IGNORECASE | re.DOTALL,
)
_TAKE_SECTION_FOR_RE = re.compile(
    r"\b(?:please\s+|kindly\s+)?take\s+(?:the\s+)?(?P<source>.+?)\s+"
    r"sections?\s+for\s+(?:the\s+)?(?P<body>.+)",
    re.IGNORECASE | re.DOTALL,
)
_TAKE_FOR_RE = re.compile(
    r"\b(?:please\s+|kindly\s+)?take\b[\s\S]{0,200}?\bfor\s+(?:the\s+)?(?P<body>.+)",
    re.IGNORECASE | re.DOTALL,
)
_JSON_NOISE_RE = re.compile(
    r"\s+(?:in|from|of)\s+this\s+json\b.*$",
    re.IGNORECASE | re.DOTALL,
)
_SOURCE_ALIASES = {
    "individual": ("profile_section", "applicant", "profile", "personal"),
    "applicant": ("profile_section", "profile"),
    "profile": ("profile_section",),
    "personal": ("profile_section",),
}

_GENERIC_TOKENS = frozenset(
    {
        "address",
        "addresses",
        "details",
        "detail",
        "information",
        "info",
        "data",
        "section",
        "sections",
        "field",
        "fields",
        "block",
        "form",
        "group",
        "groups",
    }
)
_STOP = frozenset(
    {
        "please",
        "kindly",
        "take",
        "put",
        "move",
        "place",
        "keep",
        "shift",
        "split",
        "separate",
        "separately",
        "the",
        "a",
        "an",
        "of",
        "for",
        "in",
        "into",
        "to",
        "and",
        "or",
        "their",
        "its",
        "own",
        "different",
        "two",
        "both",
        "should",
        "must",
        "means",
        "there",
        "be",
        "one",
        "another",
        "whole",
        "entire",
        "existing",
        "current",
        "with",
        "from",
        "this",
        "that",
        "these",
        "those",
        "all",
        "each",
        "respectively",
        "so",
        "that",
        "json",
    }
)
_SYN = {
    "correspondance": "correspondence",
    "correspondence": "correspondence",
}

_KNOWN_TITLES = {
    PERM_SECTION_ID: {"en": "Permanent Address", "pa": "ਸਥਾਈ ਪਤਾ"},
    CORR_SECTION_ID: {"en": "Correspondence Address", "pa": "ਪੱਤਰ-ਵਿਹਾਰ ਦਾ ਪਤਾ"},
}


@dataclass(frozen=True)
class _Group:
    phrase: str
    keys: tuple[str, ...]
    section_id: str
    title: dict[str, str]


def looks_like_split_existing_groups(instruction: str | None) -> bool:
    """True when the admin wants existing fields moved into separate sections.

    Distinct from adding canonical KB sections (add/create/insert/new).
    """
    text = (instruction or "").strip()
    if not text or not _SPLIT_EXISTING_RE.search(text):
        return False
    if _ADD_NEW_RE.search(text):
        return False
    return True


def _norm_word(word: str) -> str:
    w = (word or "").lower()
    if w in {"e-kyc", "ekyc"}:
        return "ekyc"
    return _SYN.get(w, w)


def _tokens(text: str) -> list[str]:
    t = (text or "").lower().replace("e-kyc", "ekyc")
    t = re.sub(r"\be\s+kyc\b", "ekyc", t)
    return [_norm_word(p) for p in re.findall(r"[a-z0-9]+", t)]


def _label_en(field: dict[str, Any]) -> str:
    label = field.get("label")
    if isinstance(label, dict):
        return str(label.get("en") or "")
    return str(label or "")


def _title_case(phrase: str) -> str:
    parts = [p for p in re.split(r"\s+", phrase.strip()) if p]
    return " ".join(p[:1].upper() + p[1:] if p else p for p in parts)


def _clean_phrase(raw: str) -> str:
    p = re.sub(r"\s+", " ", (raw or "").strip(" .,:;\"'"))
    p = re.sub(r"^(?:the|a|an)\s+", "", p, flags=re.I)
    p = re.sub(r"\s+sections?$", "", p, flags=re.I)
    return p.strip()


def _split_and_phrases(body: str) -> list[str]:
    parts = re.split(r"\s+and\s+(?!another\b)", body, flags=re.I)
    out: list[str] = []
    for part in parts:
        cleaned = _clean_phrase(part)
        if not cleaned:
            continue
        toks = [t for t in _tokens(cleaned) if t not in _STOP]
        if not toks:
            continue
        out.append(cleaned)
    return out


def _keys_for_phrase(phrase: str) -> tuple[str, ...]:
    toks = _tokens(phrase)
    distinctive = [t for t in toks if t not in _GENERIC_TOKENS and t not in _STOP]
    if not distinctive:
        distinctive = [t for t in toks if t not in _STOP]
    seen: list[str] = []
    for t in distinctive:
        if t not in seen:
            seen.append(t)
    return tuple(seen)


def _section_id_for(phrase: str, keys: tuple[str, ...]) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", phrase.lower()).strip("_")
    slug = _SYN.get(slug, slug)
    slug = slug.replace("correspondance", "correspondence")
    if not slug and keys:
        slug = "_".join(keys)
    if slug in {"permanent_address", "permanent"}:
        return PERM_SECTION_ID
    if slug in {"correspondence_address", "correspondence", "correspondance_address"}:
        return CORR_SECTION_ID
    if slug and not slug.endswith(("_details", "_section", "_information")):
        if "address" in _tokens(phrase) or "details" not in _tokens(phrase):
            slug = f"{slug}_details"
    return slug or "split_group_details"


def _title_for(section_id: str, phrase: str) -> dict[str, str]:
    if section_id in _KNOWN_TITLES:
        return dict(_KNOWN_TITLES[section_id])
    return {"en": _title_case(phrase)}


def _strip_noise(text: str) -> str:
    return _JSON_NOISE_RE.sub("", (text or "").strip()).strip(" .,:;")


def _section_title_en(section: dict[str, Any]) -> str:
    title = section.get("title")
    if isinstance(title, dict):
        return str(title.get("en") or "")
    return str(title or "")


def resolve_source_section_id(form: dict[str, Any], instruction: str) -> str | None:
    text = _strip_noise(instruction)
    m = _TAKE_SECTION_FOR_RE.search(text)
    if not m:
        return None
    raw = re.sub(r"\s+", " ", (m.group("source") or "").strip())
    raw = re.sub(r"^(?:the|a|an)\s+", "", raw, flags=re.I).strip()
    key = " ".join(_tokens(raw))
    if not key:
        return None
    sections = [
        s for s in (form.get("sections") or []) if isinstance(s, dict) and s.get("id")
    ]
    if not sections:
        return None
    for sec in sections:
        sid = str(sec["id"])
        title = " ".join(_tokens(_section_title_en(sec)))
        sid_key = " ".join(_tokens(sid.replace("_", " ")))
        if key in {sid.lower(), sid_key, title} or key in title or key in sid_key:
            return sid
    aliases = _SOURCE_ALIASES.get(key, ())
    ids = {str(s["id"]) for s in sections}
    for alias in aliases:
        if alias in ids:
            return alias
        for sec in sections:
            sid_key = " ".join(_tokens(str(sec["id"]).replace("_", " ")))
            title = " ".join(_tokens(_section_title_en(sec)))
            if alias in sid_key or alias in title:
                return str(sec["id"])
    return None


def parse_split_groups(instruction: str) -> list[_Group]:
    text = _strip_noise(instruction)
    blobs: list[str] = []
    m = _TAKE_SECTION_FOR_RE.search(text)
    if m:
        blobs.extend(_split_and_phrases(_strip_noise(m.group("body"))))
    m = _TAKE_FOR_RE.search(text)
    if m:
        blobs.extend(_split_and_phrases(_strip_noise(m.group("body"))))
    m = _TAKE_BODY_RE.search(text)
    if m:
        blobs.extend(_split_and_phrases(m.group("body")))
    m = _SPLIT_INTO_RE.search(text)
    if m:
        blobs.extend(_split_and_phrases(m.group("body")))
    m = _ONE_ANOTHER_RE.search(text)
    if m:
        blobs.extend(_split_and_phrases(m.group("a")))
        blobs.extend(_split_and_phrases(m.group("b")))

    groups: list[_Group] = []
    seen_keys: set[tuple[str, ...]] = set()
    seen_ids: set[str] = set()
    for phrase in blobs:
        keys = _keys_for_phrase(phrase)
        if not keys:
            continue
        sid = _section_id_for(phrase, keys)
        if keys in seen_keys or sid in seen_ids:
            continue
        seen_keys.add(keys)
        seen_ids.add(sid)
        groups.append(
            _Group(
                phrase=phrase,
                keys=keys,
                section_id=sid,
                title=_title_for(sid, phrase),
            )
        )
    return groups


def _fields_by_section(form: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    out: list[tuple[str, dict[str, Any]]] = []
    for sec in form.get("sections") or []:
        if not isinstance(sec, dict) or not sec.get("id"):
            continue
        sid = str(sec["id"])
        for fld in sec.get("fields") or []:
            if isinstance(fld, dict) and fld.get("id"):
                out.append((sid, fld))
    return out


def _same_as_assignment(fid: str, groups: list[_Group]) -> int | None:
    if not fid.startswith("same_as_") or len(groups) != 2:
        return None
    rest = fid[len("same_as_") :]
    rest_toks = _tokens(rest)
    for i, g in enumerate(groups):
        if any(rest_toks[:1] == [k] or rest.startswith(k + "_") or rest == k for k in g.keys):
            return 1 - i
    return None


def _match_score(fid: str, field: dict[str, Any], group: _Group) -> int:
    id_toks = _tokens(fid)
    label_toks = _tokens(_label_en(field))
    if not group.keys:
        return 0
    if not all(k in id_toks or k in label_toks for k in group.keys):
        return 0
    first_hit = None
    for i, tok in enumerate(id_toks):
        if tok in group.keys:
            first_hit = i
            break
    extra: list[str] = []
    if first_hit is not None:
        extra = id_toks[:first_hit]
    else:
        extra = id_toks[:1] if id_toks else []
    extra = [t for t in extra if t not in {"same", "as"}]
    if extra:
        return 0
    score = 20 * len(group.keys)
    if id_toks[: len(group.keys)] == list(group.keys):
        score += 10
    return score


def _assign_fields(
    form: dict[str, Any],
    groups: list[_Group],
    source_section_id: str | None = None,
) -> dict[int, list[tuple[str, str]]]:
    assigned: dict[int, list[tuple[str, str]]] = {i: [] for i in range(len(groups))}
    first_tokens: dict[str, set[int]] = {}
    rows = [
        (sid, fld)
        for sid, fld in _fields_by_section(form)
        if not source_section_id or sid == source_section_id
    ]
    prelim: list[tuple[int, str, dict[str, Any], list[int]]] = []
    for sid, fld in rows:
        fid = str(fld["id"])
        same_idx = _same_as_assignment(fid, groups)
        if same_idx is not None:
            prelim.append((same_idx, sid, fld, [same_idx]))
            continue
        hits: list[tuple[int, int]] = []
        for i, g in enumerate(groups):
            score = _match_score(fid, fld, g)
            if score:
                hits.append((score, i))
        hits.sort(reverse=True)
        if not hits:
            continue
        best = hits[0][0]
        idxs = [i for s, i in hits if s == best]
        prelim.append((idxs[0] if len(idxs) == 1 else -1, sid, fld, idxs))

    for _, _, fld, idxs in prelim:
        fid_toks = _tokens(str(fld["id"]))
        if not fid_toks:
            continue
        first_tokens.setdefault(fid_toks[0], set()).update(idxs)

    stolen_prefixes = {
        tok for tok, idxs in first_tokens.items() if len(idxs) > 1
    }
    group_key_set = {k for g in groups for k in g.keys}

    for chosen, sid, fld, idxs in prelim:
        fid = str(fld["id"])
        fid_toks = _tokens(fid)
        first = fid_toks[0] if fid_toks else ""
        if first in stolen_prefixes and first not in group_key_set:
            continue
        if chosen < 0:
            continue
        assigned[chosen].append((sid, fid))
    return assigned


def try_apply_split_field_groups(
    form: dict[str, Any],
    instruction: str,
) -> tuple[dict[str, Any], list[str]] | None:
    if not looks_like_split_existing_groups(instruction):
        return None
    if not isinstance(form, dict) or not isinstance(form.get("sections"), list):
        return None

    groups = parse_split_groups(instruction)
    if len(groups) < 1:
        return None

    source_section_id = resolve_source_section_id(form, instruction)
    assigned = _assign_fields(form, groups, source_section_id)
    if not any(assigned.values()):
        return None

    existing_sections = {
        str(s.get("id"))
        for s in form["sections"]
        if isinstance(s, dict) and s.get("id")
    }
    source_id = ""
    for i, rows in assigned.items():
        if rows:
            source_id = rows[0][0]
            break

    ops: list[Op] = []
    created: list[str] = []
    for i, group in enumerate(groups):
        rows = assigned[i]
        if not rows:
            continue
        already = all(sid == group.section_id for sid, _ in rows)
        if already:
            continue
        if group.section_id not in existing_sections:
            ops.append(
                Op(
                    type=OpType.ADD_SECTION,
                    section_id=group.section_id,
                    value={
                        "id": group.section_id,
                        "title": dict(group.title),
                        "fields": [fid for _, fid in rows],
                    },
                )
            )
            existing_sections.add(group.section_id)
            created.append(group.section_id)
        else:
            for _, fid in rows:
                ops.append(
                    Op(
                        type=OpType.MOVE_FIELD,
                        field_id=fid,
                        section_id=group.section_id,
                    )
                )
            created.append(group.section_id)

    if source_id and source_id not in {g.section_id for g in groups}:
        after = source_id
        for sid in created:
            if sid not in existing_sections:
                continue
            ops.append(
                Op(
                    type=OpType.MOVE_SECTION,
                    section_id=sid,
                    after_section_id=after,
                )
            )
            after = sid

    if not ops:
        return None
    applied = apply_change_set(form, ops)
    if not applied.ok:
        return None
    names = " and ".join(g.phrase for g in groups if assigned[groups.index(g)])
    warnings = [
        f"Moved existing {names} fields into separate sections "
        "(field ids unchanged; nothing added from the Knowledge Base)."
    ]
    return applied.form, warnings


def try_apply_split_address_groups(
    form: dict[str, Any],
    instruction: str,
) -> tuple[dict[str, Any], list[str]] | None:
    return try_apply_split_field_groups(form, instruction)
