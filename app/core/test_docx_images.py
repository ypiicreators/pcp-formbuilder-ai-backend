from io import BytesIO

from docx import Document

from app.core.docx_images import extract_docx_images
from app.orchestration.document_flow import prepare_document_upload

# 1x1 PNG
_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000a49444154789c63000100000500010d0a2db40000000049454e44ae426082"
)


def _docx_bytes(*captions: str) -> bytes:
    doc = Document()
    for cap in captions:
        doc.add_paragraph(cap)
        doc.add_picture(BytesIO(_PNG))
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_extracts_images_in_document_order():
    data = _docx_bytes("Screenshot 1", "Screenshot 2")
    images = extract_docx_images(data)
    assert len(images) == 2
    assert images[0].content_type == "image/png"
    assert images[0].filename.startswith("screenshot-1")
    assert images[1].filename.startswith("screenshot-2")
    assert images[0].data == _PNG
    assert images[1].data == _PNG


def test_prepare_keeps_screenshots_on_docx():
    data = _docx_bytes("Officer Name dropdown")
    prep = prepare_document_upload(
        data,
        "form.docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    assert prep.error is None
    assert len(prep.screenshots) == 1
    assert "Officer Name" in (prep.extracted_text or "")


def test_docx_without_images_has_empty_screenshots():
    doc = Document()
    doc.add_paragraph("1. Applicant Details")
    buf = BytesIO()
    doc.save(buf)
    images = extract_docx_images(buf.getvalue())
    assert images == []
