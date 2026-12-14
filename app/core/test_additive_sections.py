"""Additive section merge on large imported forms."""

from __future__ import annotations

import asyncio
import copy

from app.core.additive_sections import merge_new_sections_at_start
from app.kb.beneficiary_blocks import (
    applicant_name_pair_section,
    demographic_gender_age_dob_section,
)
from app.orchestration.edit_flow import EditStatus, run_edit_flow


def _large_base() -> dict:
    sections = [
        {"id": f"sec_{i}", "title": {"en": f"S{i}", "pa": ""}, "fields": []}
        for i in range(6)
    ]
    sections[0]["fields"] = [{"id": "legacy_field", "type": "text", "label": {"en": "X"}}]
    return {"sections": sections}


def test_merge_prepends_only_new_sections():
    base = _large_base()
    gen = {
        "sections": [
            applicant_name_pair_section(),
            demographic_gender_age_dob_section(),
        ]
    }
    merged, n = merge_new_sections_at_start(base, gen)
    assert n == 2
    assert merged is not None
    assert merged["sections"][0]["id"] == "applicant_name_section"
    assert merged["sections"][2]["id"] == "sec_0"
    assert len(merged["sections"]) == 8


class _NoLLM:
    async def generate(self, *_a, **_k):
        raise AssertionError("edit LLM should not run")


def test_edit_large_form_additive_fast_path(monkeypatch):
    async def fake_kb():
        return []

    monkeypatch.setattr("app.orchestration.generate_flow.fetch_live_kb", fake_kb)
    monkeypatch.setattr("app.orchestration.edit_flow.fetch_live_kb", fake_kb)

    prompt = (
        "create a section with the applicant name english and punjabi and "
        "create one more new section with gender dropdown, age field and date of birth field"
    )
    base = copy.deepcopy(_large_base())
    res = asyncio.run(
        run_edit_flow(base, prompt, _NoLLM(), fast_provider=_NoLLM())
    )
    assert res.status is EditStatus.PROPOSAL, res.errors
    ids = [s["id"] for s in res.form["sections"]]
    assert ids[0] == "applicant_name_section"
    assert "demographic_details_section" in ids
    assert "sec_0" in ids