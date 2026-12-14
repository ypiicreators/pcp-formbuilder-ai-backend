"""
Target resolver — turn an admin's instruction into the field(s) it means.

The single most important rule of context selection (plan v3 §7.5, §7.6): NEVER
guess. If "make mobile number mandatory" matches three different mobile fields,
we must ASK the admin, not silently edit the first one. This module resolves a
prompt to one of four outcomes:

  UNIQUE     — exactly one clear best match; proceed.
  AMBIGUOUS  — several comparable matches; return them for a clarification
               question (§7.5). No edit happens.
  ALL        — the admin explicitly said "all" (e.g. "all mobile number fields");
               every match is a target.
  NONE       — nothing matched deterministically; the caller falls back to
               Compact Full Form and lets the LLM locate the target.

Matching is deterministic and id-anchored: we score each field by how well the
prompt overlaps its id tokens and its English label. This is a heuristic pre-
filter, not the final authority — NONE hands off to the LLM with full context.

Pure Python: no LLM, no FastAPI.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field as dc_field
from enum import Enum

from app.core.form_index import FieldEntry, FormIndex

# --- Tokenization -----------------------------------------------------------

#: Words that carry no targeting signal — dropped before matching.
_STOPWORDS = frozenset({
    "make", "set", "change", "update", "the", "a", "an", "to", "of", "for",
    "field", "fields", "please", "mandatory", "required", "optional", "add",
    "remove", "this", "that", "is", "be", "as", "it", "and", "or", "with",
    "value", "values", "option", "options", "label", "when", "if", "hidden",
    "visible", "show", "hide", "enable", "disable", "readonly", "not",
    "non", "optional", "unrequired", "also", "additionally",
    "kindly", "json",
})

#: Phrases that signal the admin wants EVERY match.
_ALL_INTENT_RE = re.compile(
    r"\ball\b.*\b(field|fields|of them|matching)\b|\ball\b\s+\w+\s+(field|fields)",
    re.IGNORECASE,
)

_TOKEN_RE = re.compile(r"[a-z0-9]+")


#: Admin spelling / locale variants so "licence number" matches "License Number".
_TOKEN_ALIASES = {
    "licence": "license",
    "licences": "licenses",
    "feild": "field",
    "feilds": "fields",
    "kyc": "ekyc",
    "martial": "marital",
    "staus": "status",
}


def _tokens(text: str) -> list[str]:
    """Lowercase word tokens, splitting camelCase / snake_case boundaries."""
    # break camelCase: insert space before caps
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text)
    out: list[str] = []
    for tok in _TOKEN_RE.findall(spaced.lower()):
        out.append(_TOKEN_ALIASES.get(tok, tok))
    return out


def _content_tokens(text: str) -> set[str]:
    """Tokens with stopwords removed — the meaningful targeting terms."""
    return {t for t in _tokens(text) if t not in _STOPWORDS and len(t) > 1}


# --- Candidate scoring ------------------------------------------------------


@dataclass
class Candidate:
    """A field that plausibly matches the prompt, with its match score."""

    entry: FieldEntry
    score: float
    covered_count: int = 0

    @property
    def field_id(self) -> str:
        return self.entry.id


@dataclass
class _ScoreParts:
    """The components behind a field's match score (used for tie-breaking)."""

    covered_count: int   # how many prompt terms the field covers (id or label)
    score: float         # the weighted score


def _score_field_parts(entry: FieldEntry, prompt_terms: set[str]) -> _ScoreParts:
    """
    Score how well a field matches the prompt terms.

    Combines id-token overlap and label-token overlap. Exact matches are boosted
    so a precise instruction wins cleanly. `covered_count` (how many prompt terms
    the field accounts for) is the primary tie-breaker: a scoped instruction like
    "applicant mobile number" covers one more term for `applicant_mobile` than for
    the sibling mobile fields, which makes it the unique winner (plan v3 §7.5).
    """
    if not prompt_terms:
        return _ScoreParts(0, 0.0)

    id_terms = set(_tokens(entry.id))
    label_terms = _content_tokens(_label_en(entry))

    covered = prompt_terms & (id_terms | label_terms)
    if not covered:
        return _ScoreParts(0, 0.0)

    coverage = len(covered) / len(prompt_terms)
    score = coverage
    if label_terms and label_terms == prompt_terms:
        score += 1.0            # prompt terms exactly equal the label terms
    if prompt_terms <= id_terms:
        score += 0.5            # every prompt term appears in the id
    if prompt_terms <= label_terms:
        score += 0.5            # every prompt term appears in the label

    return _ScoreParts(len(covered), score)


def _score_field(entry: FieldEntry, prompt_terms: set[str]) -> float:
    """Backwards-compatible scalar score."""
    return _score_field_parts(entry, prompt_terms).score


# --- Resolution -------------------------------------------------------------


class Outcome(str, Enum):
    UNIQUE = "unique"
    AMBIGUOUS = "ambiguous"
    ALL = "all"
    NONE = "none"


@dataclass
class Resolution:
    """Result of resolving a prompt against a form."""

    outcome: Outcome
    candidates: list[Candidate] = dc_field(default_factory=list)

    @property
    def target(self) -> FieldEntry | None:
        """The single resolved field, when the outcome is UNIQUE."""
        if self.outcome is Outcome.UNIQUE and self.candidates:
            return self.candidates[0].entry
        return None

    @property
    def targets(self) -> list[FieldEntry]:
        """All resolved fields, when the outcome is ALL."""
        return [c.entry for c in self.candidates] if self.outcome is Outcome.ALL else []


#: A candidate must score at least this to be considered a real match.
MIN_SCORE = 0.5

#: Max options returned in a clarification chip list (keeps UI scannable).
MAX_CLARIFICATION_OPTIONS = 12

# --- Intent-aware target-clause extraction ----------------------------------
# When an admin writes "change the label of Applicant Mobile to Primary Contact
# Number" or "rename father name as Guardian Name", the new value after "to/as"
# must NOT pollute target scoring (otherwise coverage drops below MIN_SCORE and
# the resolver misses the field or fails to offer selectable candidates).

_LABEL_CHANGE_WITH_TARGET_RE = re.compile(
    r"\b(?:change|update|edit|modify|set|rename)\s+"
    r"(?:the\s+)?(?:(?:field\s+)?label\s+(?:of|for)\s+|field\s+)?"
    r"(?P<target>.+?)\s+(?:label\s+)?(?:to|as|into)\s+(?P<new_val>.+)$",
    re.IGNORECASE,
)

_LABEL_CHANGE_NO_TARGET_RE = re.compile(
    r"^\s*(?:please\s+|kindly\s+)?(?:change|update|edit|modify|set|rename)\s+"
    r"(?:the\s+|a\s+)?(?:field(?:'s)?\s+)?label\s*(?:to|as|into)\s+.+$",
    re.IGNORECASE,
)

_FIELD_SCOPED_EDIT_VERB_RE = re.compile(
    r"\b(rename|relabel|label|mandatory|required|optional|unrequired|"
    r"remove|delete|drop|hide|show|disable|enable|readonly|read-only)\b",
    re.IGNORECASE,
)

# "add a field", "add these fields in section one", "insert into the first section"
_ADD_OR_SECTION_INTENT_RE = re.compile(
    r"\b(add|create|insert|new)\b[\s\S]{0,120}\b"
    r"(?:a\s+|an\s+|one\s+|the\s+|these\s+|those\s+|below\s+)?"
    r"(?:section|sub[- ]?section|fields?|columns?|tables?)\b"
    r"|"
    r"\b(?:section|sub[- ]?section|fields?)\b[\s\S]{0,80}\b(add|create|insert)\b",
    re.IGNORECASE,
)

# Pasted Form Builder field objects ("id" + "type"). Those keys include
# "label" / "required" and must not be treated as a rename/update of existing fields.
_FIELD_JSON_PASTE_RE = re.compile(
    r'"id"\s*:\s*"[^"]+"[\s\S]{0,400}"type"\s*:\s*"[^"]+"'
    r'|"type"\s*:\s*"[^"]+"[\s\S]{0,400}"id"\s*:\s*"[^"]+"',
    re.IGNORECASE,
)

_IN_SECTION_RE = re.compile(
    r"\bin\s+(?:the\s+)?(?P<sec>[a-z0-9][a-z0-9\s_-]{1,40}?)(?:\s+section)?(?:\s*[,.;]|$|\s+(?:to|as|make|set|change|rename|update))",
    re.IGNORECASE,
)


def extract_target_clause(prompt: str) -> str:
    """Return the portion of `prompt` that refers to the target field, stripping new-value text.

    For example:
      "Change the label of Applicant Mobile to Primary Contact Number"
        -> "Applicant Mobile"
      "Rename father_name to Guardian Full Name"
        -> "father_name"
      "Change the field label to Full Name"
        -> ""   (no target named)
    """
    text = (prompt or "").strip()
    if not text:
        return ""
    if _LABEL_CHANGE_NO_TARGET_RE.match(text):
        return ""
    m = _LABEL_CHANGE_WITH_TARGET_RE.search(text)
    if m:
        target = m.group("target").strip(" \"'`.,:;")
        # Strip trailing "field" / "label" filler
        target = re.sub(r"\b(?:field|label)\s*$", "", target, flags=re.I).strip()
        if target.lower() in {"the", "a", "an", "this", "that", "it", "field", "label", ""}:
            return ""
        return target
    return text


def _section_scoped_entries(index: FormIndex, prompt: str) -> list[FieldEntry]:
    """If `prompt` mentions an existing section title/id, return fields in that section."""
    text_l = (prompt or "").lower()
    if not text_l:
        return []
    matched_sections: set[str] = set()
    for e in index.fields.values():
        path_l = (e.path or "").lower()
        sec_id = (e.section_id or "").lower()
        if sec_id and len(sec_id) >= 3 and re.search(rf"\b{re.escape(sec_id)}\b", text_l):
            matched_sections.add(e.section_id)
        elif path_l:
            # Match full section title segment (e.g. "in basic details")
            for seg in (p.strip() for p in path_l.split(">")):
                if len(seg) >= 4 and seg in text_l:
                    matched_sections.add(e.section_id)
    if not matched_sections:
        return []
    return [e for e in index.fields.values() if e.section_id in matched_sections]


def _partial_label_candidates(
    entries: list[FieldEntry], target_clause: str
) -> list[Candidate]:
    """Fallback partial / substring matcher when strict coverage drops below MIN_SCORE."""
    clause_l = (target_clause or "").strip().lower()
    terms = _content_tokens(clause_l)
    if not terms:
        return []

    hits: list[Candidate] = []
    for e in entries:
        label_en = _label_en(e).lower()
        fid_l = e.id.lower()
        id_terms = set(_tokens(e.id))
        label_terms = _content_tokens(label_en)
        all_field_terms = id_terms | label_terms

        overlap = terms & all_field_terms
        substr_hit = any(
            len(t) >= 3 and (t in label_en or t in fid_l) for t in terms
        )
        if not overlap and not substr_hit:
            continue

        covered = len(overlap)
        score = (covered / len(terms)) if terms else 0.0
        if clause_l and len(clause_l) >= 3 and (clause_l in label_en or clause_l in fid_l):
            score += 0.6
        elif substr_hit and score == 0.0:
            score = 0.35
            covered = 1
        hits.append(Candidate(entry=e, score=score, covered_count=covered))

    hits.sort(key=lambda c: (c.covered_count, c.score), reverse=True)
    return hits


def looks_like_structural_add(prompt: str) -> bool:
    """True when the admin is inserting fields/sections (including pasted JSON)."""
    text = prompt or ""
    if _FIELD_JSON_PASTE_RE.search(text):
        return True
    return bool(_ADD_OR_SECTION_INTENT_RE.search(text))


def resolve_target(index: FormIndex, prompt: str) -> Resolution:
    """
    Resolve `prompt` to a target field (or the clarification set).

    Decision logic (correctness-first, plan v3 §7.5, §7.6):
      0. EXACT ID MATCH (highest priority): if the prompt literally contains a
         token equal to a field id (e.g. "make mobile_number required"), resolve
         directly to that field. Multiple distinct ids named -> ALL.
      1. Extract target clause (strips "to <new label>" on rename/label edits)
         and score fields by id/label term overlap; keep >= MIN_SCORE.
      2. If nothing meets MIN_SCORE on a field-scoped edit (e.g. label change),
         run partial/substring matching so matching fields are offered as
         selectable clarification chips rather than guessing or failing.
      3. ALL if the prompt has explicit "all ... fields" intent.
      4. Otherwise the winner must DOMINATE on term coverage; ties -> AMBIGUOUS.
    """
    # --- Step 0: exact field-id mention -----------------------------------
    # Check target clause first so renaming a field to a string that happens
    # to collide with another id doesn't mis-target.
    # Adding fields (or pasting field JSON) is not an edit of existing ids.
    if looks_like_structural_add(prompt):
        return Resolution(outcome=Outcome.NONE)

    from app.core.cross_field_validators import looks_like_cross_field_validator_prompt

    if looks_like_cross_field_validator_prompt(prompt):
        return Resolution(outcome=Outcome.NONE)

    target_clause = extract_target_clause(prompt)
    id_hits = _exact_id_hits(index, target_clause) if target_clause else []
    if not id_hits and target_clause == (prompt or "").strip():
        id_hits = _exact_id_hits(index, prompt)
    if len(id_hits) == 1:
        return Resolution(
            outcome=Outcome.UNIQUE,
            candidates=[Candidate(entry=id_hits[0], score=99.0, covered_count=99)],
        )
    if len(id_hits) > 1:
        return Resolution(
            outcome=Outcome.ALL,
            candidates=[Candidate(entry=e, score=99.0, covered_count=99) for e in id_hits],
        )

    all_entries = list(index.fields.values())
    if not all_entries:
        return Resolution(outcome=Outcome.NONE)

    scoped_entries = _section_scoped_entries(index, prompt)
    pool = scoped_entries if scoped_entries else all_entries

    # Explicit label change with NO target named ("change field label to Full Name")
    # -> offer selectable options immediately instead of guessing.
    if not target_clause and _LABEL_CHANGE_NO_TARGET_RE.match((prompt or "").strip()):
        return Resolution(
            outcome=Outcome.AMBIGUOUS,
            candidates=[
                Candidate(entry=e, score=0.5, covered_count=0)
                for e in pool[:MAX_CLARIFICATION_OPTIONS]
            ],
        )

    prompt_terms = _content_tokens(target_clause or prompt)
    scored: list[Candidate] = []
    for e in pool:
        parts = _score_field_parts(e, prompt_terms)
        if parts.score >= MIN_SCORE:
            scored.append(
                Candidate(
                    entry=e,
                    score=parts.score,
                    covered_count=parts.covered_count,
                )
            )

    # If section-scoped search found nothing, widen to the whole form.
    if not scored and scoped_entries:
        for e in all_entries:
            parts = _score_field_parts(e, prompt_terms)
            if parts.score >= MIN_SCORE:
                scored.append(
                    Candidate(
                        entry=e,
                        score=parts.score,
                        covered_count=parts.covered_count,
                    )
                )

    matches = sorted(scored, key=lambda c: (c.covered_count, c.score), reverse=True)

    # --- Step 1b: fuzzy / partial fallback for field-scoped edits ---------
    if not matches and _FIELD_SCOPED_EDIT_VERB_RE.search(prompt or "") and not _ADD_OR_SECTION_INTENT_RE.search(prompt or ""):
        partial = _partial_label_candidates(pool, target_clause or prompt)
        if not partial and scoped_entries:
            partial = _partial_label_candidates(all_entries, target_clause or prompt)
        if len(partial) == 1 and partial[0].score >= 0.4:
            return Resolution(outcome=Outcome.UNIQUE, candidates=[partial[0]])
        if len(partial) >= 2:
            # Offer all reasonable contenders as selectable chips!
            top_cov = partial[0].covered_count
            contenders = [c for c in partial if c.covered_count >= max(1, top_cov - 1)]
            return Resolution(
                outcome=Outcome.AMBIGUOUS,
                candidates=contenders[:MAX_CLARIFICATION_OPTIONS],
            )
        # If user asked to rename/change a label and nothing matched even partially,
        # offer selectable fields when the form is reasonably sized.
        if re.search(r"\b(label|rename|relabel)\b", prompt or "", re.I) and len(pool) <= MAX_CLARIFICATION_OPTIONS:
            return Resolution(
                outcome=Outcome.AMBIGUOUS,
                candidates=[Candidate(entry=e, score=0.1, covered_count=0) for e in pool],
            )
        return Resolution(outcome=Outcome.NONE)

    if not matches:
        return Resolution(outcome=Outcome.NONE)

    if _ALL_INTENT_RE.search(prompt):
        top_cov = matches[0].covered_count
        return Resolution(
            outcome=Outcome.ALL,
            candidates=[c for c in matches if c.covered_count == top_cov],
        )

    # Candidates tied at the maximum term coverage are the contenders.
    top_cov = matches[0].covered_count
    contenders = [c for c in matches if c.covered_count == top_cov]

    if len(contenders) == 1:
        return Resolution(outcome=Outcome.UNIQUE, candidates=[contenders[0]])

    # SAFETY (plan v3 §7.5): if two or more contenders have a label that EXACTLY
    # equals the prompt terms, they are semantically indistinguishable to the
    # admin regardless of id-token scoring quirks. Never let an incidental id
    # boost silently pick one — ask.
    prompt_key = frozenset(prompt_terms)
    exact_label = [
        c for c in contenders
        if frozenset(_content_tokens(_label_en(c.entry))) == prompt_key
    ]
    if len(exact_label) >= 2:
        return Resolution(
            outcome=Outcome.AMBIGUOUS,
            candidates=exact_label[:MAX_CLARIFICATION_OPTIONS],
        )

    # Otherwise break the tie by weighted score (exact-match boosts).
    top_score = contenders[0].score
    best_by_score = [c for c in contenders if abs(c.score - top_score) < 1e-9]
    if len(best_by_score) == 1:
        return Resolution(outcome=Outcome.UNIQUE, candidates=[best_by_score[0]])

    # Genuine tie => ask the admin with selectable chips.
    return Resolution(
        outcome=Outcome.AMBIGUOUS,
        candidates=best_by_score[:MAX_CLARIFICATION_OPTIONS],
    )


# --- Helpers ----------------------------------------------------------------


#: Identifier-like tokens as they appear verbatim (keep _ and - and digits),
#: so a field id such as "mobile_number" or "parent_mobile_no" is matched whole.
_ID_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_\-]*")


def _exact_id_hits(index: FormIndex, prompt: str) -> list[FieldEntry]:
    """
    Return field entries whose id appears VERBATIM as a token in the prompt.

    Deterministic and exact: an id is globally unique, so a verbatim mention is
    an unambiguous target. Preserves prompt order and de-duplicates. Column ids
    are intentionally excluded (they aren't in the field-edit namespace).
    """
    tokens = set(_ID_TOKEN_RE.findall(prompt))
    if not tokens:
        return []
    hits: list[FieldEntry] = []
    seen: set[str] = set()
    for fid in index.all_field_ids():
        if fid in tokens and fid not in seen:
            entry = index.get_field(fid)
            if entry is not None:
                hits.append(entry)
                seen.add(fid)
    return hits


def _label_en(entry: FieldEntry) -> str:
    label = entry.node.get("label")
    if isinstance(label, dict) and isinstance(label.get("en"), str):
        return label["en"]
    return ""


def candidate_options(resolution: Resolution) -> list[dict[str, str]]:
    """
    Shape the ambiguous candidates for the ClarificationResponse.

    Each entry gives the unique field id, the display label, and the section
    path so the admin can tell duplicates apart (plan v3 §7.5).
    """
    return [
        {
            "field_id": c.entry.id,
            "label": _label_en(c.entry) or c.entry.id,
            "section_path": c.entry.path,
        }
        for c in resolution.candidates
    ]
