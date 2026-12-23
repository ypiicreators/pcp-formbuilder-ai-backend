"""
Change-set — the ID-anchored edit contract.

This is the cornerstone of Edit mode (plan v3 §2.3, §5, §7.1). Instead of asking
the LLM to regenerate a 6,000-line form (slow, drift-prone, and it drops locale
strings), the model returns a small list of OPERATIONS that name the field id and
the change. This module:

  1. Parses/validates that operation list (parse_change_set).
  2. Applies it to a DEEP COPY of the full server-side form (apply_change_set).
  3. Produces a before/after diff for the human reviewer (build_diff).

Non-negotiable rules baked in here:
  - **ID-anchored, never index-based.** Every op names a `fieldId`, `sectionId`
    (section props), or `tableId` (columns). We resolve via form_index; we never
    touch `sections[3]`.
  - **All-or-nothing per request.** We apply to a copy and collect per-op errors.
    If any op fails, the caller keeps the untouched original (plan §9: nothing
    applied on failure).
  - **Metadata is out of scope.** Ops that target top-level metadata keys are
    rejected (plan v3 §0/§5). The change-set edits fields, not serviceCode/title.
  - **Locale-preserving.** setProp replaces a single property; it never rewrites
    a whole field, so `pa`/`hi` strings elsewhere on the field survive.

Pure Python: no LLM, no FastAPI.
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from app.core.form_autofix import _ensure_placeholders
from app.core.form_index import COLUMN_BEARING_TYPES, build_index
from app.kb.binder import _walk_fields


class OpType(str, Enum):
    """The operations the LLM may emit. Deliberately small and explicit."""

    SET_PROP = "setProp"           # set/replace a property on a field
    UNSET_PROP = "unsetProp"       # remove a property from a field
    SET_SECTION_PROP = "setSectionProp"    # set/replace a property on a section
    UNSET_SECTION_PROP = "unsetSectionProp"  # remove a property from a section
    SET_COLUMN_PROP = "setColumnProp"    # set/replace a property on a table column
    UNSET_COLUMN_PROP = "unsetColumnProp"  # remove a property from a table column
    ADD_OPTION = "addOption"       # append an option to a select/radio field
    REMOVE_OPTION = "removeOption" # remove an option (by value) from a field
    ADD_SECTION = "addSection"     # append a new section to the form
    ADD_FIELD = "addField"         # add a new field to a section
    REMOVE_FIELD = "removeField"   # remove an existing field
    MOVE_FIELD = "moveField"       # reorder an existing field (after/before another)
    MOVE_SECTION = "moveSection"   # reorder a whole section (after/before another section)
    ADD_COLUMN = "addColumn"       # append a column to a table / computed_table / verification
    REMOVE_COLUMN = "removeColumn" # remove a column from a table-like field
    MOVE_COLUMN = "moveColumn"     # reorder a table column (after/before another)
    ADD_CROSS_FIELD_VALIDATOR = "addCrossFieldValidator"
    REMOVE_CROSS_FIELD_VALIDATOR = "removeCrossFieldValidator"
    CLEAR_CROSS_FIELD_VALIDATORS = "clearCrossFieldValidators"


#: Top-level keys the change-set must never touch (backend-owned metadata).
PROTECTED_TOP_LEVEL_KEYS = frozenset({
    "serviceCode", "title", "description", "category", "version",
})

#: Properties the change-set must never set directly on a field.
#: `order` is store-derived; `id` renames would break every reference.
PROTECTED_FIELD_PROPS = frozenset({"order", "id"})

#: Same protection for sections (id/order are store-derived).
PROTECTED_SECTION_PROPS = frozenset({"order", "id", "fields", "subSections"})

#: Nested keys omitted from section diffs (fields are diffed separately).
_SECTION_DIFF_SKIP = frozenset({"fields", "subSections"})

_ALLOWED_OPS = ", ".join(op.value for op in OpType)

#: Common hallucinated aliases → the op the model should have used.
_UNKNOWN_OP_HINTS = {
    "updateColumn": "use setColumnProp (tableId + fieldId + property + value)",
    "updateField": "use setProp (fieldId + property + value)",
    "updateSection": "use setSectionProp (sectionId + property + value)",
    "setSection": "use setSectionProp (sectionId + property + value)",
    "patchColumn": "use setColumnProp",
    "patchField": "use setProp",
    "move": "use moveField for fields, or moveSection for whole sections",
    "reorder": "use moveField for fields, or moveSection for whole sections",
    "reorderField": "use moveField (fieldId + afterFieldId or beforeFieldId)",
    "reorderSection": "use moveSection (sectionId + afterSectionId or beforeSectionId)",
    "moveSectionAfter": "use moveSection (sectionId + afterSectionId or beforeSectionId)",
    "setOrder": "use moveField; never set property 'order'",
}


@dataclass
class Op:
    """A single parsed, shape-valid operation."""

    type: OpType
    field_id: str = ""
    table_id: str = ""          # for column ops
    property: str = ""          # for prop ops
    value: Any = None           # for setProp / addOption / addField payloads
    option_value: str = ""      # for removeOption
    section_id: str = ""        # for addField / setSectionProp / unsetSectionProp
    after_field_id: str = ""    # for moveField / moveColumn / addField placement
    before_field_id: str = ""   # for moveField / moveColumn / addField placement
    after_section_id: str = ""  # for moveSection
    before_section_id: str = ""  # for moveSection
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class ParseResult:
    """Outcome of parsing an LLM change-set payload."""

    ops: list[Op] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


@dataclass
class ApplyResult:
    """Outcome of applying a change-set to a form."""

    form: dict[str, Any]                 # the resulting form (copy) if ok, else original
    errors: list[str] = field(default_factory=list)
    applied_field_ids: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


# --- Parsing ----------------------------------------------------------------


def parse_change_set(payload: Any) -> ParseResult:
    """
    Turn raw LLM output into a list of validated Ops.

    Accepts:
      - a raw JSON STRING (LLM text; markdown fences are stripped),
      - a bare list of ops, or
      - `{ "changes": [...] }` (the shape used in the plan examples).
    Each op is shape-checked; unknown op types and protected targets are
    rejected here, before anything is applied.
    """
    result = ParseResult()

    # Raw model text -> parse to an object first (fence-tolerant).
    if isinstance(payload, str):
        obj, err = _loads_tolerant(payload)
        if err:
            result.errors.append(err)
            return result
        payload = obj

    if isinstance(payload, dict) and "changes" in payload:
        payload = payload.get("changes")

    if not isinstance(payload, list):
        result.errors.append("change-set must be a list of operations (or {changes: [...]})")
        return result

    if len(payload) == 0:
        result.errors.append(
            "change-set is empty. If the instruction adds columns, enables a "
            "feature, or otherwise changes the form, emit operations. Use "
            "addColumn (not addField) to add table columns. To enable "
            "transliteration, set transliteration true AND transliterationField "
            "on the source field/column (add a sibling *_pa column first if needed)."
        )
        return result

    for i, raw in enumerate(payload):
        if not isinstance(raw, dict):
            result.errors.append(f"op[{i}] must be an object")
            continue
        op_name = raw.get("op") or raw.get("type")
        try:
            op_type = OpType(op_name)
        except ValueError:
            result.errors.append(_unknown_op_error(i, op_name))
            continue

        parsed, err = _parse_one(op_type, raw, i)
        if err:
            result.errors.append(err)
        else:
            result.ops.append(parsed)

    return result


_FENCE_RE = re.compile(r"^```[a-zA-Z]*\s*\n?(.*?)\n?```$", re.DOTALL)
_BLOCK_RE = re.compile(r"(\{.*\}|\[.*\])", re.DOTALL)


def _loads_tolerant(text: str) -> tuple[Any, str]:
    """
    Parse JSON from possibly-fenced model text. Returns (obj, "") on success or
    (None, error_message) on failure. Mirrors the provider's recovery so the
    core stays self-contained (no provider import).
    """
    if not text or not text.strip():
        return None, "change-set was empty"
    s = text.strip()
    fence = _FENCE_RE.match(s)
    if fence:
        s = fence.group(1).strip()
    try:
        return json.loads(s), ""
    except (TypeError, ValueError):
        pass
    block = _BLOCK_RE.search(s)
    if block:
        try:
            return json.loads(block.group(1)), ""
        except (TypeError, ValueError) as exc:
            return None, f"could not parse change-set JSON: {exc}"
    return None, "change-set contained no JSON"


def _set_prop_as_add_field(raw: dict, fid: str) -> Op | None:
    """
    `{ op: setProp, fieldId, value: { type, label, options } }` with no
    `property` is the model stuffing a new field into setProp. Treat as addField.
    """
    val = raw.get("value")
    if not isinstance(val, dict):
        return None
    looks_like_field = any(k in val for k in ("type", "label", "options", "id"))
    if not looks_like_field:
        return None
    newf = copy.deepcopy(val)
    if not newf.get("id"):
        newf["id"] = fid
    raw_type = str(newf.get("type") or "").strip().lower()
    if raw_type in _TYPE_ALIASES:
        newf["type"] = _TYPE_ALIASES[raw_type]
    elif not raw_type:
        newf["type"] = "select" if newf.get("options") else "text"
    return Op(
        type=OpType.ADD_FIELD,
        section_id=str(raw.get("sectionId") or ""),
        field_id=str(newf["id"]),
        value=newf,
        raw=raw,
    )


def _parse_one(op_type: OpType, raw: dict, i: int) -> tuple[Op | None, str]:
    """Shape-check a single op and build the Op, or return an error string."""
    fid = raw.get("fieldId", "")
    prop = raw.get("property", "")

    if op_type in (OpType.SET_PROP, OpType.UNSET_PROP):
        if not fid:
            return None, f"op[{i}] {op_type.value} requires 'fieldId'"
        if not prop:
            prop = str(raw.get("prop") or raw.get("name") or raw.get("key") or "")
        if not prop and op_type is OpType.SET_PROP:
            rewritten = _set_prop_as_add_field(raw, fid)
            if rewritten is not None:
                return rewritten, ""
            val = raw.get("value")
            if isinstance(val, list):
                prop = "options"
        if not prop:
            return None, f"op[{i}] {op_type.value} requires 'property'"
        if prop in PROTECTED_FIELD_PROPS:
            return None, f"op[{i}] cannot modify protected property '{prop}'"
        if op_type is OpType.SET_PROP and "value" not in raw:
            return None, f"op[{i}] setProp requires 'value'"
        return Op(type=op_type, field_id=fid, property=prop,
                  value=raw.get("value"), raw=raw), ""

    if op_type in (OpType.SET_SECTION_PROP, OpType.UNSET_SECTION_PROP):
        sec = raw.get("sectionId", "")
        if not sec:
            return None, f"op[{i}] {op_type.value} requires 'sectionId'"
        if not prop:
            return None, f"op[{i}] {op_type.value} requires 'property'"
        if prop in PROTECTED_SECTION_PROPS:
            return None, f"op[{i}] cannot modify protected section property '{prop}'"
        if op_type is OpType.SET_SECTION_PROP and "value" not in raw:
            return None, f"op[{i}] setSectionProp requires 'value'"
        return Op(type=op_type, section_id=str(sec), property=prop,
                  value=raw.get("value"), raw=raw), ""

    if op_type in (OpType.SET_COLUMN_PROP, OpType.UNSET_COLUMN_PROP):
        tid = raw.get("tableId", "")
        if not tid or not fid:
            if (
                op_type is OpType.SET_COLUMN_PROP
                and fid
                and isinstance(raw.get("value"), bool)
            ):
                return (
                    Op(
                        type=OpType.SET_PROP,
                        field_id=str(fid),
                        property="required",
                        value=raw.get("value"),
                        raw=raw,
                    ),
                    "",
                )
            return None, f"op[{i}] {op_type.value} requires 'tableId' and 'fieldId' (column id)"
        if not prop:
            if op_type is OpType.SET_COLUMN_PROP and isinstance(raw.get("value"), bool):
                return (
                    Op(
                        type=OpType.SET_PROP,
                        field_id=str(fid),
                        property="required",
                        value=raw.get("value"),
                        raw=raw,
                    ),
                    "",
                )
            return None, (
                f"op[{i}] {op_type.value} requires 'property'. "
                "To move/reorder a field use moveField with fieldId and "
                "afterFieldId (or beforeFieldId); do not use setColumnProp."
            )
        if op_type is OpType.SET_COLUMN_PROP and "value" not in raw:
            return None, f"op[{i}] setColumnProp requires 'value'"
        return Op(type=op_type, table_id=tid, field_id=fid, property=prop,
                  value=raw.get("value"), raw=raw), ""

    if op_type is OpType.ADD_OPTION:
        if not fid:
            return None, f"op[{i}] addOption requires 'fieldId'"
        opt = raw.get("value")
        if not isinstance(opt, dict) or "value" not in opt or "label" not in opt:
            return None, f"op[{i}] addOption 'value' must be an option object with value+label"
        return Op(type=op_type, field_id=fid, value=opt, raw=raw), ""

    if op_type is OpType.REMOVE_OPTION:
        if not fid:
            return None, f"op[{i}] removeOption requires 'fieldId'"
        ov = raw.get("optionValue")
        if not isinstance(ov, str) or not ov:
            return None, f"op[{i}] removeOption requires string 'optionValue'"
        return Op(type=op_type, field_id=fid, option_value=ov, raw=raw), ""

    if op_type is OpType.ADD_SECTION:
        sec = raw.get("sectionId", "")
        val = raw.get("value")
        if isinstance(val, dict) and val.get("id") and not sec:
            sec = str(val["id"])
        if not sec:
            return None, f"op[{i}] addSection requires 'sectionId'"
        if not isinstance(val, dict):
            val = {"id": sec, "title": {"en": sec.replace("_", " ").title()}}
        return Op(type=op_type, section_id=str(sec), value=val, raw=raw), ""

    if op_type is OpType.ADD_FIELD:
        sec = raw.get("sectionId", "")
        newf = raw.get("value")
        if not sec:
            return None, f"op[{i}] addField requires 'sectionId'"
        if not isinstance(newf, dict) or not newf.get("id") or not newf.get("type"):
            return None, f"op[{i}] addField 'value' must be a field object with id+type"
        after, before, place_err = _parse_placement(raw, i, "addField")
        if place_err:
            return None, place_err
        return Op(type=op_type, section_id=sec, field_id=str(newf["id"]),
                  value=newf, after_field_id=after, before_field_id=before,
                  raw=raw), ""

    if op_type is OpType.REMOVE_FIELD:
        if not fid:
            return None, f"op[{i}] removeField requires 'fieldId'"
        return Op(type=op_type, field_id=fid, raw=raw), ""

    if op_type is OpType.ADD_CROSS_FIELD_VALIDATOR:
        val = raw.get("value")
        if not isinstance(val, dict) or not str(val.get("expression") or "").strip():
            return (
                None,
                f"op[{i}] addCrossFieldValidator requires value.expression (string)",
            )
        return Op(type=op_type, value=val, raw=raw), ""

    if op_type is OpType.REMOVE_CROSS_FIELD_VALIDATOR:
        vid = str(raw.get("validatorId") or raw.get("id") or "")
        return Op(type=op_type, field_id=vid, raw=raw), ""

    if op_type is OpType.CLEAR_CROSS_FIELD_VALIDATORS:
        return Op(type=op_type, raw=raw), ""

    if op_type is OpType.MOVE_FIELD:
        if not fid:
            return None, f"op[{i}] moveField requires 'fieldId'"
        after, before, place_err = _parse_placement(raw, i, "moveField", required=False)
        if place_err:
            return None, place_err
        sec = str(raw.get("sectionId") or "")
        if not after and not before and not sec:
            return None, (
                f"op[{i}] moveField requires 'afterFieldId', 'beforeFieldId', or "
                "'sectionId' (use sectionId to move into a new/empty section)"
            )
        if fid in {after, before}:
            return None, f"op[{i}] moveField cannot place a field relative to itself"
        return Op(
            type=op_type,
            field_id=fid,
            section_id=sec,
            after_field_id=after,
            before_field_id=before,
            raw=raw,
        ), ""

    if op_type is OpType.MOVE_SECTION:
        sec = str(raw.get("sectionId") or "")
        if not sec:
            return None, f"op[{i}] moveSection requires 'sectionId'"
        after_sec = str(
            raw.get("afterSectionId") or raw.get("after_section_id") or ""
        )
        before_sec = str(
            raw.get("beforeSectionId") or raw.get("before_section_id") or ""
        )
        if not after_sec and not before_sec:
            return None, (
                f"op[{i}] moveSection requires 'afterSectionId' or 'beforeSectionId'"
            )
        if sec in {after_sec, before_sec}:
            return None, (
                f"op[{i}] moveSection cannot place a section relative to itself"
            )
        return Op(
            type=op_type,
            section_id=sec,
            after_section_id=after_sec,
            before_section_id=before_sec,
            raw=raw,
        ), ""

    if op_type is OpType.ADD_COLUMN:
        tid = raw.get("tableId", "")
        newc = raw.get("value")
        if not tid:
            return None, f"op[{i}] addColumn requires 'tableId'"
        if not isinstance(newc, dict) or not newc.get("id") or not newc.get("type"):
            return None, f"op[{i}] addColumn 'value' must be a column object with id+type"
        return Op(type=op_type, table_id=tid, field_id=str(newc["id"]),
                  value=newc, raw=raw), ""

    if op_type is OpType.REMOVE_COLUMN:
        tid = raw.get("tableId", "")
        if not tid or not fid:
            return None, f"op[{i}] removeColumn requires 'tableId' and 'fieldId' (column id)"
        return Op(type=op_type, table_id=tid, field_id=fid, raw=raw), ""

    if op_type is OpType.MOVE_COLUMN:
        tid = raw.get("tableId", "")
        if not tid or not fid:
            return None, f"op[{i}] moveColumn requires 'tableId' and 'fieldId' (column id)"
        after, before, place_err = _parse_placement(raw, i, "moveColumn", required=True)
        if place_err:
            return None, place_err
        if fid in {after, before}:
            return None, f"op[{i}] moveColumn cannot place a column relative to itself"
        return Op(
            type=op_type,
            table_id=tid,
            field_id=fid,
            after_field_id=after,
            before_field_id=before,
            raw=raw,
        ), ""

    return None, f"op[{i}] unsupported op '{op_type.value}'"


def _parse_placement(
    raw: dict, i: int, op_name: str, *, required: bool = False
) -> tuple[str, str, str]:
    """Return (afterFieldId, beforeFieldId, error)."""
    after = str(raw.get("afterFieldId") or "").strip()
    before = str(raw.get("beforeFieldId") or "").strip()
    if after and before:
        return "", "", (
            f"op[{i}] {op_name} takes only one of 'afterFieldId' or 'beforeFieldId'"
        )
    if required and not after and not before:
        return "", "", (
            f"op[{i}] {op_name} requires 'afterFieldId' or 'beforeFieldId' "
            "(do not use setColumnProp / setProp to reorder)"
        )
    return after, before, ""


# --- Applying ---------------------------------------------------------------


def apply_change_set(form: dict[str, Any], ops: list[Op]) -> ApplyResult:
    """
    Apply `ops` to a DEEP COPY of `form`, ID-anchored.

    Validates every op against the current form state, then mutates. If ANY op
    fails, returns the untouched original with the collected errors — nothing is
    partially applied (plan §9). Structural ops (addField/removeField/
    addColumn/removeColumn) rebuild the index so later ops see the updated form.
    """
    working = copy.deepcopy(form)
    errors: list[str] = []
    applied: list[str] = []

    # Models often emit setProp/addOption on a new id (e.g. "add gender dropdown")
    # instead of addField. Promote those into addField before validation.
    ops = _promote_unknown_field_ops(working, ops)
    default_sec = _last_section_id(working)
    if default_sec:
        for op in ops:
            if op.type is OpType.ADD_FIELD and not op.section_id:
                op.section_id = default_sec
    for op in ops:
        if op.type is not OpType.ADD_FIELD or not isinstance(op.value, dict):
            continue
        raw_type = str(op.value.get("type") or "").strip().lower()
        if raw_type in _TYPE_ALIASES:
            op.value["type"] = _TYPE_ALIASES[raw_type]
        if op.value.get("type") in ("select", "multiselect", "radio") and isinstance(
            op.value.get("options"), list
        ):
            op.value["options"] = _integer_static_options(op.value["options"])
    for op in ops:
        if op.type is OpType.ADD_COLUMN and isinstance(op.value, dict) and "type" in op.value:
            op.value["type"] = coerce_column_type(op.value["type"])
        if op.type is OpType.SET_COLUMN_PROP and op.property == "type":
            op.value = coerce_column_type(op.value)

    ops = _drop_noop_required_ops(working, ops)

    # First pass: validate all ops against the ORIGINAL state so we can bail
    # before mutating. addField / addColumn ids are excluded from the
    # "must exist" check so later setColumnProp can target a column added
    # in the same change-set.
    _normalize_section_ids(working, ops)

    index = build_index(working)
    pending_new_ids = {op.field_id for op in ops if op.type is OpType.ADD_FIELD}
    pending_new_columns = {
        (op.table_id, op.field_id) for op in ops if op.type is OpType.ADD_COLUMN
    }
    pending_new_sections = {op.section_id for op in ops if op.type is OpType.ADD_SECTION}
    section_add_counts: dict[str, int] = {}
    for op in ops:
        if op.type is OpType.ADD_SECTION:
            section_add_counts[op.section_id] = section_add_counts.get(op.section_id, 0) + 1

    for op in ops:
        err = _validate_op_targets(
            op,
            index,
            working,
            pending_new_ids,
            pending_new_columns,
            pending_new_sections,
            section_add_counts,
        )
        if err:
            errors.append(err)

    if errors:
        return ApplyResult(form=form, errors=errors)

    # Second pass: mutate. Rebuild the index after structural changes.
    for op in ops:
        try:
            changed_id = _apply_one(op, working)
            if changed_id:
                applied.append(changed_id)
            if op.type in (
                OpType.ADD_SECTION,
                OpType.ADD_FIELD,
                OpType.REMOVE_FIELD,
                OpType.MOVE_FIELD,
                OpType.MOVE_SECTION,
                OpType.ADD_COLUMN,
                OpType.REMOVE_COLUMN,
                OpType.MOVE_COLUMN,
            ):
                index = build_index(working)
        except Exception as exc:  # defensive: never leak a half-applied form
            target = op.field_id or op.section_id or op.table_id
            return ApplyResult(
                form=form,
                errors=[f"failed applying {op.type.value} on '{target}': {exc}"],
            )

    return ApplyResult(form=working, applied_field_ids=applied)


def _validate_op_targets(
    op: Op,
    index,
    form: dict,
    pending_new_ids: set,
    pending_new_columns: set | None = None,
    pending_new_sections: set | None = None,
    section_add_counts: dict[str, int] | None = None,
) -> str:
    """Check that an op's target ids resolve in the current form."""
    pending_new_columns = pending_new_columns or set()
    pending_new_sections = pending_new_sections or set()
    section_add_counts = section_add_counts or {}

    if op.type in (OpType.SET_PROP, OpType.UNSET_PROP, OpType.REMOVE_FIELD,
                   OpType.MOVE_FIELD, OpType.ADD_OPTION, OpType.REMOVE_OPTION):
        if not index.has_id(op.field_id) and op.field_id not in pending_new_ids:
            return f"{op.type.value} targets unknown field '{op.field_id}'"

    if op.type is OpType.MOVE_FIELD:
        anchor = op.after_field_id or op.before_field_id
        if (
            anchor
            and not index.has_id(anchor)
            and anchor not in pending_new_ids
        ):
            return f"moveField anchor '{anchor}' is not a field on the form"
        if op.section_id and not _find_section(form, op.section_id) and (
            op.section_id not in pending_new_sections
        ):
            return f"moveField targets unknown section '{op.section_id}'"

    if op.type is OpType.MOVE_SECTION:
        if not _find_section(form, op.section_id) and (
            op.section_id not in pending_new_sections
        ):
            return f"moveSection targets unknown section '{op.section_id}'"
        anchor = op.after_section_id or op.before_section_id
        if (
            anchor
            and not _find_section(form, anchor)
            and anchor not in pending_new_sections
        ):
            return f"moveSection anchor '{anchor}' is not a section on the form"

    if op.type in (OpType.ADD_OPTION, OpType.REMOVE_OPTION):
        entry = index.get_field(op.field_id)
        if entry and entry.node.get("type") not in ("select", "multiselect", "radio"):
            return f"{op.type.value} field '{op.field_id}' is not an option-bearing type"

    if op.type is OpType.ADD_SECTION:
        if _find_section(form, op.section_id):
            return f"addSection section '{op.section_id}' already exists"
        if section_add_counts.get(op.section_id, 0) > 1:
            return f"addSection section '{op.section_id}' duplicated in change-set"
        return ""

    if op.type is OpType.ADD_CROSS_FIELD_VALIDATOR:
        return ""

    if op.type is OpType.REMOVE_CROSS_FIELD_VALIDATOR:
        return ""

    if op.type is OpType.CLEAR_CROSS_FIELD_VALIDATORS:
        return ""

    if op.type in (OpType.SET_COLUMN_PROP, OpType.UNSET_COLUMN_PROP,
                   OpType.REMOVE_COLUMN, OpType.MOVE_COLUMN):
        if (op.table_id, op.field_id) in pending_new_columns:
            pass  # column is created by addColumn in this same change-set
        elif not index.get_column(op.table_id, op.field_id):
            return (f"{op.type.value} targets unknown column "
                    f"'{op.table_id}.{op.field_id}'")
        if op.type is OpType.MOVE_COLUMN:
            anchor = op.after_field_id or op.before_field_id
            if (
                anchor
                and (op.table_id, anchor) not in pending_new_columns
                and not index.get_column(op.table_id, anchor)
            ):
                return (
                    f"moveColumn anchor '{op.table_id}.{anchor}' is not a column "
                    "on that table"
                )

    if op.type in (OpType.SET_SECTION_PROP, OpType.UNSET_SECTION_PROP):
        if not _find_section(form, op.section_id) and op.section_id not in pending_new_sections:
            return f"{op.type.value} targets unknown section '{op.section_id}'"

    if op.type is OpType.ADD_FIELD:
        if (
            not _find_section(form, op.section_id)
            and op.section_id not in pending_new_sections
        ):
            return (
                f"addField targets unknown section '{op.section_id}'. "
                "Use an existing sectionId from the compact view or addSection first."
            )
        # Existing ids are moved into the target section (not duplicated).
        if op.field_id not in index.all_field_ids():
            pending_other = pending_new_ids - {op.field_id}
            if op.field_id in pending_other:
                return f"addField id '{op.field_id}' duplicated in change-set"

    if op.type is OpType.ADD_COLUMN:
        table = index.get_field(op.table_id)
        if table is None:
            return f"addColumn targets unknown table '{op.table_id}'"
        if table.node.get("type") not in COLUMN_BEARING_TYPES:
            return (f"addColumn target '{op.table_id}' is type "
                    f"'{table.node.get('type')}', not a table")
        if index.get_column(op.table_id, op.field_id):
            return f"addColumn id '{op.field_id}' already exists on '{op.table_id}'"

    return ""


#: LLM sometimes uses informal type names for a new select.
_TYPE_ALIASES = {
    "dropdown": "select",
    "drop-down": "select",
    "drop_down": "select",
    "picklist": "select",
    "combo": "select",
    "combobox": "select",
}

#: Table columns use a smaller type set than fields. Map common LLM mistakes
#: (e.g. textarea on an address column) so we do not 422 / spend a repair loop.
_COLUMN_TYPE_ALIASES = {
    **_TYPE_ALIASES,
    "textarea": "text",
    "text_area": "text",
    "textbox": "text",
    "longtext": "text",
    "multiline": "text",
    "email": "text",
    "phone": "text",
    "tel": "text",
    "url": "text",
    "password": "text",
    "time": "text",
    "datetime": "date",
}


def coerce_column_type(ctype: Any) -> Any:
    if not isinstance(ctype, str):
        return ctype
    mapped = _COLUMN_TYPE_ALIASES.get(ctype.strip().lower())
    return mapped if mapped else ctype


def _drop_noop_required_ops(form: dict[str, Any], ops: list[Op]) -> list[Op]:
    """Drop required=false / unset required when the field is already optional.

    The model often repeats that on every optional field; it only removes the
    JSON key and shows up as a false diff on unrelated fields.
    """
    index = build_index(form)
    kept: list[Op] = []
    for op in ops:
        if op.property != "required":
            kept.append(op)
            continue
        if op.type is OpType.UNSET_PROP:
            entry = index.get_field(op.field_id)
            if entry is not None and entry.node.get("required") is not True:
                continue
        if op.type is OpType.SET_PROP and op.value in (False, None):
            entry = index.get_field(op.field_id)
            if entry is not None and entry.node.get("required") is not True:
                continue
        kept.append(op)
    return kept


def coerce_form_column_types(form: dict[str, Any]) -> None:
    """In-place: rewrite invalid table-column types to the closest allowed type."""
    for field in _walk_fields(form):
        if field.get("type") not in COLUMN_BEARING_TYPES:
            continue
        cols = field.get("columns")
        if not isinstance(cols, list):
            continue
        for col in cols:
            if isinstance(col, dict) and "type" in col:
                col["type"] = coerce_column_type(col["type"])


#: Select/radio/multiselect option values must be integers (or YES/NO).
_STATIC_INT_OPTION_TYPES = frozenset({"select", "multiselect", "radio"})
_CONDITION_KEYS = ("visibleWhen", "hiddenWhen", "disabledWhen")


def coerce_form_static_option_values(form: dict[str, Any]) -> None:
    """
    In-place: rewrite string option values ('male', 'option_1') to 1, 2, 3.

    Edit-mode already does this per-op. Generate/document enrich did not, so the
    model was asked to regenerate the whole form when L2 rejected string values.
    visibleWhen / hiddenWhen / disabledWhen entries that used the old strings are
    rewritten to the new integers so conditions still match.
    """
    maps: dict[str, dict[Any, Any]] = {}
    for field in _walk_fields(form):
        if field.get("type") not in _STATIC_INT_OPTION_TYPES:
            continue
        if field.get("datasource"):
            continue
        options = field.get("options")
        if not isinstance(options, list):
            continue
        coerced, mapping = _integer_static_options_with_map(options)
        field["options"] = coerced
        fid = field.get("id")
        if fid and mapping:
            maps[str(fid)] = mapping
    if not maps:
        return
    for field in _walk_fields(form):
        for key in _CONDITION_KEYS:
            if key in field:
                _remap_condition_values(field[key], maps)
    for section in form.get("sections") or []:
        if not isinstance(section, dict):
            continue
        for key in _CONDITION_KEYS:
            if key in section:
                _remap_condition_values(section[key], maps)


def _remap_condition_values(cond: Any, maps: dict[str, dict[Any, Any]]) -> None:
    if not isinstance(cond, dict):
        return
    for ref_id, vals in cond.items():
        remap = maps.get(str(ref_id))
        if not remap or not isinstance(vals, list):
            continue
        cond[ref_id] = [remap[v] if v in remap else v for v in vals]


def _last_section_id(form: dict[str, Any]) -> str:
    for section in reversed(form.get("sections") or []):
        if isinstance(section, dict) and section.get("id"):
            return str(section["id"])
    return ""


def _promote_unknown_field_ops(form: dict[str, Any], ops: list[Op]) -> list[Op]:
    """
    Turn setProp/addOption on a missing field id into addField.

    "Add gender dropdown" often comes back as setProp on `gender` with no
    addField. That used to 422; we create the field on the last section instead.
    """
    if not ops:
        return ops
    index = build_index(form)
    existing = index.all_field_ids()
    pending_add = {op.field_id for op in ops if op.type is OpType.ADD_FIELD and op.field_id}

    unknown: list[str] = []
    seen: set[str] = set()
    for op in ops:
        if op.type not in (
            OpType.SET_PROP,
            OpType.UNSET_PROP,
            OpType.ADD_OPTION,
            OpType.REMOVE_OPTION,
        ):
            continue
        fid = op.field_id
        if not fid or fid in existing or fid in pending_add or fid in seen:
            continue
        seen.add(fid)
        unknown.append(fid)

    if not unknown:
        return ops

    section_id = _last_section_id(form)
    if not section_id:
        return ops

    absorbed: set[int] = set()
    created: list[Op] = []
    for fid in unknown:
        field: dict[str, Any] = {"id": fid}
        extra_options: list[Any] = []
        for op in ops:
            if op.field_id != fid:
                continue
            if op.type is OpType.SET_PROP:
                if op.property in ("id", "") or op.property in PROTECTED_FIELD_PROPS:
                    absorbed.add(id(op))
                    continue
                field[op.property] = copy.deepcopy(op.value)
                absorbed.add(id(op))
            elif op.type is OpType.ADD_OPTION:
                if isinstance(op.value, dict):
                    extra_options.append(copy.deepcopy(op.value))
                absorbed.add(id(op))
            elif op.type in (OpType.UNSET_PROP, OpType.REMOVE_OPTION):
                absorbed.add(id(op))
        if extra_options:
            existing_opts = field.get("options")
            merged = list(existing_opts) if isinstance(existing_opts, list) else []
            merged.extend(extra_options)
            field["options"] = merged
        raw_type = str(field.get("type") or "").strip().lower()
        if raw_type in _TYPE_ALIASES:
            field["type"] = _TYPE_ALIASES[raw_type]
        elif not raw_type:
            field["type"] = "select" if field.get("options") else "text"
        if not isinstance(field.get("label"), dict) or not field["label"].get("en"):
            field["label"] = {"en": fid.replace("_", " ").title()}
        if field.get("type") in ("select", "multiselect", "radio") and isinstance(
            field.get("options"), list
        ):
            field["options"] = _integer_static_options(field["options"])
        created.append(
            Op(
                type=OpType.ADD_FIELD,
                section_id=section_id,
                field_id=fid,
                value=field,
            )
        )

    rest = [op for op in ops if id(op) not in absorbed]
    return created + rest


def _integer_static_options(options: list[Any]) -> list[Any]:
    """Static select values must be integers (or YES/NO); strings become 1, 2, 3."""
    coerced, _ = _integer_static_options_with_map(options)
    return coerced


def _integer_static_options_with_map(
    options: list[Any],
) -> tuple[list[Any], dict[Any, Any]]:
    """Like _integer_static_options, plus old-value → new-value for condition rewrite."""
    out: list[Any] = []
    mapping: dict[Any, Any] = {}
    next_int = 1
    used: set[int] = set()
    for opt in options:
        if not isinstance(opt, dict):
            continue
        item = copy.deepcopy(opt)
        val = item.get("value")
        if isinstance(val, bool):
            mapping[val] = val
            out.append(item)
            continue
        if isinstance(val, int):
            used.add(val)
            mapping[val] = val
            out.append(item)
            continue
        if isinstance(val, str):
            s = val.strip()
            if s.upper() in {"YES", "NO"}:
                item["value"] = s.upper()
                mapping[val] = item["value"]
                out.append(item)
                continue
            if s.isdigit():
                n = int(s)
                item["value"] = n
                used.add(n)
                mapping[val] = n
                out.append(item)
                continue
        while next_int in used:
            next_int += 1
        item["value"] = next_int
        used.add(next_int)
        mapping[val] = next_int
        next_int += 1
        out.append(item)
    return out, mapping


def _auto_fill_target_ids(mapping: dict[str, Any]) -> list[str]:
    """Field ids that auto_fill_mapping writes into (values, not response paths)."""
    ids: list[str] = []
    for val in mapping.values():
        if isinstance(val, str):
            fid = val.strip()
            if fid:
                ids.append(fid)
        elif isinstance(val, list):
            for item in val:
                if isinstance(item, str) and item.strip():
                    ids.append(item.strip())
    return ids


def _csv_id_list(value: Any) -> list[str]:
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    if isinstance(value, list):
        return [str(part).strip() for part in value if str(part).strip()]
    return []


def _union_csv_ids(existing: Any, extra: Any) -> str:
    current = _csv_id_list(existing)
    seen = set(current)
    for fid in _csv_id_list(extra):
        if fid not in seen:
            current.append(fid)
            seen.add(fid)
    return ",".join(current)


def _append_conditional_lock_ids(merged: dict[str, Any], extra_ids: list[str]) -> None:
    """Keep lock_filled_fields_conditional in sync when mapping gains targets."""
    existing = merged.get("lock_filled_fields_conditional")
    if not extra_ids or not isinstance(existing, str) or not existing.strip():
        return
    merged["lock_filled_fields_conditional"] = _union_csv_ids(existing, extra_ids)


def _deep_merge_dicts(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, val in patch.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge_dicts(merged[key], val)
        else:
            merged[key] = copy.deepcopy(val)
    return merged


def _merge_api_config(existing: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Deep-merge partial api_config patches without dropping endpoint/mapping."""
    merged = copy.deepcopy(existing)
    mapping_patch: dict[str, Any] | None = None
    for key, val in patch.items():
        if key == "lock_filled_fields" and val is False:
            merged.pop("lock_filled_fields", None)
            continue
        if key == "lock_filled_fields_conditional":
            if val is None or val is False:
                merged.pop("lock_filled_fields_conditional", None)
            else:
                # Model often re-emits only the NEW lock ids; union so old ids stay.
                merged[key] = _union_csv_ids(merged.get(key), val)
            continue
        if (
            key == "auto_fill_mapping"
            and isinstance(val, dict)
            and isinstance(merged.get(key), dict)
        ):
            mapping_patch = val
            merged[key] = {**merged[key], **val}
        elif (
            key == "payload_mapping"
            and isinstance(val, dict)
            and isinstance(merged.get(key), dict)
        ):
            merged[key] = _deep_merge_dicts(merged[key], val)
        else:
            if key == "auto_fill_mapping" and isinstance(val, dict):
                mapping_patch = val
            merged[key] = copy.deepcopy(val)
    if mapping_patch is not None:
        _append_conditional_lock_ids(merged, _auto_fill_target_ids(mapping_patch))
    return merged


def _apply_one(op: Op, form: dict) -> str:
    """Mutate `form` for a single (already-validated) op. Returns changed id."""
    index = build_index(form)

    if op.type is OpType.SET_PROP:
        node = index.get_field(op.field_id).node
        if op.property == "api_config" and isinstance(op.value, dict):
            existing = node.get("api_config")
            node["api_config"] = _merge_api_config(
                existing if isinstance(existing, dict) else {}, op.value
            )
        elif (
            op.property in ("label", "placeholder", "description")
            and isinstance(op.value, dict)
            and isinstance(node.get(op.property), dict)
        ):
            node[op.property] = {**node[op.property], **op.value}
        else:
            node[op.property] = op.value
        return op.field_id

    if op.type is OpType.UNSET_PROP:
        index.get_field(op.field_id).node.pop(op.property, None)
        return op.field_id

    if op.type is OpType.SET_SECTION_PROP:
        section = _find_section(form, op.section_id)
        if (
            op.property in ("title", "description")
            and isinstance(op.value, dict)
            and isinstance(section.get(op.property), dict)
        ):
            section[op.property] = {**section[op.property], **op.value}
        else:
            section[op.property] = op.value
        return op.section_id

    if op.type is OpType.UNSET_SECTION_PROP:
        section = _find_section(form, op.section_id)
        section.pop(op.property, None)
        return op.section_id
    if op.type is OpType.ADD_SECTION:
        val = op.value if isinstance(op.value, dict) else {}
        sec_id = op.section_id or str(val.get("id") or "")
        title = val.get("title")
        if not isinstance(title, dict):
            title = {"en": str(title or sec_id.replace("_", " ").title())}
        incoming = val.get("fields") if isinstance(val.get("fields"), list) else []
        form.setdefault("sections", []).append(
            {
                "id": sec_id,
                "title": title,
                "fields": [],
            }
        )
        dest = form["sections"][-1]["fields"]
        index = build_index(form)
        for item in incoming:
            if isinstance(item, str) and item:
                if index.has_id(item):
                    _move_field(form, item, dest_section_id=sec_id)
                continue
            if not isinstance(item, dict) or not item.get("id"):
                continue
            fid = str(item["id"])
            if index.has_id(fid):
                _move_field(form, fid, dest_section_id=sec_id)
            else:
                _ensure_placeholders(item)
                dest.append(item)
        return sec_id


    if op.type is OpType.SET_COLUMN_PROP:
        col = index.get_column(op.table_id, op.field_id).node
        if op.property == "api_config" and isinstance(op.value, dict):
            existing = col.get("api_config")
            col["api_config"] = _merge_api_config(
                existing if isinstance(existing, dict) else {}, op.value
            )
        else:
            col[op.property] = op.value
        return op.table_id

    if op.type is OpType.UNSET_COLUMN_PROP:
        index.get_column(op.table_id, op.field_id).node.pop(op.property, None)
        return op.table_id

    if op.type is OpType.ADD_OPTION:
        node = index.get_field(op.field_id).node
        node.setdefault("options", []).append(op.value)
        return op.field_id

    if op.type is OpType.REMOVE_OPTION:
        node = index.get_field(op.field_id).node
        opts = node.get("options", [])
        node["options"] = [o for o in opts if o.get("value") != op.option_value]
        return op.field_id

    if op.type is OpType.ADD_FIELD:
        section = _find_section(form, op.section_id)
        existing_list, _, existing = _locate_field(form, op.field_id)
        if existing is not None:
            _move_field(
                form,
                op.field_id,
                after_id=op.after_field_id,
                before_id=op.before_field_id,
                dest_section_id=op.section_id,
            )
            return op.field_id
        fields = section.setdefault("fields", [])
        if isinstance(op.value, dict):
            _ensure_placeholders(op.value)
        _place_in_list(
            fields,
            op.value,
            after_id=op.after_field_id,
            before_id=op.before_field_id,
        )
        return op.field_id

    if op.type is OpType.REMOVE_FIELD:
        _remove_field_everywhere(form, op.field_id)
        return op.field_id

    if op.type is OpType.MOVE_FIELD:
        _move_field(
            form,
            op.field_id,
            after_id=op.after_field_id,
            before_id=op.before_field_id,
            dest_section_id=op.section_id,
        )
        return op.field_id

    if op.type is OpType.MOVE_SECTION:
        _move_section(
            form,
            op.section_id,
            after_id=op.after_section_id,
            before_id=op.before_section_id,
        )
        return op.section_id

    if op.type is OpType.ADD_COLUMN:
        table = index.get_field(op.table_id)
        col = copy.deepcopy(op.value)
        if isinstance(col, dict):
            _ensure_placeholders(col)
        table.node.setdefault("columns", []).append(col)
        return op.table_id

    if op.type is OpType.REMOVE_COLUMN:
        table = index.get_field(op.table_id)
        cols = table.node.get("columns") or []
        table.node["columns"] = [
            c for c in cols
            if not (isinstance(c, dict) and c.get("id") == op.field_id)
        ]
        return op.table_id

    if op.type is OpType.MOVE_COLUMN:
        table = index.get_field(op.table_id)
        cols = table.node.setdefault("columns", [])
        item = next(
            (c for c in cols if isinstance(c, dict) and c.get("id") == op.field_id),
            None,
        )
        if item is None:
            raise ValueError(f"column '{op.field_id}' not found on '{op.table_id}'")
        _place_in_list(
            cols,
            item,
            after_id=op.after_field_id,
            before_id=op.before_field_id,
            already_in_list=True,
        )
        return op.table_id

    if op.type is OpType.ADD_CROSS_FIELD_VALIDATOR:
        from app.core.cross_field_validators import (
            _existing_validator_ids,
            _normalize_rule,
        )

        used = _existing_validator_ids(form)
        rule = _normalize_rule(op.value if isinstance(op.value, dict) else {}, used)
        if not rule:
            raise ValueError("addCrossFieldValidator value must include expression")
        rows = form.get("crossFieldValidators")
        if not isinstance(rows, list):
            rows = []
            form["crossFieldValidators"] = rows
        by_id = {
            str(r.get("id")): r for r in rows if isinstance(r, dict) and r.get("id")
        }
        by_id[rule["id"]] = rule
        form["crossFieldValidators"] = list(by_id.values())
        return rule["id"]

    if op.type is OpType.REMOVE_CROSS_FIELD_VALIDATOR:
        rows = form.get("crossFieldValidators")
        if not isinstance(rows, list):
            return op.field_id or "crossFieldValidators"
        vid = (op.field_id or "").strip()
        if not vid:
            form.pop("crossFieldValidators", None)
            return "crossFieldValidators"
        form["crossFieldValidators"] = [
            r
            for r in rows
            if not (isinstance(r, dict) and str(r.get("id")) == vid)
        ]
        if not form["crossFieldValidators"]:
            form.pop("crossFieldValidators", None)
        return vid or "crossFieldValidators"

    if op.type is OpType.CLEAR_CROSS_FIELD_VALIDATORS:
        form.pop("crossFieldValidators", None)
        return "crossFieldValidators"

    return ""


def _find_section(form: dict, section_id: str) -> dict | None:
    for section in form.get("sections", []):
        if isinstance(section, dict) and section.get("id") == section_id:
            return section
    return None


def _move_section(
    form: dict,
    section_id: str,
    *,
    after_id: str = "",
    before_id: str = "",
) -> None:
    """Reorder a top-level section; keeps all of its fields and subsections."""
    sections = form.setdefault("sections", [])
    item = next(
        (
            s
            for s in sections
            if isinstance(s, dict) and s.get("id") == section_id
        ),
        None,
    )
    if item is None:
        raise ValueError(f"section '{section_id}' not found")
    _place_in_list(
        sections,
        item,
        after_id=after_id,
        before_id=before_id,
        already_in_list=True,
    )


def _section_snapshot(section: dict[str, Any] | None) -> dict[str, Any] | None:
    """Section metadata only — fields are diffed as their own ids."""
    if not isinstance(section, dict):
        return None
    return {
        k: copy.deepcopy(v)
        for k, v in section.items()
        if k not in _SECTION_DIFF_SKIP
    }


def _resolve_section_id(
    form: dict, requested: str, *, allow_only_section: bool = True
) -> str | None:
    """Map invented section ids (e.g. 'address') to an existing section when obvious."""
    if not requested:
        return None
    if _find_section(form, requested):
        return requested
    sections = [s for s in form.get("sections", []) if isinstance(s, dict)]
    req = requested.lower().replace("_", " ").strip()
    req_id = requested.lower().replace(" ", "_")
    for sec in sections:
        sid = str(sec.get("id", ""))
        if sid.lower() == req_id:
            return sid
    for sec in sections:
        title = ((sec.get("title") or {}).get("en") or "").lower()
        if req in title or (len(req) > 3 and req in title.replace(" ", "")):
            return sec.get("id")
    for sec in sections:
        sid = str(sec.get("id", "")).lower()
        if req_id in sid or sid in req_id:
            return sec.get("id")
    if allow_only_section and len(sections) == 1:
        only = sections[0].get("id")
        # Do not dump a new Permanent/Correspondence section into the only
        # existing section (e.g. Basic Details).
        if any(
            token in req_id
            for token in ("permanent", "correspond", "beneficiary", "ekyc")
        ):
            return None
        if isinstance(only, str) and only:
            return only
    return None


def _normalize_section_ids(form: dict, ops: list[Op]) -> None:
    pending_sections = {
        op.section_id for op in ops if op.type is OpType.ADD_SECTION and op.section_id
    }
    for op in ops:
        if not op.section_id:
            continue
        if op.section_id in pending_sections:
            continue
        if op.type in (
            OpType.ADD_FIELD,
            OpType.MOVE_FIELD,
            OpType.SET_SECTION_PROP,
            OpType.UNSET_SECTION_PROP,
        ):
            resolved = _resolve_section_id(
                form,
                op.section_id,
                allow_only_section=op.type is not OpType.MOVE_FIELD,
            )
            if resolved:
                op.section_id = resolved




def _unknown_op_error(i: int, op_name: Any) -> str:
    name = str(op_name) if op_name else ""
    hint = _UNKNOWN_OP_HINTS.get(name)
    extra = f"; {hint}" if hint else f". Allowed ops: {_ALLOWED_OPS}"
    return f"op[{i}] has unknown op '{op_name}'{extra}"


def _iter_field_lists(form: dict) -> list[list]:
    lists: list[list] = []
    for section in form.get("sections", []) or []:
        if not isinstance(section, dict):
            continue
        if isinstance(section.get("fields"), list):
            lists.append(section["fields"])
        for sub in section.get("subSections") or []:
            if isinstance(sub, dict) and isinstance(sub.get("fields"), list):
                lists.append(sub["fields"])
    return lists


def _locate_field(form: dict, field_id: str) -> tuple[list | None, int, dict | None]:
    for lst in _iter_field_lists(form):
        for i, item in enumerate(lst):
            if isinstance(item, dict) and item.get("id") == field_id:
                return lst, i, item
    return None, -1, None


def _place_in_list(
    dest: list,
    item: dict,
    *,
    after_id: str = "",
    before_id: str = "",
    already_in_list: bool = False,
) -> None:
    """Insert `item` after/before an id, or append. Handles same-list moves."""
    if already_in_list or any(
        isinstance(f, dict) and f.get("id") == item.get("id") for f in dest
    ):
        dest[:] = [
            f for f in dest
            if not (isinstance(f, dict) and f.get("id") == item.get("id"))
        ]
    if after_id:
        for i, f in enumerate(dest):
            if isinstance(f, dict) and f.get("id") == after_id:
                dest.insert(i + 1, item)
                return
        dest.append(item)
        return
    if before_id:
        for i, f in enumerate(dest):
            if isinstance(f, dict) and f.get("id") == before_id:
                dest.insert(i, item)
                return
        dest.append(item)
        return
    dest.append(item)


def _move_field(
    form: dict,
    field_id: str,
    *,
    after_id: str = "",
    before_id: str = "",
    dest_section_id: str = "",
) -> None:
    src, _, item = _locate_field(form, field_id)
    if item is None or src is None:
        raise ValueError(f"field '{field_id}' not found")
    src.remove(item)

    dest: list | None = None
    if dest_section_id:
        section = _find_section(form, dest_section_id)
        if section is None:
            src.append(item)
            raise ValueError(f"section '{dest_section_id}' not found")
        dest = section.setdefault("fields", [])
    else:
        anchor = after_id or before_id
        if anchor:
            dest, _, _ = _locate_field(form, anchor)
        if dest is None:
            dest = src

    _place_in_list(dest, item, after_id=after_id, before_id=before_id)


def _remove_field_everywhere(form: dict, field_id: str) -> None:
    """Remove a field by id from any section.fields or subSection.fields list."""
    for section in form.get("sections", []):
        if not isinstance(section, dict):
            continue
        if isinstance(section.get("fields"), list):
            section["fields"] = [
                f for f in section["fields"]
                if not (isinstance(f, dict) and f.get("id") == field_id)
            ]
        for sub in section.get("subSections", []) or []:
            if isinstance(sub, dict) and isinstance(sub.get("fields"), list):
                sub["fields"] = [
                    f for f in sub["fields"]
                    if not (isinstance(f, dict) and f.get("id") == field_id)
                ]


# --- Diff -------------------------------------------------------------------


@dataclass
class FieldDiff:
    """Before/after snapshot for one affected field id."""

    field_id: str
    before: dict[str, Any] | None   # None => the field was added
    after: dict[str, Any] | None    # None => the field was removed


def build_diff(
    original: dict[str, Any],
    updated: dict[str, Any],
    changed_ids: list[str],
) -> list[FieldDiff]:
    """
    Produce a per-field (or per-section) before/after diff for the reviewer.

    Field ids resolve via the form index. Ids that are sections (and not fields)
    snapshot section metadata only — nested fields stay out of that snapshot.
    """
    before_index = build_index(original)
    after_index = build_index(updated)

    diffs: list[FieldDiff] = []
    for fid in dict.fromkeys(changed_ids):  # de-dupe, preserve order
        before = before_index.get_field(fid)
        after = after_index.get_field(fid)
        if before is not None or after is not None:
            diffs.append(FieldDiff(
                field_id=fid,
                before=copy.deepcopy(before.node) if before else None,
                after=copy.deepcopy(after.node) if after else None,
            ))
            continue
        bsec = _find_section(original, fid)
        asec = _find_section(updated, fid)
        if bsec is not None or asec is not None:
            diffs.append(FieldDiff(
                field_id=fid,
                before=_section_snapshot(bsec),
                after=_section_snapshot(asec),
            ))
    return diffs


def list_changed_ids(
    original: dict[str, Any], updated: dict[str, Any]
) -> list[str]:
    """
    Field ids whose node changed, plus section ids whose metadata changed
    (visibleWhen, title, etc. — not nested fields).
    """
    before = build_index(original)
    after = build_index(updated)
    ids: list[str] = []
    all_ids = before.all_field_ids() | after.all_field_ids()
    for fid in all_ids:
        b = before.get_field(fid)
        a = after.get_field(fid)
        if (b is None) != (a is None):
            ids.append(fid)
        elif b is not None and a is not None and b.node != a.node:
            ids.append(fid)

    before_sections = {
        str(s.get("id")): s
        for s in original.get("sections") or []
        if isinstance(s, dict) and s.get("id")
    }
    after_sections = {
        str(s.get("id")): s
        for s in updated.get("sections") or []
        if isinstance(s, dict) and s.get("id")
    }
    for sid in list(dict.fromkeys([*before_sections, *after_sections])):
        if _section_snapshot(before_sections.get(sid)) != _section_snapshot(
            after_sections.get(sid)
        ):
            ids.append(sid)

    before_sids = [
        str(s.get("id"))
        for s in original.get("sections") or []
        if isinstance(s, dict) and s.get("id")
    ]
    after_sids = [
        str(s.get("id"))
        for s in updated.get("sections") or []
        if isinstance(s, dict) and s.get("id")
    ]
    if before_sids != after_sids:
        for sid in after_sids:
            if sid not in before_sids:
                continue
            if before_sids.index(sid) != after_sids.index(sid) and sid not in ids:
                ids.append(sid)

    before_order = _section_field_orders(original)
    after_order = _section_field_orders(updated)
    for sid in list(dict.fromkeys([*before_order, *after_order])):
        bpos = {fid: i for i, fid in enumerate(before_order.get(sid, []))}
        apos = {fid: i for i, fid in enumerate(after_order.get(sid, []))}
        for fid in dict.fromkeys([*bpos, *apos]):
            if bpos.get(fid) != apos.get(fid) and fid not in ids:
                ids.append(fid)
    return ids


def _section_field_orders(form: dict[str, Any]) -> dict[str, list[str]]:
    orders: dict[str, list[str]] = {}
    for section in form.get("sections") or []:
        if not isinstance(section, dict) or not section.get("id"):
            continue
        sid = str(section["id"])
        ids: list[str] = []
        for f in section.get("fields") or []:
            if isinstance(f, dict) and f.get("id"):
                ids.append(str(f["id"]))
        for sub in section.get("subSections") or []:
            if not isinstance(sub, dict):
                continue
            for f in sub.get("fields") or []:
                if isinstance(f, dict) and f.get("id"):
                    ids.append(str(f["id"]))
        orders[sid] = ids
    return orders


def diff_to_dicts(diffs: list[FieldDiff]) -> list[dict[str, Any]]:
    """Serialize diffs for the API response `diff` field."""
    return [
        {"fieldId": d.field_id, "before": d.before, "after": d.after}
        for d in diffs
    ]
