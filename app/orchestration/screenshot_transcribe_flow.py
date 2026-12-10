"""
DOCX screenshots -> Haiku compact spec (preferred) or text transcript.

Images are sent only to the vision (Haiku) provider. Enrich/repair never
see them. Images are resized first. Batches can run in parallel.
"""

from __future__ import annotations

import asyncio
import logging

from app.config import get_settings
from app.core.caption_conditions import apply_caption_conditions
from app.core.doc_chrome import ensure_live_capture_photos
from app.core.doc_spec_parser import ParsedFieldSpec, spec_from_object, union_field_specs
from app.core.doc_trace import stage
from app.core.image_optimize import optimize_screenshot_attachments
from app.prompts.screenshot_transcribe_prompts import (
    SCREENSHOT_SPEC_SYSTEM,
    SCREENSHOT_TRANSCRIBE_SYSTEM,
    build_screenshot_spec_user_prompt,
    build_screenshot_transcribe_user_prompt,
)
from app.providers.base import Attachment, LLMError, LLMProvider

logger = logging.getLogger("app.orchestration.screenshot_transcribe")

SCREENSHOTS_NEED_VISION_MESSAGE = (
    "This Word file contains screenshots. Screenshot reading needs the Anthropic "
    "Haiku vision model (set ANTHROPIC_API_KEY and ANTHROPIC_VISION_MODEL)."
)

TRANSCRIPT_EMPTY_MESSAGE = (
    "The screenshots in this Word file could not be read. "
    "Try clearer images, or upload a field-spec table."
)

SPEC_EMPTY_MESSAGE = (
    "The screenshots in this Word file could not be turned into a field list. "
    "Try clearer images, or upload a field-spec table."
)


async def extract_spec_from_screenshots(
    images: list[Attachment],
    captions: str,
    vision_provider: LLMProvider,
) -> tuple[ParsedFieldSpec | None, str | None, list[str]]:
    """
    Haiku reads images and returns a ParsedFieldSpec (skips a later extract).
    """
    if not images:
        return None, None, []

    settings = get_settings()
    optimized, notes = optimize_screenshot_attachments(images)
    batch_size = max(1, settings.doc_screenshot_batch_size)
    max_tokens = settings.doc_spec_extract_max_tokens
    batches = _chunks(optimized, batch_size)
    with stage(
        logger,
        "screenshot_spec",
        images=len(optimized),
        batches=len(batches),
        model=getattr(vision_provider, "name", "vision"),
    ) as st:
        try:
            specs = await _run_batches(
                batches,
                captions,
                vision_provider,
                max_tokens=max_tokens,
                parallel=settings.doc_screenshot_parallel_batches,
                spec_mode=True,
            )
        except LLMError as exc:
            logger.error("screenshot_spec failed: %s", exc)
            return None, f"Could not read screenshots in the Word file: {exc}", notes

        parsed: ParsedFieldSpec | None = None
        for raw in specs:
            obj = _parse_spec_payload(raw)
            if obj is None:
                continue
            piece = spec_from_object(obj)
            parsed = union_field_specs(parsed, piece) if parsed else piece

        fields = sum(len(s.fields) for s in parsed.sections) if parsed else 0
        st["sections"] = len(parsed.sections) if parsed else 0
        st["fields"] = fields
        if parsed is None or fields == 0:
            logger.warning("screenshot_spec: empty spec")
            return None, SPEC_EMPTY_MESSAGE, notes

        parsed = ensure_live_capture_photos(parsed, captions)
        parsed = apply_caption_conditions(parsed, captions)
        fields = sum(len(s.fields) for s in parsed.sections)

        logger.info(
            "screenshot_spec: images=%d sections=%d fields=%d titles=%s",
            len(optimized),
            len(parsed.sections),
            fields,
            [s.title for s in parsed.sections],
        )
        notes.append(
            f"Read {len(optimized)} screenshot(s) with Haiku into a field spec "
            f"({len(parsed.sections)} section(s), {fields} field(s)); skipped a second extract."
        )
        return parsed, None, notes


async def transcribe_screenshots(
    images: list[Attachment],
    captions: str,
    vision_provider: LLMProvider,
) -> tuple[str | None, str | None]:
    """
    Return (transcript, error). Fallback when direct spec extraction fails.
    """
    if not images:
        return "", None

    settings = get_settings()
    optimized, _notes = optimize_screenshot_attachments(images)
    batch_size = max(1, settings.doc_screenshot_batch_size)
    max_tokens = settings.doc_screenshot_transcribe_max_tokens
    batches = _chunks(optimized, batch_size)
    with stage(
        logger,
        "screenshot_transcribe",
        images=len(optimized),
        batches=len(batches),
        model=getattr(vision_provider, "name", "vision"),
    ) as st:
        try:
            parts = await _run_batches(
                batches,
                captions,
                vision_provider,
                max_tokens=max_tokens,
                parallel=settings.doc_screenshot_parallel_batches,
                spec_mode=False,
            )
        except LLMError as exc:
            logger.error("screenshot_transcribe failed: %s", exc)
            return None, f"Could not read screenshots in the Word file: {exc}"

        transcript = "\n\n".join(p.strip() for p in parts if (p or "").strip()).strip()
        st["transcript_chars"] = len(transcript)
        if len(transcript) < 40:
            logger.warning("screenshot_transcribe: empty/short transcript")
            return None, TRANSCRIPT_EMPTY_MESSAGE

        logger.info(
            "screenshot_transcribe: images=%d transcript_chars=%d",
            len(optimized),
            len(transcript),
        )
        return transcript, None


def merge_captions_and_transcript(captions: str, transcript: str) -> str:
    cap = (captions or "").strip()
    tr = (transcript or "").strip()
    if cap and tr:
        return (
            f"{cap}\n\n"
            "--- Screenshot transcript (from images; use this for fields and options) ---\n"
            f"{tr}"
        )
    return tr or cap


async def _run_batches(
    batches: list[list[Attachment]],
    captions: str,
    vision_provider: LLMProvider,
    *,
    max_tokens: int,
    parallel: bool,
    spec_mode: bool,
) -> list[str]:
    async def one(bi: int, batch: list[Attachment]) -> str:
        start = 1 + (bi - 1) * max(1, get_settings().doc_screenshot_batch_size)
        if spec_mode:
            user = build_screenshot_spec_user_prompt(
                captions,
                batch_index=bi,
                batch_count=len(batches),
                image_start=start,
                image_count=len(batch),
            )
            system = SCREENSHOT_SPEC_SYSTEM
        else:
            user = build_screenshot_transcribe_user_prompt(
                captions,
                batch_index=bi,
                batch_count=len(batches),
                image_start=start,
                image_count=len(batch),
            )
            system = SCREENSHOT_TRANSCRIBE_SYSTEM
        raw = await vision_provider.generate(
            system,
            user,
            attachments=batch,
            max_tokens=max_tokens,
        )
        return (raw or "").strip()

    if parallel and len(batches) > 1:
        return list(
            await asyncio.gather(
                *[one(bi, batch) for bi, batch in enumerate(batches, start=1)]
            )
        )
    out: list[str] = []
    for bi, batch in enumerate(batches, start=1):
        out.append(await one(bi, batch))
    return out


def _parse_spec_payload(raw: str) -> dict | None:
    from app.orchestration.spec_extract_flow import _loads_spec_json

    obj, err = _loads_spec_json(raw)
    if err or not isinstance(obj, dict):
        logger.warning("screenshot_spec: not JSON (%s)", err or "not an object")
        return None
    return obj


def _chunks(items: list[Attachment], size: int) -> list[list[Attachment]]:
    return [items[i : i + size] for i in range(0, len(items), size)]
