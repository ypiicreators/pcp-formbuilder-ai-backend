from app.core.table_api_payload import try_apply_table_api_payload_update

_FORM = {
    "sections": [
        {
            "id": "stamp_section",
            "title": {"en": "Add Stamp Details"},
            "fields": [
                {
                    "id": "stamp_details",
                    "type": "table",
                    "columns": [
                        {"id": "Stamp Paper Number", "type": "text"},
                        {"id": "Denomination ", "type": "number"},
                        {
                            "id": "Verify_Stamp_trigger",
                            "type": "_api_trigger",
                            "api_config": {
                                "endpoint": "/api/applicationintake/CitizenApplication/ValidateStampNumber",
                                "payload_mapping": {
                                    "ApiKey": "",
                                    "OrgId": 1,
                                    "ApiParams": {
                                        "service_id": 270,
                                        "submission_id": 0,
                                        "stamp_number": "Stamp Paper Number",
                                    },
                                },
                            },
                        },
                    ],
                }
            ],
        }
    ]
}

_PROMPT = """in a stamp_details table their is API Trigger Verify_Stamp_trigger  .Please Update the Below Payload

{
  "ApiKey": "",
  "OrgId": 1,
  "ApiParams": {
    "service_id": 270,
    "submission_id": 0,
    "stamp_number": "Stamp Paper Number",
    "Fees": "Denomination"
  },
  "ResponseId": 0,
  "Path": "",
  "Module": "CitizenApplication",
  "UserId": 0,
  "UserDetails": "",
  "UserSessionModel": "",
  "Language": "en",
  "FormAction": 0
}
"""


def test_user_prompt_updates_verify_stamp_payload():
    out = try_apply_table_api_payload_update(_FORM, _PROMPT)
    assert out is not None
    form, warnings = out
    col = form["sections"][0]["fields"][0]["columns"][2]
    mapping = col["api_config"]["payload_mapping"]
    assert mapping["ApiParams"]["Fees"] == "Denomination "
    assert mapping["ApiParams"]["stamp_number"] == "Stamp Paper Number"
    assert mapping["Module"] == "CitizenApplication"
    assert col["api_config"]["endpoint"].endswith("ValidateStampNumber")
    assert warnings


def test_unrelated_prompt_falls_through():
    assert try_apply_table_api_payload_update(_FORM, "make applicant_name required") is None


def test_geo_datasource_payload_does_not_hijack_stamp_table():
    prompt = """
in a stamp_details table API Trigger Verify_Stamp_trigger please update the below payload
{
  "ApiKey": "",
  "OrgId": 1,
  "ApiParams": {"ParentId": 95, "GeoTypeId": 10}
}
"""
    assert try_apply_table_api_payload_update(_FORM, prompt) is None


def test_payload_without_table_or_trigger_ids_falls_through():
    prompt = """Please Update the Below Payload
{"ApiKey":"","OrgId":1,"ApiParams":{"Fees":"Denomination"}}
"""
    assert try_apply_table_api_payload_update(_FORM, prompt) is None


def test_pasted_section_json_is_not_treated_as_stamp_payload():
    prompt = """
replace this section
{
  "id": "stamp_section",
  "title": {"en": "Add Stamp Details"},
  "fields": [
    {"id": "stamp_details", "type": "table", "columns": []}
  ]
}
"""
    assert try_apply_table_api_payload_update(_FORM, prompt) is None


def test_section_move_prompt_falls_through():
    assert (
        try_apply_table_api_payload_update(
            _FORM, "move the entire stamp_section to the top of the form"
        )
        is None
    )
