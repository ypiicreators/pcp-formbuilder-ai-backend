"""
Document-mode orchestration — uploaded file -> whole form (or adapted reference form).

Supports two major workflows:
    1. Field-spec / application document (PDF, DOCX, image, plain text):
       - Deterministic pipe-table parser -> skeleton -> slim enrich call (fast, low tokens).
       - Layout-agnostic LLM spec extraction -> skeleton -> slim enrich call.
       - Address/beneficiary extras in the same prompt are KB bundles (0 LLM).
         Other add/remove/rename extras are a follow-up edit unless
         DOC_SPEC_LLM_DELTA_ON_UPLOAD is true.

  2. Reference Form Builder JSON (`.json` or JSON text with a `"sections"` array):
     - Blank / import instruction -> normalize, bind KB, validate (0 LLM tokens).
     - Targeted change instruction ("similar form, remove X, rename Y, add Z") ->
       runs the change-set edit pipeline directly against the reference JSON (preserving
       all datasources, locales, validators, and dependencies) with automatic fallback
       to full compact Reference-Adapt generation for broad redesigns.

  DOCX path: text + tables are extracted server-side. Embedded screenshots are
  resized then read by Haiku into a field spec (or a text transcript fallback);
  Sonnet only runs enrich on the Python skeleton.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field as dc_field
from pathlib import Path
from typing import Any, AsyncIterator

from app.config import get_settings
from app.core.compaction import compact_form
from app.core.doc_content_gate import NOT_A_FORM_MESSAGE, document_is_not_a_form
from app.core.doc_spec_parser import ParsedFieldSpec, parse_field_spec_document
from app.core.doc_trace import ensure_trace, stage
from app.core.document_convert import (
    DocumentConversionError,
    PDF_PASSWORD_PROTECTED_MESSAGE,
    extract_docx_text,
    extract_pdf_text,
    is_docx,
    is_pdf,
)
from app.core.docx_images import extract_docx_images
from app.core.form_autofix import ensure_form_l1_defaults
from app.core.form_merge import merge_generated_sections
from app.kb.binder import bind_kb_to_form
from app.kb.identity import (
    apply_kb_field_ids,
    coerce_dependency_lists,
    ensure_punjabi_pairs,
    form_field_ids,
    identity_entries,
)
from app.kb.address_blocks import (
    address_bundle_key_from_kb,
    requested_address_section_ids,
)
from app.kb.beneficiary_blocks import (
    beneficiary_bundle_key_from_kb,
    requested_beneficiary_section_ids,
)
from app.kb.loader import fetch_live_kb
from app.kb.prompt import KbPromptContext, build_kb_prompt_block
from app.kb.recommendations import apply_bundle
from app.orchestration.edit_flow import EditStatus, run_edit_flow
from app.orchestration.generate_flow import (
    GenerateResult,
    GenerateStatus,
    _METADATA_KEYS,
    _parse_and_validate,
)
from app.prompts.contract_select import get_system_prompt_for_request
from app.prompts.user_prompts import (
    build_reference_adapt_prompt,
    build_repair_prompt,
)
from app.providers.base import Attachment, LLMError, LLMProvider

logger = logging.getLogger("app.orchestration.document_flow")

#: Content types Claude can read natively as an attachment.
_NATIVE_CONTENT_TYPES = {
    "application/pdf",
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
    "text/plain",
}

#: Filename extensions -> content type, used when the browser sends a generic
#: type (e.g. application/octet-stream) so we can still route correctly.
_EXT_CONTENT_TYPE = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".txt": "text/plain",
    ".json": "application/json",
}

#: Hard upper bound on the attachment we send to the model.
_MAX_ATTACHMENT_BYTES = 15 * 1024 * 1024  # 15 MB

#: Max images attached to one Assist prompt (same pipeline as DOCX screenshots).
_MAX_PROMPT_IMAGES = 40

UploadPart = tuple[bytes, str, str | None]

# Detects instructions that treat the uploaded file as a reference baseline to adapt
# rather than a verbatim spec ("similar form but...", "based on this with changes...").
_REFERENCE_ADAPT_RE = re.compile(
    r"\b("
    r"similar|like\s+this|based\s+on|reference|same\s+as|copy\s+of|adapt|"
    r"with\s+(?:these|following|some)\s+changes|but\s+(?:with|add|remove|change|replace|rename|without)|"
    r"except|instead\s+of|without\s+(?:the\s+)?|only\s+include|only\s+keep|"
    r"remove\s+|delete\s+|rename\s+|add\s+(?:a\s+|an\s+|one\s+|these\s+|extra\s+|new\s+)?"
    r")\b",
    re.IGNORECASE,
)

# True deltas on a document spec (add/remove/rename). Bare "reference document"
# is NOT enough — that still means "build the uploaded file".
_SPEC_DELTA_RE = re.compile(
    r"\b("
    r"add\s+(?:a\s+|an\s+|one\s+|these\s+|extra\s+|new\s+|the\s+)?|"
    r"remove\s+|delete\s+|rename\s+|replace\s+|"
    r"except|instead\s+of|without\s+(?:the\s+)?|"
    r"only\s+include|only\s+keep|"
    r"similar|adapt|"
    r"with\s+(?:these|following|some)\s+changes"
    r")\b",
    re.IGNORECASE,
)

_SPEC_REMOVAL_RE = re.compile(
    r"\b("
    r"remove\s+|delete\s+|rename\s+|replace\s+|"
    r"except|instead\s+of|without\s+(?:the\s+)?|"
    r"only\s+include|only\s+keep"
    r")\b",
    re.IGNORECASE,
)

# Signals a broad redesign / brand-new service inspired by a reference JSON, where
# full compact Reference-Adapt generation is cleaner than field-level change-sets.
_BROAD_REDESIGN_RE = re.compile(
    r"\b("
    r"similar\s+form\s+for|new\s+form\s+for|design\s+(?:a\s+)?similar|create\s+(?:a\s+)?similar|"
    r"redesign|adapt\s+for|for\s+(?:a\s+)?(?:different|another|new)\s+(?:service|scheme|department)|"
    r"replace\s+all\s+sections|only\s+keep\s+these\s+fields"
    r")\b",
    re.IGNORECASE,
)

_IMPORT_ONLY_RE = re.compile(
    r"^\s*(?:please\s+|kindly\s+)?(?:import|load|use|open|apply)(?:\s+this)?(?:\s+(?:form|json|file))?[.!?\s]*$",
    re.IGNORECASE,
)


def instruction_is_reference_adapt(instruction: str | None) -> bool:
    """True when the admin wants to adapt/modify the uploaded document rather than copy verbatim."""
    text = (instruction or "").strip()
    if not text:
        return False
    return bool(_REFERENCE_ADAPT_RE.search(text))


def instruction_needs_spec_delta(instruction: str | None) -> bool:
    """True when extra sections/fields or removals should be applied after document extract."""
    text = (instruction or "").strip()
    if not text:
        return False
    return bool(_SPEC_DELTA_RE.search(text))


def instruction_is_additive_only(instruction: str | None) -> bool:
    """True when the admin only asked to add sections/fields (no remove/rename)."""
    if not instruction_needs_spec_delta(instruction):
        return False
    return not bool(_SPEC_REMOVAL_RE.search(instruction or ""))


#: Phrases that map to published address / beneficiary KB bundles. Longer first.
_KB_COVERED_SECTION_RES = [
    re.compile(
        r"permanent\s+address(?:es)?(?:\s+and\s+(?:location\s+details|"
        r"correspondence\s+address|correspondance\s+address))?",
        re.IGNORECASE,
    ),
    re.compile(r"correspondence\s+address(?:es)?", re.IGNORECASE),
    re.compile(r"correspondance\s+address(?:es)?", re.IGNORECASE),
    re.compile(r"beneficiary['’]?s?\s+e-?kyc", re.IGNORECASE),
    re.compile(r"applicant['’]?s?\s+e-?kyc", re.IGNORECASE),
    re.compile(r"beneficiary\s+details", re.IGNORECASE),
    re.compile(r"applicant\s+details", re.IGNORECASE),
    re.compile(r"address\s+details", re.IGNORECASE),
]


def instruction_requests_kb_bundles(instruction: str | None) -> bool:
    text = instruction or ""
    return bool(requested_address_section_ids(text)) or bool(
        requested_beneficiary_section_ids(text)
    )


def strip_kb_section_phrases(instruction: str | None) -> str:
    """Remove extras that will be inserted from KB so spec-delta can ignore them."""
    text = instruction or ""
    for pat in _KB_COVERED_SECTION_RES:
        text = pat.sub("", text)
    text = re.sub(r"(?:,\s*){2,}", ", ", text)
    text = re.sub(r"sections\s*[-:]\s*,+\s*", "Sections - ", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+,", ",", text)
    text = re.sub(r",\s*$", "", text, flags=re.MULTILINE)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return text.strip()


def spec_delta_instruction(instruction: str | None) -> str | None:
    """Instruction for the spec-delta LLM, or None when KB bundles cover the extras."""
    text = (instruction or "").strip()
    if not instruction_needs_spec_delta(text):
        return None
    if not instruction_requests_kb_bundles(text):
        return text
    stripped = strip_kb_section_phrases(text)
    if not instruction_needs_spec_delta(stripped):
        return None
    listed = re.search(r"sections\s*[-:]\s*(.*)", stripped, re.IGNORECASE | re.DOTALL)
    if listed is not None and not re.sub(r"[\s,]+", "", listed.group(1)):
        return None
    return stripped


def apply_instruction_kb_bundles(
    form: dict[str, Any],
    instruction: str | None,
    kb_snapshot: list[dict[str, Any]] | None,
) -> tuple[dict[str, Any], list[str]]:
    """Append published address / beneficiary sections requested in the prompt."""
    warnings: list[str] = []
    text = instruction or ""
    addr_ids = requested_address_section_ids(text)
    ben_ids = requested_beneficiary_section_ids(text)
    if not addr_ids and not ben_ids:
        return form, warnings
    entries = kb_snapshot or []
    if addr_ids:
        key = address_bundle_key_from_kb(entries)
        if key:
            form, extra = apply_bundle(
                form, entries, key, only_section_ids=addr_ids
            )
            warnings.extend(extra)
            logger.info(
                "document_flow: inserted address sections from KB bundle %s (0 LLM tokens)",
                key,
            )
        else:
            warnings.append(
                "Address sections were requested but the Knowledge Base bundle "
                "is not published."
            )
    if ben_ids:
        key = beneficiary_bundle_key_from_kb(entries)
        if key:
            form, extra = apply_bundle(
                form, entries, key, only_section_ids=ben_ids
            )
            warnings.extend(extra)
            logger.info(
                "document_flow: inserted beneficiary sections from KB bundle %s (0 LLM tokens)",
                key,
            )
        else:
            warnings.append(
                "Beneficiary details were requested but the Knowledge Base bundle "
                "is not published."
            )
    return form, warnings


@dataclass
class _Prepared:
    """
    A normalised upload, resolved to ONE of:
      - `reference_form`  : a parsed Form Builder JSON object (`.json` upload)
      - `attachment`      : a native file to attach (PDF/image/text)
      - `extracted_text`  : text pulled from a DOCX or text-layer PDF
    `screenshots` holds raster images from a Word file until Haiku reads them;
    they must be cleared before Sonnet enrich.
    `vision_spec` is a field spec produced directly from screenshots (skips extract).
    `error` is set instead when the upload can't be used.
    """

    attachment: Attachment | None = None
    extracted_text: str | None = None
    reference_form: dict[str, Any] | None = None
    screenshots: list[Attachment] = dc_field(default_factory=list)
    vision_spec: ParsedFieldSpec | None = None
    warnings: list[str] = dc_field(default_factory=list)
    error: str | None = None


async def run_document_flow(
    file_bytes: bytes | None = None,
    filename: str = "document",
    content_type: str | None = None,
    instruction: str | None = None,
    provider: LLMProvider | None = None,
    *,
    uploads: list[UploadPart] | None = None,
    base_form: dict[str, Any] | None = None,
    max_repair_attempts: int | None = None,
    fast_provider: LLMProvider | None = None,
) -> GenerateResult:
    """
    Generate (or adapt) a complete form from an uploaded document or reference JSON.

    When `base_form` is provided (admin already has a form on the canvas), newly
    generated sections from a document are APPENDED onto that form so prior sections
    and fields are preserved.
    """
    if max_repair_attempts is None:
        max_repair_attempts = get_settings().max_repair_attempts

    if provider is None:
        return GenerateResult(
            status=GenerateStatus.FAILED, errors=["LLM provider is required."]
        )
    resolved_uploads = _resolve_uploads(uploads, file_bytes, filename, content_type)
    if isinstance(resolved_uploads, str):
        return GenerateResult(status=GenerateStatus.FAILED, errors=[resolved_uploads])

    append = base_form is not None
    trace_file, trace_bytes = _uploads_trace(resolved_uploads)
    ensure_trace(logger, "document_flow", file=trace_file, bytes=trace_bytes)
    prep_started = time.monotonic()
    prepared = _prepare_uploads_traced(resolved_uploads)
    if prepared.error:
        logger.error("document_flow: upload rejected: %s", prepared.error)
        return GenerateResult(status=GenerateStatus.FAILED, errors=[prepared.error])

    # --- Path 1: Reference Form JSON upload -------------------------------
    if prepared.reference_form is not None:
        return await _run_reference_form_flow(
            prepared.reference_form,
            instruction=instruction,
            provider=provider,
            fast_provider=fast_provider,
            base_form=base_form,
            max_repair_attempts=max_repair_attempts,
            prep_warnings=prepared.warnings,
        )

    prepared = await _hydrate_screenshots(prepared)
    if prepared.error:
        logger.error("document_flow: screenshot hydrate failed: %s", prepared.error)
        return GenerateResult(status=GenerateStatus.FAILED, errors=[prepared.error])

    not_form = document_is_not_a_form(prepared.extracted_text)
    if not_form:
        logger.warning("document_flow: rejected non-form document")
        return GenerateResult(status=GenerateStatus.FAILED, errors=[not_form])

    kb_snapshot, kb_block, kb_ctx = await _load_kb_traced(instruction, prepared)
    finalize = _timed_finalize(
        _kb_bound_finalize(_finalize_document_result, kb_snapshot, instruction)
    )
    logger.info(
        "document_flow: prepare took=%.2fs path=%s append=%s",
        time.monotonic() - prep_started,
        "docx_text" if prepared.extracted_text is not None else "attachment",
        append,
    )

    extract_provider = fast_provider or provider
    parsed_spec = await _resolve_spec(
        prepared,
        instruction,
        extract_provider,
        kb_entries=kb_snapshot,
    )
    if parsed_spec:
        logger.info(
            "document_flow: spec enrich path sections=%d delta=%s",
            len(parsed_spec.sections),
            bool(spec_delta_instruction(instruction)),
        )
        from app.orchestration import spec_enrich_flow

        result = await spec_enrich_flow.run_spec_enrich_flow(
            parsed_spec.sections,
            provider,
            instruction,
            finalize=finalize,
            base_form=base_form,
            max_repair_attempts=max_repair_attempts,
            service_name=parsed_spec.service_name,
            cross_field_validators=parsed_spec.cross_field_validators,
            kb=kb_ctx,
        )
        result.kb_snapshot = kb_snapshot
        return result

    return GenerateResult(
        status=GenerateStatus.FAILED,
        errors=[
            "Could not extract a field list from this document. "
            "Try a Word/PDF with a clearer text layer, a field-spec table, "
            "or a reference Form Builder .json file."
        ],
    )


async def run_document_flow_stream(
    file_bytes: bytes | None = None,
    filename: str = "document",
    content_type: str | None = None,
    instruction: str | None = None,
    provider: LLMProvider | None = None,
    *,
    uploads: list[UploadPart] | None = None,
    base_form: dict[str, Any] | None = None,
    max_repair_attempts: int | None = None,
    fast_provider: LLMProvider | None = None,
) -> AsyncIterator[tuple[str, Any]]:
    """Stream document-mode generation or reference-JSON adaptation as (event, payload) tuples."""
    if max_repair_attempts is None:
        max_repair_attempts = get_settings().max_repair_attempts

    from app.orchestration.progress import event as progress_event

    yield progress_event("read", "Reading your upload…")

    if provider is None:
        yield ("error", ["LLM provider is required."])
        return
    resolved_uploads = _resolve_uploads(uploads, file_bytes, filename, content_type)
    if isinstance(resolved_uploads, str):
        yield ("error", [resolved_uploads])
        return

    trace_file, trace_bytes = _uploads_trace(resolved_uploads)
    ensure_trace(logger, "document_flow(stream)", file=trace_file, bytes=trace_bytes)
    prepared = _prepare_uploads_traced(resolved_uploads)
    if prepared.error:
        logger.error("document_flow(stream): upload rejected: %s", prepared.error)
        yield ("error", [prepared.error])
        return

    # --- Path 1: Reference Form JSON upload -------------------------------
    if prepared.reference_form is not None:
        sec_count = len(prepared.reference_form.get("sections") or [])
        yield progress_event(
            "read",
            f"Loaded reference form JSON ({sec_count} section{'s' if sec_count != 1 else ''})…",
            sections=sec_count,
        )
        if (instruction or "").strip() and not _IMPORT_ONLY_RE.match(instruction or ""):
            yield progress_event(
                "build",
                "Adapting the reference form with your requested changes…",
            )
        result = await _run_reference_form_flow(
            prepared.reference_form,
            instruction=instruction,
            provider=provider,
            fast_provider=fast_provider,
            base_form=base_form,
            max_repair_attempts=max_repair_attempts,
            prep_warnings=prepared.warnings,
        )
        if result.status is GenerateStatus.FAILED:
            yield ("error", result.errors)
        else:
            yield ("done", result.form or {})
        return

    if prepared.screenshots:
        n = len(prepared.screenshots)
        if prepared.extracted_text:
            yield progress_event("read", "Reading screenshots in the Word file…")
        else:
            yield progress_event(
                "read",
                f"Reading {n} uploaded image{'s' if n != 1 else ''}…",
            )
    prepared = await _hydrate_screenshots(prepared)
    if prepared.error:
        logger.error("document_flow(stream): screenshot hydrate failed: %s", prepared.error)
        yield ("error", [prepared.error])
        return

    not_form = document_is_not_a_form(prepared.extracted_text)
    if not_form:
        logger.warning("document_flow(stream): rejected non-form document")
        yield ("error", [not_form])
        return

    yield progress_event("read", "Extracting fields and sections…")
    kb_snapshot, _kb_block, kb_ctx = await _load_kb_traced(instruction, prepared)
    finalize = _timed_finalize(
        _kb_bound_finalize(_finalize_document_result, kb_snapshot, instruction)
    )

    extract_provider = fast_provider or provider
    parsed_spec = (
        _parse_spec_traced(prepared.extracted_text, kb_snapshot)
        if prepared.extracted_text
        else None
    )
    if parsed_spec is None and prepared.vision_spec is not None:
        from app.core.filled_form_spec import normalize_filled_form_spec

        parsed_spec = normalize_filled_form_spec(prepared.vision_spec, kb_snapshot)
        logger.info(
            "document_flow(stream): using Haiku screenshot spec sections=%d",
            len(parsed_spec.sections) if parsed_spec else 0,
        )
    if parsed_spec is None:
        yield progress_event("spec", "Understanding the document structure…")
        parsed_spec = await _extract_spec_traced(
            prepared,
            instruction,
            extract_provider,
            document_only=True,
        )

    delta_instruction = spec_delta_instruction(instruction)
    if parsed_spec and delta_instruction:
        if get_settings().doc_spec_llm_delta_on_upload:
            yield progress_event(
                "spec",
                "Adding the extra sections and changes from your instruction…",
            )
            parsed_spec = await _apply_spec_delta_traced(
                parsed_spec,
                delta_instruction,
                extract_provider,
            )
        else:
            logger.info(
                "document_flow(stream): skipping spec_delta LLM; leftover extras=%s",
                delta_instruction[:200],
            )
    if parsed_spec and instruction_requests_kb_bundles(instruction):
        yield progress_event(
            "spec",
            "Adding address and beneficiary sections from the Knowledge Base…",
        )

    if parsed_spec:
        logger.info(
            "document_flow(stream): spec enrich path sections=%d delta=%s kb_bundles=%s",
            len(parsed_spec.sections),
            bool(delta_instruction),
            instruction_requests_kb_bundles(instruction),
        )
        from app.orchestration import spec_enrich_flow

        titles = [s.title for s in parsed_spec.sections if s.title]
        preview = ", ".join(titles[:5])
        extra = f" and {len(titles) - 5} more" if len(titles) > 5 else ""
        yield progress_event(
            "spec",
            f"Found {len(parsed_spec.sections)} section"
            f"{'s' if len(parsed_spec.sections) != 1 else ''}"
            + (f": {preview}{extra}" if preview else ""),
            sections=len(parsed_spec.sections),
        )

        async for event in spec_enrich_flow.run_spec_enrich_flow_stream(
            parsed_spec.sections,
            provider,
            instruction,
            finalize=finalize,
            base_form=base_form,
            max_repair_attempts=max_repair_attempts,
            service_name=parsed_spec.service_name,
            cross_field_validators=parsed_spec.cross_field_validators,
            kb=kb_ctx,
        ):
            yield event
        return

    yield (
        "error",
        [
            "Could not extract a field list from this document. "
            "Try a Word/PDF with a clearer text layer, a field-spec table, "
            "or a reference Form Builder .json file."
        ],
    )


# --- Reference Form JSON flow -----------------------------------------------


async def _run_reference_form_flow(
    reference_form: dict[str, Any],
    *,
    instruction: str | None,
    provider: LLMProvider,
    fast_provider: LLMProvider | None,
    base_form: dict[str, Any] | None,
    max_repair_attempts: int,
    prep_warnings: list[str],
) -> GenerateResult:
    """Adapt an uploaded Form Builder JSON reference according to `instruction`."""
    cleaned_ref = {k: v for k, v in reference_form.items() if k not in _METADATA_KEYS}
    ensure_form_l1_defaults(cleaned_ref)
    kb_snapshot = await fetch_live_kb()
    text = (instruction or "").strip()

    # Case A: blank or "import/load this" -> zero-LLM direct load!
    if not text or _IMPORT_ONLY_RE.match(text):
        bound, kb_warnings = (
            bind_kb_to_form(cleaned_ref, kb_snapshot, text)
            if kb_snapshot
            else (cleaned_ref, [])
        )
        res = _finalize_document_result(bound, prep_warnings + kb_warnings, base_form)
        res.kb_snapshot = kb_snapshot
        return res

    # Case B: targeted delta on the reference JSON -> use the change-set edit
    # pipeline directly! Keeps all rich datasources, locales, validators intact
    # while using a fraction of the tokens of full-form regeneration.
    if not _BROAD_REDESIGN_RE.search(text):
        edit_res = await run_edit_flow(
            cleaned_ref,
            text,
            provider,
            max_repair_attempts=max_repair_attempts,
            fast_provider=fast_provider,
        )
        if edit_res.status is EditStatus.PROPOSAL and edit_res.form is not None:
            logger.info(
                "document_flow: reference JSON adapted via change-set edit_flow (%s)",
                edit_res.context_level,
            )
            return GenerateResult(
                status=GenerateStatus.PROPOSAL,
                form=edit_res.form,
                warnings=prep_warnings + edit_res.warnings,
                kb_snapshot=edit_res.kb_snapshot or kb_snapshot,
            )
        logger.info(
            "document_flow: reference JSON edit_flow returned %s -> falling back to Reference-Adapt LLM",
            edit_res.status.value,
        )

    # Case C: broad redesign ("design a similar form for X with these changes...")
    # -> compact reference skeleton + full delta instruction + KB + bounded repair.
    ref_compact = compact_form(cleaned_ref)
    canvas_compact = compact_form(base_form) if base_form else None
    kb_block = build_kb_prompt_block(kb_snapshot, text, mode="generate")
    system_prompt, tier = get_system_prompt_for_request(
        text, mode="generate", form=ref_compact
    )
    user_prompt = build_reference_adapt_prompt(
        ref_compact,
        text,
        current_canvas_compact=canvas_compact,
    )
    if kb_block:
        user_prompt = f"{user_prompt}\n\n{kb_block}"

    logger.info(
        "document_flow: reference adapt LLM tier=%s sys_chars=%d user_chars=%d",
        tier,
        len(system_prompt),
        len(user_prompt),
    )

    try:
        raw = await provider.generate(system_prompt, user_prompt)
    except LLMError as exc:
        return GenerateResult(
            status=GenerateStatus.FAILED, errors=[f"LLM call failed: {exc}"]
        )

    outcome = _parse_and_validate(raw, kb_snapshot=kb_snapshot, user_text=text)
    if outcome.ok and outcome.form:
        return GenerateResult(
            status=GenerateStatus.PROPOSAL,
            form=outcome.form,
            warnings=prep_warnings + outcome.warnings,
            kb_snapshot=kb_snapshot,
        )

    attempts = 0
    last_errors = outcome.errors
    last_raw = raw
    while attempts < max_repair_attempts:
        attempts += 1
        repair_prompt = build_repair_prompt(last_raw, last_errors, is_edit_mode=False)
        try:
            last_raw = await provider.generate(system_prompt, repair_prompt)
        except LLMError as exc:
            return GenerateResult(
                status=GenerateStatus.FAILED,
                errors=[f"LLM repair call failed: {exc}"],
            )
        outcome = _parse_and_validate(last_raw, kb_snapshot=kb_snapshot, user_text=text)
        if outcome.ok and outcome.form:
            return GenerateResult(
                status=GenerateStatus.PROPOSAL,
                form=outcome.form,
                warnings=prep_warnings + outcome.warnings,
                kb_snapshot=kb_snapshot,
            )
        last_errors = outcome.errors

    return GenerateResult(status=GenerateStatus.FAILED, errors=last_errors)


# --- Internal tracing / spec helpers ----------------------------------------


async def _hydrate_screenshots(prepared: _Prepared) -> _Prepared:
    """Haiku reads Word screenshots into a spec (or transcript); Sonnet never sees images."""
    shots = list(prepared.screenshots or [])
    if not shots:
        return prepared

    from app.orchestration.screenshot_transcribe_flow import (
        SCREENSHOTS_NEED_VISION_MESSAGE,
        extract_spec_from_screenshots,
        merge_captions_and_transcript,
        transcribe_screenshots,
    )
    from app.providers.factory import get_vision_provider

    captions = (prepared.extracted_text or "").strip()
    has_spec = bool(captions) and parse_field_spec_document(captions) is not None
    if has_spec:
        prepared.warnings.append(
            f"Ignored {len(shots)} screenshot(s); the Word file already has a field table."
        )
        prepared.screenshots = []
        return prepared

    vision = get_vision_provider()
    if vision is None:
        prepared.error = SCREENSHOTS_NEED_VISION_MESSAGE
        prepared.screenshots = []
        return prepared

    settings = get_settings()
    if settings.doc_screenshot_direct_spec:
        spec, spec_err, notes = await extract_spec_from_screenshots(
            shots, captions, vision
        )
        prepared.warnings.extend(notes)
        if spec is not None:
            prepared.vision_spec = spec
            prepared.screenshots = []
            return prepared
        logger.warning(
            "document_flow: screenshot spec failed (%s); falling back to transcript",
            spec_err,
        )

    transcript, err = await transcribe_screenshots(shots, captions, vision)
    prepared.screenshots = []
    if err:
        prepared.error = err
        return prepared
    prepared.extracted_text = merge_captions_and_transcript(captions, transcript or "")
    prepared.warnings.append(
        f"Read {len(shots)} screenshot(s) with the vision model, then built the form from that text."
    )
    return prepared


def _resolve_uploads(
    uploads: list[UploadPart] | None,
    file_bytes: bytes | None,
    filename: str,
    content_type: str | None,
) -> list[UploadPart] | str:
    if uploads:
        return uploads
    if file_bytes is not None:
        return [(file_bytes, filename, content_type)]
    return "No upload provided."


def _uploads_trace(uploads: list[UploadPart]) -> tuple[str, int]:
    names = [u[1] or "document" for u in uploads]
    label = names[0] if len(names) == 1 else f"{names[0]} (+{len(names) - 1} more)"
    return label, sum(len(u[0]) for u in uploads)


def _prepare_traced(
    file_bytes: bytes, filename: str, content_type: str | None
) -> _Prepared:
    return _prepare_uploads_traced([(file_bytes, filename, content_type)])


def _prepare_uploads_traced(uploads: list[UploadPart]) -> _Prepared:
    trace_file, trace_bytes = _uploads_trace(uploads)
    with stage(
        logger, "prepare_upload", file=trace_file, bytes=trace_bytes, count=len(uploads)
    ) as st:
        prepared = prepare_document_from_uploads(uploads)
        st["path"] = (
            "rejected"
            if prepared.error
            else "reference_json"
            if prepared.reference_form is not None
            else "multi_image_screenshots"
            if prepared.screenshots and not prepared.extracted_text and len(uploads) > 1
            else "docx_text"
            if prepared.extracted_text is not None
            else "screenshots_only"
            if prepared.screenshots
            else "attachment"
        )
        st["text_chars"] = len(prepared.extracted_text or "")
        st["screenshots"] = len(prepared.screenshots)
        if prepared.error:
            st["error"] = prepared.error
        return prepared


def _is_raster_image(filename: str, content_type: str | None) -> bool:
    ext = Path(filename or "").suffix.lower()
    ctype = (content_type or "").split(";")[0].strip().lower()
    if ctype in {"image/png", "image/jpeg", "image/gif", "image/webp"}:
        return True
    return ext in {".png", ".jpg", ".jpeg", ".gif", ".webp"}


def _resolve_raster_content_type(filename: str, content_type: str | None) -> str:
    ctype = (content_type or "").split(";")[0].strip().lower()
    if ctype in {"image/png", "image/jpeg", "image/gif", "image/webp"}:
        return ctype
    ext = Path(filename or "").suffix.lower()
    return _EXT_CONTENT_TYPE.get(ext, "image/png")


def prepare_document_from_uploads(uploads: list[UploadPart]) -> _Prepared:
    """Route one or more uploads; multiple raster images use the DOCX screenshot pipeline."""
    if not uploads:
        return _Prepared(error="No upload provided.")
    if len(uploads) == 1:
        data, name, ctype = uploads[0]
        return prepare_document_upload(data, name, ctype)

    screenshots: list[Attachment] = []
    for i, (data, filename, content_type) in enumerate(uploads):
        if not data:
            return _Prepared(error=f"Upload {i + 1} is empty.")
        if len(data) > _MAX_ATTACHMENT_BYTES:
            mb = _MAX_ATTACHMENT_BYTES // (1024 * 1024)
            return _Prepared(
                error=f"Image {i + 1} is too large (limit {mb} MB per file)."
            )
        if not _is_raster_image(filename, content_type):
            return _Prepared(
                error=(
                    "When attaching multiple files, each must be an image "
                    "(PNG, JPEG, GIF, or WebP). For PDF, Word, or reference JSON, "
                    "attach one file at a time."
                )
            )
        ctype = _resolve_raster_content_type(filename, content_type)
        screenshots.append(
            Attachment(
                filename=filename or f"image-{i + 1}.png",
                content_type=ctype,
                data=data,
            )
        )

    if len(screenshots) > _MAX_PROMPT_IMAGES:
        return _Prepared(
            error=f"Too many images (limit {_MAX_PROMPT_IMAGES} per message)."
        )

    return _Prepared(
        screenshots=screenshots,
        warnings=[
            f"Processing {len(screenshots)} uploaded image(s) with the screenshot pipeline."
        ],
    )


async def _load_kb_traced(instruction: str | None, prepared: _Prepared):
    """Fetch the live KB and build the prompt block/context, logging what was picked."""
    with stage(logger, "kb_load") as st:
        kb_snapshot = await fetch_live_kb()
        kb_block = build_kb_prompt_block(
            kb_snapshot,
            "\n".join(t for t in (instruction, prepared.extracted_text) if t),
            mode="document",
        )
        st["entries"] = len(kb_snapshot)
        st["prompt_block_chars"] = len(kb_block)
        pinned = identity_entries(kb_snapshot)
        st["identity_fields"] = [e["payload"]["id"] for e in pinned]
        if pinned:
            logger.info(
                "document_flow: KB identity fields: %s",
                ", ".join(
                    f'{e["payload"]["id"]} ({e["payload"].get("type")}) from {e["key"]}'
                    for e in pinned
                ),
            )
        else:
            logger.warning(
                "document_flow: KB has no identity fields (no template payload.id and no "
                "policy body declaring e.g. applying_for_yourself: type applying_for) — "
                "document types like 'radio' will be kept as-is"
            )
        if not kb_snapshot:
            logger.warning(
                "document_flow: KB is EMPTY for this run - KB policies, datasources and fixed "
                "field ids will NOT be applied (see the 'KB snapshot EMPTY' line above for why)"
            )
    return kb_snapshot, kb_block, KbPromptContext(kb_snapshot, mode="document")


def _parse_spec_traced(
    text: str | None,
    kb_entries: list[dict[str, Any]] | None = None,
):
    if not (text or "").strip():
        return None
    with stage(logger, "parse_spec", text_chars=len(text)) as st:
        from app.core.filled_form_spec import try_parse_or_normalize_filled_spec

        parsed = try_parse_or_normalize_filled_spec(
            text, parse_field_spec_document(text), kb_entries
        )
        from app.core.caption_conditions import apply_caption_conditions
        from app.core.doc_chrome import ensure_live_capture_photos

        parsed = ensure_live_capture_photos(parsed, text)
        parsed = apply_caption_conditions(parsed, text)
        if parsed:
            st["sections"] = len(parsed.sections)
            st["fields"] = sum(len(sec.fields) for sec in parsed.sections)
            st["validators"] = len(parsed.cross_field_validators or [])
            st["titles"] = [sec.title for sec in parsed.sections]
        else:
            st["result"] = "no deterministic layout"
        return parsed


async def _extract_spec_traced(
    prepared: _Prepared,
    instruction: str | None,
    provider: LLMProvider,
    *,
    is_reference_adapt: bool = False,
    document_only: bool = False,
):
    """Layout-agnostic fallback: model lists sections/fields, then enrich runs as usual."""
    from app.orchestration.spec_extract_flow import extract_spec_from_document

    attachments = [prepared.attachment] if prepared.attachment else None
    extract_instruction = (
        None if document_only and instruction_is_additive_only(instruction) else instruction
    )
    parsed = await extract_spec_from_document(
        provider,
        extracted_text=prepared.extracted_text,
        instruction=extract_instruction,
        attachments=attachments,
        is_reference_adapt=is_reference_adapt and not document_only,
        document_only=document_only,
    )
    if parsed is None:
        logger.warning(
            "document_flow: spec extract produced nothing; "
            "not falling back to one-shot form JSON (too large and often truncated)"
        )
    return parsed


async def _apply_spec_delta_traced(
    document_spec,
    instruction: str | None,
    provider: LLMProvider,
):
    from app.orchestration.spec_extract_flow import apply_instruction_to_spec

    return await apply_instruction_to_spec(
        document_spec,
        instruction or "",
        provider,
        additive=instruction_is_additive_only(instruction),
    )


async def _maybe_apply_spec_delta(parsed, instruction: str | None, provider: LLMProvider):
    """Second LLM on the same upload is opt-in (DOC_SPEC_LLM_DELTA_ON_UPLOAD)."""
    if parsed is None:
        return parsed
    delta_instruction = spec_delta_instruction(instruction)
    if not delta_instruction:
        return parsed
    if not get_settings().doc_spec_llm_delta_on_upload:
        logger.info(
            "document_flow: skipping spec_delta LLM; leftover extras=%s "
            "(KB bundles / a follow-up edit cover extras)",
            delta_instruction[:200],
        )
        return parsed
    return await _apply_spec_delta_traced(parsed, delta_instruction, provider)


async def _resolve_spec(
    prepared: _Prepared,
    instruction: str | None,
    provider: LLMProvider,
    *,
    is_reference_adapt: bool = False,
    kb_entries: list[dict[str, Any]] | None = None,
):
    parsed = _parse_spec_traced(prepared.extracted_text, kb_entries)
    if parsed is None and prepared.vision_spec is not None:
        from app.core.filled_form_spec import normalize_filled_form_spec

        parsed = normalize_filled_form_spec(prepared.vision_spec, kb_entries)
        logger.info(
            "document_flow: using Haiku screenshot spec sections=%d",
            len(parsed.sections) if parsed else 0,
        )
    if parsed is None:
        parsed = await _extract_spec_traced(
            prepared,
            instruction,
            provider,
            is_reference_adapt=is_reference_adapt,
            document_only=True,
        )
    parsed = await _maybe_apply_spec_delta(parsed, instruction, provider)
    return parsed


def _timed_finalize(finalize):
    """Time + log the post-generation step (KB ids/binding, append onto the canvas)."""

    def _timed(generated, warnings, base_form):
        with stage(logger, "finalize", append=base_form is not None) as st:
            result = finalize(generated, warnings, base_form)
            st["status"] = getattr(result.status, "value", result.status)
            st["warnings"] = len(result.warnings or [])
            if result.status is GenerateStatus.FAILED:
                logger.error(
                    "document_flow: finalize FAILED: %s",
                    " | ".join(result.errors)[:800],
                )
            return result

    return _timed


def _with_kb(prompt: str, kb_block: str) -> str:
    """Append the published-KB block to a prompt (no-op when empty)."""
    return f"{prompt}\n\n{kb_block}" if kb_block else prompt


def _kb_bound_finalize(
    finalize, kb_snapshot: list[dict[str, Any]], user_text: str | None
):
    """
    Wrap a finalizer so the generated form gets live KB datasources (e.g. the
    District list for State) before it is merged or returned.
    """

    def _bound(
        generated: dict[str, Any] | None,
        warnings: list[str],
        base_form: dict[str, Any] | None,
    ) -> GenerateResult:
        if generated is None:
            return finalize(generated, warnings, base_form)
        extra: list[str] = []
        from app.kb.form_coercion import coerce_document_form_fields

        generated, coerce_notes = coerce_document_form_fields(
            generated, kb_entries=kb_snapshot
        )
        extra.extend(coerce_notes)
        if kb_snapshot:
            generated, id_warnings = apply_kb_field_ids(
                generated, kb_snapshot, reserved_ids=form_field_ids(base_form)
            )
            extra.extend(id_warnings)
        generated, bundle_warnings = apply_instruction_kb_bundles(
            generated, user_text, kb_snapshot
        )
        extra.extend(bundle_warnings)
        generated, pair_warnings = ensure_punjabi_pairs(generated)
        extra.extend(pair_warnings)
        generated = coerce_dependency_lists(generated)
        bound, kb_warnings = (
            bind_kb_to_form(generated, kb_snapshot, user_text or "")
            if kb_snapshot
            else (generated, [])
        )
        extra.extend(kb_warnings)
        bound, dob_notes = coerce_document_form_fields(
            bound, kb_entries=kb_snapshot
        )
        extra.extend(dob_notes)
        for note in extra:
            logger.info("document_flow: KB applied: %s", note)
        return finalize(bound, warnings + extra, base_form)

    return _bound


def _finalize_document_result(
    generated: dict[str, Any] | None,
    warnings: list[str],
    base_form: dict[str, Any] | None,
) -> GenerateResult:
    """Return `generated` as-is (fresh canvas) or appended onto `base_form`."""
    from app.core.form_merge import ensure_unique_field_ids

    if not generated:
        return GenerateResult(
            status=GenerateStatus.FAILED,
            errors=["Document generation produced no form."],
        )
    generated, dedupe_warnings = ensure_unique_field_ids(generated)
    warnings = warnings + dedupe_warnings
    if base_form is None:
        return GenerateResult(
            status=GenerateStatus.PROPOSAL,
            form=generated,
            warnings=warnings,
        )
    try:
        merged, merge_warnings = merge_generated_sections(base_form, generated)
    except ValueError as exc:
        return GenerateResult(status=GenerateStatus.FAILED, errors=[str(exc)])
    merged, dedupe_merged = ensure_unique_field_ids(merged)
    return GenerateResult(
        status=GenerateStatus.PROPOSAL,
        form=merged,
        warnings=warnings + merge_warnings + dedupe_merged,
    )


# --- Internal: normalise the upload -----------------------------------------


def _try_parse_reference_form_json(
    file_bytes: bytes, *, explicit_json: bool
) -> tuple[dict[str, Any] | None, str | None]:
    """Parse an uploaded `.json` (or JSON-shaped `.txt`) as a Form Builder JSON object."""
    try:
        raw_text = file_bytes.decode("utf-8-sig").strip()
    except UnicodeDecodeError:
        return (
            None,
            "Uploaded JSON file must be valid UTF-8 text." if explicit_json else None,
        )
    if not raw_text.startswith("{"):
        return (
            None,
            "Uploaded JSON must be a Form Builder object with a 'sections' array."
            if explicit_json
            else None,
        )
    try:
        obj = json.loads(raw_text)
    except ValueError as exc:
        return (
            None,
            f"Uploaded JSON is not valid JSON: {exc}" if explicit_json else None,
        )
    if isinstance(obj, dict) and isinstance(obj.get("sections"), list):
        return obj, None
    if explicit_json:
        return (
            None,
            "Uploaded JSON must be a Form Builder object containing a 'sections' array.",
        )
    return None, None


def prepare_document_upload(
    file_bytes: bytes, filename: str, content_type: str | None
) -> _Prepared:
    """
    Route a raw upload to the right input path.

    - Empty file       -> error.
    - JSON form        -> parsed reference Form Builder JSON.
    - DOCX             -> extract text+tables (python-docx); no system dependency.
    - PDF/image/text   -> text-layer extract (PDF) or native attachment.
    - Anything else    -> error listing what's supported.
    """
    if not file_bytes:
        return _Prepared(error="The uploaded file is empty.")

    ext = Path(filename or "").suffix.lower()
    ctype = (content_type or "").split(";")[0].strip().lower()
    explicit_json = ext == ".json" or ctype == "application/json"

    # Reference Form Builder JSON (explicit .json or JSON-formatted .txt)
    if explicit_json or ext == ".txt" or ctype == "text/plain":
        ref_form, json_err = _try_parse_reference_form_json(
            file_bytes, explicit_json=explicit_json
        )
        if json_err:
            return _Prepared(error=json_err)
        if ref_form is not None:
            return _Prepared(
                reference_form=ref_form,
                warnings=["Loaded uploaded Form Builder JSON as reference."],
            )

    # DOCX: extract text server-side and take the text-fallback path.
    # Screenshots (if any) are transcribed by Haiku before Sonnet sees the text.
    if is_docx(filename, content_type):
        screenshots = extract_docx_images(file_bytes)
        text = ""
        try:
            text = extract_docx_text(file_bytes)
        except DocumentConversionError as exc:
            if not screenshots:
                return _Prepared(error=str(exc))
            logger.info(
                "document_flow: Word file has no text layer; %d screenshot(s) will be read",
                len(screenshots),
            )
        warnings = ["Read the Word document by extracting its text and tables."]
        if screenshots:
            warnings.append(
                f"Found {len(screenshots)} screenshot(s) in the Word file."
            )
        return _Prepared(
            extracted_text=text or None,
            screenshots=screenshots,
            warnings=warnings,
        )

    # PDF with a text layer: extract text so pipe-table specs use the fast path.
    if is_pdf(filename, content_type):
        try:
            text = extract_pdf_text(file_bytes)
        except DocumentConversionError as exc:
            msg = str(exc)
            if (
                msg == PDF_PASSWORD_PROTECTED_MESSAGE
                or "password" in msg.lower()
                or "encrypt" in msg.lower()
            ):
                return _Prepared(error=PDF_PASSWORD_PROTECTED_MESSAGE)
        else:
            if text.strip():
                return _Prepared(
                    extracted_text=text,
                    warnings=[
                        "Read the PDF by extracting its text (same path as Word specs)."
                    ],
                )

    # Native attachment path. Resolve the type, falling back to the extension.
    if ctype not in _NATIVE_CONTENT_TYPES:
        inferred = _EXT_CONTENT_TYPE.get(ext)
        if inferred and inferred in _NATIVE_CONTENT_TYPES:
            ctype = inferred

    if ctype not in _NATIVE_CONTENT_TYPES:
        return _Prepared(
            error=(
                f"Unsupported file type ({content_type or 'unknown'}). Supported: "
                "PDF, Word (.docx), PNG, JPEG, plain text, or Form Builder JSON (.json)."
            )
        )

    if len(file_bytes) > _MAX_ATTACHMENT_BYTES:
        mb = _MAX_ATTACHMENT_BYTES // (1024 * 1024)
        return _Prepared(error=f"The document is too large (limit {mb} MB).")

    return _Prepared(
        attachment=Attachment(
            filename=filename or "document",
            content_type=ctype,
            data=file_bytes,
        )
    )
