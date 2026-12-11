"""Canonical applicant / beneficiary details insert from the KB bundle."""

import asyncio

from app.kb.address_blocks import PERMANENT_SECTION_ID
from app.kb.beneficiary_blocks import (
    BENEFICIARY_BUNDLE_KEY,
    BENEFICIARY_POLICY_KEY,
    DETAILS_SECTION_ID,
    EKYC_SECTION_ID,
    beneficiary_bundle_key_from_kb,
    beneficiary_details_section,
    instruction_asks_for_beneficiary_sections,
    requested_beneficiary_section_ids,
)
from app.kb.core_pack import BUNDLES, POLICIES
from app.kb.validate import validate_create
from app.orchestration import edit_flow, generate_flow
from app.providers.base import LLMProvider


def _live(entries):
    return [
        {
            "key": e.key,
            "kind": e.kind.value,
            "title": e.title,
            "body": e.body,
            "appliesTo": e.appliesTo.model_dump(),
            "payload": e.payload,
        }
        for e in entries
    ]


def test_user_prompt_matches_beneficiary_insert():
    assert instruction_asks_for_beneficiary_sections("add beneficiary details")
    assert instruction_asks_for_beneficiary_sections("applicant details")
    assert requested_beneficiary_section_ids("beneficiary details") == [
        DETAILS_SECTION_ID
    ]
    assert requested_beneficiary_section_ids("beneficiary beneficiary details") == [
        DETAILS_SECTION_ID
    ]
    assert requested_beneficiary_section_ids("add beneficiary ekyc") == [EKYC_SECTION_ID]
    assert requested_beneficiary_section_ids(
        "add beneficiary details and ekyc"
    ) == [EKYC_SECTION_ID, DETAILS_SECTION_ID]
    assert not instruction_asks_for_beneficiary_sections("make mobile number required")


def test_ekyc_reorder_prompt_does_not_trigger_kb_insert():
    msg = (
        "Applicant's eKYC (Recommended for faster processing) this section "
        "should be placed at the top in the form"
    )
    assert requested_beneficiary_section_ids(msg) == []
    assert not instruction_asks_for_beneficiary_sections(msg)


def test_beneficiary_bundle_and_policy_validate():
    policy = next(p for p in POLICIES if p.key == BENEFICIARY_POLICY_KEY)
    bundle = next(b for b in BUNDLES if b.key == BENEFICIARY_BUNDLE_KEY)
    assert validate_create(policy) == []
    assert validate_create(bundle) == []
    assert policy.payload["bundleKey"] == BENEFICIARY_BUNDLE_KEY
    assert (
        beneficiary_bundle_key_from_kb(_live([policy, bundle])) == BENEFICIARY_BUNDLE_KEY
    )


def test_section_builders_keep_reference_ids():
    ids = [f["id"] for f in beneficiary_details_section()["fields"]]
    assert ids == [
        "beneficiary_salutation",
        "applicant_name",
        "applicant_name_pa",
        "father_husband_name",
        "father_husband_name_pa",
        "mother_name",
        "mother_name_pa",
        "gender",
        "date_of_birth",
        "age",
        "marital_status",
        "spouse_name",
        "spouse_name_pa",
        "beneficiary_photo",
        "beneficiary_name",
        "beneficiary_name_pa",
    ]


class _Boom(LLMProvider):
    name = "boom"

    async def generate(self, system_prompt, user_prompt, attachments=None, *, max_tokens=None):
        raise AssertionError("beneficiary section insert must not call the LLM")


def test_generate_beneficiary_details_uses_bundle(monkeypatch):
    async def kb():
        return _live(POLICIES + BUNDLES)

    monkeypatch.setattr(generate_flow, "fetch_live_kb", kb)
    res = asyncio.run(generate_flow.run_generate_flow("beneficiary details", _Boom()))
    assert res.status is generate_flow.GenerateStatus.PROPOSAL, res.errors
    assert [s["id"] for s in res.form["sections"]] == [DETAILS_SECTION_ID]
    assert [f["id"] for f in res.form["sections"][0]["fields"]][0] == (
        "beneficiary_salutation"
    )
    assert [f["id"] for f in res.form["sections"][0]["fields"]][7] == "gender"
    assert [f["id"] for f in res.form["sections"][0]["fields"]][8] == "date_of_birth"


def test_generate_mixed_address_and_beneficiary_uses_bundles(monkeypatch):
    async def kb():
        return _live(POLICIES + BUNDLES)

    monkeypatch.setattr(generate_flow, "fetch_live_kb", kb)
    res = asyncio.run(
        generate_flow.run_generate_flow(
            "create as sections and add address details and beneficiary details",
            _Boom(),
        )
    )
    assert res.status is generate_flow.GenerateStatus.PROPOSAL, res.errors
    assert [s["id"] for s in res.form["sections"]] == [
        PERMANENT_SECTION_ID,
        DETAILS_SECTION_ID,
    ]


def test_edit_flow_inserts_beneficiary_details(monkeypatch):
    form = {
        "sections": [
            {
                "id": "basic_details",
                "title": {"en": "Basic Details"},
                "fields": [{"id": "notes", "type": "text", "label": {"en": "Notes"}}],
            }
        ]
    }

    async def kb():
        return _live(POLICIES + BUNDLES)

    monkeypatch.setattr(edit_flow, "fetch_live_kb", kb)
    res = asyncio.run(
        edit_flow.run_edit_flow(form, "add beneficiary details", _Boom())
    )
    assert res.status is edit_flow.EditStatus.PROPOSAL, res.errors
    assert [s["id"] for s in res.form["sections"]] == [
        "basic_details",
        DETAILS_SECTION_ID,
    ]
