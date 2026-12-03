"""Contract subsetting for system prompts — keep full manual when unsure."""

from app.prompts.constants import FEATURE_CONTRACTS, render_feature_contracts
from app.prompts.contract_select import all_contract_names, select_contract_names
from app.prompts.system_prompt import CONTRACTS_HEADER, get_system_prompt, SYSTEM_PROMPT
from app.providers.anthropic import AnthropicProvider


def test_all_names_match_contracts():
    assert all_contract_names() == [f["name"] for f in FEATURE_CONTRACTS]


def test_document_and_open_generate_keep_every_chapter():
    full = all_contract_names()
    assert select_contract_names("anything", mode="document") == full
    assert select_contract_names("create a form for domicile certificate") == full
    assert select_contract_names("build the complete service application") == full


def test_narrow_name_section_omits_table_and_ocr():
    names = select_contract_names(
        "create a section with the applicant name english and punjabi",
        mode="generate",
    )
    assert "Transliteration (script conversion, e.g. English -> Punjabi)" in names
    assert "Table field configuration (row actions, keys, validators, columns)" not in names
    assert "File upload / live capture" not in names
    slim = get_system_prompt(
        "create a section with the applicant name english and punjabi",
        mode="generate",
    )
    assert CONTRACTS_HEADER in slim
    assert len(slim) < len(SYSTEM_PROMPT) * 0.6
    assert "transliterationField" in slim
    assert "enableBlurDetection" not in slim


def test_edit_includes_table_when_form_already_has_one():
    form = {
        "sections": [
            {
                "id": "s1",
                "title": {"en": "S"},
                "fields": [
                    {
                        "id": "income_table",
                        "type": "table",
                        "label": {"en": "Income"},
                        "columns": [{"id": "amt", "type": "number", "label": {"en": "Amt"}}],
                    }
                ],
            }
        ]
    }
    names = select_contract_names("make amount required", mode="edit", form=form)
    assert "Table field configuration (row actions, keys, validators, columns)" in names


def test_render_filter_falls_back_when_empty():
    text = render_feature_contracts(["not a real contract"])
    assert "Transliteration" in text
    assert "Computed table" in text


def test_anthropic_splits_form_system_for_cache():
    p = AnthropicProvider(
        api_key="test",
        model="claude-sonnet-5",
        api_version="2023-06-01",
        base_url="https://api.anthropic.com",
        prompt_cache=True,
    )
    blocks = p._system_payload(SYSTEM_PROMPT)
    assert isinstance(blocks, list) and len(blocks) == 2
    assert blocks[0]["cache_control"] == {"type": "ephemeral"}
    assert blocks[1]["text"].startswith(CONTRACTS_HEADER)
    workflow = p._system_payload("You are a workflow editor.")
    assert isinstance(workflow, list) and len(workflow) == 1
    off = AnthropicProvider(
        api_key="test",
        model="x",
        api_version="2023-06-01",
        base_url="https://api.anthropic.com",
        prompt_cache=False,
    )
    assert off._system_payload(SYSTEM_PROMPT) == SYSTEM_PROMPT
