"""Document enrich coercion — DOB, gender, geo dropdowns."""

from app.kb.form_coercion import (
    coerce_document_form_fields,
    try_apply_dob_live_capture_edit,
)


def _applicant_section_fields():
    return [
        {"id": "gender", "type": "text", "label": {"en": "Gender"}},
        {"id": "beneficiary_photo", "type": "live_capture", "label": {"en": "Date of birth"}},
        {"id": "state", "type": "text", "label": {"en": "State"}},
        {"id": "district", "type": "text", "label": {"en": "District"}},
        {"id": "tehsil", "type": "text", "label": {"en": "Tehsil"}},
        {"id": "region", "type": "text", "label": {"en": "Region"}},
        {"id": "village", "type": "text", "label": {"en": "Village"}},
    ]


def test_coercion_fixes_gender_state_and_dob():
    form = {
        "sections": [
            {
                "id": "applicant_s_details",
                "title": {"en": "Applicant's Details"},
                "fields": _applicant_section_fields(),
            }
        ]
    }
    fixed, warnings = coerce_document_form_fields(form)
    fields = {f["id"]: f for f in fixed["sections"][0]["fields"]}
    assert fields["gender"]["type"] == "select"
    assert fields["state"]["type"] == "select"
    assert fields["district"]["type"] == "select"
    assert "date_of_birth" in fields
    assert fields["date_of_birth"]["type"] == "date"
    assert "beneficiary_photo" not in fields
    assert fields["region"]["type"] == "radio"
    assert any("date_of_birth" in w for w in warnings)


def test_dob_live_capture_with_format_hint_becomes_date():
    form = {
        "sections": [
            {
                "id": "beneficiary_details",
                "fields": [
                    {
                        "id": "beneficiary_photo",
                        "type": "live_capture",
                        "label": {
                            "en": "Date of Birth (dd/mm/yyyy)",
                            "pa": "ਜਨਮ ਦੀ ਤਾਰੀਖ (dd/mm/yyyy)",
                        },
                        "allowedTypes": ["pdf", "jpg", "jpeg", "png"],
                    }
                ],
            }
        ]
    }
    fixed, _ = coerce_document_form_fields(form)
    fields = {f["id"]: f for f in fixed["sections"][0]["fields"]}
    assert "date_of_birth" in fields
    assert fields["date_of_birth"]["type"] == "date"
    assert fields["date_of_birth"]["format"] == "DD/MM/YYYY"
    assert "allowedTypes" not in fields["date_of_birth"]
    assert "beneficiary_photo" not in fields


def test_edit_prompt_converts_dob_live_capture_and_rewrites_age():
    form = {
        "sections": [
            {
                "id": "child_details",
                "fields": [
                    {
                        "id": "beneficiary_photo",
                        "type": "live_capture",
                        "label": {"en": "Date of Birth", "pa": "ਜਨਮ ਮਿਤੀ"},
                        "allowedTypes": ["jpg"],
                        "format": "DD/MM/YYYY",
                    },
                    {
                        "id": "age",
                        "type": "calculated",
                        "label": {"en": "Age"},
                        "formula": "calculateAge(beneficiary_photo)",
                    },
                    {
                        "id": "registration_date",
                        "type": "date",
                        "label": {"en": "Registration Date"},
                        "validators": [
                            {
                                "type": "dateEqualOrAfterField",
                                "field": "beneficiary_photo",
                            }
                        ],
                    },
                ],
            }
        ]
    }
    prompt = (
        'Take the date of birth in the "Date" format instead of benificiary live pic'
    )
    out = try_apply_dob_live_capture_edit(form, prompt)
    assert out is not None
    updated, notes = out
    fields = {f["id"]: f for f in updated["sections"][0]["fields"]}
    assert "beneficiary_photo" not in fields
    assert fields["date_of_birth"]["type"] == "date"
    assert "allowedTypes" not in fields["date_of_birth"]
    assert fields["age"]["formula"] == "calculateAge(date_of_birth)"
    assert fields["registration_date"]["validators"][0]["field"] == "date_of_birth"
    assert any("date_of_birth" in w for w in notes)


def test_skeleton_wins_over_full_form_enrich():
    skeleton = {
        "sections": [
            {
                "id": "s1",
                "fields": [{"id": "gender", "type": "select", "label": {"en": "Gender"}}],
            }
        ]
    }
    enriched = {
        "sections": [
            {
                "id": "s1",
                "fields": [{"id": "gender", "type": "text", "label": {"en": "Gender"}}],
            }
        ]
    }
    from app.core.enrich_patch import materialize_enrich_output

    import json

    raw = json.dumps(enriched)
    out, err = materialize_enrich_output(raw, skeleton)
    assert not err
    assert out["sections"][0]["fields"][0]["type"] == "select"