"""Small NL generate uses Haiku first; invalid JSON is repaired on the primary model."""

from __future__ import annotations

import asyncio
import json

from app.core.form_autofix import ensure_form_l1_defaults
from app.kb.address_blocks import PERMANENT_SECTION_ID
from app.kb.core_pack import BUNDLES, POLICIES
from app.kb.test_identity import APPLICANT_IDENTITY
from app.orchestration.generate_flow import (
    GenerateStatus,
    prompt_is_kb_section_blocks_only,
    run_generate_flow,
    should_use_fast_generate,
)
from app.prompts.user_prompts import build_nl_prompt
from app.providers.base import LLMProvider


class _NamedStub(LLMProvider):
    name = "stub"

    def __init__(self, response: str, *, model: str) -> None:
        self._model = model
        self.response = response
        self.calls = 0
        self.prompts: list[str] = []

    async def generate(self, system_prompt, user_prompt, attachments=None, *, max_tokens=None):
        self.calls += 1
        self.prompts.append(user_prompt)
        return self.response


_VALID = json.dumps(
    {
        "sections": [
            {
                "id": "basic_details",
                "title": {"en": "Basic Details"},
                "fields": [
                    {
                        "id": "full_name",
                        "type": "text",
                        "label": {"en": "Full Name"},
                        "required": True,
                    }
                ],
            }
        ]
    }
)


def test_should_use_fast_generate_for_basic_details():
    prompt = (
        "Create a Basic Details section with Full Name, Date of Birth, Gender, and Mobile"
    )
    assert should_use_fast_generate(prompt, "standard") is True
    assert should_use_fast_generate(prompt, "full") is True
    assert should_use_fast_generate("form for birth certificate", "full") is False
    assert should_use_fast_generate("add an income table with show total", "advanced") is False


def test_nl_prompt_asks_for_compact_json():
    text = build_nl_prompt("Create a Basic Details section with Full Name")
    assert "COMPACT" in text
    assert "showTotal" in text


def test_autofix_moves_transliteration_to_english():
    form = {
        "sections": [
            {
                "id": "s1",
                "title": {"en": "Name"},
                "fields": [
                    {
                        "id": "applicant_name_english",
                        "type": "text",
                        "label": {"en": "Applicant Name (English)"},
                    },
                    {
                        "id": "applicant_name_punjabi",
                        "type": "textarea",
                        "label": {"en": "Applicant Name (Punjabi)"},
                        "transliteration": True,
                        "transliterationField": "applicant_name_english",
                    },
                ],
            }
        ]
    }
    ensure_form_l1_defaults(form)
    en = form["sections"][0]["fields"][0]
    pa = form["sections"][0]["fields"][1]
    assert en.get("transliteration") is True
    assert en.get("transliterationField") == "applicant_name_punjabi"
    assert "transliteration" not in pa


def test_autofix_fills_empty_pa(monkeypatch):
    form = {
        "sections": [
            {
                "id": "s1",
                "title": {"en": "Basic"},
                "fields": [{"id": "n", "type": "text", "label": {"en": "Name"}}],
            }
        ]
    }
    ensure_form_l1_defaults(form)
    assert form["sections"][0]["title"]["pa"] == ""
    assert form["sections"][0]["fields"][0]["label"]["pa"] == ""


def test_small_generate_uses_fast_provider_not_sonnet(monkeypatch):
    async def fake_kb():
        return []

    monkeypatch.setattr("app.orchestration.generate_flow.fetch_live_kb", fake_kb)
    haiku = _NamedStub(_VALID, model="claude-haiku-4-5")
    sonnet = _NamedStub("not-used", model="claude-sonnet-5")
    res = asyncio.run(
        run_generate_flow(
            "Create a Basic Details section with Gender and Date of Birth",
            sonnet,
            fast_provider=haiku,
        )
    )
    assert res.status is GenerateStatus.PROPOSAL, res.errors
    assert haiku.calls == 1
    assert sonnet.calls == 0
    assert res.form["sections"][0]["fields"][0]["id"] == "full_name"


def test_haiku_generate_applies_kb_identity_like_sonnet(monkeypatch):
    async def fake_kb():
        return [APPLICANT_IDENTITY]

    monkeypatch.setattr("app.orchestration.generate_flow.fetch_live_kb", fake_kb)
    raw = json.dumps(
        {
            "sections": [
                {
                    "id": "basic_details",
                    "title": {"en": "Basic Details"},
                    "fields": [
                        {
                            "id": "applicant_name_english",
                            "type": "text",
                            "label": {"en": "Applicant Name (English)"},
                            "required": True,
                        },
                        {
                            "id": "gender",
                            "type": "select",
                            "label": {"en": "Gender"},
                            "options": [
                                {"value": 1, "label": {"en": "Male"}},
                                {"value": 2, "label": {"en": "Female"}},
                            ],
                        },
                    ],
                }
            ]
        }
    )
    haiku = _NamedStub(raw, model="claude-haiku-4-5")
    res = asyncio.run(
        run_generate_flow(
            "Create a section with gender and applicant name english",
            haiku,
            fast_provider=haiku,
        )
    )
    assert res.status is GenerateStatus.PROPOSAL, res.errors
    assert haiku.calls == 1
    assert "PUBLISHED KNOWLEDGE BASE" in haiku.prompts[0]
    # _NamedStub.calls is an int not list of prompts - check calls count only
    ids = [f["id"] for f in res.form["sections"][0]["fields"]]
    assert "applicant_name" in ids
    assert "applicant_name_pa" in ids
    en = next(f for f in res.form["sections"][0]["fields"] if f["id"] == "applicant_name")
    pa = next(f for f in res.form["sections"][0]["fields"] if f["id"] == "applicant_name_pa")
    assert en.get("transliteration") is True
    assert en.get("transliterationField") == "applicant_name_pa"
    assert not pa.get("transliteration")


def test_invalid_haiku_json_repairs_on_sonnet(monkeypatch):
    async def fake_kb():
        return []

    monkeypatch.setattr("app.orchestration.generate_flow.fetch_live_kb", fake_kb)
    haiku = _NamedStub("{", model="claude-haiku-4-5")
    sonnet = _NamedStub(_VALID, model="claude-sonnet-5")
    res = asyncio.run(
        run_generate_flow(
            "Create a Basic Details section with Gender and Date of Birth",
            sonnet,
            fast_provider=haiku,
            max_repair_attempts=1,
        )
    )
    assert res.status is GenerateStatus.PROPOSAL, res.errors
    assert haiku.calls == 1
    assert sonnet.calls == 1


class _Boom(LLMProvider):
    name = "boom"

    async def generate(self, system_prompt, user_prompt, attachments=None, *, max_tokens=None):
        raise AssertionError("KB name/address insert must not call the LLM")


def test_prompt_blocks_only_name_and_address():
    name_only = "create a section with applicant name english and punjabi"
    mixed = (
        f"{name_only} and also add the address details section"
    )
    assert prompt_is_kb_section_blocks_only("address details") is True
    assert prompt_is_kb_section_blocks_only(name_only) is True
    assert prompt_is_kb_section_blocks_only(mixed) is True


def test_basic_details_quick_prompt_skips_llm(monkeypatch):
    """UI chip: Full Name, DOB, Gender, Mobile — KB only, unique field ids."""

    async def fake_kb():
        return []

    monkeypatch.setattr("app.orchestration.generate_flow.fetch_live_kb", fake_kb)
    prompt = (
        "Create a Basic Details section with Full Name, Date of Birth, "
        "Gender, and Mobile Number"
    )
    res = asyncio.run(run_generate_flow(prompt, _Boom()))
    assert res.status is GenerateStatus.PROPOSAL, res.errors
    field_ids = [f["id"] for s in res.form["sections"] for f in s.get("fields") or []]
    assert len(field_ids) == len(set(field_ids)), field_ids
    assert {
        "applicant_name",
        "applicant_name_pa",
        "gender",
        "date_of_birth",
        "age",
        "mobile_number",
    }.issubset(set(field_ids))


def test_applicant_name_pair_from_kb_not_address(monkeypatch):
    async def fake_kb():
        return []

    monkeypatch.setattr("app.orchestration.generate_flow.fetch_live_kb", fake_kb)
    res = asyncio.run(
        run_generate_flow(
            "create a section with applicant name english and punjabi",
            _Boom(),
        )
    )
    assert res.status is GenerateStatus.PROPOSAL, res.errors
    ids = [s["id"] for s in res.form["sections"]]
    assert ids == ["applicant_name_section"]
    fields = {f["id"]: f for f in res.form["sections"][0]["fields"]}
    assert set(fields) == {"applicant_name", "applicant_name_pa"}
    assert fields["applicant_name"].get("transliteration") is True
    assert fields["applicant_name"].get("transliterationField") == "applicant_name_pa"
    assert not fields["applicant_name_pa"].get("transliteration")


def test_mixed_applicant_name_and_address_keeps_kb_address(monkeypatch):
    live = [
        {
            "key": e.key,
            "kind": e.kind.value,
            "title": e.title,
            "body": e.body,
            "appliesTo": e.appliesTo.model_dump(),
            "payload": e.payload,
        }
        for e in POLICIES + BUNDLES
    ]

    async def fake_kb():
        return live

    monkeypatch.setattr("app.orchestration.generate_flow.fetch_live_kb", fake_kb)
    res = asyncio.run(
        run_generate_flow(
            "create a section with applicant name english and punjabi "
            "and also add the address details section",
            _Boom(),
        )
    )
    assert res.status is GenerateStatus.PROPOSAL, res.errors
    ids = [s["id"] for s in res.form["sections"]]
    assert ids[0] == "applicant_name_section"
    assert PERMANENT_SECTION_ID in ids
    field_ids = [f["id"] for s in res.form["sections"] for f in s.get("fields") or []]
    assert "applicant_name" in field_ids
    assert "applicant_name_pa" in field_ids
    assert "permanent_address" in field_ids


def test_open_ended_generate_stays_on_sonnet(monkeypatch):
    async def fake_kb():
        return []

    monkeypatch.setattr("app.orchestration.generate_flow.fetch_live_kb", fake_kb)
    haiku = _NamedStub("not-used", model="claude-haiku-4-5")
    sonnet = _NamedStub(_VALID, model="claude-sonnet-5")
    res = asyncio.run(
        run_generate_flow(
            "Create a form for a birth certificate service",
            sonnet,
            fast_provider=haiku,
        )
    )
    assert res.status is GenerateStatus.PROPOSAL, res.errors
    assert haiku.calls == 0
    assert sonnet.calls == 1
