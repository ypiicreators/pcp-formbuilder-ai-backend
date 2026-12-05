from app.core.doc_content_gate import (
    NOT_A_FORM_MESSAGE,
    document_is_not_a_form,
    spec_looks_like_junk,
)
from app.core.doc_spec_parser import spec_from_object


def test_lorem_ipsum_pdf_is_rejected():
    text = (
        "Lorem ipsum dolor sit amet, consectetur adipiscing elit. "
        "Nunc ac faucibus odio. Vestibulum neque massa. Column 1 Column 2"
    )
    assert document_is_not_a_form(text) == NOT_A_FORM_MESSAGE


def test_citizen_application_is_allowed():
    text = (
        "APPLICATION FORM – SURVIVING MEMBER CERTIFICATE\n"
        "Name of Beneficiary\nDate of Birth\nGender\nAadhaar Card"
    )
    assert document_is_not_a_form(text) is None


def test_typed_spec_is_allowed():
    text = "1. Applicant Details\nField Name | Type | Mandatory?\nFull Name | text | Mandatory"
    assert document_is_not_a_form(text) is None


def test_indic_script_is_allowed():
    assert document_is_not_a_form("आवेदक का नाम और पता यहाँ लिखें") is None


def test_reject_flag_from_model_is_empty_spec():
    assert spec_from_object({"serviceName": None, "sections": [], "reject": "not a form document"}) is None


def test_junk_extract_names_are_detected():
    parsed = spec_from_object(
        {
            "sections": [
                {
                    "title": "Lorem",
                    "fields": [["Column 1", "text"], ["Row 1", "text"], ["Lorem", "text"]],
                }
            ]
        }
    )
    assert spec_looks_like_junk(parsed) is True
