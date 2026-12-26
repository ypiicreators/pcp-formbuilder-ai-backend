"""Canonical permanent / correspondence address insert from the KB bundle."""

import asyncio

from app.kb.address_blocks import (
    ADDRESS_BUNDLE_KEY,
    ADDRESS_POLICY_KEY,
    CORRESPONDENCE_SECTION_ID,
    PERMANENT_SECTION_ID,
    address_bundle_key_from_kb,
    correspondence_address_section,
    instruction_asks_for_address_sections,
    permanent_address_section,
    requested_address_section_ids,
)
from app.kb.core_pack import BUNDLES, POLICIES
from app.kb.recommendations import apply_bundle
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


def test_user_prompt_matches_address_insert():
    assert instruction_asks_for_address_sections(
        "add new section with permanent address and correspondance address"
    )
    assert instruction_asks_for_address_sections(
        "add permanent address and correspondance address"
    )
    assert not instruction_asks_for_address_sections("make mobile number required")
    assert requested_address_section_ids("address details") == [PERMANENT_SECTION_ID]
    assert requested_address_section_ids("address address details") == [
        PERMANENT_SECTION_ID
    ]
    assert requested_address_section_ids("add address section") == [PERMANENT_SECTION_ID]
    assert requested_address_section_ids(
        "add permanent address and correspondance address"
    ) == [PERMANENT_SECTION_ID, CORRESPONDENCE_SECTION_ID]
    assert requested_address_section_ids("add correspondence address") == [
        CORRESPONDENCE_SECTION_ID
    ]
    assert not instruction_asks_for_address_sections(
        "create a section with applicant name english and punjabi"
    )
    assert not instruction_asks_for_address_sections(
        "please take permanent Address and correspondence address in separate section"
    )
    assert not instruction_asks_for_address_sections(
        "Please take the Individual section for the Permanent Address and "
        "Correspondence Address in this JSON"
    )


def test_address_bundle_and_policy_validate():
    policy = next(p for p in POLICIES if p.key == ADDRESS_POLICY_KEY)
    bundle = next(b for b in BUNDLES if b.key == ADDRESS_BUNDLE_KEY)
    assert validate_create(policy) == []
    assert validate_create(bundle) == []
    assert policy.payload["bundleKey"] == ADDRESS_BUNDLE_KEY
    assert address_bundle_key_from_kb(_live([policy, bundle])) == ADDRESS_BUNDLE_KEY


def test_kb_bundle_inserts_both_sections():
    form = {
        "sections": [
            {
                "id": "basic_details",
                "title": {"en": "Basic Details"},
                "fields": [
                    {"id": "applicant_name", "type": "text", "label": {"en": "Full Name"}},
                    {
                        "id": "applicant_address",
                        "type": "textarea",
                        "label": {"en": "Address"},
                    },
                ],
            }
        ]
    }
    updated, warnings = apply_bundle(
        form, _live(BUNDLES), ADDRESS_BUNDLE_KEY
    )
    ids = [s["id"] for s in updated["sections"]]
    assert ids == [
        "basic_details",
        PERMANENT_SECTION_ID,
        CORRESPONDENCE_SECTION_ID,
    ]
    assert [f["id"] for f in updated["sections"][0]["fields"]] == [
        "applicant_name",
        "applicant_address",
    ]
    assert updated["sections"][1]["fields"][0]["id"] == "permanent_address"
    assert "correspondance_address" in [
        f["id"] for f in updated["sections"][2]["fields"]
    ]
    assert any("Knowledge Base bundle" in w for w in warnings)


class _Boom(LLMProvider):
    name = "boom"

    async def generate(self, system_prompt, user_prompt, attachments=None, *, max_tokens=None):
        raise AssertionError("address section insert must not call the LLM")


def test_edit_flow_requires_published_kb_bundle(monkeypatch):
    form = {
        "sections": [
            {
                "id": "basic_details",
                "title": {"en": "Basic Details"},
                "fields": [{"id": "applicant_name", "type": "text", "label": {"en": "Name"}}],
            }
        ]
    }

    async def empty_kb():
        return []

    monkeypatch.setattr(edit_flow, "fetch_live_kb", empty_kb)
    res = asyncio.run(
        edit_flow.run_edit_flow(
            form,
            "add new section with permanent address and correspondance address",
            _Boom(),
        )
    )
    assert res.status is edit_flow.EditStatus.FAILED
    assert any("Knowledge Base" in e for e in res.errors)


def test_edit_flow_inserts_from_published_kb_bundle(monkeypatch):
    form = {
        "sections": [
            {
                "id": "basic_details",
                "title": {"en": "Basic Details"},
                "fields": [{"id": "applicant_name", "type": "text", "label": {"en": "Name"}}],
            }
        ]
    }
    live = _live(
        [p for p in POLICIES if p.key == ADDRESS_POLICY_KEY]
        + [b for b in BUNDLES if b.key == ADDRESS_BUNDLE_KEY]
    )

    async def kb():
        return live

    monkeypatch.setattr(edit_flow, "fetch_live_kb", kb)
    res = asyncio.run(
        edit_flow.run_edit_flow(
            form,
            "add new section with permanent address and correspondance address",
            _Boom(),
        )
    )
    assert res.status is edit_flow.EditStatus.PROPOSAL, res.errors
    assert [s["id"] for s in res.form["sections"]] == [
        "basic_details",
        PERMANENT_SECTION_ID,
        CORRESPONDENCE_SECTION_ID,
    ]


def test_generate_flow_uses_kb_bundle_without_llm(monkeypatch):
    live = _live(
        [p for p in POLICIES if p.key == ADDRESS_POLICY_KEY]
        + [b for b in BUNDLES if b.key == ADDRESS_BUNDLE_KEY]
    )

    async def kb():
        return live

    monkeypatch.setattr(generate_flow, "fetch_live_kb", kb)
    res = asyncio.run(
        generate_flow.run_generate_flow(
            "address details",
            _Boom(),
        )
    )
    assert res.status is generate_flow.GenerateStatus.PROPOSAL, res.errors
    assert [s["id"] for s in res.form["sections"]] == [PERMANENT_SECTION_ID]
    perm_ids = [f["id"] for f in res.form["sections"][0]["fields"]]
    assert perm_ids[:4] == [
        "permanent_address",
        "permanent_address_pa",
        "permanent_address_2",
        "permanent_address_pa_2",
    ]
    assert perm_ids[-1] == "pin_code"


def test_section_builders_keep_reference_ids():
    perm = [f["id"] for f in permanent_address_section()["fields"]]
    corr = [f["id"] for f in correspondence_address_section()["fields"]]
    assert perm[0] == "permanent_address"
    assert perm[-1] == "pin_code"
    assert "tehsil" in perm
    assert "village" in perm
    assert "tehsil_text" not in perm
    assert "tehsil_text_pa" not in perm
    assert "village_text" not in perm
    assert "village_text_pa" not in perm
    tehsil = next(f for f in permanent_address_section()["fields"] if f["id"] == "tehsil")
    assert tehsil["type"] == "select"
    assert "visibleWhen" not in tehsil
    assert corr[0] == "same_as_permanent"
    assert "correspondance_pin_code" in corr
