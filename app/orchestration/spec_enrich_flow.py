"""
Parse -> skeleton -> one slim enrich call (fast, low tokens).

If enrich/repair still fails, return errors by default (valid JSON only).
Section-by-section LLM fallback is opt-in via DOC_SPEC_SECTION_FALLBACK.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, AsyncIterator, Callable

from app.core.doc_trace import stage
from app.config import get_settings
from app.core.doc_spec_parser import SpecCrossFieldValidator, SpecSection
from app.core.enrich_patch import (
    all_field_ids,
    compact_fields_for_prompt,
    fields_needing_enrich,
    kb_scope_text,
    materialize_enrich_output,
)
from app.core.spec_skeleton import (
    build_spec_skeleton,
    skeleton_field_counts,
)
from app.orchestration.generate_flow import (
    GenerateResult,
    GenerateStatus,
    _Outcome,
    _parse_and_validate,
)
from app.kb.binder import bind_kb_to_form
from app.kb.prompt import KbPromptContext
from app.orchestration.spec_document_flow import section_scope_text
from app.prompts.spec_enrich_prompts import (
    build_spec_enrich_system_prompt,
    build_spec_enrich_user_prompt,
    build_spec_repair_full_system_prompt,
)
from app.prompts.user_prompts import build_repair_prompt
from app.orchestration.progress import creating_section, event as progress_event, validating_section
from app.providers.base import LLMError, LLMProvider

logger = logging.getLogger("app.orchestration.spec_enrich_flow")

_SECTION_FALLBACK_HINT = (
    "Section-by-section generation is off to control token cost. "
    "Use a numbered field-spec table and try again, or set "
    "DOC_SPEC_SECTION_FALLBACK=true."
)

Finalize = Callable[
    [dict[str, Any] | None, list[str], dict[str, Any] | None], GenerateResult
]


def _bind_geo_on_skeleton(
    skeleton: dict[str, Any],
    sections: list[SpecSection],
    kb: KbPromptContext | None,
    warnings: list[str],
) -> dict[str, Any]:
    """Apply datasources before enrich so the model does not invent static geo options."""
    if not kb or not kb.entries:
        return skeleton
    bound, notes = bind_kb_to_form(
        skeleton, kb.entries, section_scope_text(sections)
    )
    warnings.extend(notes)
    return bound


async def run_spec_enrich_flow(
    sections: list[SpecSection],
    provider: LLMProvider,
    instruction: str | None,
    *,
    finalize: Finalize,
    base_form: dict[str, Any] | None = None,
    max_repair_attempts: int | None = None,
    service_name: str | None = None,
    cross_field_validators: list[SpecCrossFieldValidator] | None = None,
    kb: KbPromptContext | None = None,
) -> GenerateResult:
    settings = get_settings()
    if max_repair_attempts is None:
        max_repair_attempts = settings.max_repair_attempts

    started = time.monotonic()
    with stage(logger, "skeleton", sections=len(sections)) as st:
        skeleton, manifest, skel_warnings = build_spec_skeleton(
            sections,
            service_name=service_name,
            cross_field_validators=cross_field_validators,
            identity=kb.identity_for if kb else None,
        )
        skeleton = _bind_geo_on_skeleton(skeleton, sections, kb, skel_warnings)
        st["fields"] = len(manifest)
        st["warnings"] = len(skel_warnings)

    need_ids, kb_block, user = _enrich_prompt_parts(
        skeleton, manifest, sections, instruction, kb
    )
    if not need_ids:
        logger.info("spec_enrich: skip LLM (all fields already complete)")
        enriched, enrich_warnings, ok = skeleton, [], True
    else:
        enriched, enrich_warnings, ok = await _enrich_once(
            skeleton,
            manifest,
            sections,
            provider,
            instruction,
            max_repair_attempts=max_repair_attempts,
            max_tokens=settings.doc_spec_enrich_max_tokens,
            kb_block=kb_block,
            kb_entries=kb.entries if kb else None,
            user_prompt=user,
        )
    if not ok or enriched is None:
        return await _after_enrich_failure(
            sections,
            provider,
            instruction,
            finalize,
            base_form,
            max_repair_attempts,
            reason="enrich call failed",
            errors=None,
            kb=kb,
        )

    outcome = _validate_enriched(sections, enriched, kb_entries=kb.entries if kb else None)
    if not outcome.ok:
        repaired = await _repair_full_form(
            sections,
            enriched,
            provider,
            outcome.errors,
            max_repair_attempts,
            max_tokens=settings.doc_spec_repair_max_tokens,
            kb_block=kb_block,
            kb_entries=kb.entries if kb else None,
        )
        if repaired is not None:
            outcome = _validate_enriched(
                sections, repaired, kb_entries=kb.entries if kb else None
            )

    if outcome.ok and outcome.form:
        warnings = skel_warnings + enrich_warnings + outcome.warnings
        warnings.insert(
            0,
            f"Built {len(sections)} section(s) via skeleton + enrich in "
            f"{time.monotonic() - started:.1f}s.",
        )
        logger.info(
            "spec_enrich_flow: SUCCESS sections=%d total=%.1fs",
            len(sections),
            time.monotonic() - started,
        )
        return finalize(outcome.form, warnings, base_form)

    return await _after_enrich_failure(
        sections,
        provider,
        instruction,
        finalize,
        base_form,
        max_repair_attempts,
        reason="; ".join(outcome.errors[:3]) if outcome.errors else "validation failed",
        errors=outcome.errors,
        kb=kb,
    )


async def run_spec_enrich_flow_stream(
    sections: list[SpecSection],
    provider: LLMProvider,
    instruction: str | None,
    *,
    finalize: Finalize,
    base_form: dict[str, Any] | None = None,
    max_repair_attempts: int | None = None,
    service_name: str | None = None,
    cross_field_validators: list[SpecCrossFieldValidator] | None = None,
    kb: KbPromptContext | None = None,
) -> AsyncIterator[tuple[str, Any]]:
    settings = get_settings()
    if max_repair_attempts is None:
        max_repair_attempts = settings.max_repair_attempts

    started = time.monotonic()
    total = len(sections)
    yield progress_event(
        "skeleton",
        f"Creating {total} section{'s' if total != 1 else ''} from the document…",
        sections=total,
    )
    for i, sec in enumerate(sections, start=1):
        yield creating_section(i, total, sec.title)
    with stage(logger, "skeleton", sections=len(sections)) as st:
        skeleton, manifest, skel_warnings = build_spec_skeleton(
            sections,
            service_name=service_name,
            cross_field_validators=cross_field_validators,
            identity=kb.identity_for if kb else None,
        )
        skeleton = _bind_geo_on_skeleton(skeleton, sections, kb, skel_warnings)
        st["fields"] = len(manifest)
        st["warnings"] = len(skel_warnings)
    yield ("partial", skeleton)

    need_ids, kb_block, user = _enrich_prompt_parts(
        skeleton, manifest, sections, instruction, kb
    )
    yield progress_event(
        "enrich",
        "Adding field types, options, and validations…",
        sections=total,
    )

    enriched: dict[str, Any] | None = None
    enrich_warnings: list[str] = []
    raw_from_stream: str | None = None
    system = build_spec_enrich_system_prompt()

    if not need_ids:
        logger.info("spec_enrich stream: skip LLM (all fields already complete)")
        enriched = skeleton

    streamed = bool(
        need_ids
        and settings.doc_spec_enrich_use_stream
        and getattr(provider, "supports_streaming", False)
    )
    if streamed:
        chunks: list[str] = []
        with stage(
            logger,
            "enrich",
            mode="stream",
            prompt_chars=len(system) + len(user),
            max_tokens=settings.doc_spec_enrich_max_tokens,
        ) as st:
            try:
                seen_titles: list[str] = []
                last_beat = time.monotonic()
                async for frag in provider.generate_stream(
                    system,
                    user,
                    attachments=None,
                    max_tokens=settings.doc_spec_enrich_max_tokens,
                ):
                    chunks.append(frag)
                    yield ("delta", frag)
                    buf = "".join(chunks)
                    newly = _new_section_titles(buf, sections, seen_titles)
                    for idx, title in newly:
                        seen_titles.append(title)
                        yield creating_section(idx, total, title)
                        last_beat = time.monotonic()
                    now = time.monotonic()
                    if now - last_beat >= 15:
                        last_beat = now
                        current = seen_titles[-1] if seen_titles else None
                        if current:
                            yield progress_event(
                                "enrich",
                                f"Still adding fields in {current}…",
                            )
                        else:
                            yield progress_event(
                                "enrich",
                                "Still adding field types and validations…",
                            )
                raw_from_stream = "".join(chunks)
                st["output_chars"] = len(raw_from_stream)
                parsed = _outcome_from_enrich_raw(
                    raw_from_stream,
                    skeleton,
                    kb_entries=kb.entries if kb else None,
                )
                if parsed.ok and parsed.form:
                    enriched = parsed.form
                    enrich_warnings = parsed.warnings
                    st["result"] = "valid"
                else:
                    st["result"] = f"INVALID ({len(parsed.errors)} errors)"
                    logger.warning(
                        "spec_enrich stream: output failed validation (%d errors): %s",
                        len(parsed.errors),
                        " | ".join(parsed.errors[:5])[:800],
                    )
            except LLMError as exc:
                st["result"] = "LLM error"
                logger.warning("spec_enrich stream: LLM error: %s", exc)

    if enriched is None and raw_from_stream:
        yield progress_event("repair", "Optimizing the generated form…")
        partial = _outcome_from_enrich_raw(
            raw_from_stream,
            skeleton,
            kb_entries=kb.entries if kb else None,
        )
        base = partial.form if partial.form else skeleton
        repaired = await _repair_full_form(
            sections,
            base,
            provider,
            partial.errors if not partial.ok else [],
            max_repair_attempts,
            max_tokens=settings.doc_spec_repair_max_tokens,
            kb_block=kb_block,
            kb_entries=kb.entries if kb else None,
        )
        if repaired is not None:
            check = _validate_enriched(
                sections, repaired, kb_entries=kb.entries if kb else None
            )
            if check.ok:
                enriched = check.form
                enrich_warnings = check.warnings

    if enriched is None and not streamed:
        enriched, enrich_warnings, _ok = await _enrich_once(
            skeleton,
            manifest,
            sections,
            provider,
            instruction,
            max_repair_attempts=max_repair_attempts,
            max_tokens=settings.doc_spec_enrich_max_tokens,
            kb_block=kb_block,
            kb_entries=kb.entries if kb else None,
            user_prompt=user,
        )
    if enriched is None:
        # A streamed attempt that failed is not retried as a second full enrich.
        async for ev in _after_enrich_failure_stream(
            sections,
            provider,
            instruction,
            finalize,
            base_form,
            max_repair_attempts,
            "enrich failed",
            errors=None,
            kb=kb,
        ):
            yield ev
        return

    for i, sec in enumerate(sections, start=1):
        yield validating_section(i, total, sec.title)
    outcome = _validate_enriched(sections, enriched, kb_entries=kb.entries if kb else None)
    if not outcome.ok:
        yield progress_event("repair", "Optimizing the generated form…")
        repaired = await _repair_full_form(
            sections,
            enriched,
            provider,
            outcome.errors,
            max_repair_attempts,
            max_tokens=settings.doc_spec_repair_max_tokens,
            kb_block=kb_block,
            kb_entries=kb.entries if kb else None,
        )
        if repaired is not None:
            outcome = _validate_enriched(
                sections, repaired, kb_entries=kb.entries if kb else None
            )

    if outcome.ok and outcome.form:
        warnings = skel_warnings + enrich_warnings + outcome.warnings
        warnings.insert(
            0,
            f"Built {len(sections)} section(s) via skeleton + enrich in "
            f"{time.monotonic() - started:.1f}s.",
        )
        yield progress_event("finalize", "Applying platform field rules…")
        finalized = finalize(outcome.form, warnings, base_form)
        if finalized.status is GenerateStatus.FAILED:
            yield ("error", finalized.errors)
        else:
            yield ("done", finalized.form or {})
        return

    async for ev in _after_enrich_failure_stream(
        sections,
        provider,
        instruction,
        finalize,
        base_form,
        max_repair_attempts,
        "; ".join(outcome.errors[:2]) if outcome.errors else "validation",
        errors=outcome.errors,
        kb=kb,
    ):
        yield ev


def _new_section_titles(
    buf: str, sections: list[SpecSection], already: list[str]
) -> list[tuple[int, str]]:
    """Return newly appeared spec section titles in the streamed JSON buffer."""
    found: list[tuple[int, str]] = []
    seen = set(already)
    for i, sec in enumerate(sections, start=1):
        title = (sec.title or "").strip()
        if not title or title in seen:
            continue
        if title in buf:
            found.append((i, title))
            seen.add(title)
    return found


def _enrich_prompt_parts(
    skeleton: dict[str, Any],
    manifest: list[dict[str, str]],
    sections: list[SpecSection],
    instruction: str | None,
    kb: KbPromptContext | None,
) -> tuple[list[str], str, str]:
    need_ids = fields_needing_enrich(skeleton, manifest)
    need_fields = compact_fields_for_prompt(skeleton, need_ids)
    dep_by_id = {
        str(row.get("fieldId") or ""): str(row.get("dependency") or "").strip()
        for row in manifest
        if str(row.get("fieldId") or "").strip()
    }
    for row in need_fields:
        dep = dep_by_id.get(str(row.get("id") or ""))
        if dep:
            row["dependency"] = dep
    ids = all_field_ids(skeleton)
    kb_block = ""
    if kb:
        scope = kb_scope_text(skeleton, need_ids) or section_scope_text(sections)
        kb_block = kb.block_for(scope)
    user = build_spec_enrich_user_prompt(
        skeleton,
        manifest,
        instruction,
        kb_block=kb_block,
        need_fields=need_fields,
        all_ids=ids,
    )
    logger.info(
        "spec_enrich: patch mode need=%d skip=%d kb_chars=%d",
        len(need_ids),
        max(0, len(ids) - len(need_ids)),
        len(kb_block),
    )
    return need_ids, kb_block, user


def _outcome_from_enrich_raw(
    raw: str,
    skeleton: dict[str, Any],
    *,
    kb_entries: list | None = None,
) -> _Outcome:
    form, err = materialize_enrich_output(raw, skeleton)
    if form is None:
        return _Outcome(ok=False, errors=[err or "could not parse enrich JSON"])
    return _parse_and_validate(json.dumps(form), kb_identity=kb_entries)


def _validate_enriched(
    sections: list[SpecSection],
    form: dict[str, Any],
    *,
    kb_entries: list | None = None,
) -> _Outcome:
    outcome = _parse_and_validate(json.dumps(form), kb_identity=kb_entries)
    if not outcome.ok:
        logger.warning(
            "spec_enrich: validation failed (%d errors): %s",
            len(outcome.errors),
            " | ".join(outcome.errors[:5])[:800],
        )
        return outcome
    count_errors = skeleton_field_counts(sections, form)
    if count_errors:
        logger.warning(
            "spec_enrich: field-count mismatch vs document (%d): %s",
            len(count_errors),
            " | ".join(count_errors[:5])[:800],
        )
        return _Outcome(ok=False, errors=count_errors)
    return outcome


async def _enrich_once(
    skeleton: dict,
    manifest: list[dict[str, str]],
    sections: list[SpecSection],
    provider: LLMProvider,
    instruction: str | None,
    *,
    max_repair_attempts: int,
    max_tokens: int,
    kb_block: str = "",
    kb_entries: list | None = None,
    user_prompt: str | None = None,
) -> tuple[dict[str, Any] | None, list[str], bool]:
    system = build_spec_enrich_system_prompt()
    user = user_prompt or build_spec_enrich_user_prompt(
        skeleton, manifest, instruction, kb_block=kb_block
    )
    with stage(
        logger, "enrich", mode="single-call", prompt_chars=len(system) + len(user)
    ) as st:
        try:
            raw = await provider.generate(
                system, user, attachments=None, max_tokens=max_tokens
            )
        except LLMError as exc:
            st["result"] = "LLM error"
            logger.warning("spec_enrich: LLM error: %s", exc)
            return None, [], False
        st["output_chars"] = len(raw)
    outcome = _outcome_from_enrich_raw(raw, skeleton, kb_entries=kb_entries)
    if outcome.ok and outcome.form:
        count_errors = skeleton_field_counts(sections, outcome.form)
        if not count_errors:
            return outcome.form, outcome.warnings, True
        outcome = _Outcome(ok=False, errors=count_errors)
        logger.warning(
            "spec_enrich: count mismatch after enrich: %s",
            count_errors[:2],
        )

    base_form = outcome.form if outcome.form else skeleton
    errors = outcome.errors or ["Enrich output failed validation."]
    logger.warning("spec_enrich: attempting repair before fallback: %s", errors[:2])
    repaired = await _repair_full_form(
        sections,
        base_form,
        provider,
        errors,
        max_repair_attempts,
        max_tokens=get_settings().doc_spec_repair_max_tokens,
        kb_block=kb_block,
        kb_entries=kb_entries,
    )
    if repaired is not None:
        check = _validate_enriched(sections, repaired, kb_entries=kb_entries)
        if check.ok and check.form:
            return check.form, check.warnings, True

    logger.warning("spec_enrich: parse/validate failed: %s", errors[:2])
    return None, [], False


async def _repair_full_form(
    sections: list[SpecSection],
    form: dict[str, Any],
    provider: LLMProvider,
    errors: list[str],
    max_attempts: int,
    *,
    max_tokens: int,
    kb_block: str = "",
    kb_entries: list | None = None,
) -> dict[str, Any] | None:
    system = build_spec_repair_full_system_prompt()
    last_raw = json.dumps(form, ensure_ascii=False)
    last_errors = errors
    for attempt in range(1, max_attempts + 1):
        repair_prompt = build_repair_prompt(last_raw, last_errors, is_edit_mode=False)
        if kb_block:
            repair_prompt = f"{repair_prompt}\n\n{kb_block}"
        with stage(
            logger,
            f"repair_full_form#{attempt}",
            attempt=f"{attempt}/{max_attempts}",
            fixing=len(last_errors),
            prompt_chars=len(repair_prompt),
        ) as st:
            logger.warning(
                "spec_enrich: repair %d/%d fixing: %s",
                attempt,
                max_attempts,
                " | ".join(last_errors[:3])[:500],
            )
            try:
                last_raw = await provider.generate(
                    system, repair_prompt, attachments=None, max_tokens=max_tokens
                )
            except LLMError as exc:
                st["result"] = "LLM error"
                logger.warning("spec_enrich: repair %d LLM error: %s", attempt, exc)
                return None
            parsed = _parse_and_validate(last_raw, kb_identity=kb_entries)
            if parsed.ok and parsed.form:
                check = skeleton_field_counts(sections, parsed.form)
                if not check:
                    st["result"] = "fixed"
                    return parsed.form
                last_errors = check
            else:
                last_errors = parsed.errors
            st["result"] = f"still invalid ({len(last_errors)} errors)"
    logger.warning("spec_enrich: repair exhausted; last errors: %s", " | ".join(last_errors[:3])[:500])
    return None


def _no_fallback_result(
    reason: str, errors: list[str] | None
) -> GenerateResult:
    msgs = [e for e in (errors or []) if e]
    if not msgs:
        msgs = [f"Could not complete the form from this document ({reason})."]
    if _SECTION_FALLBACK_HINT not in msgs:
        msgs.append(_SECTION_FALLBACK_HINT)
    logger.warning("spec_enrich: giving up without section fallback (%s)", reason)
    return GenerateResult(status=GenerateStatus.FAILED, errors=msgs)


async def _after_enrich_failure(
    sections: list[SpecSection],
    provider: LLMProvider,
    instruction: str | None,
    finalize: Finalize,
    base_form: dict[str, Any] | None,
    max_repair_attempts: int,
    reason: str,
    errors: list[str] | None,
    kb: KbPromptContext | None = None,
) -> GenerateResult:
    if get_settings().doc_spec_section_fallback:
        return await _fallback_section_flow(
            sections,
            provider,
            instruction,
            finalize,
            base_form,
            max_repair_attempts,
            reason,
            kb=kb,
        )
    return _no_fallback_result(reason, errors)


async def _after_enrich_failure_stream(
    sections: list[SpecSection],
    provider: LLMProvider,
    instruction: str | None,
    finalize: Finalize,
    base_form: dict[str, Any] | None,
    max_repair_attempts: int,
    reason: str,
    errors: list[str] | None,
    kb: KbPromptContext | None = None,
) -> AsyncIterator[tuple[str, Any]]:
    if get_settings().doc_spec_section_fallback:
        yield progress_event(
            "fallback",
            "Building the form section by section…",
        )
        async for event in _fallback_section_stream(
            sections,
            provider,
            instruction,
            finalize,
            base_form,
            max_repair_attempts,
            reason,
            kb=kb,
        ):
            yield event
        return
    yield ("error", _no_fallback_result(reason, errors).errors)


async def _fallback_section_flow(
    sections: list[SpecSection],
    provider: LLMProvider,
    instruction: str | None,
    finalize: Finalize,
    base_form: dict[str, Any] | None,
    max_repair_attempts: int,
    reason: str,
    kb: KbPromptContext | None = None,
) -> GenerateResult:
    logger.warning("spec_enrich: falling back to section-by-section (%s)", reason)
    from app.orchestration import spec_document_flow

    result = await spec_document_flow.run_spec_document_flow(
        sections,
        provider,
        instruction,
        finalize=finalize,
        base_form=base_form,
        max_repair_attempts=max_repair_attempts,
        kb=kb,
    )
    result.warnings = (result.warnings or []) + [
        f"Used section-by-section fallback ({reason}).",
    ]
    return result


async def _fallback_section_stream(
    sections: list[SpecSection],
    provider: LLMProvider,
    instruction: str | None,
    finalize: Finalize,
    base_form: dict[str, Any] | None,
    max_repair_attempts: int,
    reason: str,
    kb: KbPromptContext | None = None,
) -> AsyncIterator[tuple[str, Any]]:
    from app.orchestration import spec_document_flow

    logger.warning("spec_enrich stream: fallback (%s)", reason)
    async for event in spec_document_flow.run_spec_document_flow_stream(
        sections,
        provider,
        instruction,
        finalize=finalize,
        base_form=base_form,
        max_repair_attempts=max_repair_attempts,
        kb=kb,
    ):
        yield event