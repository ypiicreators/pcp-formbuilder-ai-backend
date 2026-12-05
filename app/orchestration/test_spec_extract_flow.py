"""LLM spec extract: unknown layouts become the same ParsedFieldSpec."""

import asyncio
import json

from app.orchestration.spec_extract_flow import extract_spec_from_document
from app.providers.base import LLMProvider


class _SpecStub(LLMProvider):
    name = "stub"

    async def generate(self, system_prompt, user_prompt, attachments=None, *, max_tokens=None):
        assert "field SPEC" in system_prompt or "FIELD SPEC" in system_prompt
        return json.dumps(
            {
                "serviceName": "Firearms",
                "sections": [
                    {
                        "title": "Application Details",
                        "fields": [{"name": "Applicant Name", "type": "text"}],
                    },
                    {
                        "title": "Service Details",
                        "fields": [
                            {"name": "Nomenclature", "type": "select"},
                            {"name": "Business Address", "type": "text"},
                        ],
                    },
                    {
                        "title": "Documents",
                        "fields": [{"name": "Application Form", "type": "file"}],
                    },
                ],
            }
        )


class _TruncThenOk(_SpecStub):
    def __init__(self):
        self.calls = 0
        self.caps: list = []

    async def generate(self, system_prompt, user_prompt, attachments=None, *, max_tokens=None):
        self.calls += 1
        self.caps.append(max_tokens)
        if self.calls == 1:
            return "not json at all"
        return await super().generate(system_prompt, user_prompt, attachments, max_tokens=max_tokens)


def test_extract_retries_after_truncated_json():
    provider = _TruncThenOk()
    parsed = asyncio.run(
        extract_spec_from_document(
            provider,
            extracted_text="not a pipe table at all",
            instruction=None,
        )
    )
    assert parsed is not None
    assert provider.calls == 2
    assert provider.caps[0] < provider.caps[1]
    assert [s.title for s in parsed.sections] == [
        "Application Details",
        "Service Details",
        "Documents",
    ]


def test_salvage_truncated_compact_json():
    from app.orchestration.spec_extract_flow import _loads_spec_json

    raw = '{"serviceName":null,"sections":[{"title":"A","fields":[["Name","text"],["Age"'
    obj, err = _loads_spec_json(raw)
    assert err == ""
    assert obj["sections"][0]["title"] == "A"
    assert obj["sections"][0]["fields"][0] == ["Name", "text"]


def test_extract_spec_from_freeform_text():
    parsed = asyncio.run(
        extract_spec_from_document(
            _SpecStub(),
            extracted_text="random write-up, not a pipe table",
            instruction="frame json from the table",
        )
    )
    assert parsed is not None
    assert [s.title for s in parsed.sections] == [
        "Application Details",
        "Service Details",
        "Documents",
    ]
    assert [f.name for f in parsed.sections[1].fields] == [
        "Nomenclature",
        "Business Address",
    ]
