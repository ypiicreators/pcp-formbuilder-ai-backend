"""Edit Assist must not rebind KB onto an imported form."""

import json

from app.orchestration.edit_flow import _parse_apply_validate

DISTRICT_API = {
    "key": "geo.district_api",
    "kind": "api_endpoint",
    "title": "District",
    "body": "",
    "appliesTo": {"keywords": ["district"], "fieldTypes": ["select"], "modes": []},
    "payload": {
        "url": "api/um/GeoUnit/GetGeoUnitDList",
        "method": "POST",
        "payload": {"parentId": "{state}"},
    },
}

PIN_TEMPLATE = {
    "key": "std.pincode",
    "kind": "template",
    "title": "PIN",
    "body": "",
    "appliesTo": {"keywords": ["pin", "pincode"], "fieldTypes": ["pincode"], "modes": []},
    "payload": {"type": "pincode", "validators": [{"type": "regex", "pattern": "^[1-9][0-9]{5}$"}]},
}


def _form():
    return {
        "sections": [
            {
                "id": "sec1",
                "title": {"en": "Applicant"},
                "fields": [
                    {
                        "id": "state",
                        "type": "select",
                        "label": {"en": "State"},
                        "options": [{"value": 1, "label": {"en": "Punjab"}}],
                    },
                    {
                        "id": "district",
                        "type": "select",
                        "label": {"en": "District"},
                        "options": [{"value": 1, "label": {"en": "A"}}],
                    },
                    {
                        "id": "tehsil",
                        "type": "select",
                        "label": {"en": "Tehsil"},
                        "required": True,
                        "options": [{"value": 1, "label": {"en": "T"}}],
                    },
                    {
                        "id": "pin_code",
                        "type": "pincode",
                        "label": {"en": "PIN"},
                    },
                ],
            }
        ]
    }


def test_optional_edit_does_not_strip_unrelated_required_false_keys():
    form = {
        "sections": [
            {
                "id": "reg",
                "title": {"en": "Reg"},
                "fields": [
                    {
                        "id": "dsn_no",
                        "type": "text",
                        "label": {"en": "License Number"},
                        "required": True,
                    },
                    {
                        "id": "email_id",
                        "type": "email",
                        "label": {"en": "Email ID"},
                        "required": False,
                    },
                    {
                        "id": "UIN",
                        "type": "text",
                        "label": {"en": "UIN"},
                        "required": False,
                        "hidden": True,
                    },
                ],
            }
        ]
    }
    raw = json.dumps(
        [
            {"op": "unsetProp", "fieldId": "dsn_no", "property": "required"},
            {"op": "unsetProp", "fieldId": "email_id", "property": "required"},
            {"op": "setProp", "fieldId": "UIN", "property": "required", "value": False},
        ]
    )
    outcome = _parse_apply_validate(form, raw, user_text="make licence number optional")
    assert outcome.ok, outcome.errors
    fields = {f["id"]: f for f in outcome.updated["sections"][0]["fields"]}
    assert "required" not in fields["dsn_no"]
    assert fields["email_id"].get("required") is False
    assert fields["UIN"].get("required") is False


def test_declaration_and_ekyc_mandatory_keeps_other_required_false_keys():
    form = {
        "sections": [
            {
                "id": "reg",
                "title": {"en": "Reg"},
                "fields": [
                    {
                        "id": "beneficiary_aadhaar_ekyc",
                        "type": "beneficiary_aadhaar_ekyc",
                        "label": {"en": "Applicant's Aadhaar eKYC"},
                    },
                    {
                        "id": "checkbox_declaration",
                        "type": "checkbox",
                        "label": {"en": "I hereby declare that the details given above are true."},
                    },
                    {
                        "id": "email_id",
                        "type": "email",
                        "label": {"en": "Email ID"},
                        "required": False,
                    },
                    {
                        "id": "UIN",
                        "type": "text",
                        "label": {"en": "UIN"},
                        "required": False,
                        "hidden": True,
                    },
                ],
            }
        ]
    }
    raw = json.dumps(
        [
            {
                "op": "setProp",
                "fieldId": "checkbox_declaration",
                "property": "required",
                "value": True,
            },
            {
                "op": "setProp",
                "fieldId": "beneficiary_aadhaar_ekyc",
                "property": "required",
                "value": True,
            },
            {"op": "unsetProp", "fieldId": "email_id", "property": "required"},
            {"op": "unsetProp", "fieldId": "UIN", "property": "required"},
        ]
    )
    outcome = _parse_apply_validate(
        form,
        raw,
        user_text=(
            "In this JSON kindly make checkbox_declaration field mandatory "
            "and also field for e-kyc field also mandatory"
        ),
    )
    assert outcome.ok, outcome.errors
    fields = {f["id"]: f for f in outcome.updated["sections"][0]["fields"]}
    assert fields["checkbox_declaration"].get("required") is True
    assert fields["beneficiary_aadhaar_ekyc"].get("required") is True
    assert fields["email_id"].get("required") is False
    assert fields["UIN"].get("required") is False


def test_named_field_edit_does_not_require_declaration_or_ekyc():
    form = {
        "sections": [
            {
                "id": "reg",
                "title": {"en": "Reg"},
                "fields": [
                    {
                        "id": "dsn_no",
                        "type": "text",
                        "label": {"en": "License Number"},
                        "required": True,
                    },
                    {
                        "id": "beneficiary_aadhaar_ekyc",
                        "type": "beneficiary_aadhaar_ekyc",
                        "label": {"en": "Applicant's Aadhaar eKYC"},
                    },
                    {
                        "id": "checkbox_declaration",
                        "type": "checkbox",
                        "label": {
                            "en": "I hereby declare that the details given above are true."
                        },
                    },
                ],
            }
        ]
    }
    raw = json.dumps(
        [
            {"op": "unsetProp", "fieldId": "dsn_no", "property": "required"},
            {
                "op": "setProp",
                "fieldId": "beneficiary_aadhaar_ekyc",
                "property": "required",
                "value": True,
            },
            {
                "op": "setProp",
                "fieldId": "checkbox_declaration",
                "property": "required",
                "value": True,
            },
        ]
    )
    outcome = _parse_apply_validate(
        form, raw, user_text="make licence number non-mandatory"
    )
    assert outcome.ok, outcome.errors
    fields = {f["id"]: f for f in outcome.updated["sections"][0]["fields"]}
    assert "required" not in fields["dsn_no"]
    assert "required" not in fields["beneficiary_aadhaar_ekyc"]
    assert "required" not in fields["checkbox_declaration"]


def test_preexisting_invalid_column_type_does_not_block_unrelated_edit():
    form = {
        "sections": [
            {
                "id": "reg",
                "title": {"en": "Reg"},
                "fields": [
                    {
                        "id": "dsn_no",
                        "type": "text",
                        "label": {"en": "License Number"},
                        "required": True,
                    }
                ],
            },
            {
                "id": "weapon",
                "title": {"en": "Weapon"},
                "fields": [
                    {
                        "id": "heir_details",
                        "type": "table",
                        "label": {"en": "Heir"},
                        "columns": [
                            {
                                "id": "heir_address",
                                "type": "textarea",
                                "label": {"en": "Heir's Address"},
                                "required": True,
                            }
                        ],
                    }
                ],
            },
        ]
    }
    raw = json.dumps(
        [{"op": "unsetProp", "fieldId": "dsn_no", "property": "required"}]
    )
    outcome = _parse_apply_validate(form, raw, user_text="make licence number optional")
    assert outcome.ok, outcome.errors
    assert "required" not in outcome.updated["sections"][0]["fields"][0]
    addr = outcome.updated["sections"][1]["fields"][0]["columns"][0]
    assert addr["type"] == "textarea"


def test_property_edit_does_not_bind_kb_on_other_fields():
    raw = json.dumps(
        [{"op": "setProp", "fieldId": "tehsil", "property": "required", "value": False}]
    )
    imported = _form()
    district_before = json.dumps(imported["sections"][0]["fields"][1])
    pin_before = json.dumps(imported["sections"][0]["fields"][3])

    outcome = _parse_apply_validate(
        imported,
        raw,
        kb_snapshot=[DISTRICT_API, PIN_TEMPLATE],
        user_text="make this field non mandatory [refs: tehsil]",
        target_field_ids=["tehsil"],
    )
    assert outcome.ok
    fields = outcome.updated["sections"][0]["fields"]
    assert fields[2]["required"] is False
    assert json.dumps(fields[1]) == district_before
    assert json.dumps(fields[3]) == pin_before
    assert fields[1].get("datasource") is None
    assert "kbKey" not in fields[3]


def test_property_edit_does_not_rebind_the_target_field():
    raw = json.dumps(
        [{"op": "setProp", "fieldId": "tehsil", "property": "required", "value": False}]
    )
    outcome = _parse_apply_validate(
        _form(),
        raw,
        kb_snapshot=[DISTRICT_API],
        user_text="make tehsil optional",
        target_field_ids=["tehsil"],
    )
    assert outcome.ok
    tehsil = outcome.updated["sections"][0]["fields"][2]
    assert tehsil["required"] is False
    assert tehsil.get("datasource") is None
    assert "options" in tehsil


def test_add_field_binds_kb_only_on_the_new_field():
    raw = json.dumps(
        [
            {
                "op": "addField",
                "sectionId": "sec1",
                "value": {
                    "id": "other_district",
                    "type": "select",
                    "label": {"en": "Other District"},
                },
            }
        ]
    )
    imported = _form()
    district_before = json.dumps(imported["sections"][0]["fields"][1])

    outcome = _parse_apply_validate(
        imported,
        raw,
        kb_snapshot=[DISTRICT_API],
        user_text="add another district dropdown",
    )
    assert outcome.ok
    fields = {f["id"]: f for f in outcome.updated["sections"][0]["fields"]}
    assert json.dumps(fields["district"]) == district_before
    assert fields["other_district"].get("datasource") is not None
    assert fields["other_district"].get("kbKey") == "geo.district_api"


def test_llm_datasource_ops_on_other_fields_are_reverted():
    """Imported geo fields must not be restamped when editing api_trigger."""
    raw = json.dumps(
        [
            {
                "op": "setProp",
                "fieldId": "api_trigger_bd2826fc",
                "property": "api_config",
                "value": {
                    "endpoint": "https://example.test/api",
                    "lock_filled_fields_conditional": "a,b,c",
                },
            },
            {
                "op": "setProp",
                "fieldId": "district",
                "property": "datasource",
                "value": {"url": "api/um/GeoUnit/GetGeoUnitDList"},
            },
        ]
    )
    imported = _form()
    imported["sections"][0]["fields"].append(
        {
            "id": "api_trigger_bd2826fc",
            "type": "api_trigger",
            "label": {"en": "API Trigger"},
                "api_config": {
                    "endpoint": "https://example.test/api",
                    "lock_filled_fields": True,
                },
        }
    )
    district_before = json.dumps(imported["sections"][0]["fields"][1])

    outcome = _parse_apply_validate(
        imported,
        raw,
        kb_snapshot=[DISTRICT_API],
        user_text=(
            "for api trigger, uncheck disable all fields after successful filling "
            "and check disable specific field"
        ),
        keep_field_ids={"api_trigger_bd2826fc"},
    )
    assert outcome.ok
    fields = {f["id"]: f for f in outcome.updated["sections"][0]["fields"]}
    assert json.dumps(fields["district"]) == district_before
    cfg = fields["api_trigger_bd2826fc"].get("api_config") or {}
    assert cfg.get("lock_filled_fields_conditional") == "a,b,c"


def test_target_chips_drop_ops_on_other_fields():
    raw = json.dumps(
        [
            {"op": "setProp", "fieldId": "tehsil", "property": "required", "value": False},
            {"op": "setProp", "fieldId": "district", "property": "required", "value": False},
        ]
    )
    outcome = _parse_apply_validate(
        _form(),
        raw,
        kb_snapshot=[],
        user_text="make tehsil optional",
        target_field_ids=["tehsil"],
    )
    assert outcome.ok
    fields = {f["id"]: f for f in outcome.updated["sections"][0]["fields"]}
    assert fields["tehsil"]["required"] is False
    assert fields["district"].get("required") is not False
