"""Typo-tolerant KB section detection for NL generate."""

from app.kb.address_blocks import (
    CORRESPONDENCE_SECTION_ID,
    PERMANENT_SECTION_ID,
    requested_address_section_ids,
)
from app.kb.beneficiary_blocks import DETAILS_SECTION_ID, requested_beneficiary_section_ids
from app.orchestration.generate_flow import prompt_is_kb_section_blocks_only

TYPO_THREE_SECTIONS = (
    "Create a new form with 3 sections : "
    "Benificiary deatils, permanent address, coresspondence address"
)


def test_typo_prompt_finds_all_three_kb_sections():
    assert requested_beneficiary_section_ids(TYPO_THREE_SECTIONS) == [DETAILS_SECTION_ID]
    assert requested_address_section_ids(TYPO_THREE_SECTIONS) == [
        PERMANENT_SECTION_ID,
        CORRESPONDENCE_SECTION_ID,
    ]
    assert prompt_is_kb_section_blocks_only(TYPO_THREE_SECTIONS)