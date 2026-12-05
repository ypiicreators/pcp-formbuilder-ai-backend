import io

import fitz

from app.core.document_convert import PDF_PASSWORD_PROTECTED_MESSAGE, extract_pdf_text
from app.orchestration.document_flow import prepare_document_upload


def _encrypted_pdf_bytes() -> bytes:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Name of Beneficiary")
    buf = io.BytesIO()
    doc.save(
        buf,
        encryption=fitz.PDF_ENCRYPT_AES_256,
        user_pw="secret",
        owner_pw="owner",
    )
    doc.close()
    return buf.getvalue()


def test_extract_rejects_password_pdf():
    try:
        extract_pdf_text(_encrypted_pdf_bytes())
    except Exception as exc:
        assert PDF_PASSWORD_PROTECTED_MESSAGE in str(exc)
    else:
        raise AssertionError("expected password-protected PDF to fail extract")


def test_prepare_rejects_password_pdf_without_llm():
    prep = prepare_document_upload(
        _encrypted_pdf_bytes(), "locked.pdf", "application/pdf"
    )
    assert prep.error == PDF_PASSWORD_PROTECTED_MESSAGE
    assert prep.attachment is None
    assert not prep.extracted_text
