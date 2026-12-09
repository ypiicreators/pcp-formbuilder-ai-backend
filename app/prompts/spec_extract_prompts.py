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
) -> str:
    admin = (instruction or "").strip()
    admin_block = f'ADMIN NOTE:\n"""\n{admin}\n"""\n\n' if admin else ""
    adapt_rules = (
        "REFERENCE ADAPTATION MODE: The uploaded document is a REFERENCE baseline. "
        "The ADMIN NOTE overrides the document: INCLUDE any extra sections/fields "
        "the admin asks to add, OMIT any sections/fields the admin asks to remove "
        "or exclude, and APPLY any renames or field-type changes requested.\n\n"
        if is_reference_adapt and admin
        else ""
    )
    if extracted_text and extracted_text.strip():
        return (
            f"{admin_block}{adapt_rules}"
            "The text below was extracted from the uploaded document. "
            "List the sections and fields needed.\n\n"
            'DOCUMENT:\n"""\n'
            f"{extracted_text.strip()}\n"
            '"""\n'
        )
    return (
        f"{admin_block}{adapt_rules}"
        "The source document is ATTACHED. Read its tables, lists, and headings "
        "and list the sections and fields needed.\n"
    )
