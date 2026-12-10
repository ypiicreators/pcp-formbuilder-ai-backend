"""Tests for Form Builder AI optimizations:
- KB batched loading, TTL cache + invalidation, relevance ranking & prompt budget
- Tiered system prompts + compact edit prompts
- Smart target resolution (label changes, partial matches -> selectable chips, section scoping)
- Strict zero-LLM deterministic fast path (rename, required/optional, isolated delete)
- Reference Form JSON upload + "similar form with changes" adaptation mode
"""

from __future__ import annotations

import asyncio
import json

from app.core.fast_edit import try_apply_fast_edit
from app.core.form_index import build_index
from app.core.target_resolver import Outcome, extract_target_clause, resolve_target
from app.kb import loader as kb_loader
from app.kb.match import select_kb_entries
from app.kb.prompt import build_kb_prompt_block
from app.orchestration import document_flow, edit_flow, generate_flow
from app.prompts.contract_select import get_system_prompt_for_request, select_prompt_tier
from app.prompts.system_prompt import SYSTEM_PROMPT
from app.prompts.user_prompts import build_edit_prompt
from app.providers.base import LLMProvider


def _sample_form() -> dict:
    return {
        "sections": [
            {
                "id": "basic_details",
                "title": {"en": "Basic Details"},
                "fields": [
                    {
                        "id": "applicant_name",
                        "type": "text",
                        "label": {"en": "Applicant Name", "pa": "ਅਰਜ਼ੀਦਾਰ ਦਾ ਨਾਮ"},
                        "required": True,
                    },
                    {
                        "id": "applicant_mobile",
                        "type": "phone",
                        "label": {"en": "Applicant Mobile", "pa": "ਮੋਬਾਈਲ ਨੰਬਰ"},
                        "required": True,
                    },
                    {
                        "id": "email_id",
                        "type": "email",
                        "label": {"en": "Email Address"},
                        "required": False,
                    },
                ],
            },
            {
                "id": "father_details",
                "title": {"en": "Father Details"},
                "fields": [
                    {
                        "id": "father_name",
                        "type": "text",
                        "label": {"en": "Father Name"},
                        "required": False,
                    },
                    {
                        "id": "father_mobile",
                        "type": "phone",
                        "label": {"en": "Father Mobile"},
                        "required": False,
                    },
                ],
            },
        ],
        "crossFieldValidators": [],
    }


class _CountingStubProvider(LLMProvider):
    name = "stub"

    def __init__(self, response: str = "[]") -> None:
        self.response = response
        self.calls: list[tuple[str, str]] = []

    async def generate(self, system_prompt, user_prompt, attachments=None, *, max_tokens=None):
        self.calls.append((system_prompt, user_prompt))
        return self.response


# --- 1. Target resolution & selectable chips --------------------------------


def test_extract_target_clause_strips_new_label():
    assert (
        extract_target_clause(
            "Change the label of Applicant Mobile to Primary Contact Number"
        )
        == "Applicant Mobile"
    )
    assert extract_target_clause("Rename father_name as Guardian Name") == "father_name"
    assert extract_target_clause("Change the field label to Full Name") == ""


def test_label_change_with_long_new_label_resolves_uniquely():
    index = build_index(_sample_form())
    res = resolve_target(
        index, "Change the label of Applicant Mobile to Primary Contact Number"
    )
    assert res.outcome is Outcome.UNIQUE
    assert res.target is not None
    assert res.target.id == "applicant_mobile"


def test_ambiguous_label_change_returns_selectable_chip_options():
    index = build_index(_sample_form())
    res = resolve_target(index, "Change the label of mobile to Primary Contact Number")
    assert res.outcome is Outcome.AMBIGUOUS
    ids = {c.field_id for c in res.candidates}
    assert ids == {"applicant_mobile", "father_mobile"}


def test_label_change_without_naming_field_offers_selectable_options():
    index = build_index(_sample_form())
    res = resolve_target(index, "Change the field label to Full Name")
    assert res.outcome is Outcome.AMBIGUOUS
    assert len(res.candidates) == 5


def test_add_fields_in_section_does_not_clarify():
    index = build_index(_sample_form())
    res = resolve_target(
        index, "these below fields i need to add in the section one"
    )
    assert res.outcome is Outcome.NONE


def test_pasted_field_json_does_not_clarify_as_label_edit():
    index = build_index(_sample_form())
    prompt = """
add these fields in section one
{
  "id": "license_no",
  "type": "text",
  "label": {"en": "License No"},
  "required": true
}
"""
    res = resolve_target(index, prompt)
    assert res.outcome is Outcome.NONE


def test_section_scoped_label_change_resolves_uniquely():
    index = build_index(_sample_form())
    res = resolve_target(
        index, "Change label of mobile in Father Details to Father Contact Number"
    )
    assert res.outcome is Outcome.UNIQUE
    assert res.target is not None
    assert res.target.id == "father_mobile"


# --- 2. Strict zero-LLM deterministic fast path -----------------------------


def test_fast_edit_rename_preserves_locales_and_uses_zero_llm_calls(monkeypatch):
    async def fake_kb():
        return []

    monkeypatch.setattr(edit_flow, "fetch_live_kb", fake_kb)
    provider = _CountingStubProvider()
    res = asyncio.run(
        edit_flow.run_edit_flow(
            _sample_form(),
            "Change the label of Applicant Mobile to Primary Contact Number",
            provider,
        )
    )
    assert res.status is edit_flow.EditStatus.PROPOSAL
    assert len(provider.calls) == 0, "Trivial rename should not invoke LLM"
    sec0 = res.form["sections"][0]
    mob = next(f for f in sec0["fields"] if f["id"] == "applicant_mobile")
    assert mob["label"]["en"] == "Primary Contact Number"
    assert mob["label"]["pa"] == "ਮੋਬਾਈਲ ਨੰਬਰ"
    assert len(res.diff) == 1


def test_fast_edit_toggle_required_zero_llm(monkeypatch):
    async def fake_kb():
        return []

    monkeypatch.setattr(edit_flow, "fetch_live_kb", fake_kb)
    provider = _CountingStubProvider()
    res = asyncio.run(
        edit_flow.run_edit_flow(
            _sample_form(),
            "Make Email Address mandatory",
            provider,
        )
    )
    assert res.status is edit_flow.EditStatus.PROPOSAL
    assert len(provider.calls) == 0
    sec0 = res.form["sections"][0]
    email = next(f for f in sec0["fields"] if f["id"] == "email_id")
    assert email["required"] is True


def test_fast_edit_skips_conditional_required():
    # Conditional required must NOT take the deterministic fast path!
    out = try_apply_fast_edit(
        _sample_form(),
        "Make email_id required when father_name is filled",
        ["email_id"],
    )
    assert out is None


def test_fast_edit_skips_delete_when_field_is_referenced():
    form = _sample_form()
    form["sections"][0]["fields"][2]["visibleWhen"] = {"applicant_name": ["yes"]}
    out = try_apply_fast_edit(form, "Remove applicant_name", ["applicant_name"])
    assert out is None
    # Unreferenced field deletes cleanly
    out2 = try_apply_fast_edit(form, "Remove father_mobile", ["father_mobile"])
    assert out2 is not None
    updated, _ = out2
    ids = [
        f["id"]
        for s in updated["sections"]
        for f in s.get("fields", [])
    ]
    assert "father_mobile" not in ids


# --- 3. Tiered system prompts & compact edit prompts ------------------------


def test_tiered_system_prompts_save_tokens_on_simple_edits_and_narrow_generates():
    prompt_simple, tier_simple = get_system_prompt_for_request(
        "make email_id optional", mode="edit", form={"sections": []}
    )
    assert tier_simple == "core_only"
    assert len(prompt_simple) < len(SYSTEM_PROMPT) * 0.35

    prompt_gen_narrow, tier_gen_narrow = get_system_prompt_for_request(
        "add one section of basic details with name and phone", mode="generate"
    )
    assert tier_gen_narrow == "standard"
    assert len(prompt_gen_narrow) < len(SYSTEM_PROMPT) * 0.65

    prompt_gen_open, tier_gen_open = get_system_prompt_for_request(
        "create a form for domicile certificate", mode="generate"
    )
    assert tier_gen_open == "full"
    assert prompt_gen_open == SYSTEM_PROMPT


def test_edit_prompt_is_compact_and_conditionally_includes_specialized_rules():
    simple = build_edit_prompt(
        {"sections": [{"id": "s1", "fields": [{"id": "name", "type": "text"}]}]},
        "make name required",
    )
    assert "setColumnProp" not in simple
    assert "lock_filled_fields" not in simple

    table_prompt = build_edit_prompt(
        {"sections": [{"id": "s1", "fields": [{"id": "fam", "type": "table"}]}]},
        "tick Show Total Sum on income column",
    )
    assert "setColumnProp" in table_prompt
    assert "showTotal" in table_prompt


# --- 4. KB relevance ranking, budget cap & batched cache --------------------


def test_kb_prompt_block_respects_budget_and_ranks_specific_entries_first():
    entries = [
        {
            "key": "policy.generic",
            "kind": "policy",
            "title": "Generic policy",
            "body": "G" * 600,
            "appliesTo": {"modes": [], "fieldTypes": [], "keywords": []},
            "payload": None,
        },
        {
            "key": "geo.district_api",
            "kind": "api_endpoint",
            "title": "District API",
            "body": "District lookup rule",
            "appliesTo": {
                "modes": [],
                "fieldTypes": ["select"],
                "keywords": ["district"],
            },
            "payload": {"url": "api/geo/district", "method": "POST"},
        },
    ]
    ranked = select_kb_entries(entries, "add district dropdown", mode="generate")
    assert ranked[0]["key"] == "geo.district_api"

    capped = build_kb_prompt_block(
        entries,
        "add district dropdown",
        mode="generate",
        max_chars=500,
        max_entries=1,
    )
    assert "geo.district_api" in capped
    assert "policy.generic" not in capped


def test_kb_batched_loader_and_cache_invalidation(monkeypatch):
    class _FakeCursor:
        def __init__(self, docs):
            self._docs = docs

        def __aiter__(self):
            self._iter = iter(self._docs)
            return self

        async def __anext__(self):
            try:
                return next(self._iter)
            except StopIteration:
                raise StopAsyncIteration

    class _FakeCollection:
        def __init__(self, docs):
            self._docs = docs
            self.find_calls = 0
            self.find_one_calls = 0

        def find(self, query, projection=None):
            self.find_calls += 1
            return _FakeCursor(self._docs)

        async def find_one(self, query):
            self.find_one_calls += 1
            for d in self._docs:
                if all(d.get(k) == v for k, v in query.items()):
                    return d
            return None

    versions_col = _FakeCollection(
        [
            {"key": f"k{i}", "version": 1, "title": f"T{i}", "body": "B", "appliesTo": {}}
            for i in range(10)
        ]
    )
    entries_col = _FakeCollection(
        [{"key": f"k{i}", "kind": "policy"} for i in range(10)]
    )
    releases_col = _FakeCollection(
        [{"id": "rel_1", "liveSet": {f"k{i}": 1 for i in range(10)}}]
    )
    meta_col = _FakeCollection([{"_id": "singleton", "currentReleaseId": "rel_1"}])

    fake_db = {
        kb_loader.VERSIONS: versions_col,
        kb_loader.ENTRIES: entries_col,
        kb_loader.RELEASES: releases_col,
        kb_loader.repo.META: meta_col,
    }

    monkeypatch.setattr(kb_loader.mongo, "is_configured", lambda: True)
    monkeypatch.setattr(kb_loader.mongo, "get_db", lambda: fake_db)
    kb_loader.invalidate_kb_cache()

    first = asyncio.run(kb_loader.fetch_live_kb())
    assert len(first) == 10
    # Batched: 1 find on versions + 1 find on entries (NOT 20 find_one calls!)
    assert versions_col.find_calls == 1
    assert entries_col.find_calls == 1
    assert versions_col.find_one_calls == 0

    # Second call within TTL hits cache -> 0 additional DB queries!
    second = asyncio.run(kb_loader.fetch_live_kb())
    assert len(second) == 10
    assert versions_col.find_calls == 1
    assert meta_col.find_one_calls == 1

    # Explicit invalidation triggers fresh batched reload
    kb_loader.invalidate_kb_cache()
    third = asyncio.run(kb_loader.fetch_live_kb())
    assert len(third) == 10
    assert versions_col.find_calls == 2


# --- 5. Reference JSON upload & "similar form with changes" -----------------


def test_reference_json_upload_import_and_delta_adaptation(monkeypatch):
    async def fake_kb():
        return []

    monkeypatch.setattr(document_flow, "fetch_live_kb", fake_kb)
    monkeypatch.setattr(edit_flow, "fetch_live_kb", fake_kb)

    raw_bytes = json.dumps(_sample_form()).encode("utf-8")
    provider = _CountingStubProvider()

    # Blank instruction -> direct import (0 LLM calls)
    imported = asyncio.run(
        document_flow.run_document_flow(
            raw_bytes, "existing_app.json", "application/json", None, provider
        )
    )
    assert imported.status is generate_flow.GenerateStatus.PROPOSAL
    assert len(imported.form["sections"]) == 2
    assert len(provider.calls) == 0

    # Targeted delta on uploaded reference JSON -> runs edit_flow (even hits fast path!)
    adapted = asyncio.run(
        document_flow.run_document_flow(
            raw_bytes,
            "existing_app.json",
            "application/json",
            "Change the label of Applicant Mobile to Contact Phone",
            provider,
        )
    )
    assert adapted.status is generate_flow.GenerateStatus.PROPOSAL
    mob = next(
        f
        for f in adapted.form["sections"][0]["fields"]
        if f["id"] == "applicant_mobile"
    )
    assert mob["label"]["en"] == "Contact Phone"
    assert mob["label"]["pa"] == "ਮੋਬਾਈਲ ਨੰਬਰ"
    assert len(provider.calls) == 0


def test_reference_json_broad_redesign_calls_reference_adapt_llm(monkeypatch):
    async def fake_kb():
        return []

    monkeypatch.setattr(document_flow, "fetch_live_kb", fake_kb)

    canned = json.dumps(
        {
            "sections": [
                {
                    "id": "pension_applicant",
                    "title": {"en": "Pension Applicant"},
                    "fields": [
                        {
                            "id": "pensioner_name",
                            "type": "text",
                            "label": {"en": "Pensioner Name"},
                            "required": True,
                        }
                    ],
                }
            ],
            "crossFieldValidators": [],
        }
    )
    provider = _CountingStubProvider(response=canned)
    raw_bytes = json.dumps(_sample_form()).encode("utf-8")

    res = asyncio.run(
        document_flow.run_document_flow(
            raw_bytes,
            "reference.json",
            "application/json",
            "Design a similar form for Old Age Pension Scheme with Pensioner Name field",
            provider,
        )
    )
    assert res.status is generate_flow.GenerateStatus.PROPOSAL
    assert len(provider.calls) == 1
    assert "MODE: adapt_from_reference_form" in provider.calls[0][1]
    assert res.form["sections"][0]["id"] == "pension_applicant"


def test_instruction_is_reference_adapt_detection():
    assert document_flow.instruction_is_reference_adapt(
        "Design a similar form but remove father details and add bank account"
    )
    assert document_flow.instruction_is_reference_adapt(
        "Based on this document, rename Applicant Name to Beneficiary Name"
    )
    assert not document_flow.instruction_is_reference_adapt(None)
    assert not document_flow.instruction_is_reference_adapt(
        "Implement every section and field."
    )


_USER_DOC_PLUS_SECTIONS = (
    "Please create a form with the reference document provided.\n"
    "Add these sections and fields in that section according to the previous json "
    "with the reference document details :\n"
    "Sections - Beneficiary's eKYC, Document Upload, Beneficiary Details, "
    "Permanent address and correspondence address"
)


def test_add_sections_prompt_is_additive_delta_not_document_replace():
    assert document_flow.instruction_needs_spec_delta(_USER_DOC_PLUS_SECTIONS)
    assert document_flow.instruction_is_additive_only(_USER_DOC_PLUS_SECTIONS)
    assert not document_flow.instruction_needs_spec_delta(
        "Please create a form with the reference document provided."
    )
    assert not document_flow.instruction_is_additive_only(
        "Design a similar form but remove father details and add bank account"
    )


def test_doc_plus_sections_uses_kb_bundles_and_keeps_document_upload_delta():
    from app.kb.address_blocks import (
        CORRESPONDENCE_SECTION_ID,
        PERMANENT_SECTION_ID,
        requested_address_section_ids,
    )
    from app.kb.beneficiary_blocks import (
        DETAILS_SECTION_ID,
        EKYC_SECTION_ID,
        requested_beneficiary_section_ids,
    )
    from app.kb.core_pack import BUNDLES, POLICIES

    assert document_flow.instruction_requests_kb_bundles(_USER_DOC_PLUS_SECTIONS)
    assert requested_address_section_ids(_USER_DOC_PLUS_SECTIONS) == [
        PERMANENT_SECTION_ID,
        CORRESPONDENCE_SECTION_ID,
    ]
    assert requested_beneficiary_section_ids(_USER_DOC_PLUS_SECTIONS) == [
        EKYC_SECTION_ID,
        DETAILS_SECTION_ID,
    ]
    delta = document_flow.spec_delta_instruction(_USER_DOC_PLUS_SECTIONS)
    assert delta is not None
    assert "Document Upload" in delta
    assert "Permanent address" not in delta
    assert "Beneficiary Details" not in delta
    assert "eKYC" not in delta

    form = {
        "sections": [
            {
                "id": "affidavit_details",
                "title": {"en": "Affidavit Details"},
                "fields": [
                    {"id": "deponent_name", "type": "text", "label": {"en": "Name"}}
                ],
            }
        ]
    }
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
    updated, warnings = document_flow.apply_instruction_kb_bundles(
        form, _USER_DOC_PLUS_SECTIONS, live
    )
    ids = [s["id"] for s in updated["sections"]]
    assert ids == [
        "affidavit_details",
        PERMANENT_SECTION_ID,
        CORRESPONDENCE_SECTION_ID,
        EKYC_SECTION_ID,
        DETAILS_SECTION_ID,
    ]
    assert any("Knowledge Base bundle" in w for w in warnings)


def test_same_request_spec_delta_llm_skipped_by_default(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(
        document_flow,
        "get_settings",
        lambda: SimpleNamespace(doc_spec_llm_delta_on_upload=False),
    )

    async def boom(*_a, **_k):
        raise AssertionError("spec_delta LLM must not run on the same upload")

    monkeypatch.setattr(document_flow, "_apply_spec_delta_traced", boom)
    spec = object()
    out = asyncio.run(
        document_flow._maybe_apply_spec_delta(
            spec, "add a new section called Bank details", None
        )
    )
    assert out is spec
