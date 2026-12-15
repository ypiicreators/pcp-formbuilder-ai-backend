"""
Mode-specific user prompts + the repair prompt for the PCP AI Form Builder.

The system prompt (system_prompt.py) carries the schema rules. These user prompts
carry the admin's input for each mode:

  - generate_nl   : natural-language description -> whole form
  - generate_doc  : uploaded document + instruction -> whole form
  - edit_json     : existing form + instruction -> ID-anchored change-set
  - repair        : previous invalid output + validation errors -> corrected output
"""

import json

# Default instruction when document-mode prompt is blank (API contract §4.7).
DEFAULT_DOC_INSTRUCTION: str = (
    "Implement every section and field defined in the uploaded document as "
    "Form Builder JSON. Do not omit, merge, or rename sections or fields."
)

#: Used when a document is uploaded against an EXISTING form — only sections
#: defined in this document are generated; the server appends them.
DEFAULT_DOC_APPEND_INSTRUCTION: str = (
    "Implement every NEW section and field defined in this document only. Do "
    "not recreate or replace existing canvas sections — your output will be "
    "appended."
)

# Shared fidelity rules for attachment and extracted-text document paths.
_DOC_FIDELITY_RULES: str = """\
Rules specific to this mode:
- The uploaded document IS the source of truth for sections and fields. Your job
  is to IMPLEMENT it in Form Builder JSON — not to guess, summarize, redesign, or
  infer a different form.
- Include EVERY section the document defines (numbered headings, titled blocks,
  tables grouped by section, etc.). Do not merge separate sections or drop any.
- Include EVERY field the document lists for each section. One row/line per field
  unless the document explicitly defines a table/computed_table field type.
- Preserve section titles and field labels from the document (use "en" labels;
  add "pa" / "hi" only when the document provides that text).
- Use the field TYPE named in the document when it matches allowed FieldTypes;
  otherwise choose the closest allowed type and keep the label.
- Map dependency / visibility / autofill notes from the document to visibleWhen,
  dependsOn, datasource, eKYC autofill, profile autofill, and related FEATURE
  CONTRACT properties using stable field ids derived from labels.
- Do NOT invent fields, sections, or options that are not in the document.
- Do NOT replace a list of fields with a generic table unless the document's
  type column says table or computed_table.
- Issuing-authority boilerplate, signatures, and decorative seals are not fields —
  skip only those if they appear as document chrome, not as listed inputs.
"""


def _doc_append_rules() -> str:
    return """
- An existing form ALREADY exists on the canvas. Emit ONLY section(s) and fields
  defined in THIS document. Do not recreate prior canvas sections.
- Prefer fresh section/field ids that will not collide with names already in use.
- The server APPENDS your sections; existing canvas fields must remain untouched.
"""


def build_nl_prompt(description: str) -> str:
    """Mode A -- natural language. The description IS the instruction (required)."""
    return f"""\
MODE: generate_from_description

Create a Form Builder configuration for the following requirement. Infer sensible
field types, validations, and options. For every user-facing label, title,
placeholder, helpText, and static option label, use LocalizedText with both "en"
(English) and "pa" (Punjabi in Gurmukhi script). Translate sensible English UI
copy to Gurmukhi; keep proper nouns and codes as appropriate.

Emit COMPACT valid JSON: only the sections and fields named in the requirement.
Omit empty "hi", omit false/empty optional keys, omit unused FEATURE CONTRACT
properties. Do not invent extra sections. The server fills structural defaults
after parse — still emit real field types, stable ids, and real select/radio/checkbox
options when the requirement names them (e.g. Male/Female for Gender).

Section order: emit sections in the same order the requirement lists them (first
mentioned section appears first in the sections array).

English/Punjabi pairs: ids applicant_name + applicant_name_pa (or <id> + <id>_pa).
Enable transliteration on the ENGLISH field only; transliterationField is the
Punjabi field id. Do not enable transliteration on the Punjabi field.

Date of birth: type "date", id date_of_birth, format DD/MM/YYYY. Age: type
"calculated", formula calculateAge(date_of_birth). Do not use live_capture or
beneficiary_photo for date of birth.

If the requirement asks for a total / sum of a specific table column (e.g.
income), that column MUST be type "number" with "showTotal": true. Do not set
showTotal on any other column unless the requirement also asks to sum it.

Use FEATURE CONTRACT property names for advanced config: every file upload uses
defaults allowedTypes ["pdf","jpg","jpeg","png"], minSizeKB 500, maxSizeMB 3
(never maxSizeKB for the MB cap), maxFiles 1, plus DocumentType; file OCR adds
OCR + doc_type. API dropdowns
(datasource url/method/payload), eKYC
autofill (source + autoFillFormAadharEkyc), PAN autofill, profile autofill,
computed_table.computation, api_trigger api_config, date validators, highlightRules,
requiredExpression, htmlContent on htmlDescription. Never invent aliases.

REQUIREMENT:
\"\"\"
{description.strip()}
\"\"\"
"""


def build_section_spec_prompt(
    *,
    section_number: int,
    section_title: str,
    field_rows: list[tuple[str, str, str]],
    section_index: int,
    total_sections: int,
    instruction: str | None,
    document_checklist: str,
) -> str:
    """
    One numbered spec section -> a single Section in { "sections": [ ... ] }.
    Used by section-by-section document orchestration for pipe-table specs.
    """
    admin_instruction = (instruction or "").strip() or DEFAULT_DOC_INSTRUCTION
    rows = "\n".join(
        f"  - {name} | {ftype} | {dep}"
        for name, ftype, dep in field_rows
    )
    return f"""\
MODE: generate_from_document_section ({section_index} of {total_sections})

Implement ONLY the section below as Form Builder JSON. Output a form object with
EXACTLY ONE entry in "sections" — no other sections.

{_DOC_FIDELITY_RULES}
DOCUMENT CHECKLIST (full form — do not skip other sections in later calls):
\"\"\"
{document_checklist.strip()}
\"\"\"

THIS SECTION ({section_number}. {section_title}) — implement EVERY row:
\"\"\"
{rows}
\"\"\"

- section.id: stable snake_case from the section title (unique within the form).
- One field per row; label.en from the Field Name column; type from the Type column.
- Map the Dependency column to visibleWhen, dependsOn, autofill/source props, etc.
- Punjabi label fields only when the row name mentions Punjabi.

ADMIN INSTRUCTION:
\"\"\"
{admin_instruction}
\"\"\"
"""


def build_doc_prompt(
    instruction: str | None, *, append_to_existing: bool = False
) -> str:
    """
    Mode B -- document upload, native document input.

    The document itself is attached to the provider call as an attachment; this
    prompt only carries the intent. If the instruction is blank, the server
    default is used.

    When `append_to_existing` is True, the admin already has a form on the
    canvas: instruct the model to emit ONLY new sections for this document
    (the server will append them without touching existing sections).
    """
    default = (
        DEFAULT_DOC_APPEND_INSTRUCTION
        if append_to_existing
        else DEFAULT_DOC_INSTRUCTION
    )
    admin_instruction = (instruction or "").strip() or default
    append_rules = _doc_append_rules() if append_to_existing else ""
    return f"""\
MODE: generate_from_document

A document is ATTACHED (read its text, tables, and layout directly). Implement
the form configuration it describes.

{_DOC_FIDELITY_RULES}{append_rules}
ADMIN INSTRUCTION:
\"\"\"
{admin_instruction}
\"\"\"
"""


def build_doc_prompt_text_fallback(
    instruction: str | None,
    extracted_text: str,
    *,
    append_to_existing: bool = False,
) -> str:
    """
    Mode B fallback -- used when the active provider cannot accept attachments.

    Same intent and rules as build_doc_prompt, but the document content is injected
    as extracted text instead of an attachment.
    """
    default = (
        DEFAULT_DOC_APPEND_INSTRUCTION
        if append_to_existing
        else DEFAULT_DOC_INSTRUCTION
    )
    admin_instruction = (instruction or "").strip() or default
    append_rules = _doc_append_rules() if append_to_existing else ""
    return f"""\
MODE: generate_from_document

The text below was EXTRACTED from the uploaded document. Implement the form
configuration it describes.

{_DOC_FIDELITY_RULES}{append_rules}
ADMIN INSTRUCTION:
\"\"\"
{admin_instruction}
\"\"\"

EXTRACTED DOCUMENT TEXT:
\"\"\"
{extracted_text.strip()}
\"\"\"
"""


def _section_ids_hint(context: dict) -> str:
    sections = context.get("sections") if isinstance(context, dict) else None
    if not isinstance(sections, list):
        return ""
    ids = [str(s.get("id")) for s in sections if isinstance(s, dict) and s.get("id")]
    if not ids:
        return ""
    return (
        "\nEXISTING SECTION IDS (use these sectionId values for addField): "
        + ", ".join(ids)
        + "\n"
    )


def build_edit_prompt(
    context: dict,
    instruction: str,
    target_field_ids: list[str] | None = None,
) -> str:
    """
    Mode C -- edit existing form. Produces an ID-anchored CHANGE-SET (not the
    whole form).

    `context` is the COMPACT, context-selected slice of the form (from
    context_selector) -- a small skeleton of ids/types/structure, NOT the full
    production JSON. The full form stays server-side; the change-set is applied
    to it there. Reference fields by the ids shown in the context.
    """
    # Compact JSON saves ~30% tokens vs indent=2 while remaining unambiguous to LLMs.
    context_text = json.dumps(context, separators=(",", ":"), ensure_ascii=False)
    section_hint = _section_ids_hint(context)
    target_section = ""
    if target_field_ids:
        targets_list = "\n".join(f"- {tid}" for tid in target_field_ids)
        target_section = f"""
TARGET FIELD(S) SPECIFIED BY USER:
The user explicitly selected and attached the following field(s) for this edit:
{targets_list}

Apply the requested changes specifically to the target field(s) listed above. Do not modify other fields unless strictly necessary due to dependency rules.
"""

    hay = f"{instruction}\n{context_text}".lower()
    has_table = any(
        k in hay
        for k in (
            '"table"', '"computed_table"', '"verification"',
            "table", "column", "showtotal", "show total", "show as tag", "showastag",
            "rowkey", "minrows", "maxrows", "rowvalidator", "tablevalidator",
        )
    )
    has_api = any(
        k in hay
        for k in (
            "api_trigger", "api trigger", "api_config", "datasource",
            "lock_filled", "lookup", "endpoint", "api",
        )
    )
    has_cross_field = any(
        k in hay
        for k in (
            "crossfieldvalidators",
            "cross field validator",
            "cross-field validator",
            "cross field rule",
            "addcrossfieldvalidator",
            "clearcrossfieldvalidators",
        )
    )
    has_advanced = any(
        k in hay
        for k in (
            "ocr", "ekyc", "e-kyc", "aadhaar", "aadhar", "computed_table",
            "computation", "form_field", "default value", "autofill", "pre-fill",
            "prefill", "transliterat", "visiblewhen", "show ", "hide ", "when ",
        )
    )

    ops_lines = [
        '  { "op": "setProp",         "fieldId": "<id>", "property": "<name>", "value": <any> },',
        '  { "op": "unsetProp",       "fieldId": "<id>", "property": "<name>" },',
        '  { "op": "setSectionProp",  "sectionId": "<section_id>", "property": "<name>", "value": <any> },',
        '  { "op": "unsetSectionProp","sectionId": "<section_id>", "property": "<name>" },',
        '  { "op": "addOption",       "fieldId": "<select_id>", "value": { "value": 1, "label": { "en": "<text>" } } },',
        '  { "op": "removeOption",    "fieldId": "<select_id>", "optionValue": <val> },',
        '  { "op": "addSection",      "sectionId": "<new_section_id>", "value": { "id": "<new_section_id>", "title": { "en": "<Title>" } } },',
        '  { "op": "addField",        "sectionId": "<section_id>", "value": { "id": "<new_id>", "type": "<FieldType>", "label": { "en": "<text>" } } },',
        '  { "op": "removeField",     "fieldId": "<id>" },',
        '  { "op": "moveField",       "fieldId": "<id>", "afterFieldId": "<existing_id>" } // or "sectionId": "<section_id>"',
        '  { "op": "moveSection",     "sectionId": "<section_id>", "afterSectionId": "<other_section_id>" } // or "beforeSectionId"',
    ]
    if has_cross_field:
        ops_lines.extend(
            [
                '  { "op": "addCrossFieldValidator", "value": { "id": "<rule_id>", "type": "custom", "expression": "<bool expression over field ids>", "errorMessage": { "en": "<text>", "pa": "<text>" } } },',
                '  { "op": "removeCrossFieldValidator", "validatorId": "<rule_id>" },',
                '  { "op": "clearCrossFieldValidators" },',
            ]
        )
    if has_table:
        ops_lines.extend(
            [
                '  { "op": "setColumnProp",   "tableId": "<table_id>", "fieldId": "<column_id>", "property": "<name>", "value": <any> },',
                '  { "op": "unsetColumnProp", "tableId": "<table_id>", "fieldId": "<column_id>", "property": "<name>" },',
                '  { "op": "addColumn",       "tableId": "<table_id>", "value": { "id": "<col_id>", "type": "<TableColumnType>", "label": { "en": "<text>" }, "required"?: boolean } },',
                '  { "op": "removeColumn",    "tableId": "<table_id>", "fieldId": "<column_id>" },',
                '  { "op": "moveColumn",      "tableId": "<table_id>", "fieldId": "<column_id>", "afterFieldId": "<existing_column_id>" }',
            ]
        )
    ops_block = "[\n" + "\n".join(ops_lines) + "\n]"

    extra_rules: list[str] = []
    if has_cross_field:
        extra_rules.append(
            "- crossFieldValidators live on the FORM ROOT (see crossFieldValidators in "
            "COMPACT VIEW). Expression true = validation error. Use addCrossFieldValidator "
            "to append/update a rule; clearCrossFieldValidators or removeCrossFieldValidator "
            "to delete. Do NOT removeField for cross-field rules; do NOT strip visibleWhen "
            "unless asked."
        )
    if has_advanced:
        extra_rules.append(
            '- Show/hide a SECTION: setSectionProp "visibleWhen" on sectionId; '
            'show/hide a FIELD: setProp "visibleWhen" on fieldId. Values MUST be arrays of option values '
            '(e.g. {"search_method":["PROPERTY_ID","SCHEME_NAME"]}).\n'
            '- "Enable Default Value" / static pre-fill on form load: setProp "autoFillWhen" with '
            '{"field":"form_load","value":"true","source":{"type":"static","value":"<val>"}} (NO "defaultValue" key).\n'
            '- File upload: setProp allowedTypes ["pdf","jpg","jpeg","png"], minSizeKB 500, maxSizeMB 3, maxFiles 1, DocumentType.\n'
            '- File OCR: setProp OCR=true AND doc_type (aadhaar|pan|passport|driving_license|voter_id) with those upload defaults.\n'
            '- eKYC fill: setProp source + autoFillFormAadharEkyc. Computed table: setProp computation (never formula).'
        )
    if has_api:
        extra_rules.append(
            '- Dropdown from API: setProp datasource {"url","method","payload"}; never use datasource for static lists.\n'
            '- API lookup button: setProp trigger_mode + api_config (endpoint required) on api_trigger. '
            'For field locking, emit ONE setProp property "api_config" with partial keys '
            '(lock_filled_fields: bool, lock_filled_fields_conditional: "id1,id2") — server merges with existing api_config. '
            'When adding auto_fill_mapping entries and lock_filled_fields_conditional already lists ids, '
            'include the new TARGET field ids in that comma list (not the CustomObject.* response paths).'
        )
    if has_table:
        extra_rules.append(
            '- Table row actions/keys/validators use setProp on the TABLE fieldId '
            '(disableAddRow, disableEdit, disableDelete, disableEditWhen, disableDeleteWhen, '
            'rowKey, rowKeyStrategy, rowValidators, tableValidators, enableListColumns, listColumns, minRows, maxRows).\n'
            '- Column flags use setColumnProp (showAsTag, dynamicId, showTotal, transliteration, transliterationField, '
            'options, conditionalAutoFillWhen, minValue, maxValue, maxLength, datasource, OCR, doc_type, allowedTypes, format, requiredExpression, api_config, button_props).\n'
            '- To ADD columns use addColumn on tableId (NEVER addField; NEVER replace the whole columns array).\n'
            '- Options from another table: setColumnProp datasource {"type":"form_field","sourceField":"<tableId>","valueKey":"<col>"}.\n'
            '- "Enable transliteration" on a table: addColumn sibling "<source>_pa" if missing, then setColumnProp transliteration=true and transliterationField="<source>_pa" on the SOURCE column.\n'
            '- "Show Total Sum" / total sum: ONLY when asked for a sum of a named column, setColumnProp showTotal=true on that NUMBER column (change type to number first if needed). NEVER set showTotal on the table field itself.'
        )

    extra_block = ("\n" + "\n".join(extra_rules)) if extra_rules else ""

    return f"""\
MODE: edit_existing

Given a COMPACT VIEW of an existing Form Builder form (ids, types, labels, structure)
and an instruction, produce a JSON array of ID-ANCHORED change-set operations describing
ONLY the deltas requested. Reference targets by ID, never position. Do not restate the form.

SUPPORTED OPERATIONS (use only these):
{ops_block}

RULES:
- Every fieldId / tableId / sectionId MUST exist in COMPACT VIEW, except new ids from addSection/addField/addColumn. For a new section, emit addSection BEFORE addField.
- Never invent op names (no updateField/updateColumn/updateSection).
- Move/reorder an existing field: use moveField (afterFieldId or sectionId). When moving to a new section, emit addSection with empty fields then moveField — never duplicate an id or remove+re-add.
- Move/reorder an ENTIRE SECTION (keep all of its fields): use moveSection with that section's id plus afterSectionId (below/after) or beforeSectionId (above/before). Never remove+re-add the section. Never use moveField for a whole section.
- Never change a field's "id" or "order", never replace section "fields"/"subSections" via setSectionProp, and never edit top-level metadata.
- setProp / setSectionProp replace ONE property only (never re-emit a whole field/section).
- For label change, emit setProp property "label" with {{"en":"<New Label>"}} (server preserves existing pa/hi locales if omitted, or pass them if provided).
- Mandatory/required/optional: setProp "required" to true or false (or unsetProp "required").
- Remove/delete a field: emit removeField for that field's id.
- Respect existing "features" markers (e.g. visibleWhen, dependsOn). Address ONLY what the instruction asks for.
- Do not return an empty array when asked to add, enable, or change something.{extra_block}
- Output the JSON array ONLY. No markdown fences, no commentary.
{target_section}{section_hint}
COMPACT VIEW OF THE FORM:
\"\"\"
{context_text}
\"\"\"

INSTRUCTION:
\"\"\"
{instruction.strip()}
\"\"\"
"""


def build_reference_adapt_prompt(
    reference_compact: dict,
    instruction: str,
    *,
    current_canvas_compact: dict | None = None,
) -> str:
    """
    Mode D -- Reference Form Adaptation ("design a similar form with these changes").

    Given an existing/reference Form Builder JSON (compacted to stay token-efficient)
    plus the admin's delta instruction, produce a complete Form Builder form JSON
    that adapts the reference according to the admin's requested changes.
    """
    ref_text = json.dumps(reference_compact, separators=(",", ":"), ensure_ascii=False)
    canvas_block = ""
    if current_canvas_compact:
        canvas_text = json.dumps(
            current_canvas_compact, separators=(",", ":"), ensure_ascii=False
        )
        canvas_block = f"""
EXISTING CANVAS FORM (keep compatible / avoid duplicate ids if appending):
\"\"\"
{canvas_text}
\"\"\"
"""
    return f"""\
MODE: adapt_from_reference_form

The admin uploaded an EXISTING / REFERENCE Form Builder JSON and wants a similar
form adapted with the changes described in ADMIN INSTRUCTION below.

RULES:
- Use the REFERENCE FORM as the structural baseline (section organization, naming
  conventions, field types, dependencies, validations, options/datasources).
- ADMIN INSTRUCTION ALWAYS OVERRIDES the reference form: apply every requested
  addition, removal, rename, reorder, type change, or new section/field.
- Preserve sensible conventions from the reference (e.g. integer option values 1,2,3...,
  localized labels {{"en": "..."}}, valid visibleWhen/dependsOn references, KB datasources).
- Never leave dangling references to fields you removed or renamed.
- Output a complete, valid Form Builder JSON object with a "sections" array (no top-level
  metadata keys like serviceCode/title/description/category/version).
- Output JSON only. No markdown fences, no prose.

REFERENCE FORM (compact structure):
\"\"\"
{ref_text}
\"\"\"{canvas_block}
ADMIN INSTRUCTION:
\"\"\"
{instruction.strip()}
\"\"\"
"""


def build_repair_prompt(previous_output: str, errors: list[str], is_edit_mode: bool) -> str:
    """
    Repair prompt for the validate -> repair loop. Given the previous (invalid)
    output and the exact validation errors, instruct the model to fix ONLY those.
    """
    error_block = "\n".join(f"- {e}" for e in errors)
    output_format = (
        "an ID-anchored change-set (JSON array)"
        if is_edit_mode
        else "the full form object (flat, top-level keys)"
    )
    return f"""\
MODE: repair

Your previous output failed validation. Fix ONLY the listed problems and return
the corrected result in the same format you produced before: {output_format}. Do
not change anything unrelated to these errors. Output JSON only, no markdown fences.

When repairing a FULL FORM (not edit mode): keep the SAME number of sections and
the SAME fields unless an error explicitly requires removing one invalid field.
Never fix validation by dropping whole sections or summarizing the form.

CHANGE-SET REPAIR HINTS (edit mode):
- Allowed ops only: setProp, unsetProp, setSectionProp, unsetSectionProp,
  setColumnProp, unsetColumnProp, addOption, removeOption, addField,
  removeField, moveField, moveSection, addColumn, removeColumn, moveColumn. Never invent
  names like updateColumn.
- Reorder / “place X after Y”: moveField with fieldId + afterFieldId. Never
  use setColumnProp for field order (setColumnProp always needs property).
- Reorder a whole section: moveSection with sectionId + afterSectionId or
  beforeSectionId. Do not rebuild the section with addSection.
- Move an existing field into a new section: addSection (empty fields) then
  moveField with that sectionId. Never addField a second copy of the same id.
- Show/hide a section: setSectionProp visibleWhen on sectionId. Values MUST be
  arrays of option values, e.g. {{ "search_method": ["PROPERTY_ID", "SCHEME_NAME"] }}.
- Enable Default Value / static pre-fill on a field: setProp autoFillWhen with
  {{ "field": "form_load", "value": "true",
     "source": {{ "type": "static", "value": "<the default>" }} }}.
  Never use a top-level "defaultValue" key.
- addColumn requires tableId and a column value with id+type. Do not use
  addColumn unless adding a table column.
- Show Total Sum / column total: setColumnProp showTotal=true only on the
  NUMBER column the user asked to sum. Do not invent showTotal elsewhere.
- updateColumn is invalid; use setColumnProp. updateSection is invalid; use
  setSectionProp.

VALIDATION ERRORS:
\"\"\"
{error_block}
\"\"\"

YOUR PREVIOUS OUTPUT:
\"\"\"
{previous_output.strip()}
\"\"\"
"""
