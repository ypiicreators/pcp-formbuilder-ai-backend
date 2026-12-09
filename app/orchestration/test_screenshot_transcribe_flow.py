import asyncio
from io import BytesIO
from unittest.mock import patch

from docx import Document

from app.core.docx_images import extract_docx_images
from app.orchestration.document_flow import _Prepared, _hydrate_screenshots
from app.orchestration.screenshot_transcribe_flow import (
    SCREENSHOTS_NEED_VISION_MESSAGE,
    TRANSCRIPT_EMPTY_MESSAGE,
    merge_captions_and_transcript,
    transcribe_screenshots,
)
from app.providers.base import Attachment, LLMProvider

_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000a49444154789c63000100000500010d0a2db40000000049454e44ae426082"
)

_LONG_TRANSCRIPT = (
    "[Screenshot 1]\n"
    "Section Service Details:\n"
    "Officer Name | dropdown required\n"
)


class _FakeVision(LLMProvider):
    name = "fake-haiku"

    def __init__(self, text: str, store: list | None = None):
        self._text = text
        self.store = store if store is not None else []

    async def generate(self, system_prompt, user_prompt, attachments=None, *, max_tokens=None):
        self.store.append({"n": len(attachments or []), "user": user_prompt})
        return self._text


def _shot() -> Attachment:
    return Attachment("screenshot-1.png", "image/png", _PNG)


def test_merge_puts_transcript_after_captions():
    out = merge_captions_and_transcript("Screenshot 1: Form", "Officer Name | dropdown")
    assert out.startswith("Screenshot 1: Form")
    assert "Officer Name | dropdown" in out
    assert "Screenshot transcript" in out


def test_transcribe_sends_images_to_vision_only():
    calls: list = []
    vision = _FakeVision(_LONG_TRANSCRIPT, calls)
    text, err = asyncio.run(
        transcribe_screenshots([_shot()], "Screenshot 1: Form", vision)
    )
    assert err is None
    assert "Officer Name" in (text or "")
    assert calls[0]["n"] == 1


def test_short_transcript_is_an_error():
    text, err = asyncio.run(transcribe_screenshots([_shot()], "", _FakeVision("ok")))
    assert text is None
    assert err == TRANSCRIPT_EMPTY_MESSAGE


def test_hydrate_folds_transcript_and_drops_images():
    async def _fake_transcribe(images, captions, vision):
        return "Officer Name | dropdown required", None

    with (
        patch(
            "app.orchestration.screenshot_transcribe_flow.transcribe_screenshots",
            _fake_transcribe,
        ),
        patch(
            "app.providers.factory.get_vision_provider",
            lambda: _FakeVision("unused"),
        ),
    ):
        prepared = _Prepared(
            extracted_text="Screenshot 1: Form",
            screenshots=[_shot()],
        )
        out = asyncio.run(_hydrate_screenshots(prepared))
    assert out.error is None
    assert out.screenshots == []
    assert "Officer Name | dropdown" in (out.extracted_text or "")
    assert any("screenshot" in w.lower() for w in out.warnings)


def test_hydrate_without_vision_errors_when_not_a_spec():
    with patch("app.providers.factory.get_vision_provider", lambda: None):
        prepared = _Prepared(
            extracted_text="Screenshot 1: Affidavit form",
            screenshots=[_shot()],
        )
        out = asyncio.run(_hydrate_screenshots(prepared))
    assert out.error == SCREENSHOTS_NEED_VISION_MESSAGE
    assert out.screenshots == []


def test_hydrate_skips_vision_when_field_table_present():
    with patch("app.providers.factory.get_vision_provider", lambda: None):
        spec = (
            "Service Name: Birth Certificate\n"
            "1. Applicant Details\n"
            "Field Name | Type | Mandatory? | Dependency\n"
            "Applicant Full Name (English) | text | Mandatory | —\n"
            "Applicant Full Name (Punjabi) | text | Mandatory | —\n"
            "2. Contact\n"
            "Field Name | Type | Mandatory? | Dependency\n"
            "Mobile | phone | Non-mandatory | Visible when Applicant is adult\n"
        )
        prepared = _Prepared(extracted_text=spec, screenshots=[_shot()])
        out = asyncio.run(_hydrate_screenshots(prepared))
    assert out.error is None
    assert out.screenshots == []
    assert "Ignored 1 screenshot" in out.warnings[0]
    assert out.extracted_text == spec


def test_extract_two_images_from_python_docx():
    doc = Document()
    doc.add_paragraph("A")
    doc.add_picture(BytesIO(_PNG))
    doc.add_paragraph("B")
    doc.add_picture(BytesIO(_PNG))
    buf = BytesIO()
    doc.save(buf)
    assert len(extract_docx_images(buf.getvalue())) == 2
