"""Multi-image Assist uploads use the same screenshot pipeline as DOCX embeds."""

from __future__ import annotations

from app.orchestration.document_flow import prepare_document_from_uploads


def _png_bytes() -> bytes:
    # Minimal valid 1×1 PNG
    return (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01"
        b"\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc"
        b"\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82"
    )


def test_single_image_still_uses_attachment_path():
    data = _png_bytes()
    prepared = prepare_document_from_uploads([(data, "a.png", "image/png")])
    assert prepared.error is None
    assert prepared.attachment is not None
    assert not prepared.screenshots


def test_multi_image_builds_screenshot_list():
    data = _png_bytes()
    prepared = prepare_document_from_uploads(
        [
            (data, "page1.png", "image/png"),
            (data, "page2.png", "image/png"),
        ]
    )
    assert prepared.error is None
    assert prepared.attachment is None
    assert len(prepared.screenshots) == 2
    assert all(s.content_type == "image/png" for s in prepared.screenshots)


def test_multi_upload_rejects_mixed_pdf_and_image():
    data = _png_bytes()
    prepared = prepare_document_from_uploads(
        [
            (data, "page1.png", "image/png"),
            (b"%PDF-1.4", "doc.pdf", "application/pdf"),
        ]
    )
    assert prepared.error is not None
    assert "image" in prepared.error.lower()