"""Normalize common typos in natural-language form prompts before KB section detection."""

from __future__ import annotations

import re


def normalize_section_prompt_typos(text: str) -> str:
    if not text:
        return text
    t = text
    t = re.sub(r"\bbenificiar\w*\b", "beneficiary", t, flags=re.IGNORECASE)
    t = re.sub(r"\bbeneficar\w*\b", "beneficiary", t, flags=re.IGNORECASE)
    t = re.sub(r"\bdeatils\b", "details", t, flags=re.IGNORECASE)
    t = re.sub(r"\bdetials\b", "details", t, flags=re.IGNORECASE)
    t = re.sub(r"\bdetais\b", "details", t, flags=re.IGNORECASE)
    t = re.sub(r"\bcore?s+pondenc\w*\b", "correspondence", t, flags=re.IGNORECASE)
    t = re.sub(r"\bcorrespondanc\w*\b", "correspondence", t, flags=re.IGNORECASE)
    t = re.sub(r"\bpermanant\b", "permanent", t, flags=re.IGNORECASE)
    t = re.sub(r"\bpermenent\b", "permanent", t, flags=re.IGNORECASE)
    return t