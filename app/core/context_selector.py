"""
Context selector — decide how much of the (already-compacted) form the LLM sees.

This is the heart of the §7 enhancement. Compaction shrinks the form's SIZE;
context selection decides HOW MUCH of that compact form to send for a given
request (plan v3 §7.8). It picks the smallest context that still lets the model
edit correctly, and falls back to more context whenever correctness is at risk
(§7.7: correctness over token savings).

Four outcomes:

  CLARIFY            — the prompt matched several fields; we can't safely pick.
                       Return candidates for a clarification question (§7.5).
                       No LLM context is produced yet.
  TARGETED_FIELD     — one field resolved and it has NO dependency edges. Send
                       just that field's compact node (§7.2).
  TARGETED_DEPENDENCY— one field resolved and it participates in a dependency
                       graph. Send the field plus its bounded neighborhood (§7.3).
  COMPACT_FULL_FORM  — the request is broad, the target is unknown (NONE), spans
                       many fields (ALL), or the neighborhood is too large to
                       bound safely. Send the whole compact form (§7.4).

Whatever the level, the FULL production form stays server-side (§7.9). The
selected context is reasoning input only; the change-set the LLM returns is
applied to the original.

Pure Python: no LLM, no FastAPI.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field as dc_field
from enum import Enum
from typing import Any

from app.core.compaction import _compact_field, compact_form
from app.core.dependency_graph import build_dependency_graph, neighborhood
from app.core.form_index import FormIndex, build_index
from app.core.target_resolver import (
    Outcome,
    Resolution,
    candidate_options,
    looks_like_structural_add,
    resolve_target,
)


class ContextLevel(str, Enum):
    CLARIFY = "clarify"
    TARGETED_FIELD = "targeted_field"
    TARGETED_DEPENDENCY = "targeted_dependency"
    COMPACT_FULL_FORM = "compact_full_form"


@dataclass
class ContextSelection:
    """
    The chosen context and the decision behind it.

    `context` is the compact structure to hand the LLM (None for CLARIFY).
    `target_ids` are the field ids the edit is expected to touch (empty for the
    full-form fallback). `clarification` carries candidate options when CLARIFY.
    `reason` is a short human-readable explanation for logs/telemetry.
    """

    level: ContextLevel
    context: dict[str, Any] | None = None
    target_ids: list[str] = dc_field(default_factory=list)
    clarification: list[dict[str, str]] = dc_field(default_factory=list)
    reason: str = ""


#: Neighborhood expansion settings (mirror dependency_graph defaults).
_NEIGHBORHOOD_DEPTH = 2
_NEIGHBORHOOD_MAX = 25

#: A multi-clause prompt ("remove X and add Y") must not resolve to a single
#: field — otherwise the LLM only sees that field and skips the other actions.
_ACTION_VERB_RE = re.compile(
    r"\b(remove|delete|add|create|insert|replace|build|generate|make|set|"
    r"update|change|hide|show|move|place|reorder|rename|require|enable|"
    r"disable|edit)\b",
    re.IGNORECASE,
)
_PLACEMENT_RE = re.compile(
    r"\b(place|placed|placing|reorder|reordered|reposition)\b"
    r"|"
    r"\b(move|moved|moving)\b[\s\S]{0,80}\b(after|before|below|above|under)\b"
    r"|"
    r"\b(after|before)\b[\s\S]{0,40}\b(the\s+)?([a-z][a-z0-9_]*\s+)?field\b",
    re.IGNORECASE,
)
_CONNECTOR_RE = re.compile(
    r"\b(?:then|after that|also|additionally|and then)\b",
    re.IGNORECASE,
)


def _looks_like_placement(prompt: str) -> bool:
    """True when the admin asked to move a field after/before another."""
    return bool(_PLACEMENT_RE.search(prompt or ""))


def _looks_like_multi_intent(prompt: str) -> bool:
    text = (prompt or "").strip()
    if not text:
        return False
    if _CONNECTOR_RE.search(text) and _ACTION_VERB_RE.search(text):
        return True
    return len(_ACTION_VERB_RE.findall(text)) >= 2


def select_context(form: dict[str, Any], prompt: str) -> ContextSelection:
    """
    Choose the minimal LLM context for editing `form` per `prompt`.

    Builds the index once and reuses it for resolution, dependency analysis, and
    context construction.
    """
    from app.core.cross_field_validators import looks_like_cross_field_validator_prompt

    index = build_index(form)

    if looks_like_cross_field_validator_prompt(prompt):
        return _full_form(
            form,
            reason="crossFieldValidators are form-root; compact view includes them",
        )

    if _looks_like_multi_intent(prompt):
        return _full_form(
            form,
            reason="multi-intent instruction; sending full compact form",
        )

    if _looks_like_placement(prompt):
        return _full_form(
            form,
            reason="placement/reorder needs surrounding fields for after/before ids",
        )

    if looks_like_structural_add(prompt):
        return _full_form(
            form,
            reason="add/insert fields or pasted field JSON; sending full compact form",
        )

    resolution = resolve_target(index, prompt)

    if resolution.outcome is Outcome.AMBIGUOUS:
        return ContextSelection(
            level=ContextLevel.CLARIFY,
            clarification=candidate_options(resolution),
            reason=f"{len(resolution.candidates)} fields match; asking the admin",
        )

    if resolution.outcome is Outcome.NONE:
        return _full_form(form, reason="no field resolved from the prompt")

    if resolution.outcome is Outcome.ALL:
        # Explicit multi-field intent: the change spans many fields, so full
        # compact form is the safe, correct context.
        ids = [c.entry.id for c in resolution.candidates]
        return _full_form(
            form,
            reason=f"'all' intent spanning {len(ids)} fields",
            target_ids=ids,
        )

    # --- UNIQUE: decide targeted-field vs targeted-dependency -------------
    target = resolution.target
    assert target is not None  # UNIQUE guarantees a target
    graph = build_dependency_graph(index)

    related = graph.neighbors(target.id)
    if not related:
        # Isolated field, no dependencies -> smallest possible context.
        return ContextSelection(
            level=ContextLevel.TARGETED_FIELD,
            context=_targeted_context(index, [target.id]),
            target_ids=[target.id],
            reason="field has no dependencies",
        )

    nb = neighborhood(
        graph, target.id, depth=_NEIGHBORHOOD_DEPTH, max_size=_NEIGHBORHOOD_MAX
    )
    if nb.truncated:
        # Dependency web too large to bound safely -> fall back (§7.7).
        return _full_form(
            form,
            reason=f"dependency neighborhood exceeded {_NEIGHBORHOOD_MAX}",
            target_ids=[target.id],
        )

    return ContextSelection(
        level=ContextLevel.TARGETED_DEPENDENCY,
        context=_targeted_context(index, sorted(nb.ids)),
        target_ids=[target.id],
        reason=f"field + {len(nb.ids) - 1} dependency-related fields",
    )


def select_context_for_ids(
    form: dict[str, Any], target_ids: list[str]
) -> ContextSelection:
    """
    Build context for an EXPLICIT set of target field ids (the "reference chip"
    flow — the admin attached specific fields from the canvas).

    No resolution, no clarification: the admin already told us which fields.
    We include the targets plus their bounded dependency neighborhood so the
    model can edit them correctly. Unknown ids are ignored; if none resolve, we
    fall back to the full compact form.
    """
    index = build_index(form)
    known = [fid for fid in target_ids if index.has_id(fid)]
    if not known:
        return _full_form(form, reason="attached ids not found in form")

    graph = build_dependency_graph(index)
    ids: set[str] = set(known)
    truncated = False
    for fid in known:
        nb = neighborhood(graph, fid, depth=_NEIGHBORHOOD_DEPTH, max_size=_NEIGHBORHOOD_MAX)
        ids |= nb.ids
        truncated = truncated or nb.truncated
        if len(ids) > _NEIGHBORHOOD_MAX * 2:
            truncated = True
            break

    if truncated:
        return _full_form(
            form,
            reason="attached fields' dependency scope too large",
            target_ids=known,
        )

    return ContextSelection(
        level=ContextLevel.TARGETED_DEPENDENCY,
        context=_targeted_context(index, sorted(ids)),
        target_ids=known,
        reason=f"{len(known)} attached field(s) + dependencies",
    )


# --- Context construction ---------------------------------------------------


def _targeted_context(index: FormIndex, ids: list[str]) -> dict[str, Any]:
    """
    Build a compact context containing only `ids`, grouped by their section.

    Grouping by section preserves the structure the model needs to locate an id
    and keeps the shape identical to `compact_form` output (just filtered), so
    the prompt format is consistent across all context levels.
    """
    wanted = set(ids)
    # Preserve section order; include a section only if it holds a wanted field.
    sections_out: list[dict[str, Any]] = []
    for section in index_sections(index):
        sec_fields = [
            _compact_field(entry.node)
            for entry in section_field_entries(index, section["id"])
            if entry.id in wanted
        ]
        if sec_fields:
            sections_out.append({
                "id": section["id"],
                "title": section["title"],
                "fields": sec_fields,
            })
    return {"sections": sections_out}


def index_sections(index: FormIndex) -> list[dict[str, str]]:
    """Ordered, de-duplicated (id, title) of sections seen in the index."""
    seen: dict[str, str] = {}
    order: list[str] = []
    for entry in index.fields.values():
        if entry.section_id not in seen:
            # Title isn't on the field entry; derive from the path's first hop.
            title = entry.path.split(" > ")[0] if entry.path else entry.section_id
            seen[entry.section_id] = title
            order.append(entry.section_id)
    return [{"id": sid, "title": seen[sid]} for sid in order]


def section_field_entries(index: FormIndex, section_id: str):
    """All field entries belonging to `section_id`, in index order."""
    return [e for e in index.fields.values() if e.section_id == section_id]


def _full_form(
    form: dict[str, Any],
    *,
    reason: str,
    target_ids: list[str] | None = None,
) -> ContextSelection:
    """Fallback: the entire compact form as context."""
    return ContextSelection(
        level=ContextLevel.COMPACT_FULL_FORM,
        context=compact_form(form),
        target_ids=target_ids or [],
        reason=reason,
    )
