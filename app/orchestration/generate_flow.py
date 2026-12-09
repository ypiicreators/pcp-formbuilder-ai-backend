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
from app.kb.address_blocks import (
    address_bundle_key_from_kb,
    requested_address_section_ids,
)
from app.kb.beneficiary_blocks import (
    beneficiary_bundle_key_from_kb,
    requested_beneficiary_section_ids,
)
from app.kb.binder import bind_kb_to_form
from app.kb.identity import apply_kb_field_ids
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


def prompt_is_kb_section_blocks_only(description: str | None) -> bool:
    """True when generate can be served from address and/or beneficiary KB bundles."""
    text = description or ""
    if not requested_address_section_ids(text) and not requested_beneficiary_section_ids(
        text
    ):
        return False
    return not bool(_FORCE_LLM_RE.search(text))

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


async def run_generate_flow(
    description: str,
    provider: LLMProvider,
    *,
    max_repair_attempts: int | None = None,
) -> GenerateResult:
    """Generate a complete form from `description` using `provider`."""
    if max_repair_attempts is None:
        max_repair_attempts = get_settings().max_repair_attempts

    kb_snapshot = await fetch_live_kb()
    addr_ids = requested_address_section_ids(description)
    ben_ids = requested_beneficiary_section_ids(description)
    if prompt_is_kb_section_blocks_only(description):
        form: dict[str, Any] = {"sections": []}
        warnings: list[str] = []
        missing: list[str] = []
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
        missing.extend(
            w
            for w in warnings
            if "not in the published knowledge base" in w or "has no payload" in w
        )
        if form.get("sections") and not missing:
            return GenerateResult(
                status=GenerateStatus.PROPOSAL,
                form=form,
                warnings=warnings,
                kb_snapshot=kb_snapshot,
            )

    kb_block = build_kb_prompt_block(kb_snapshot, description, mode="generate")

    system_prompt, prompt_tier = get_system_prompt_for_request(
        description, mode="generate"
    )
    user_prompt = build_nl_prompt(description)
    if kb_block:
        user_prompt = f"{user_prompt}\n\n{kb_block}"

    logger.info(
        "generate_flow: tier=%s sys_chars=%d user_chars=%d",
        prompt_tier,
        len(system_prompt),
        len(user_prompt),
    )

    # --- First LLM call ---------------------------------------------------
    try:
        raw = await provider.generate(system_prompt, user_prompt)
    except LLMError as exc:
        return GenerateResult(status=GenerateStatus.FAILED, errors=[f"LLM call failed: {exc}"])

    outcome = _parse_and_validate(raw, kb_snapshot=kb_snapshot, user_text=description)
    if outcome.ok:
        return GenerateResult(
            status=GenerateStatus.PROPOSAL,
            form=outcome.form,
            warnings=outcome.warnings,
            kb_snapshot=kb_snapshot,
        )

    # --- Bounded repair ---------------------------------------------------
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
            last_raw, kb_snapshot=kb_snapshot, user_text=description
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
) -> _Outcome:
    obj, err = _loads_tolerant(raw)
    if err:
        return _Outcome(ok=False, errors=[f"could not parse form JSON: {err}"])
    if not isinstance(obj, dict) or not isinstance(obj.get("sections"), list):
        return _Outcome(ok=False, errors=["output must be a form object with a 'sections' array"])

    form = _strip_metadata(obj)
    coerce_form_column_types(form)
    coerce_form_static_option_values(form)
    ensure_form_l1_defaults(form)
    kb_warnings: list[str] = []
    if kb_identity:
        # KB-pinned ids (e.g. applying_for_yourself) must be in place before the
        # business rules run, otherwise a model-chosen id fails validation.
        form, id_warnings = apply_kb_field_ids(form, kb_identity)
        kb_warnings.extend(id_warnings)
    if kb_snapshot:
        form, kb_warnings = bind_kb_to_form(form, kb_snapshot, user_text)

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
