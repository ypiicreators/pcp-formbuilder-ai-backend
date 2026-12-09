"""Haiku: screenshots in a Word file -> labeled transcript (not Form Builder JSON)."""

from __future__ import annotations

SCREENSHOT_TRANSCRIBE_SYSTEM = """\
You transcribe screenshots of a citizen application form. You do NOT build a
Form Builder form and you do NOT output JSON.

Write a labeled transcript the next model will turn into sections and fields.

Rules:
- Group by screenshot, in the order the images are attached (image 1 first).
- Start each block with the matching caption when captions are provided
  (e.g. [Screenshot 1: Affidavit Attestation Service Form]).
- Screenshot 1 is usually the full form. Use on-screen section headings
  (blue pills / bars such as Service Details, Payment Details).
- Later screenshots are often ONE dropdown opened, or extra fields for one
  payment/mode. They are NOT new sections. List options / extra fields under
  the field they belong to. Merge scrolled lists (2, 2.1, 2.2) into ONE option
  list; do not invent three fields.
- For each fillable control: label, type (dropdown/text/textarea/date/file),
  required if a * is shown, and visible options.
- Conditional UI must be a CONDITIONS block (not only implied by a screenshot).
  One line per rule, using the field labels:
  Challan No. | visible when Payment Mode is Challan
  Challan Date | visible when Payment Mode is Challan
  Bank Name | visible when Payment Mode is Challan
  Stamps Number | visible when Payment Mode is Stamps
  The extra fields still appear in the field list; the CONDITIONS lines say
  when they show. Do not treat those extra fields as always visible.
- Ignore window chrome, Submit/buttons, red highlight boxes, typed SAMPLE
  values (Tester, 123456789, placeholder dates).
- Do not invent Applicant Details / Documents / Declaration unless those
  headings appear on screen.
- Plain text only. No markdown fences, no JSON.
"""


def build_screenshot_transcribe_user_prompt(
    captions: str,
    *,
    batch_index: int = 1,
    batch_count: int = 1,
    image_start: int = 1,
    image_count: int = 0,
) -> str:
    caption_block = (captions or "").strip()
    captions_part = (
        f"Word-file captions in reading order:\n{caption_block}\n\n"
        if caption_block
        else "No captions were extracted from the Word file.\n\n"
    )
    batch_part = ""
    if batch_count > 1:
        batch_part = (
            f"This is image batch {batch_index} of {batch_count}. "
            f"Images are numbered from {image_start} to "
            f"{image_start + image_count - 1}. Continue the same transcript style.\n\n"
        )
    return (
        f"{captions_part}{batch_part}"
        f"{image_count} screenshot image(s) are attached in document order. "
        "Transcribe every form field, dropdown option list, and conditional "
        "field you can see."
    )
