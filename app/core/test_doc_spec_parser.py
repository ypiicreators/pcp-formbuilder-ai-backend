from pathlib import Path

from app.core.document_convert import extract_docx_text
from app.core.doc_chrome import (
    ensure_live_capture_photos,
    is_chrome_field_name,
    is_photo_instruction,
)
from app.core.doc_spec_parser import (
    parse_field_spec_document,
    parse_numbered_field_spec,
    spec_from_object,
    union_field_specs,
)


SAMPLE = """\
1. Applicant Details
Field Name | Type | Dependency
Applicant Full Name (English) | text | —
2. Beneficiary's eKYC
Field Name | Type | Dependency
Do you want to opt for Aadhaar eKYC? | radio | —
Beneficiary Aadhaar eKYC | beneficiary_aadhaar_ekyc | Visible when YES
"""

FOUR_COL = """\
Service Name: Birth Certificate
1. Applicant Details
Field Name | Type | Mandatory? | Dependency
Applicant Full Name (English) | text | Mandatory | —
Applicant Full Name (Punjabi) | text | Mandatory | —
2. Contact
Field Name | Type | Mandatory? | Dependency
Mobile | phone | Non-mandatory | Visible when Applicant is adult
"""


def test_parse_sample_spec():
    spec = parse_numbered_field_spec(SAMPLE)
    assert spec is not None
    assert len(spec) == 2
    assert spec[0].title == "Applicant Details"
    assert len(spec[0].fields) == 1
    assert spec[1].fields[1].field_type == "beneficiary_aadhaar_ekyc"


def test_parse_four_column_header_and_service_name():
    parsed = parse_field_spec_document(FOUR_COL)
    assert parsed is not None
    assert parsed.service_name == "Birth Certificate"
    assert len(parsed.sections) == 2
    row = parsed.sections[0].fields[0]
    assert row.mandatory == "Mandatory"
    assert row.dependency == "—"
    row2 = parsed.sections[0].fields[1]
    assert row2.name.endswith("(Punjabi)")
    assert row2.mandatory == "Mandatory"
    mob = parsed.sections[1].fields[0]
    assert mob.mandatory == "Non-mandatory"
    assert "Visible when" in mob.dependency


CROSS_FIELD_APPENDIX = """\
10. Contact Details
Field Name | Type | Mandatory?
Mobile | phone | Mandatory
11. Self Declaration
Field Name | Type | Mandatory?
Declaration checkbox | checkbox | Mandatory
Declaration | declaration | Mandatory
Cross-Field Validators (Not a Section)
Validator ID | Type | Error Message | Expression
rule_a | custom | Error A | field_a == 'YES'
rule_b | custom | Error B | field_b < field_c
"""


def test_cross_field_validators_not_section_fields():
    parsed = parse_field_spec_document(CROSS_FIELD_APPENDIX)
    assert parsed is not None
    assert len(parsed.sections) == 2
    assert parsed.sections[1].title == "Self Declaration"
    assert len(parsed.sections[1].fields) == 2
    assert len(parsed.cross_field_validators) == 2
    assert parsed.cross_field_validators[0].validator_id == "rule_a"
    assert "field_a" in parsed.cross_field_validators[0].expression


FIREARMS_DOCX = Path(
    "/Users/yashashvipaliwal/Downloads/"
    "Issuance of Firearms Free Zone License service.docx"
)


OUTLINE = """\
Application Details
Applicant Name
Father Name
Gender
Service Details
Nomenclature
Name of Company/Business
Business Address
Documents
Application Form
Site Plan
"""


def test_titled_outline_without_tables():
    """Untyped heading lists are not builder specs — extract-LLM handles them."""
    parsed = parse_field_spec_document(OUTLINE)
    assert parsed is None


def test_chrome_names_are_detected():
    assert is_chrome_field_name("DD")
    assert is_chrome_field_name("OR")
    assert is_chrome_field_name("MM YYYY")
    assert is_chrome_field_name("Size – 5 x 4.5 (Cm.)")
    assert is_photo_instruction("Size – 5 x 4.5 (Cm.)")
    assert not is_chrome_field_name("Date of Birth")
    assert not is_chrome_field_name("Applicant Name")


def test_photo_size_chrome_becomes_live_capture():
    parsed = spec_from_object(
        {
            "sections": [
                {
                    "title": "BENEFICIARY DETAILS",
                    "fields": [
                        {"name": "Size – 5 x 4.5 (Cm.)", "type": "text"},
                        {"name": "Name of Beneficiary", "type": "text"},
                    ],
                }
            ]
        }
    )
    assert parsed is not None
    names = [(f.name, f.field_type) for f in parsed.sections[0].fields]
    assert ("Beneficiary Photo", "live_capture") in names
    assert ("Name of Beneficiary", "text") in names
    assert all(n != "Size – 5 x 4.5 (Cm.)" for n, _ in names)


def test_source_photo_box_adds_live_capture_if_extract_skipped_it():
    parsed = spec_from_object(
        {
            "sections": [
                {
                    "title": "BENEFICIARY DETAILS",
                    "fields": [["Name of Beneficiary", "text"]],
                }
            ]
        }
    )
    parsed = ensure_live_capture_photos(
        parsed,
        "BENEFICIARY COLOUR PHOTOGRAPH Size – 5 x 4.5 (Cm.) Name of Beneficiary",
    )
    assert parsed is not None
    assert parsed.sections[0].fields[0].field_type == "live_capture"
    assert parsed.sections[0].fields[0].name == "Beneficiary Photo"


def test_citizen_application_outline_is_not_a_spec():
    text = """\
APPLICATION FORM – SURVIVING MEMBER CERTIFICATE
1. e-DistrictRegistration Number :
OR
2. UID (AADHAAR) No :
3. Name of Beneficiary : ___________________________________________
7. Gender : Male Female Other
8. Date of Birth :
DD
MM YYYY
13. Details of continous residence in Delhi
Continuous
3 years
14. Identity Proof of Beneficiary
Aadhaar Card Passport
"""
    assert parse_field_spec_document(text) is None


def test_numbered_outline_without_pipe_rows():
    text = """\
1. Application Details
Applicant Name
Father Name
2. Service Details
1. Nomenclature (Mandatory) : Dropdown
2. Business Address (Mandatory) : Textbox
3. Documents
1. Application Form (Mandatory)
"""
    parsed = parse_field_spec_document(text)
    assert parsed is not None
    assert len(parsed.sections) == 3
    assert parsed.sections[1].fields[0].name == "Nomenclature"
    assert parsed.sections[1].fields[0].field_type == "select"


def test_spec_from_object_accepts_compact_tuples():
    parsed = spec_from_object(
        {
            "sections": [
                {
                    "title": "Personal",
                    "fields": [["Full Name", "text"], ["DOB", "date"]],
                }
            ]
        }
    )
    assert parsed is not None
    assert [f.name for f in parsed.sections[0].fields] == ["Full Name", "DOB"]
    assert parsed.sections[0].fields[1].field_type == "date"


def test_spec_from_object_tuple_keeps_dependency():
    parsed = spec_from_object(
        {
            "sections": [
                {
                    "title": "Pay",
                    "fields": [
                        ["Challan No.", "text", "Visible when Payment Mode is Challan"]
                    ],
                }
            ]
        }
    )
    assert parsed is not None
    assert "Challan" in parsed.sections[0].fields[0].dependency


def test_spec_from_object_drops_chrome_fields():
    parsed = spec_from_object(
        {
            "sections": [
                {
                    "title": "Beneficiary",
                    "fields": [
                        {"name": "Name of Beneficiary", "type": "text"},
                        {"name": "DD", "type": "text"},
                        {"name": "OR", "type": "text"},
                    ],
                }
            ]
        }
    )
    assert parsed is not None
    names = [f.name for f in parsed.sections[0].fields]
    assert names == ["Name of Beneficiary"]


def test_spec_from_object_accepts_aliases():
    parsed = spec_from_object(
        {
            "serviceName": "Firearms",
            "sections": [
                {
                    "title": "Service Details",
                    "fields": [
                        {"label": {"en": "Nomenclature"}, "fieldType": "dropdown"},
                        "Business Address (Mandatory) : Textbox",
                    ],
                },
                {"name": "Documents", "fields": [{"name": "Site Plan", "type": "file"}]},
            ],
        }
    )
    assert parsed is not None
    assert parsed.service_name == "Firearms"
    assert parsed.sections[0].fields[0].name == "Nomenclature"
    assert parsed.sections[1].fields[0].name == "Site Plan"


def test_catalog_table_preserves_section_field_names():
    """Service | Section | Field catalog: 3 sections, not a 4-col Field Name|Type table."""
    if not FIREARMS_DOCX.is_file():
        return
    text = extract_docx_text(FIREARMS_DOCX.read_bytes())
    parsed = parse_field_spec_document(text)
    assert parsed is not None
    titles = [s.title for s in parsed.sections]
    assert titles == ["Application Details", "Service Details", "Documents"]
    assert "Declaration" not in titles
    app_names = [f.name for f in parsed.sections[0].fields]
    assert "Applicant Name" in app_names
    assert "Father Name" in app_names
    service_names = [f.name for f in parsed.sections[1].fields]
    assert "Nomenclature" in service_names
    assert "Name of Company/Business" in service_names
    assert "Nature of business or activity carried out" in service_names
    assert len(service_names) >= 18
    docs = [f.name for f in parsed.sections[2].fields]
    assert any("Application Form" in n for n in docs)
    assert any("checkbox" in n.lower() or n.lower() == "declaration" for n in docs)


def test_parse_user_docx_when_present():
    path = Path(
        "/Users/yashashvipaliwal/Downloads/"
        "service_form_json_field_dependencies_tables_only.docx"
    )
    if not path.is_file():
        return
    text = extract_docx_text(path.read_bytes())
    spec = parse_numbered_field_spec(text)
    assert spec is not None
    assert len(spec) == 11
    assert sum(len(s.fields) for s in spec) >= 50


def test_union_field_specs_keeps_document_and_appends_extras():
    document = spec_from_object(
        {
            "serviceName": "Affidavit",
            "sections": [
                {
                    "title": "Service Details",
                    "fields": [["Service Type", "select", ""]],
                },
                {
                    "title": "Affidavit Details",
                    "fields": [["Deponent Name", "text", ""]],
                },
            ],
        }
    )
    extras = spec_from_object(
        {
            "sections": [
                {
                    "title": "Beneficiary's eKYC",
                    "fields": [["Do you want eKYC?", "radio", ""]],
                },
                {
                    "title": "Affidavit Details",
                    "fields": [["Deponent Name", "text", ""], ["Place", "text", ""]],
                },
            ]
        }
    )
    merged = union_field_specs(document, extras)
    assert [s.title for s in merged.sections] == [
        "Service Details",
        "Affidavit Details",
        "Beneficiary's eKYC",
    ]
    affidavit = merged.sections[1]
    assert [f.name for f in affidavit.fields] == ["Deponent Name", "Place"]