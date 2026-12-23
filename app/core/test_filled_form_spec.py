from app.core.doc_spec_parser import SpecField, SpecSection, parse_field_spec_document, spec_from_object
from app.core.filled_form_spec import (
    looks_like_filled_form_layout,
    normalize_filled_form_spec,
    parse_filled_form_document,
)
from app.core.spec_skeleton import build_spec_skeleton
from app.kb.identity import resolve_identity

_KB = [
    {
        "key": "std.gender",
        "kind": "template",
        "title": "Gender",
        "body": "",
        "appliesTo": {"modes": [], "fieldTypes": [], "keywords": ["gender"]},
        "payload": {"id": "gender", "type": "select"},
    },
    {
        "key": "geo.state",
        "kind": "template",
        "title": "State",
        "body": "",
        "appliesTo": {"modes": [], "fieldTypes": [], "keywords": ["state"]},
        "payload": {"id": "state", "type": "select"},
    },
]

FILLED_SAMPLE = """
Applicant's Details
Applicant Name: Sanjay Kumar
Gender: Male
Marital Status: Married
Mobile Number: 9876543210
Date of Birth: 12/05/1990
State: Punjab
District: Amritsar
Tehsil: Amritsar
Village: Beas
"""

LLM_MISTYPED = {
    "sections": [
        {
            "title": "Applicant's Details",
            "fields": [
                {"name": "Gender", "type": "Male"},
                {"name": "State", "type": "Punjab"},
                {"name": "District", "type": "Amritsar"},
                {"name": "Applicant Name", "type": "text"},
            ],
        }
    ]
}


def test_looks_like_filled_form():
    assert looks_like_filled_form_layout(FILLED_SAMPLE)


def test_parse_filled_form_document_types_from_labels():
    parsed = parse_filled_form_document(FILLED_SAMPLE)
    assert parsed is not None
    fields = {f.name: f.field_type for f in parsed.sections[0].fields}
    assert fields["Gender"] == "select"
    assert fields["State"] == "select"
    assert fields["Mobile Number"] == "phone"
    assert fields["Date of Birth"] == "date"


def test_parse_field_spec_document_filled_path():
    parsed = parse_field_spec_document(FILLED_SAMPLE)
    assert parsed is not None
    by_name = {f.name: f.field_type for f in parsed.sections[0].fields}
    assert by_name["Gender"] == "select"
    assert by_name["State"] == "select"


def test_normalize_llm_value_as_type():
    parsed = spec_from_object(LLM_MISTYPED)
    assert parsed is not None
    by_name = {f.name: f.field_type for f in parsed.sections[0].fields}
    assert by_name["Gender"] == "select"
    assert by_name["State"] == "select"
    assert by_name["District"] == "select"


def test_normalize_dob_live_capture_to_date():
    parsed = spec_from_object(
        {
            "sections": [
                {
                    "title": "Details",
                    "fields": [
                        {
                            "name": "Date of Birth (dd/mm/yyyy)",
                            "type": "live_capture",
                        }
                    ],
                }
            ]
        }
    )
    from app.core.filled_form_spec import normalize_filled_form_spec

    out = normalize_filled_form_spec(parsed)
    assert out is not None
    assert out.sections[0].fields[0].field_type == "date"


def test_skeleton_pins_gender_with_kb():
    parsed = parse_filled_form_document(FILLED_SAMPLE)
    assert parsed is not None
    form, _, _ = build_spec_skeleton(
        parsed.sections,
        identity=lambda label, ftype: resolve_identity(_KB, label, ftype),
    )
    by_id = {f["id"]: f for sec in form["sections"] for f in sec["fields"]}
    assert by_id["gender"]["type"] == "select"
    assert by_id["state"]["type"] == "select"