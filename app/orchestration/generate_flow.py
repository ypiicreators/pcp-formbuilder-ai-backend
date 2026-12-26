"""
Generate-mode orchestration — description -> whole form.

Unlike Edit mode (which returns a small change-set applied to an existing form),
Generate mode asks the LLM to produce a COMPLETE form from a natural-language
description. The pipeline is shorter than edit — there is no context selection
and no change-set applier, because nothing exists yet:

    description
        -> build system + NL prompt
        -> provider.generate()      # LLM returns a WHOLE form object
        -> parse JSON               # a full form, not a change-set
        -> strip metadata           # keep the sections-first output contract
        -> validate_form (L1 + L2)  # reused; matters more here (free-form output)
        -> one bounded repair        # reuse the repair prompt
        -> return the form

The full form the LLM emits is the proposal itself; the frontend previews it and
applies it via loadFromJSON. Provider is INJECTABLE so it can be tested without
credentials; production passes the factory-built provider.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field as dc_field
from enum import Enum
from typing import Any

from app.config import get_settings
from app.core.change_set import (  # fence-tolerant JSON parse
    _loads_tolerant,
    coerce_form_column_types,
    coerce_form_static_option_values,
)
from app.core.form_autofix import ensure_form_l1_defaults
from app.kb.form_coercion import _fix_date_of_birth_fields
from app.kb.address_blocks import (
    CORRESPONDENCE_SECTION_ID,
    PERMANENT_SECTION_ID,
    address_bundle_key_from_kb,
    requested_address_section_ids,
)
from app.kb.beneficiary_blocks import (
    DETAILS_SECTION_ID,
    EKYC_SECTION_ID,
    NAME_PAIR_SECTION_ID,
    applicant_name_pair_section,
    beneficiary_bundle_key_from_kb,
    demographic_gender_age_dob_section,
    mobile_contact_section,
    prompt_is_basic_details_pack,
    prompt_is_name_plus_demographic_pack,
    requested_applicant_name_pair,
    requested_beneficiary_section_ids,
)
from app.core.form_merge import merge_generated_sections
from app.kb.binder import bind_kb_to_form
from app.kb.identity import apply_kb_field_ids, ensure_punjabi_pairs
from app.kb.loader import fetch_live_kb
from app.kb.prompt import build_kb_prompt_block
from app.kb.recommendations import apply_bundle
from app.prompts.contract_select import get_system_prompt_for_request
from app.prompts.system_prompt import get_system_prompt
from app.prompts.user_prompts import build_nl_prompt, build_repair_prompt
from app.providers.base import LLMError, LLMProvider
from app.validation.validator import validate_form

import logging

logger = logging.getLogger("app.orchestration.generate_flow")

#: Prompts that still need the LLM even when address/beneficiary bundles apply.
_FORCE_LLM_RE = re.compile(
    r"\b("
    r"mobile|e-?mail|document\s+upload|weapon|occupation|"
    r"declaration|pan\s*number|communication"
    r")\b",
    re.IGNORECASE,
)

_KB_SECTION_IDS = frozenset(
    {
        PERMANENT_SECTION_ID,
        CORRESPONDENCE_SECTION_ID,
        DETAILS_SECTION_ID,
        EKYC_SECTION_ID,
        NAME_PAIR_SECTION_ID,
    }
)

_REMAINDER_INSTRUCTION = """
The server already inserted canonical Knowledge Base sections (listed FIRST in the
final form). Emit ONLY additional sections for the rest of the requirement, in the
order the admin described them after those KB sections. Do NOT emit address, geo,
applicant name (applicant_name / applicant_name_pa), applicant_details, or
beneficiary_ekyc. For date of birth use type "date" with id date_of_birth; age
must be type "calculated" with formula calculateAge(date_of_birth) — never use
live_capture or beneficiary_photo for DOB. When you add English/Punjabi pairs:
enable transliteration on the ENGLISH field and set transliterationField to the
Punjabi field id. Do not enable transliteration on the Punjabi field.
"""


def prompt_is_kb_section_blocks_only(description: str | None) -> bool:
    """True when generate can be served from address, beneficiary, and/or name-pair KB."""
    from app.kb.nl_typos import normalize_section_prompt_typos

    text = normalize_section_prompt_typos(description or "")
    addr = requested_address_section_ids(text)
    ben = requested_beneficiary_section_ids(text)
    names = requested_applicant_name_pair(text)
    if not addr and not ben and not names:
        return False
    count_match = re.search(r"\b(\d+)\s+sections?\b", text, re.IGNORECASE)
    if count_match:
        want = int(count_match.group(1))
        got = len(addr) + len(ben) + (1 if names else 0)
        if got < want:
            return False
    if _FORCE_LLM_RE.search(text):
        return False
    # Gender/DOB/etc. are not in the name-pair pack (they are in full applicant_details).
    if not ben and re.search(
        r"\b(gender|date\s+of\s+birth|\bdob\b|father|mother|spouse|photo)\b",
        text,
        re.IGNORECASE,
    ):
        return False
    return True

#: Top-level metadata keys the AI must not own (plan v3 §0/§5). Stripped from the
#: generated form so the output matches the sections-first contract; the admin
#: sets metadata manually.
_METADATA_KEYS = ("serviceCode", "title", "description", "category", "version")


class GenerateStatus(str, Enum):
    PROPOSAL = "proposal"     # success: a full form ready for review
    FAILED = "failed"         # unrecoverable after the repair budget


@dataclass
class GenerateResult:
    status: GenerateStatus
    form: dict[str, Any] | None = None
    warnings: list[str] = dc_field(default_factory=list)
    errors: list[str] = dc_field(default_factory=list)
    kb_snapshot: list[dict[str, Any]] | None = None


# Heavy generate stays on Sonnet even when the prompt is short.
_HEAVY_GENERATE_RE = re.compile(
    r"\b("
    r"table|computed_table|ocr|upload|aadhaar|aadhar|ekyc|datasource|"
    r"form for|application for|scheme|certificate|\bservice\b"
    r")\b",
    re.IGNORECASE,
)


def should_use_fast_generate(description: str, prompt_tier: str) -> bool:
    """Haiku for small NL generate; Sonnet for open-ended / advanced forms."""
    tier = (prompt_tier or "").strip()
    if tier in ("core_only", "standard"):
        return True
    text = (description or "").strip()
    if not text or len(text) > 600:
        return False
    if _HEAVY_GENERATE_RE.search(text):
        return False
    return tier in ("advanced", "full")


def _apply_kb_bundles(
    kb_snapshot: list,
    *,
    addr_ids: list[str],
    ben_ids: list[str],
    name_pair: bool = False,
) -> tuple[dict[str, Any], list[str], list[str]]:
    form: dict[str, Any] = {"sections": []}
    warnings: list[str] = []
    missing: list[str] = []
    if name_pair and not ben_ids:
        form["sections"].append(applicant_name_pair_section())
        warnings.append("Inserted Applicant Name (English/Punjabi) from the Knowledge Base.")
        logger.info("generate_flow: applicant_name pair from KB (0 LLM tokens)")
    if ben_ids:
        bundle_key = beneficiary_bundle_key_from_kb(kb_snapshot)
        if bundle_key:
            form, ben_warnings = apply_bundle(
                form,
                kb_snapshot,
                bundle_key,
                only_section_ids=ben_ids,
            )
            warnings.extend(ben_warnings)
            logger.info(
                "generate_flow: form from KB beneficiary bundle %s (0 LLM tokens)",
                bundle_key,
            )
        else:
            logger.warning(
                "generate_flow: beneficiary sections requested but KB bundle is "
                "not published; falling back to LLM"
            )
            missing.append("beneficiary bundle missing")
    if addr_ids:
        bundle_key = address_bundle_key_from_kb(kb_snapshot)
        if bundle_key:
            form, addr_warnings = apply_bundle(
                form,
                kb_snapshot,
                bundle_key,
                only_section_ids=addr_ids,
            )
            warnings.extend(addr_warnings)
            logger.info(
                "generate_flow: form from KB address bundle %s (0 LLM tokens)",
                bundle_key,
            )
        else:
            logger.warning(
                "generate_flow: address sections requested but KB bundle is not "
                "published; falling back to LLM"
            )
            missing.append("address bundle missing")
    missing.extend(
        w
        for w in warnings
        if "not in the published knowledge base" in w or "has no payload" in w
    )
    return form, warnings, missing


def _drop_kb_duplicate_sections(form: dict[str, Any]) -> dict[str, Any]:
    sections = [
        s
        for s in (form.get("sections") or [])
        if isinstance(s, dict) and s.get("id") not in _KB_SECTION_IDS
    ]
    return {**form, "sections": sections}


async def _llm_generate_form(
    description: str,
    provider: LLMProvider,
    *,
    fast_provider: LLMProvider | None,
    system_prompt: str,
    prompt_tier: str,
    user_prompt: str,
    kb_snapshot: list | None,
    max_repair_attempts: int,
    punjabi_pairs: bool = True,
) -> GenerateResult:
    use_fast = fast_provider is not None and should_use_fast_generate(
        description, prompt_tier
    )
    first_provider = fast_provider if use_fast else provider
    logger.info(
        "generate_flow: tier=%s first=%s sys_chars=%d user_chars=%d",
        prompt_tier,
        getattr(first_provider, "_model", None)
        or getattr(first_provider, "name", type(first_provider).__name__),
        len(system_prompt),
        len(user_prompt),
    )
    try:
        raw = await first_provider.generate(system_prompt, user_prompt)
    except LLMError as exc:
        return GenerateResult(status=GenerateStatus.FAILED, errors=[f"LLM call failed: {exc}"])

    outcome = _parse_and_validate(
        raw,
        kb_snapshot=kb_snapshot,
        user_text=description,
        punjabi_pairs=punjabi_pairs,
    )
    if outcome.ok:
        return GenerateResult(
            status=GenerateStatus.PROPOSAL,
            form=outcome.form,
            warnings=outcome.warnings,
            kb_snapshot=kb_snapshot,
        )

    attempts = 0
    last_errors = outcome.errors
    last_raw = raw
    while attempts < max_repair_attempts:
        attempts += 1
        repair_prompt = build_repair_prompt(last_raw, last_errors, is_edit_mode=False)
        try:
            last_raw = await provider.generate(system_prompt, repair_prompt)
        except LLMError as exc:
            return GenerateResult(
                status=GenerateStatus.FAILED, errors=[f"LLM repair call failed: {exc}"]
            )
        outcome = _parse_and_validate(
            last_raw,
            kb_snapshot=kb_snapshot,
            user_text=description,
            punjabi_pairs=punjabi_pairs,
        )
        if outcome.ok:
            return GenerateResult(
                status=GenerateStatus.PROPOSAL,
                form=outcome.form,
                warnings=outcome.warnings,
                kb_snapshot=kb_snapshot,
            )
        last_errors = outcome.errors

    return GenerateResult(status=GenerateStatus.FAILED, errors=last_errors)


async def run_generate_flow(
    description: str,
    provider: LLMProvider,
    *,
    max_repair_attempts: int | None = None,
    fast_provider: LLMProvider | None = None,
) -> GenerateResult:
    """Generate a complete form from `description` using `provider`.

    Small/standard prompts use `fast_provider` (Haiku) for the first call.
    L1/L2 validation is unchanged. Repair always uses the primary provider
    (Sonnet) so invalid JSON is not returned to the canvas.
    """
    if max_repair_attempts is None:
        max_repair_attempts = get_settings().max_repair_attempts

    kb_snapshot = await fetch_live_kb()

    if prompt_is_basic_details_pack(description):
        form = {
            "sections": [
                applicant_name_pair_section(),
                demographic_gender_age_dob_section(),
                mobile_contact_section(),
            ]
        }
        ensure_form_l1_defaults(form)
        outcome = validate_form(form)
        if not outcome.ok:
            return GenerateResult(
                status=GenerateStatus.FAILED,
                errors=outcome.error_messages(),
                kb_snapshot=kb_snapshot,
            )
        logger.info(
            "generate_flow: basic details pack (name + demographic + mobile, 0 LLM tokens)"
        )
        return GenerateResult(
            status=GenerateStatus.PROPOSAL,
            form=form,
            warnings=[
                "Inserted Basic Details (name, demographic fields, and mobile) "
                "from the Knowledge Base."
            ],
            kb_snapshot=kb_snapshot,
        )

    if prompt_is_name_plus_demographic_pack(description):
        form = {
            "sections": [
                applicant_name_pair_section(),
                demographic_gender_age_dob_section(),
            ]
        }
        ensure_form_l1_defaults(form)
        outcome = validate_form(form)
        if not outcome.ok:
            return GenerateResult(
                status=GenerateStatus.FAILED,
                errors=outcome.error_messages(),
                kb_snapshot=kb_snapshot,
            )
        logger.info(
            "generate_flow: applicant name + demographic pack (0 LLM tokens)"
        )
        return GenerateResult(
            status=GenerateStatus.PROPOSAL,
            form=form,
            warnings=[
                "Inserted Applicant Name and Demographic Details from the Knowledge Base."
            ],
            kb_snapshot=kb_snapshot,
        )

    addr_ids = requested_address_section_ids(description)
    ben_ids = requested_beneficiary_section_ids(description)
    kb_form, kb_warnings, kb_missing = _apply_kb_bundles(
        kb_snapshot,
        addr_ids=addr_ids,
        ben_ids=ben_ids,
        name_pair=requested_applicant_name_pair(description),
    )
    blocks_only = prompt_is_kb_section_blocks_only(description)
    if blocks_only and kb_form.get("sections") and not kb_missing:
        return GenerateResult(
            status=GenerateStatus.PROPOSAL,
            form=kb_form,
            warnings=kb_warnings,
            kb_snapshot=kb_snapshot,
        )

    remainder = bool(kb_form.get("sections")) and not blocks_only and not kb_missing
    kb_block = build_kb_prompt_block(kb_snapshot, description, mode="generate")
    system_prompt, prompt_tier = get_system_prompt_for_request(
        description, mode="generate"
    )
    user_prompt = build_nl_prompt(description)
    if kb_block:
        user_prompt = f"{user_prompt}\n\n{kb_block}"
    if remainder:
        user_prompt = f"{user_prompt}\n{_REMAINDER_INSTRUCTION}"

    llm = await _llm_generate_form(
        description,
        provider,
        fast_provider=fast_provider,
        system_prompt=system_prompt,
        prompt_tier=prompt_tier,
        user_prompt=user_prompt,
        kb_snapshot=kb_snapshot,
        max_repair_attempts=max_repair_attempts,
    )
    if llm.status is GenerateStatus.FAILED:
        return llm

    if remainder:
        extra = _drop_kb_duplicate_sections(llm.form or {"sections": []})
        extra_sections = extra.get("sections") or []
        if not extra_sections:
            return GenerateResult(
                status=GenerateStatus.FAILED,
                errors=[
                    "The model did not return the extra fields (only Knowledge Base "
                    "sections were available). Retry the prompt."
                ],
                kb_snapshot=kb_snapshot,
            )
        merged, merge_warnings = merge_generated_sections(kb_form, extra)
        ensure_form_l1_defaults(merged)
        merged, dob_notes = _fix_date_of_birth_fields(merged)
        kb_warnings = kb_warnings + dob_notes + merge_warnings
        logger.info(
            "generate_flow: merged %d extra section(s) with %d KB section(s)",
            len(extra_sections),
            len(kb_form.get("sections") or []),
        )
        return GenerateResult(
            status=GenerateStatus.PROPOSAL,
            form=merged,
            warnings=(llm.warnings or []) + kb_warnings,
            kb_snapshot=kb_snapshot,
        )

    return llm


# --- Internal: parse -> strip metadata -> validate --------------------------


@dataclass
class _Outcome:
    ok: bool
    form: dict[str, Any] | None = None
    warnings: list[str] = dc_field(default_factory=list)
    errors: list[str] = dc_field(default_factory=list)


def _parse_and_validate(
    raw: str,
    *,
    kb_snapshot: list | None = None,
    user_text: str = "",
    kb_identity: list | None = None,
    punjabi_pairs: bool = False,
) -> _Outcome:
    obj, err = _loads_tolerant(raw)
    if err:
        return _Outcome(ok=False, errors=[f"could not parse form JSON: {err}"])
    if not isinstance(obj, dict) or not isinstance(obj.get("sections"), list):
        return _Outcome(ok=False, errors=["output must be a form object with a 'sections' array"])

    form = _strip_metadata(obj)
    coerce_form_column_types(form)
    coerce_form_static_option_values(form)
    kb_warnings: list[str] = []
    identity_src = kb_identity if kb_identity is not None else kb_snapshot
    if identity_src:
        form, id_warnings = apply_kb_field_ids(form, identity_src)
        kb_warnings.extend(id_warnings)
        if punjabi_pairs:
            form, pair_warnings = ensure_punjabi_pairs(form)
            kb_warnings.extend(pair_warnings)
    ensure_form_l1_defaults(form)
    if kb_snapshot:
        form, bind_warnings = bind_kb_to_form(form, kb_snapshot, user_text)
        kb_warnings.extend(bind_warnings)
    form, dob_notes = _fix_date_of_birth_fields(form)
    kb_warnings.extend(dob_notes)

    from app.core.form_merge import ensure_unique_field_ids

    form, dedupe_warnings = ensure_unique_field_ids(form)
    kb_warnings.extend(dedupe_warnings)

    result = validate_form(form)
    if not result.ok:
        return _Outcome(ok=False, errors=result.error_messages())
    return _Outcome(
        ok=True,
        form=form,
        warnings=kb_warnings + result.warning_messages(),
    )


def _strip_metadata(form: dict[str, Any]) -> dict[str, Any]:
    """Return a copy with backend-owned metadata keys removed."""
    return {k: v for k, v in form.items() if k not in _METADATA_KEYS}
