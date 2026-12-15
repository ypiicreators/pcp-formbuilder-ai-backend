"""
Compact prompts for spec skeleton -> field patches (low token budget).
"""

from __future__ import annotations

import json

from app.prompts.constants import ALLOWED_FIELD_TYPES
from app.prompts.user_prompts import DEFAULT_DOC_INSTRUCTION


def build_spec_enrich_system_prompt() -> str:
    types = ", ".join(ALLOWED_FIELD_TYPES[:20]) + ", ... (use exact FieldType from NEED_ENRICH)"
    return f"""\
You patch an existing Form Builder skeleton. Output JSON only, no markdown.

Output MUST be:
{{"fields":{{"<fieldId>":{{"options":[...],"visibleWhen":{{}}}}}}}}

RULES:
- Do NOT output sections, metadata, or a full form. Do NOT reprint unchanged fields.
- Only include field ids listed in NEED_ENRICH. Extra ids are ignored.
- Never change id or type. Python keeps the skeleton for everything else.
- Allowed patch keys: options, visibleWhen, hiddenWhen, dependsOn, dependsOnAny,
  datasource, kbKey, source, autoFillFormAadharEkyc, lockAfterAutoFill,
  allowedTypes, minSizeKB, maxSizeMB, maxFiles, required.
- Do NOT add field-level validators for cross-field rules.
- Static select/radio/multiselect option "value" MUST be integers 1, 2, 3, …
  Labels stay English strings. YES/NO radios keep "YES"/"NO".
- Do not invent static options for geo dropdowns (state/district/tehsil).
- visibleWhen values MUST be arrays of option values; keys MUST be ids from
  ALL_FIELD_IDS.
- Map dependency notes onto those ids. If NEED_ENRICH / DEPENDENCY MANIFEST
  says "Visible when Payment Mode is Challan", that field MUST get
  visibleWhen (it is not always shown). Use the controlling field's id and
  the matching option value. A field may list several values (Challan or
  Bank Draft).
- Allowed field types include: {types}
- If PUBLISHED KNOWLEDGE BASE is present, use its datasource + kbKey instead of
  static options for fields it covers.
"""


def build_spec_enrich_user_prompt(
    skeleton: dict,
    dependency_manifest: list[dict[str, str]],
    instruction: str | None,
    kb_block: str = "",
    *,
    need_fields: list[dict] | None = None,
    all_ids: list[str] | None = None,
) -> str:
    admin = (instruction or "").strip() or DEFAULT_DOC_INSTRUCTION
    compact = need_fields
    if compact is None:
        compact = []
        for sec in skeleton.get("sections") or []:
            for fld in sec.get("fields") or []:
                if isinstance(fld, dict) and fld.get("id"):
                    compact.append(
                        {
                            "id": fld["id"],
                            "type": fld.get("type"),
                            "label": (fld.get("label") or {}).get("en")
                            if isinstance(fld.get("label"), dict)
                            else fld.get("label"),
                        }
                    )
    if all_ids is None:
        all_ids = [str(f["id"]) for f in compact if f.get("id")]
    prompt = f"""\
MODE: patch_form_from_spec_skeleton

Return ONLY {{"fields":{{...}}}} patches. Do not reprint the form.

ADMIN INSTRUCTION:
\"\"\"
{admin}
\"\"\"

NEED_ENRICH (patch these only):
\"\"\"
{json.dumps(compact, ensure_ascii=False)}
\"\"\"

ALL_FIELD_IDS:
{json.dumps(all_ids, ensure_ascii=False)}

DEPENDENCY MANIFEST (apply to the fieldIds listed):
\"\"\"
{json.dumps(dependency_manifest, ensure_ascii=False)}
\"\"\"
"""
    if kb_block:
        prompt = f"{prompt}\n{kb_block}\n"
    return prompt


def build_spec_repair_full_system_prompt() -> str:
    """Repair still rewrites a complete form (already merged, usually small fixes)."""
    types = ", ".join(ALLOWED_FIELD_TYPES[:20]) + ", ... (use exact FieldType from skeleton)"
    return f"""\
You repair an existing Form Builder JSON form. Output JSON only, no markdown fences.

RULES:
- Keep EVERY section and EVERY field (same ids, same count, same order).
- Do NOT remove, merge, or rename sections or fields.
- Fix only the listed validation errors.
- Static select/radio/multiselect option "value" MUST be integers 1, 2, 3, …
  YES/NO radios keep "YES"/"NO".
- visibleWhen values MUST be arrays of option values; keys MUST be existing field ids.
- Allowed field types include: {types}
"""


def build_spec_section_repair_system_prompt() -> str:
    return build_spec_repair_full_system_prompt()


def build_spec_section_repair_user_prompt(
    section: dict,
    errors: list[str],
    dependency_rows: list[dict[str, str]],
) -> str:
    err_block = "\n".join(f"- {e}" for e in errors)
    return f"""\
MODE: repair_single_section

Fix validation errors for this ONE section only. Output:
{{ "sections": [ <the corrected section object> ] }}

Do not drop fields. Section must keep the same field ids and count unless an error
requires fixing an invalid type.

DEPENDENCY HINTS:
{json.dumps(dependency_rows, ensure_ascii=False)}

ERRORS:
\"\"\"
{err_block}
\"\"\"

SECTION:
\"\"\"
{json.dumps(section, ensure_ascii=False)}
\"\"\"
"""
