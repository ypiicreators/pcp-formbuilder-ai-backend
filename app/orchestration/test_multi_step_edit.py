"""Multi-step combined edit prompts."""

from __future__ import annotations

import asyncio

from app.core.paste_section import extract_pasted_fields, merge_fields_into_section
from app.orchestration.multi_step_edit import (
    should_run_multi_step_edit,
    split_instruction_segments as split_segments,
)
from app.orchestration.edit_flow import EditStatus, run_edit_flow
from app.providers.base import LLMProvider


def test_split_four_segments_like_untitled_7():
    raw = (
        "In this JSON add the Below Fields in this Section service_details_licensee "
        '{"id": "company_name", "type": "text", "label": {"en": "Co"}} '
        "and update the full Section and below is the Full section Details "
        '"other_particulars_applicant" '
        '{"id": "other_particulars_applicant", "title": {"en": "O"}, '
        '"fields": [{"id": "whether_convicted", "type": "radio", '
        '"label": {"en": "Q"}, "options": [{"value": "YES", "label": {"en": "Y"}}]}]} '
        "and Please add the Below list in the Custom Object "
        '"CustomObject.formvalues.company_name": "company_name" '
        'and add the below fields in the "lock_filled_fields_conditional" '
        "company_name, company_pan"
    )
    parts = split_segments(raw)
    assert len(parts) == 4
    assert should_run_multi_step_edit(raw, target_field_ids=None)


def test_merge_fields_into_section():
    form = {
        "sections": [
            {
                "id": "service_details_licensee",
                "fields": [{"id": "existing", "type": "text", "label": {"en": "E"}}],
            }
        ]
    }
    fields = extract_pasted_fields(
        'add Below Fields Section service_details_licensee {"id": "company_name", "type": "text", "label": {"en": "Co"}}'
    )
    assert len(fields) == 1
    n = merge_fields_into_section(form, "service_details_licensee", fields)
    assert n == 1
    ids = [f["id"] for f in form["sections"][0]["fields"]]
    assert "company_name" in ids
    assert "existing" in ids


def _api_form() -> dict:
    return {
        "sections": [
            {
                "id": "service_details_licensee",
                "fields": [],
            },
            {
                "id": "other_particulars_applicant",
                "fields": [
                    {
                        "id": "whether_convicted",
                        "type": "radio",
                        "label": {"en": "Old"},
                        "options": [{"value": "YES", "label": {"en": "Yes"}}],
                    },
                ],
            },
            {
                "id": "registration",
                "fields": [
                    {
                        "id": "fetch",
                        "type": "api_trigger",
                        "label": {"en": "Fetch"},
                        "api_config": {"endpoint": "api/x", "auto_fill_mapping": {}},
                    }
                ],
            },
        ]
    }


class _Boom(LLMProvider):
    name = "boom"

    async def generate(self, *_a, **_k):
        raise AssertionError("LLM must not run for full deterministic multi-step")


def test_multi_step_runs_without_llm():
    prompt = (
        "In this JSON add the Below Fields in this Section service_details_licensee "
        '{"id": "company_name", "type": "text", "label": {"en": "Co", "pa": ""}} '
        "and update the full Section and below is the Full section Details "
        '"other_particulars_applicant" '
        '{"id": "other_particulars_applicant", "title": {"en": "New"}, '
        '"fields": [{"id": "whether_convicted", "type": "radio", '
        '"label": {"en": "Q"}, "options": [{"value": "YES", "label": {"en": "Y"}}]}]} '
        "and Please add the Below list in the Custom Object "
        '"CustomObject.formvalues.company_name": "company_name" '
        'and add the below fields in the "lock_filled_fields_conditional" '
        "company_name, company_pan"
    )
    res = asyncio.run(run_edit_flow(_api_form(), prompt, _Boom()))
    assert res.status is EditStatus.PROPOSAL, res.errors
    by_sec = {s["id"]: s for s in res.form["sections"]}
    fids = [f["id"] for f in by_sec["service_details_licensee"]["fields"]]
    assert "company_name" in fids
    assert by_sec["other_particulars_applicant"]["title"]["en"] == "New"
    cfg = by_sec["registration"]["fields"][0]["api_config"]
    assert cfg["auto_fill_mapping"]["CustomObject.formvalues.company_name"] == "company_name"
    assert "company_name" in cfg["lock_filled_fields_conditional"]
    assert any("multi" in w.lower() or "step" in w.lower() for w in res.warnings)