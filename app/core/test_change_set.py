"""Unit tests for section-level change-set ops and hallucinated-op errors."""

from app.core.change_set import (
    apply_change_set,
    build_diff,
    coerce_form_static_option_values,
    list_changed_ids,
    parse_change_set,
)


def _form() -> dict:
    return {
        "sections": [
            {
                "id": "property_search",
                "title": {"en": "Search Property"},
                "fields": [
                    {
                        "id": "search_method",
                        "type": "radio",
                        "label": {"en": "Search Property By"},
                        "options": [
                            {"value": "PROPERTY_ID", "label": {"en": "Id"}},
                            {"value": "SCHEME_NAME", "label": {"en": "Scheme"}},
                        ],
                    }
                ],
            },
            {
                "id": "property_detail",
                "title": {"en": "Property Detail"},
                "fields": [
                    {
                        "id": "scheme_name",
                        "type": "text",
                        "label": {"en": "Scheme Name"},
                    }
                ],
            },
        ]
    }


def test_set_section_prop_visible_when():
    parsed = parse_change_set([
        {
            "op": "setSectionProp",
            "sectionId": "property_detail",
            "property": "visibleWhen",
            "value": {"search_method": ["PROPERTY_ID", "SCHEME_NAME"]},
        }
    ])
    assert parsed.ok, parsed.errors
    applied = apply_change_set(_form(), parsed.ops)
    assert applied.ok, applied.errors
    section = applied.form["sections"][1]
    assert section["visibleWhen"] == {
        "search_method": ["PROPERTY_ID", "SCHEME_NAME"]
    }
    assert section["fields"][0]["id"] == "scheme_name"


def test_unset_section_prop():
    form = _form()
    form["sections"][1]["visibleWhen"] = {"search_method": ["PROPERTY_ID"]}
    parsed = parse_change_set([
        {
            "op": "unsetSectionProp",
            "sectionId": "property_detail",
            "property": "visibleWhen",
        }
    ])
    assert parsed.ok, parsed.errors
    applied = apply_change_set(form, parsed.ops)
    assert applied.ok, applied.errors
    assert "visibleWhen" not in applied.form["sections"][1]


def test_set_prop_merges_partial_api_config():
    form = {
        "sections": [
            {
                "id": "s1",
                "title": {"en": "S"},
                "fields": [
                    {
                        "id": "fetch",
                        "type": "api_trigger",
                        "api_config": {
                            "endpoint": "api/x",
                            "auto_fill_mapping": {"a": "field_a", "b": "field_b"},
                            "lock_filled_fields": True,
                        },
                    }
                ],
            }
        ]
    }
    parsed = parse_change_set([
        {
            "op": "setProp",
            "fieldId": "fetch",
            "property": "api_config",
            "value": {
                "lock_filled_fields": False,
                "lock_filled_fields_conditional": "field_a,field_b",
            },
        }
    ])
    assert parsed.ok, parsed.errors
    applied = apply_change_set(form, parsed.ops)
    assert applied.ok, applied.errors
    cfg = applied.form["sections"][0]["fields"][0]["api_config"]
    assert cfg["endpoint"] == "api/x"
    assert cfg["auto_fill_mapping"] == {"a": "field_a", "b": "field_b"}
    assert "lock_filled_fields" not in cfg
    assert cfg["lock_filled_fields_conditional"] == "field_a,field_b"


def test_set_column_prop_merges_payload_mapping_apiparams():
    form = {
        "sections": [
            {
                "id": "s1",
                "title": {"en": "S"},
                "fields": [
                    {
                        "id": "stamp_details",
                        "type": "table",
                        "columns": [
                            {
                                "id": "Verify_Stamp_trigger",
                                "type": "_api_trigger",
                                "api_config": {
                                    "endpoint": "api/x",
                                    "payload_mapping": {
                                        "OrgId": 1,
                                        "ApiParams": {"service_id": 270},
                                    },
                                },
                            }
                        ],
                    }
                ],
            }
        ]
    }
    parsed = parse_change_set(
        [
            {
                "op": "setColumnProp",
                "tableId": "stamp_details",
                "fieldId": "Verify_Stamp_trigger",
                "property": "api_config",
                "value": {
                    "payload_mapping": {"ApiParams": {"Fees": "Denomination "}},
                },
            }
        ]
    )
    assert parsed.ok, parsed.errors
    applied = apply_change_set(form, parsed.ops)
    assert applied.ok, applied.errors
    mapping = applied.form["sections"][0]["fields"][0]["columns"][0]["api_config"][
        "payload_mapping"
    ]
    assert mapping["OrgId"] == 1
    assert mapping["ApiParams"]["service_id"] == 270
    assert mapping["ApiParams"]["Fees"] == "Denomination "


def test_auto_fill_mapping_appends_conditional_lock_ids():
    form = {
        "sections": [
            {
                "id": "s1",
                "title": {"en": "S"},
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
            }
        ]
    }
    parsed = parse_change_set([
        {
            "op": "setProp",
            "fieldId": "fetch",
            "property": "api_config",
            "value": {
                "auto_fill_mapping": {
                    "CustomObject.formvalues.company_name": "company_name",
                    "CustomObject.formvalues.company_pan": "company_pan",
                },
            },
        }
    ])
    assert parsed.ok, parsed.errors
    applied = apply_change_set(form, parsed.ops)
    assert applied.ok, applied.errors
    cfg = applied.form["sections"][0]["fields"][0]["api_config"]
    assert cfg["auto_fill_mapping"]["CustomObject.formvalues.company_name"] == "company_name"
    assert cfg["lock_filled_fields_conditional"] == (
        "aadhaar_number,company_name,company_pan"
    )


def test_explicit_lock_patch_keeps_existing_ids():
    form = {
        "sections": [
            {
                "id": "s1",
                "title": {"en": "S"},
                "fields": [
                    {
                        "id": "fetch",
                        "type": "api_trigger",
                        "api_config": {
                            "endpoint": "api/x",
                            "auto_fill_mapping": {
                                "CustomObject.formvalues.aadhaar_number": "aadhaar_number",
                            },
                            "lock_filled_fields_conditional": (
                                "aadhaar_number,previous_license_validity"
                            ),
                        },
                    }
                ],
            }
        ]
    }
    parsed = parse_change_set([
        {
            "op": "setProp",
            "fieldId": "fetch",
            "property": "api_config",
            "value": {
                "auto_fill_mapping": {
                    "CustomObject.formvalues.company_name": "company_name",
                },
                "lock_filled_fields_conditional": "company_name,company_pan",
            },
        }
    ])
    assert parsed.ok, parsed.errors
    applied = apply_change_set(form, parsed.ops)
    assert applied.ok, applied.errors
    lock = applied.form["sections"][0]["fields"][0]["api_config"][
        "lock_filled_fields_conditional"
    ]
    assert lock == (
        "aadhaar_number,previous_license_validity,company_name,company_pan"
    )


def test_unknown_update_column_has_hint():
    parsed = parse_change_set([
        {"op": "addColumn", "value": {"id": "x", "type": "text"}},
        {"op": "updateColumn", "fieldId": "scheme_name"},
    ])
    assert not parsed.ok
    assert any("addColumn requires 'tableId'" in e for e in parsed.errors)
    assert any("unknown op 'updateColumn'" in e and "setColumnProp" in e
               for e in parsed.errors)


def test_section_visible_when_shows_in_diff():
    original = _form()
    parsed = parse_change_set([
        {
            "op": "setSectionProp",
            "sectionId": "property_detail",
            "property": "visibleWhen",
            "value": {"search_method": ["PROPERTY_ID", "SCHEME_NAME"]},
        }
    ])
    applied = apply_change_set(original, parsed.ops)
    changed = list_changed_ids(original, applied.form)
    assert "property_detail" in changed
    diffs = build_diff(original, applied.form, changed)
    by_id = {d.field_id: d for d in diffs}
    assert by_id["property_detail"].after["visibleWhen"] == {
        "search_method": ["PROPERTY_ID", "SCHEME_NAME"]
    }
    assert "fields" not in (by_id["property_detail"].after or {})


def test_move_field_after_anchor():
    form = {
        "sections": [
            {
                "id": "service_details",
                "title": {"en": "Service Details"},
                "fields": [
                    {"id": "region", "type": "select", "label": {"en": "Region"}},
                    {"id": "business_address", "type": "text", "label": {"en": "Business Address"}},
                    {"id": "village", "type": "select", "label": {"en": "Village"}},
                ],
            }
        ]
    }
    parsed = parse_change_set([
        {"op": "moveField", "fieldId": "village", "afterFieldId": "region"},
    ])
    assert parsed.ok, parsed.errors
    applied = apply_change_set(form, parsed.ops)
    assert applied.ok, applied.errors
    ids = [f["id"] for f in applied.form["sections"][0]["fields"]]
    assert ids == ["region", "village", "business_address"]
    changed = list_changed_ids(form, applied.form)
    assert "village" in changed


def test_move_field_into_new_section():
    form = {
        "sections": [
            {
                "id": "documents",
                "title": {"en": "Documents"},
                "fields": [
                    {"id": "application_form", "type": "file", "label": {"en": "Application Form"}},
                    {"id": "declaration", "type": "checkbox", "label": {"en": "Declaration"}},
                ],
            }
        ]
    }
    parsed = parse_change_set([
        {
            "op": "addSection",
            "sectionId": "declaration",
            "value": {"id": "declaration", "title": {"en": "Declaration"}},
        },
        {"op": "moveField", "fieldId": "declaration", "sectionId": "declaration"},
    ])
    assert parsed.ok, parsed.errors
    applied = apply_change_set(form, parsed.ops)
    assert applied.ok, applied.errors
    docs = [f["id"] for f in applied.form["sections"][0]["fields"]]
    decl = [f["id"] for f in applied.form["sections"][1]["fields"]]
    assert docs == ["application_form"]
    assert decl == ["declaration"]
    assert applied.form["sections"][1]["id"] == "declaration"


def test_add_section_with_copied_field_moves_instead_of_duplicating():
    form = {
        "sections": [
            {
                "id": "documents",
                "fields": [
                    {"id": "declaration", "type": "checkbox", "label": {"en": "Declaration"}},
                ],
            }
        ]
    }
    parsed = parse_change_set([
        {
            "op": "addSection",
            "sectionId": "declaration",
            "value": {
                "id": "declaration",
                "title": {"en": "Declaration"},
                "fields": [
                    {"id": "declaration", "type": "checkbox", "label": {"en": "Declaration"}},
                ],
            },
        }
    ])
    assert parsed.ok, parsed.errors
    applied = apply_change_set(form, parsed.ops)
    assert applied.ok, applied.errors
    ids = [
        f["id"]
        for sec in applied.form["sections"]
        for f in sec.get("fields") or []
    ]
    assert ids == ["declaration"]
    assert applied.form["sections"][0]["fields"] == []
    assert applied.form["sections"][1]["fields"][0]["id"] == "declaration"


def test_add_field_existing_id_moves():
    form = {
        "sections": [
            {
                "id": "documents",
                "fields": [
                    {"id": "declaration", "type": "checkbox", "label": {"en": "I agree"}},
                ],
            },
            {"id": "declaration", "title": {"en": "Declaration"}, "fields": []},
        ]
    }
    parsed = parse_change_set([
        {
            "op": "addField",
            "sectionId": "declaration",
            "value": {"id": "declaration", "type": "checkbox", "label": {"en": "I agree"}},
        }
    ])
    assert parsed.ok, parsed.errors
    applied = apply_change_set(form, parsed.ops)
    assert applied.ok, applied.errors
    assert [f["id"] for f in applied.form["sections"][0]["fields"]] == []
    assert applied.form["sections"][1]["fields"][0]["label"]["en"] == "I agree"


def test_move_field_requires_anchor():
    parsed = parse_change_set([
        {"op": "moveField", "fieldId": "village"},
    ])
    assert not parsed.ok
    assert any("afterFieldId" in e for e in parsed.errors)


def test_set_column_prop_missing_property_hints_move_field():
    parsed = parse_change_set([
        {"op": "setColumnProp", "tableId": "t", "fieldId": "village"},
        {"op": "setColumnProp", "tableId": "t", "fieldId": "region"},
    ])
    assert not parsed.ok
    assert any("moveField" in e for e in parsed.errors)


def test_cannot_replace_section_fields_array():
    parsed = parse_change_set([
        {
            "op": "setSectionProp",
            "sectionId": "property_detail",
            "property": "fields",
            "value": [],
        }
    ])
    assert not parsed.ok
    assert any("protected section property 'fields'" in e for e in parsed.errors)


def test_set_prop_autofill_when_static_default():
    """Enable Default Value → autoFillWhen form_load + static source."""
    parsed = parse_change_set([
        {
            "op": "setProp",
            "fieldId": "scheme_name",
            "property": "autoFillWhen",
            "value": {
                "field": "form_load",
                "value": "true",
                "source": {"type": "static", "value": "test schme 8"},
            },
        }
    ])
    assert parsed.ok, parsed.errors
    applied = apply_change_set(_form(), parsed.ops)
    assert applied.ok, applied.errors
    field = applied.form["sections"][1]["fields"][0]
    assert field["autoFillWhen"] == {
        "field": "form_load",
        "value": "true",
        "source": {"type": "static", "value": "test schme 8"},
    }


def test_set_prop_unknown_field_becomes_add_field():
    """'Add gender dropdown' as setProp on a missing id → addField on last section."""
    parsed = parse_change_set(
        [
            {"op": "setProp", "fieldId": "gender", "property": "type", "value": "dropdown"},
            {
                "op": "setProp",
                "fieldId": "gender",
                "property": "label",
                "value": {"en": "Gender"},
            },
            {
                "op": "setProp",
                "fieldId": "gender",
                "property": "options",
                "value": [
                    {"value": "M", "label": {"en": "Male"}},
                    {"value": "F", "label": {"en": "Female"}},
                ],
            },
        ]
    )
    assert parsed.ok, parsed.errors
    applied = apply_change_set(_form(), parsed.ops)
    assert applied.ok, applied.errors
    fields = applied.form["sections"][1]["fields"]
    gender = next(f for f in fields if f["id"] == "gender")
    assert gender["type"] == "select"
    assert gender["label"]["en"] == "Gender"
    assert [o["value"] for o in gender["options"]] == [1, 2]
    assert fields[0]["id"] == "scheme_name"


def test_set_prop_whole_field_value_becomes_add_field():
    """setProp with no property and value={type,label,options} → addField."""
    parsed = parse_change_set(
        [
            {
                "op": "setProp",
                "fieldId": "gender",
                "value": {
                    "type": "dropdown",
                    "label": {"en": "Gender"},
                    "options": [
                        {"value": "MALE", "label": {"en": "Male"}},
                        {"value": "FEMALE", "label": {"en": "Female"}},
                    ],
                },
            }
        ]
    )
    assert parsed.ok, parsed.errors
    assert parsed.ops[0].type.value == "addField"
    applied = apply_change_set(_form(), parsed.ops)
    assert applied.ok, applied.errors
    gender = next(f for f in applied.form["sections"][1]["fields"] if f["id"] == "gender")
    assert gender["type"] == "select"
    assert [o["value"] for o in gender["options"]] == [1, 2]


def test_unrelated_textarea_column_not_rewritten_on_other_edit():
    form = {
        "sections": [
            {
                "id": "reg",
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
    parsed = parse_change_set(
        [
            {"op": "unsetProp", "fieldId": "dsn_no", "property": "required"},
            {"op": "unsetProp", "fieldId": "email_id", "property": "required"},
        ]
    )
    assert parsed.ok, parsed.errors
    applied = apply_change_set(form, parsed.ops)
    assert applied.ok, applied.errors
    assert "required" not in applied.form["sections"][0]["fields"][0]
    addr = applied.form["sections"][1]["fields"][0]["columns"][0]
    assert addr["type"] == "textarea"
    assert "capitalizeFirstWord" not in addr


def test_textarea_table_column_coerced_to_text():
    form = {
        "sections": [
            {
                "id": "weapon",
                "fields": [
                    {
                        "id": "heir_details",
                        "type": "table",
                        "label": {"en": "Heir"},
                        "columns": [
                            {
                                "id": "heir_name",
                                "type": "text",
                                "label": {"en": "Name"},
                            }
                        ],
                    }
                ],
            }
        ]
    }
    parsed = parse_change_set(
        [
            {
                "op": "addColumn",
                "tableId": "heir_details",
                "value": {
                    "id": "heir_address",
                    "type": "textarea",
                    "label": {"en": "Address"},
                },
            }
        ]
    )
    assert parsed.ok, parsed.errors
    applied = apply_change_set(form, parsed.ops)
    assert applied.ok, applied.errors
    cols = applied.form["sections"][0]["fields"][0]["columns"]
    addr = next(c for c in cols if c["id"] == "heir_address")
    assert addr["type"] == "text"


def test_set_column_prop_bool_value_becomes_set_required():
    parsed = parse_change_set(
        [
            {
                "op": "setColumnProp",
                "tableId": "declaration_section",
                "fieldId": "checkbox_declaration",
                "value": True,
            }
        ]
    )
    assert parsed.ok, parsed.errors
    assert parsed.ops[0].type.value == "setProp"
    assert parsed.ops[0].property == "required"
    assert parsed.ops[0].value is True


def test_coerce_form_static_option_values_rewrites_strings_and_conditions():
    form = {
        "sections": [
            {
                "id": "s1",
                "title": {"en": "A"},
                "fields": [
                    {
                        "id": "gender",
                        "type": "select",
                        "label": {"en": "Gender"},
                        "options": [
                            {"value": "male", "label": {"en": "Male"}},
                            {"value": "female", "label": {"en": "Female"}},
                        ],
                    },
                    {
                        "id": "notes",
                        "type": "text",
                        "label": {"en": "Notes"},
                        "visibleWhen": {"gender": ["male"]},
                    },
                    {
                        "id": "state",
                        "type": "select",
                        "label": {"en": "State"},
                        "options": [{"value": "option_1", "label": {"en": "Option 1"}}],
                    },
                    {
                        "id": "ok",
                        "type": "radio",
                        "label": {"en": "OK"},
                        "options": [
                            {"value": "YES", "label": {"en": "Yes"}},
                            {"value": "NO", "label": {"en": "No"}},
                        ],
                    },
                ],
            }
        ]
    }
    coerce_form_static_option_values(form)
    gender = form["sections"][0]["fields"][0]
    assert [o["value"] for o in gender["options"]] == [1, 2]
    assert gender["options"][0]["label"]["en"] == "Male"
    assert form["sections"][0]["fields"][1]["visibleWhen"] == {"gender": [1]}
    assert form["sections"][0]["fields"][2]["options"][0]["value"] == 1
    assert [o["value"] for o in form["sections"][0]["fields"][3]["options"]] == [
        "YES",
        "NO",
    ]


def _three_sections() -> dict:
    return {
        "sections": [
            {
                "id": "application_details",
                "title": {"en": "Application Details"},
                "fields": [
                    {"id": "applicant_name", "type": "text", "label": {"en": "Name"}},
                ],
            },
            {
                "id": "service_details",
                "title": {"en": "Service Details"},
                "fields": [
                    {"id": "service_name", "type": "text", "label": {"en": "Service"}},
                ],
            },
            {
                "id": "documents",
                "title": {"en": "Documents"},
                "fields": [
                    {"id": "id_proof", "type": "file", "label": {"en": "ID Proof"}},
                ],
            },
        ]
    }


def test_move_section_below_another():
    form = _three_sections()
    parsed = parse_change_set(
        [
            {
                "op": "moveSection",
                "sectionId": "application_details",
                "afterSectionId": "service_details",
            }
        ]
    )
    assert parsed.ok, parsed.errors
    applied = apply_change_set(form, parsed.ops)
    assert applied.ok, applied.errors
    ids = [s["id"] for s in applied.form["sections"]]
    assert ids == ["service_details", "application_details", "documents"]
    fields = applied.form["sections"][1]["fields"]
    assert [f["id"] for f in fields] == ["applicant_name"]
    assert "application_details" in list_changed_ids(form, applied.form)


def test_move_section_above_another():
    form = _three_sections()
    parsed = parse_change_set(
        [
            {
                "op": "moveSection",
                "sectionId": "documents",
                "beforeSectionId": "application_details",
            }
        ]
    )
    assert parsed.ok, parsed.errors
    applied = apply_change_set(form, parsed.ops)
    assert applied.ok, applied.errors
    ids = [s["id"] for s in applied.form["sections"]]
    assert ids == ["documents", "application_details", "service_details"]


def test_move_section_requires_anchor():
    parsed = parse_change_set([{"op": "moveSection", "sectionId": "documents"}])
    assert not parsed.ok
    assert any("afterSectionId" in e for e in parsed.errors)
