import json

from app.core.add_calculated_age import try_apply_add_calculated_age_field

_USER_FORM = {
    "sections": [
        {
            "id": "new_section",
            "title": {"en": "New", "pa": ""},
            "fields": [
                {"id": "date_field_1", "type": "date", "format": "DD/MM/YYYY"},
                {"id": "date_field_2", "type": "date", "format": "DD/MM/YYYY"},
                {"id": "date_field_3", "type": "date", "format": "DD/MM/YYYY"},
                {
                    "id": "date_difference_field",
                    "type": "date_difference",
                    "sourceField": "date_field_1",
                    "endDateField": "date_field_2",
                },
            ],
        }
    ]
}

_USER_PROMPT = (
    "take calculate feild component and use the calculate age function for "
    "the date_feild_3"
)


def test_user_prompt_adds_calculated_age_after_date_field_3():
    out = try_apply_add_calculated_age_field(_USER_FORM, _USER_PROMPT)
    assert out is not None
    updated, warnings = out
    fields = updated["sections"][0]["fields"]
    ids = [f["id"] for f in fields]
    assert "date_field_3_age" in ids
    idx = ids.index("date_field_3_age")
    assert ids[idx - 1] == "date_field_3"
    age = fields[idx]
    assert age["type"] == "calculated"
    assert age["formula"] == "calculateAge(date_field_3)"
    assert age.get("readonly") is True
    assert any("calculateAge" in w for w in warnings)


def test_does_not_duplicate_existing_formula():
    form = json.loads(json.dumps(_USER_FORM))
    form["sections"][0]["fields"].append(
        {
            "id": "date_field_3_age",
            "type": "calculated",
            "formula": "calculateAge(date_field_3)",
            "readonly": True,
            "label": {"en": "Age"},
        }
    )
    assert try_apply_add_calculated_age_field(form, _USER_PROMPT) is None