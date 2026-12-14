from app.core.split_address_groups import (
    CORR_SECTION_ID,
    PERM_SECTION_ID,
    try_apply_split_address_groups,
)
from app.kb.address_blocks import (
    CORRESPONDENCE_SECTION_ID,
    PERMANENT_SECTION_ID,
    instruction_asks_for_address_sections,
    requested_address_section_ids,
)


def _form() -> dict:
    return {
        "sections": [
            {
                "id": "profile_section",
                "title": {"en": "Profile Section"},
                "fields": [
                    {"id": "applicant_name", "type": "text"},
                    {"id": "permanent_address_line", "type": "textarea"},
                    {"id": "permanent_state", "type": "select"},
                    {"id": "same_as_permanent_address", "type": "radio"},
                    {"id": "correspondence_address_line", "type": "textarea"},
                    {"id": "correspondence_state", "type": "select"},
                    {"id": "applicant_image", "type": "live_capture"},
                ],
            },
            {
                "id": "service_section",
                "title": {"en": "Service"},
                "fields": [
                    {"id": "chairman_permanent_address", "type": "textarea"},
                    {"id": "chairman_correspondence_address", "type": "textarea"},
                ],
            },
        ]
    }


_USER_PROMPT = (
    "please take permanent Address and correspondence address in separate section "
    "means there should be one section of the permanent address and another "
    "section of correspondence section"
)


def test_split_prompt_does_not_request_kb_insert():
    assert requested_address_section_ids(_USER_PROMPT) == []
    assert not instruction_asks_for_address_sections(_USER_PROMPT)
    assert instruction_asks_for_address_sections(
        "add new section with permanent address and correspondance address"
    )
    assert requested_address_section_ids(
        "add permanent address and correspondance address"
    ) == [PERMANENT_SECTION_ID, CORRESPONDENCE_SECTION_ID]


def test_user_split_prompt_moves_existing_fields():
    out = try_apply_split_address_groups(_form(), _USER_PROMPT)
    assert out is not None
    form, warnings = out
    ids = [s["id"] for s in form["sections"]]
    assert ids[:3] == ["profile_section", PERM_SECTION_ID, CORR_SECTION_ID]
    profile_ids = [f["id"] for f in form["sections"][0]["fields"]]
    assert profile_ids == ["applicant_name", "applicant_image"]
    perm_ids = [f["id"] for f in form["sections"][1]["fields"]]
    assert perm_ids == ["permanent_address_line", "permanent_state"]
    corr_ids = [f["id"] for f in form["sections"][2]["fields"]]
    assert corr_ids == [
        "same_as_permanent_address",
        "correspondence_address_line",
        "correspondence_state",
    ]
    service_ids = [f["id"] for f in form["sections"][3]["fields"]]
    assert service_ids == [
        "chairman_permanent_address",
        "chairman_correspondence_address",
    ]
    assert any("Knowledge Base" not in w or "nothing added" in w.lower() for w in warnings)


def test_add_address_prompt_does_not_split():
    assert try_apply_split_address_groups(
        _form(),
        "add new section with permanent address and correspondance address",
    ) is None


def test_unrelated_prompt_does_not_split():
    assert try_apply_split_address_groups(_form(), "make applicant_name required") is None


_TAKE_INDIVIDUAL_PROMPT = (
    "Please take the Individual section for the Permanent Address and "
    "Correspondence Address in this JSON"
)


def test_take_section_for_prompt_does_not_request_kb_insert():
    assert requested_address_section_ids(_TAKE_INDIVIDUAL_PROMPT) == []
    assert not instruction_asks_for_address_sections(_TAKE_INDIVIDUAL_PROMPT)


def test_take_individual_section_for_addresses_removes_from_source():
    out = try_apply_split_address_groups(_form(), _TAKE_INDIVIDUAL_PROMPT)
    assert out is not None
    form, _ = out
    profile_ids = [f["id"] for f in form["sections"][0]["fields"]]
    assert "permanent_address_line" not in profile_ids
    assert "correspondence_address_line" not in profile_ids
    assert "same_as_permanent_address" not in profile_ids
    assert profile_ids == ["applicant_name", "applicant_image"]
    by_id = {s["id"]: [f["id"] for f in s["fields"]] for s in form["sections"]}
    assert by_id[PERM_SECTION_ID] == ["permanent_address_line", "permanent_state"]
    assert by_id[CORR_SECTION_ID] == [
        "same_as_permanent_address",
        "correspondence_address_line",
        "correspondence_state",
    ]
    assert by_id["service_section"] == [
        "chairman_permanent_address",
        "chairman_correspondence_address",
    ]


def test_split_bank_and_income_groups():
    form = {
        "sections": [
            {
                "id": "profile_section",
                "title": {"en": "Profile"},
                "fields": [
                    {"id": "applicant_name", "type": "text"},
                    {"id": "bank_name", "type": "text"},
                    {"id": "bank_account", "type": "text"},
                    {"id": "income_source", "type": "text"},
                    {"id": "income_amount", "type": "number"},
                    {"id": "applicant_image", "type": "live_capture"},
                ],
            }
        ]
    }
    out = try_apply_split_address_groups(
        form,
        "please take bank details and income details in separate section",
    )
    assert out is not None
    updated, _ = out
    ids = [s["id"] for s in updated["sections"]]
    assert ids[0] == "profile_section"
    assert "bank_details" in ids
    assert "income_details" in ids
    profile_ids = [f["id"] for f in updated["sections"][0]["fields"]]
    assert profile_ids == ["applicant_name", "applicant_image"]
    by_id = {s["id"]: [f["id"] for f in s["fields"]] for s in updated["sections"]}
    assert by_id["bank_details"] == ["bank_name", "bank_account"]
    assert by_id["income_details"] == ["income_source", "income_amount"]
