"""
Turn an arbitrary document into the same ParsedFieldSpec the table parsers emit.

Used when the upload is not a known pipe-table layout. The model returns a small
JSON spec (titles + field names); the existing skeleton + enrich path then builds
the form so section count and field names stay faithful to the document.
"""

from __future__ import annotations

import logging
import time

from app.config import get_settings
from app.core.change_set import _loads_tolerant
from app.core.caption_conditions import apply_caption_conditions
from app.core.doc_chrome import ensure_live_capture_photos
from app.core.doc_content_gate import document_is_not_a_form, spec_looks_like_junk
from app.core.doc_spec_parser import ParsedFieldSpec, spec_from_object
from app.core.doc_trace import stage
from app.prompts.spec_extract_prompts import (
    SPEC_EXTRACT_SYSTEM,
    build_spec_extract_user_prompt,
)
from app.providers.base import Attachment, LLMError, LLMProvider

logger = logging.getLogger("app.orchestration.spec_extract_flow")


def _close_truncated_json(text: str) -> str | None:
    """Close a JSON object that was cut off at max_tokens."""
    start = (text or "").find("{")
    if start < 0:
        return None
    s = text[start:]
    stack: list[str] = []
    in_str = False
    escape = False
    i = 0
    while i < len(s):
        c = s[i]
        if in_str:
            if escape:
                escape = False
            elif c == "\\":
                escape = True
            elif c == '"':
                in_str = False
            i += 1
            continue
        if c == '"':
            in_str = True
        elif c == "{":
            stack.append("}")
        elif c == "[":
            stack.append("]")
        elif c in "}]":
            if stack and stack[-1] == c:
                stack.pop()
                if not stack:
                    return s[: i + 1]
            else:
                break
        i += 1
    closed = s[:i].rstrip()
    if in_str:
        closed += '"'
    while closed and closed[-1] in ",:":
        closed = closed[:-1].rstrip()
    if not closed or not stack:
        return None
    closed += "".join(reversed(stack))
    return closed


def _loads_spec_json(raw: str) -> tuple[object | None, str]:
    obj, err = _loads_tolerant(raw)
    if obj is not None:
        return obj, ""
    closed = _close_truncated_json(raw)
    if not closed:
        return None, err
    obj2, err2 = _loads_tolerant(closed)
    if obj2 is not None:
        logger.warning("spec_extract: salvaged truncated JSON (%d -> %d chars)", len(raw), len(closed))
        return obj2, ""
    return None, err or err2


async def extract_spec_from_document(
    provider: LLMProvider,
    *,
    extracted_text: str | None,
    instruction: str | None,
    attachments: list[Attachment] | None = None,
    is_reference_adapt: bool = False,
) -> ParsedFieldSpec | None:
    """Ask the model for a canonical spec. Returns None if the output is unusable."""
    if not (extracted_text or "").strip() and not attachments:
        return None
    blocked = document_is_not_a_form(extracted_text)
    if blocked:
        logger.warning("spec_extract: skipped LLM (%s)", blocked)
        return None
    user = build_spec_extract_user_prompt(
        instruction,
        extracted_text=extracted_text,
        is_reference_adapt=is_reference_adapt,
    )
    settings = get_settings()
    caps = [settings.doc_spec_extract_max_tokens]
    retry_cap = settings.doc_spec_extract_retry_max_tokens
    if retry_cap > caps[0]:
        caps.append(retry_cap)
    with stage(logger, "spec_extract", has_text=bool(extracted_text), has_file=bool(attachments)) as st:
        started = time.monotonic()
        last_err = "no output"
        for attempt, cap in enumerate(caps, start=1):
            try:
                raw = await provider.generate(
                    SPEC_EXTRACT_SYSTEM,
                    user,
                    attachments=attachments,
                    max_tokens=cap,
                )
            except LLMError as exc:
                last_err = str(exc)
                logger.warning("spec_extract attempt %d: LLM error: %s", attempt, exc)
                continue
            obj, err = _loads_spec_json(raw)
            if err or not isinstance(obj, dict):
                last_err = err or "not an object"
                logger.warning("spec_extract attempt %d: not JSON (%s)", attempt, last_err)
                continue
            parsed = spec_from_object(obj)
            parsed = ensure_live_capture_photos(parsed, extracted_text)
            parsed = apply_caption_conditions(parsed, extracted_text)
            if parsed is not None and spec_looks_like_junk(parsed):
                logger.warning("spec_extract: rejected junk field names")
                parsed = None
            if parsed is None:
                last_err = "empty spec"
                logger.warning("spec_extract attempt %d: JSON had no usable sections/fields", attempt)
                continue
            st["sections"] = len(parsed.sections)
            st["fields"] = sum(len(s.fields) for s in parsed.sections)
            st["took"] = f"{time.monotonic() - started:.1f}s"
            st["attempts"] = attempt
            logger.info(
                "spec_extract: sections=%d fields=%d titles=%s",
                st["sections"],
                st["fields"],
                [s.title for s in parsed.sections],
            )
            return parsed
        st["result"] = last_err
        return None
