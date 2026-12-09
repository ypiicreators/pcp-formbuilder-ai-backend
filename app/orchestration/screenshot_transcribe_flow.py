"""
DOCX screenshots -> Haiku transcript -> text for Sonnet spec extract.

Images are sent only to the vision (Haiku) provider, once. Enrich/repair never
see them. If the Word file has no pictures this module is a no-op.
"""

from __future__ import annotations

import logging

from app.config import get_settings
from app.core.doc_trace import stage
from app.prompts.screenshot_transcribe_prompts import (
    SCREENSHOT_TRANSCRIBE_SYSTEM,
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


async def transcribe_screenshots(
    images: list[Attachment],
    captions: str,
    vision_provider: LLMProvider,
) -> tuple[str | None, str | None]:
    """
    Return (transcript, error). On success error is None and transcript is set.
    """
    if not images:
        return "", None

    settings = get_settings()
    batch_size = max(1, settings.doc_screenshot_batch_size)
    max_tokens = settings.doc_screenshot_transcribe_max_tokens
    parts: list[str] = []
    batches = _chunks(images, batch_size)
    with stage(
        logger,
        "screenshot_transcribe",
        images=len(images),
        batches=len(batches),
        model=getattr(vision_provider, "name", "vision"),
    ) as st:
        try:
            for bi, batch in enumerate(batches, start=1):
                start = 1 + (bi - 1) * batch_size
                user = build_screenshot_transcribe_user_prompt(
                    captions,
                    batch_index=bi,
                    batch_count=len(batches),
                    image_start=start,
                    image_count=len(batch),
                )
                raw = await vision_provider.generate(
                    SCREENSHOT_TRANSCRIBE_SYSTEM,
                    user,
                    attachments=batch,
                    max_tokens=max_tokens,
                )
                text = (raw or "").strip()
                if text:
                    parts.append(text)
        except LLMError as exc:
            logger.error("screenshot_transcribe failed: %s", exc)
            return None, f"Could not read screenshots in the Word file: {exc}"

        transcript = "\n\n".join(parts).strip()
        st["transcript_chars"] = len(transcript)
        if len(transcript) < 40:
            logger.warning("screenshot_transcribe: empty/short transcript")
            return None, TRANSCRIPT_EMPTY_MESSAGE

        logger.info(
            "screenshot_transcribe: images=%d transcript_chars=%d",
            len(images),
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


def _chunks(items: list[Attachment], size: int) -> list[list[Attachment]]:
    return [items[i : i + size] for i in range(0, len(items), size)]
