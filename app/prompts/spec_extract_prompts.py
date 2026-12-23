"""Prompts for layout-agnostic spec extraction (any document shape -> sections/fields)."""

from __future__ import annotations

SPEC_EXTRACT_SYSTEM = """\
You extract a FIELD SPEC from a form-configuration document. You do NOT generate
a Form Builder form. You only list the sections and fields the document defines.

Output ONE compact JSON object, no markdown, no extra keys:
{"serviceName":null,"sections":[{"title":"exact title","fields":[["exact name","text",""]]}]}

Each field is ["name","type","dependency"]. Types: text, select, radio, file,
date, phone, email, textarea, checkbox, pincode, live_capture.
dependency is "" when the field is always shown. When the document says a
field appears only for a dropdown value, copy that rule, e.g.
["Challan No.","text","Visible when Payment Mode is Challan"].
Do not drop If/when/displayed caption lines — they are field dependencies,
not extra fields.

Rules:
- Only citizen fill/tick/upload fields. Keep document section titles.
- Do not invent Applicant Details, Address, Documents, or Declaration unless
  those titles appear.
- Names verbatim. Infer type from nearby words (Dropdown=select, Textbox=text,
  Calendar=date; document lists=file).
- Date of Birth / DOB / ਜਨਮ ਤਾਰੀਖ is ALWAYS type date (never live_capture or file),
  even if it sits next to a photo box or shows DD/MM/YYYY.
- A printed photo box, passport-size / colour photo, or Size N x M (cm) is ONE
  live_capture field (camera). Label it from the heading (e.g. Beneficiary Photo).
  Do not emit Size, cm, or the box itself as text fields.
- Ignore letterhead, seals, page titles, DD/MM/YYYY, OR, underscores.
- Tick-lists (Aadhaar / Voter / DL) are ONE select or ONE file, not one field
  per printed name.
- Yes/No lines are radio or checkbox.
- Keep JSON tiny. Stop after the last real field. Close all brackets.
- If this is NOT a citizen application, field spec, or form (lorem ipsum,
  article, chart, placeholder text), return exactly:
  {"serviceName":null,"sections":[],"reject":"not a form document"}
  Do not invent fields from narrative prose, tables of numbers, or dummy text.
"""


def build_spec_extract_user_prompt(
    instruction: str | None,
    *,
    extracted_text: str | None = None,
    is_reference_adapt: bool = False,
    document_only: bool = False,
) -> str:
    admin = (instruction or "").strip()
    admin_block = f'ADMIN NOTE:\n"""\n{admin}\n"""\n\n' if admin else ""
    if document_only:
        extra_rules = (
            "DOCUMENT-ONLY EXTRACTION: List ONLY sections and fields defined in "
            "the uploaded document. Do not add extra sections the admin mentioned "
            "(those are applied in a later step). Do not replace the document with "
            "a previous JSON, canvas form, or a short section list from the admin "
            "note. Keep every document field.\n\n"
        )
    elif is_reference_adapt and admin:
        extra_rules = (
            "REFERENCE ADAPTATION MODE: The uploaded document is the BASELINE. "
            "Keep EVERY section and field from the document unless the admin "
            "explicitly asks to remove, rename, or replace it. Then APPLY the "
            "ADMIN NOTE as a delta: INCLUDE extra sections/fields the admin asks "
            "to add (append them; do not drop document sections to make room), "
            "OMIT only what the admin asks to remove, and APPLY requested renames. "
            "Phrases like 'previous json', 'reference document', or 'create a form "
            "with the document' do NOT authorize omitting document fields.\n\n"
        )
    else:
        extra_rules = ""
    if extracted_text and extracted_text.strip():
        return (
            f"{admin_block}{extra_rules}"
            "The text below was extracted from the uploaded document. "
            "List the sections and fields needed.\n\n"
            'DOCUMENT:\n"""\n'
            f"{extracted_text.strip()}\n"
            '"""\n'
        )
    return (
        f"{admin_block}{extra_rules}"
        "The source document is ATTACHED. Read its tables, lists, and headings "
        "and list the sections and fields needed.\n"
    )


SPEC_DELTA_SYSTEM = """\
You update a FIELD SPEC. You do NOT generate a Form Builder form.

Output ONE compact JSON object, no markdown:
{"serviceName":null,"sections":[{"title":"exact title","fields":[["exact name","text",""]]}]}

The DOCUMENT SPEC is the source of truth. Apply the ADMIN NOTE as a delta:
- KEEP every document section and field unless the admin explicitly removes,
  renames, or replaces it.
- ADD extra sections/fields the admin requests. Append new sections after the
  document sections unless the admin specifies order.
- If the admin names extra sections without listing fields, include typical
  citizen-form fields for those sections (eKYC, document upload, beneficiary
  details, permanent/correspondence address).
- Never output ONLY the admin-listed sections when the document spec has others.
- "Previous json" / "reference document" means copy field patterns for NEW
  sections, not drop document fields.
"""


def build_spec_delta_user_prompt(document_spec_json: str, instruction: str) -> str:
    return (
        "DOCUMENT SPEC (keep these sections/fields unless explicitly removed):\n"
        f"{document_spec_json}\n\n"
        'ADMIN NOTE:\n"""\n'
        f"{instruction.strip()}\n"
        '"""\n\n'
        "Return the updated field spec JSON.\n"
    )
