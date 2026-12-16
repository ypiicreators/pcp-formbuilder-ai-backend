"""Document enrich coercion — DOB, gender, geo dropdowns."""

from app.kb.form_coercion import coerce_document_form_fields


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