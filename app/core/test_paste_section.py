from app.core.paste_section import (
    extract_custom_object_mapping,
    extract_lock_field_ids,
    extract_pasted_section,
    try_apply_pasted_section_update,
)


def _form() -> dict:
    return {
        "sections": [
            {
                "id": "registration",
                "title": {"en": "Registration"},
                "fields": [
                    {
                        "id": "fetch",
                        "type": "api_trigger",
                        "api_config": {
                            "endpoint": "api/x",
                            "auto_fill_mapping": {
                                "CustomObject.formvalues.aadhaar_number": "aadhaar_number",
                            },
                            "lock_filled_fields_conditional": "aadhaar_number",
                        },
                    }
                ],
            },
            {
                "id": "other_particulars_applicant",
                "title": {"en": "Other Particulars of Applicant"},
                "fields": [
                    {
                        "id": "whether_convicted",
                        "type": "radio",
                        "label": {"en": "Old convicted"},
                        "options": [{"value": "YES", "label": {"en": "Yes"}}],
                    }
                ],
            },
            {
                "id": "documents",
                "title": {"en": "Documents"},
                "fields": [
                    {"id": "id_proof", "type": "file", "label": {"en": "ID"}},
                ],
            },
        ]
    }


_NEW_SECTION = {
    "id": "other_particulars_applicant",
    "title": {
        "en": "Other Particulars of Applicant",
        "pa": "ਬਿਨੈਕਾਰ ਦੇ ਹੋਰ ਵੇਰਵੇ",
    },
    "fields": [
        {
            "id": "whether_convicted",
            "type": "radio",
            "label": {"en": "Whether the applicant has been convicted?"},
            "required": True,
            "visibleWhen": {
                "operator": "AND",
                "conditions": [
                    {
                        "field": "category_of_licensee",
                        "operator": "not_equals",
                        "value": "1495",
                    }
                ],
            },
            "options": [
                {"value": "YES", "label": {"en": "Yes"}},
                {"value": "NO", "label": {"en": "No"}},
            ],
        },
        {
            "id": "retainers_training_details",
            "type": "textarea",
            "label": {"en": "Retainers training"},
            "required": True,
        },
    ],
}


def test_extract_pasted_section_from_prompt():
    prompt = (
        "In this JSON Please update the full other_particulars_applicant Section "
        "Below is the Updated Section "
        + __import__("json").dumps(_NEW_SECTION)
    )
    sec = extract_pasted_section(prompt)
    assert sec is not None
    assert sec["id"] == "other_particulars_applicant"
    assert len(sec["fields"]) == 2


def test_replace_section_keeps_neighbors_and_merges_api():
    prompt = (
        "update the full other_particulars_applicant Section\n"
        + __import__("json").dumps(_NEW_SECTION)
        + """
and also add the below values in the Custom Object
"CustomObject.formvalues.company_name": "company_name",
"CustomObject.formvalues.retainers_training_details": "retainers_training_details"

and also add the below valued in the lock_filled_fields_conditional part
company_name, retainers_training_details
"""
    )
    out = try_apply_pasted_section_update(_form(), prompt)
    assert out is not None
    updated, warnings = out
    ids = [s["id"] for s in updated["sections"]]
    assert ids == ["registration", "other_particulars_applicant", "documents"]
    fields = updated["sections"][1]["fields"]
    assert [f["id"] for f in fields] == [
        "whether_convicted",
        "retainers_training_details",
    ]
    assert fields[0]["label"]["en"] == "Whether the applicant has been convicted?"
    assert fields[0]["visibleWhen"]["operator"] == "AND"
    cfg = updated["sections"][0]["fields"][0]["api_config"]
    assert cfg["auto_fill_mapping"]["CustomObject.formvalues.company_name"] == "company_name"
    assert cfg["auto_fill_mapping"]["CustomObject.formvalues.aadhaar_number"] == "aadhaar_number"
    lock = cfg["lock_filled_fields_conditional"]
    assert "aadhaar_number" in lock
    assert "company_name" in lock
    assert "retainers_training_details" in lock
    assert any("Replaced section" in w for w in warnings)


def test_lock_and_mapping_extractors():
    text = """
"CustomObject.formvalues.company_pan": "company_pan"
lock_filled_fields_conditional part
company_name, company_pan, company_cin
"""
    mapping = extract_custom_object_mapping(text)
    assert mapping["CustomObject.formvalues.company_pan"] == "company_pan"
    assert extract_lock_field_ids(text) == [
        "company_name",
        "company_pan",
        "company_cin",
    ]


def test_no_section_json_is_not_this_path():
    assert try_apply_pasted_section_update(_form(), "make whether_convicted required") is None


def test_pasted_section_fills_missing_placeholders_keeps_existing():
    section = {
        "id": "other_particulars_applicant",
        "title": {"en": "Other"},
        "fields": [
            {
                "id": "whether_convicted",
                "type": "radio",
                "label": {"en": "Whether convicted?"},
                "options": [
                    {"value": "YES", "label": {"en": "Yes"}},
                    {"value": "NO", "label": {"en": "No"}},
                ],
            },
            {
                "id": "retainers_training_details",
                "type": "textarea",
                "label": {"en": "Retainers training"},
                "placeholder": {"en": "Describe training", "pa": ""},
            },
        ],
    }
    prompt = "update the full other_particulars_applicant Section " + __import__("json").dumps(
        section
    )
    out = try_apply_pasted_section_update(_form(), prompt)
    assert out is not None
    updated, _ = out
    fields = updated["sections"][1]["fields"]
    assert fields[0]["placeholder"]["en"] == "Select Whether convicted?"
    assert fields[1]["placeholder"]["en"] == "Describe training"
