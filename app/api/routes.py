"""
API routes for the PCP AI Form Builder.

UNIFIED CHAT ENTRY (current): POST /api/form-ai/assist is the single endpoint the
frontend chat uses for text. It infers the mode from the request:
  - base_json ABSENT  -> GENERATE a new form from the prompt (first message)
  - base_json PRESENT -> EDIT that form with the prompt (every later message)
Document uploads use /form-ai/assist-document(-stream). The model implements
sections/fields defined in the file. When base_json is sent, new sections from
the document are APPENDED onto the existing form.

The older per-mode endpoints (/generate multipart, /generate-nl, /edit) are
COMMENTED OUT below — kept for reference, superseded by /assist. The underlying
flows (run_edit_flow, run_generate_flow) are unchanged and reused here.

NOTE (plan v3 §7.12): the flows are LINEAR pipelines, NOT a LangGraph graph.
"""

# import json  # (was used by the commented-out multipart /generate endpoint)

import asyncio
import json as _json
import logging
import time
from typing import Annotated

from fastapi import APIRouter, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import StreamingResponse

from app.config import get_settings
from app.core.doc_trace import begin_trace, log_summary
from app.core.generate_prompt_gate import assess_generate_prompt_sufficiency
from app.core.pa_translation import (
    fill_missing_pa_translations,
    instruction_is_pa_fill_only,
)
from app.db import mongo
from app.kb.loader import fetch_live_kb
from app.kb.recommendations import (
    apply_followup_choice,
    clarification_options,
    clarification_question,
    first_recommendation,
    parse_followup_choice,
)
from app.models.schemas import (
    AssistRequest,
    ClarificationResponse,
    # EditRequest,        # (commented-out /edit endpoint)
    ErrorResponse,
    # GenerateNlRequest,  # (commented-out /generate-nl endpoint)
    GenerateOutcome,
    GenerateResponse,
    # GenerationMode,     # (commented-out multipart /generate endpoint)
    HealthResponse,
    WorkflowAssistRequest,
)
from app.orchestration.document_flow import (
    UploadPart,
    run_document_flow,
    run_document_flow_stream,
)
from app.orchestration.edit_flow import EditStatus, run_edit_flow
from app.orchestration.generate_flow import GenerateStatus, run_generate_flow
from app.orchestration.workflow_document_flow import (
    run_workflow_document_flow,
    run_workflow_document_flow_stream,
)
from app.orchestration.workflow_edit_flow import (
    WorkflowEditStatus,
    run_workflow_edit_flow,
)
from app.orchestration.workflow_generate_flow import (
    WorkflowGenerateStatus,
    run_workflow_generate_flow,
)
from app.providers.base import LLMError
from app.providers.factory import get_fast_provider, get_provider
from app.usage.context import track_request

logger = logging.getLogger("app.api.routes")

#: Max upload accepted by the document endpoint (pre-conversion). A generous cap
#: that still guards against absurd uploads; the flow enforces a tighter
#: post-conversion limit before sending to the model.
_MAX_UPLOAD_BYTES = 20 * 1024 * 1024  # 20 MB

router = APIRouter()


@router.get("/health", response_model=HealthResponse, tags=["meta"])
async def health() -> HealthResponse:
    """Liveness check: confirms the server booted and reports the active provider."""
    settings = get_settings()
    if not mongo.is_configured():
        mongo_status = "disabled"
    else:
        mongo_status = "ok" if await mongo.is_connected() else "down"
    return HealthResponse(
        app=settings.app_name,
        version=settings.app_version,
        provider=settings.llm_provider,
        mongo=mongo_status,
    )


# --- Unified chat endpoint --------------------------------------------------


@router.post(
    "/form-ai/assist",
    response_model=GenerateOutcome,
    responses={422: {"model": ErrorResponse}},
    tags=["form-ai"],
)
async def assist(
    req: AssistRequest,
    x_ai_session_id: Annotated[str | None, Header()] = None,
) -> GenerateOutcome:
    """
    Single entry for the AI Assist chat.

    Body: { "prompt": "...", "base_json"?: { ...current form... } }
      - no base_json  -> GENERATE a new form from the prompt
      - with base_json -> EDIT that form with the prompt
    Returns a proposal (form + diff? + warnings) or a clarification request.
    """
    if not req.prompt.strip():
        raise HTTPException(status_code=422, detail="prompt is required")

    kind = "edit" if req.base_json is not None else "generate"
    begin_trace(logger, "assist", kind=kind)
    async with track_request(
        api="/form-ai/assist",
        kind=kind,
        prompt=req.prompt,
        session_id=x_ai_session_id,
    ) as run:
        if req.base_json is not None:
            if not isinstance(req.base_json, dict) or "sections" not in req.base_json:
                raise HTTPException(
                    status_code=422,
                    detail="base_json must be a form object with a 'sections' array",
                )
            result = await _run_edit(
                req.base_json,
                req.prompt,
                req.target_field_ids,
                dismissed_kb_recommendations=req.dismissed_kb_recommendations,
            )
        else:
            result = await _run_generate(
                req.prompt, dismissed_kb_recommendations=req.dismissed_kb_recommendations
            )
        run["outcome"] = (
            "needs_clarification"
            if isinstance(result, ClarificationResponse)
            else "done"
        )
        return result


# --- Document upload endpoint (multipart) -----------------------------------


async def _read_form_document_uploads(
    file: UploadFile | None,
    files: list[UploadFile] | None,
) -> tuple[list[UploadPart], str]:
    """Read legacy single `file` or multiple `files` parts from multipart form."""
    parts: list[UploadFile] = []
    if files:
        parts.extend(files)
    elif file is not None:
        parts.append(file)
    if not parts:
        raise HTTPException(status_code=422, detail="No file uploaded.")

    uploads: list[UploadPart] = []
    names: list[str] = []
    for i, part in enumerate(parts):
        data = await part.read()
        if not data:
            raise HTTPException(
                status_code=422,
                detail=f"Upload {i + 1} is empty." if len(parts) > 1 else "The uploaded file is empty.",
            )
        if len(data) > _MAX_UPLOAD_BYTES:
            mb = _MAX_UPLOAD_BYTES // (1024 * 1024)
            raise HTTPException(
                status_code=422,
                detail=(
                    f"File {i + 1} is too large (limit {mb} MB)."
                    if len(parts) > 1
                    else f"File too large (limit {mb} MB)."
                ),
            )
        name = part.filename or "document"
        uploads.append((data, name, part.content_type))
        names.append(name)

    label = names[0] if len(names) == 1 else f"{names[0]} (+{len(names) - 1} more)"
    return uploads, label


@router.post(
    "/form-ai/assist-document",
    response_model=GenerateOutcome,
    responses={422: {"model": ErrorResponse}},
    tags=["form-ai"],
)
async def assist_document(
    file: UploadFile | None = File(
        default=None,
        description="Single source document (legacy). Use `files` for multiple images.",
    ),
    files: list[UploadFile] | None = File(
        default=None,
        description="One or more uploads; multiple images use the screenshot pipeline.",
    ),
    prompt: str | None = Form(default=None, description="Optional instruction; a server default is used if blank."),
    x_ai_session_id: Annotated[str | None, Header()] = None,
    base_json: str | None = Form(
        default=None,
        description=(
            "Optional JSON string of the current form. When present, new "
            "sections from the document are APPENDED (existing sections kept)."
        ),
    ),
) -> GenerateOutcome:
    """
    Document-mode entry (multipart/form-data).

    The admin uploads a document that defines form sections and fields; the AI
    implements that structure as Form Builder JSON (no summarization). PDFs,
    images, and plain text are sent as attachments; DOCX is extracted to text
    server-side first.

    When `base_json` is sent (a form already on the canvas), sections from this
    document are appended onto that form so earlier sections/fields are kept.

    Kept separate from /form-ai/assist because that endpoint carries a JSON body
    (a form object), while this one carries a binary upload — two different
    transports on one handler is not expressible cleanly. The frontend picks the
    endpoint by whether a file is attached.
    """
    uploads, file_label = await _read_form_document_uploads(file, files)
    total_bytes = sum(len(u[0]) for u in uploads)

    base_form = _parse_optional_base_json(base_json)

    try:
        provider = get_provider()
    except LLMError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    begin_trace(
        logger,
        "assist-document",
        file=file_label,
        bytes=total_bytes,
        content_type=uploads[0][2] if len(uploads) == 1 else "multipart",
        append=base_form is not None,
        upload_count=len(uploads),
        provider=getattr(provider, "name", type(provider).__name__),
    )
    outcome = "error"
    async with track_request(
        api="/form-ai/assist-document",
        kind="document",
        prompt=prompt,
        file_name=file_label,
        session_id=x_ai_session_id,
    ) as run:
        try:
            result = await run_document_flow(
                instruction=prompt,
                provider=provider,
                uploads=uploads,
                base_form=base_form,
                fast_provider=get_fast_provider(),
            )
            if result.status is GenerateStatus.FAILED:
                outcome = "failed"
                run["outcome"] = "failed"
                logger.error(
                    "assist-document FAILED (%d errors): %s",
                    len(result.errors),
                    " | ".join(result.errors)[:1500],
                )
                raise HTTPException(status_code=422, detail={"errors": result.errors})
            outcome = "done"
            run["outcome"] = "done"
        except HTTPException:
            raise
        except Exception:
            run["outcome"] = "crashed"
            logger.exception("assist-document crashed")
            raise
        finally:
            log_summary(logger, outcome)

    # Document mode creates a whole form (like generate): no "before" diff.
    return await _kb_followup_response(
        result.form or {},
        result.warnings,
        None,
        kb_snapshot=result.kb_snapshot,
    )


@router.post("/form-ai/assist-document-stream", tags=["form-ai"])
async def assist_document_stream(
    file: UploadFile | None = File(
        default=None,
        description="Single source document (legacy). Use `files` for multiple images.",
    ),
    files: list[UploadFile] | None = File(
        default=None,
        description="One or more uploads; multiple images use the screenshot pipeline.",
    ),
    prompt: str | None = Form(default=None, description="Optional instruction; a server default is used if blank."),
    x_ai_session_id: Annotated[str | None, Header()] = None,
    base_json: str | None = Form(
        default=None,
        description=(
            "Optional JSON string of the current form. When present, new "
            "sections from the document are APPENDED (existing sections kept)."
        ),
    ),
) -> StreamingResponse:
    """
    Streaming document-mode entry (Server-Sent Events).

    Same input as /form-ai/assist-document, but the response is an SSE stream so
    the UI can show the form building live instead of waiting ~minutes on a
    spinner. Events (one JSON object per `data:` line):

        {"type": "delta", "text": "..."}   # a text fragment as the model writes
        {"type": "done",  "form": {...}}   # the validated, apply-ready form
        {"type": "error", "errors": [...]}  # unrecoverable failure

    The `delta` events are for DISPLAY ONLY; the client applies the form from the
    `done` event (validated server-side on the complete output). Errors are sent
    as an `error` event, NOT an HTTP error, because the 200 response has already
    started streaming by the time a failure can be known.
    """
    try:
        uploads, file_label = await _read_form_document_uploads(file, files)
    except HTTPException as exc:
        detail = exc.detail
        err = [detail] if isinstance(detail, str) else [str(detail)]

        async def reject_source():
            yield _sse({"type": "error", "errors": err})

        return StreamingResponse(reject_source(), media_type="text/event-stream")

    async def event_source():
        trace_started = time.monotonic()
        total_bytes = sum(len(u[0]) for u in uploads)
        begin_trace(
            logger,
            "assist-document-stream",
            file=file_label,
            bytes=total_bytes,
            content_type=uploads[0][2] if len(uploads) == 1 else "multipart",
            has_instruction=bool(prompt and prompt.strip()),
            append=bool(base_json and base_json.strip()),
            upload_count=len(uploads),
        )
        async with track_request(
            api="/form-ai/assist-document-stream",
            kind="document",
            prompt=prompt,
            file_name=file_label,
            session_id=x_ai_session_id,
        ) as run:
            async for chunk in _assist_document_stream_events(
                uploads=uploads,
                prompt=prompt,
                base_json=base_json,
                trace_started=trace_started,
                run=run,
            ):
                yield chunk

    return StreamingResponse(
        event_source(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",  # disable proxy buffering (nginx) for live flush
        },
    )


async def _assist_document_stream_events(
    *,
    uploads: list[UploadPart],
    prompt: str | None,
    base_json: str | None,
    trace_started: float,
    run: dict[str, str],
):
        # Guard rails first — emit as an error event (stream has 200 status).
        try:
            parsed_base = _parse_optional_base_json(base_json)
        except HTTPException as exc:
            detail = exc.detail
            errors = [detail] if isinstance(detail, str) else [str(detail)]
            yield _sse({"type": "error", "errors": errors})
            run["outcome"] = "rejected"
            return
        try:
            provider = get_provider()
        except LLMError as exc:
            logger.error("assist-document-stream: provider unavailable: %s", exc)
            yield _sse({"type": "error", "errors": [str(exc)]})
            run["outcome"] = "rejected"
            return

        outcome = "ended-without-terminal-event"
        deltas = delta_chars = 0
        try:
            async for event, payload in run_document_flow_stream(
                instruction=prompt,
                provider=provider,
                uploads=uploads,
                base_form=parsed_base,
                fast_provider=get_fast_provider(),
            ):
                at = time.monotonic() - trace_started
                if event == "delta":
                    deltas += 1
                    delta_chars += len(payload)
                    yield _sse({"type": "delta", "text": payload})
                elif event == "progress":
                    logger.info("sse progress +%.1fs: %s", at, _json.dumps(payload, default=str)[:300])
                    yield _sse(
                        {"type": "progress", **(payload if isinstance(payload, dict) else {})}
                    )
                elif event == "partial":
                    logger.info("sse partial form +%.1fs", at)
                    yield _sse({"type": "partial", "form": payload})
                elif event == "done":
                    outcome = "done"
                    logger.info(
                        "sse done +%.1fs (deltas=%d chars=%d sections=%d)",
                        at,
                        deltas,
                        delta_chars,
                        len((payload or {}).get("sections", [])) if isinstance(payload, dict) else -1,
                    )
                    done_evt: dict = {"type": "done", "form": payload}
                    if isinstance(payload, dict):
                        filled, pa_warn = await _form_with_pa_fill(payload, None)
                        done_evt["form"] = filled
                        if pa_warn:
                            logger.info(
                                "assist-document-stream: pa fill: %s",
                                "; ".join(pa_warn)[:500],
                            )
                        follow = await _kb_followup_event(filled)
                        if follow:
                            done_evt.update(follow)
                    yield _sse(done_evt)
                elif event == "error":
                    outcome = "failed"
                    errs = payload if isinstance(payload, list) else [payload]
                    logger.error(
                        "sse error +%.1fs (%d errors): %s",
                        at,
                        len(errs),
                        " | ".join(str(e) for e in errs)[:1500],
                    )
                    yield _sse({"type": "error", "errors": payload})
        except (asyncio.CancelledError, GeneratorExit):
            outcome = "client-disconnected"
            logger.warning(
                "assist-document-stream cancelled after %.1fs (client closed the connection "
                "or the server reloaded)",
                time.monotonic() - trace_started,
            )
            raise
        except Exception as exc:  # never leak a raw traceback into the stream
            outcome = "crashed"
            logger.exception("assist-document-stream crashed")
            yield _sse({"type": "error", "errors": [f"Streaming failed: {exc}"]})
        finally:
            run["outcome"] = outcome
            log_summary(logger, outcome)


def _parse_optional_base_json(base_json: str | None) -> dict | None:
    """Parse an optional multipart `base_json` string into a sections form dict."""
    if base_json is None or not str(base_json).strip():
        return None
    try:
        parsed = _json.loads(base_json)
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="base_json is not valid JSON")
    if not isinstance(parsed, dict) or "sections" not in parsed:
        raise HTTPException(
            status_code=422,
            detail="base_json must be a form object with a 'sections' array",
        )
    return parsed


def _sse(obj: dict) -> str:
    """Serialise one object as a single SSE `data:` event."""
    return f"data: {_json.dumps(obj, ensure_ascii=False)}\n\n"


def _dismissed_kb_keys(raw: list[str] | None) -> set[str]:
    if not raw:
        return set()
    return {k.strip() for k in raw if isinstance(k, str) and k.strip()}


async def _form_with_pa_fill(
    form: dict,
    warnings: list[str] | None = None,
    *,
    enabled: bool = True,
) -> tuple[dict, list[str]]:
    """Optional Gurmukhi fill for empty pa on LocalizedText (proposal forms only)."""
    if not enabled:
        return form, list(warnings or [])
    if not isinstance(form, dict) or not isinstance(form.get("sections"), list):
        return form, list(warnings or [])
    filled, pa_warnings = await fill_missing_pa_translations(form)
    return filled, list(warnings or []) + pa_warnings


async def _kb_followup_event(
    form: dict,
    dismissed_kb_recommendations: list[str] | None = None,
    *,
    kb_snapshot: list | None = None,
) -> dict | None:
    """Published follow-up fields, or None if the form already satisfies the rule."""
    try:
        kb = kb_snapshot if kb_snapshot is not None else await fetch_live_kb()
        rec = first_recommendation(
            form, kb, skip_keys=_dismissed_kb_keys(dismissed_kb_recommendations)
        )
    except Exception:
        logger.exception("KB follow-up check failed")
        return None
    if not rec:
        return None
    return {
        "status": "needs_clarification",
        "question": clarification_question(rec),
        "options": clarification_options(rec),
        "allow_all": False,
    }


async def _kb_followup_response(
    form: dict,
    warnings: list[str] | None = None,
    diff: list | None = None,
    dismissed_kb_recommendations: list[str] | None = None,
    *,
    kb_snapshot: list | None = None,
    fill_pa: bool = True,
) -> GenerateOutcome:
    """If a published recommendation matches, ask before returning a proposal."""
    form, warnings = await _form_with_pa_fill(form, warnings, enabled=fill_pa)
    follow = await _kb_followup_event(
        form, dismissed_kb_recommendations, kb_snapshot=kb_snapshot
    )
    if not follow:
        return GenerateResponse(form=form, warnings=warnings or [], diff=diff)
    return ClarificationResponse(
        question=follow["question"],
        options=follow["options"],
        allow_all=False,
        form=form,
        warnings=warnings or [],
        diff=diff,
    )


async def _run_generate(
    description: str,
    *,
    dismissed_kb_recommendations: list[str] | None = None,
) -> GenerateOutcome:
    """Drive the generate-mode pipeline and map its result to an HTTP response."""
    clarify = assess_generate_prompt_sufficiency(description)
    if clarify:
        return ClarificationResponse(question=clarify, options=[], allow_all=False)

    try:
        provider = get_provider()
        fast_provider = get_fast_provider()
    except LLMError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    result = await run_generate_flow(
        description, provider, fast_provider=fast_provider
    )
    if result.status is GenerateStatus.FAILED:
        raise HTTPException(status_code=422, detail={"errors": result.errors})

    return await _kb_followup_response(
        result.form or {},
        result.warnings,
        None,
        dismissed_kb_recommendations=dismissed_kb_recommendations,
        kb_snapshot=result.kb_snapshot,
    )


async def _run_edit(
    base_json: dict,
    instruction: str,
    target_field_ids: list[str] | None = None,
    *,
    dismissed_kb_recommendations: list[str] | None = None,
) -> GenerateOutcome:
    """Drive the edit-mode pipeline and map its result to an HTTP response."""
    settings = get_settings()
    fill_pa = settings.auto_fill_pa_on_edit or instruction_is_pa_fill_only(instruction)

    kb_choice = parse_followup_choice(instruction, target_field_ids)
    if kb_choice:
        kb = await fetch_live_kb()
        form, warnings, err = apply_followup_choice(base_json, kb, kb_choice)
        if err:
            raise HTTPException(status_code=422, detail={"errors": [err]})
        form, warnings = await _form_with_pa_fill(
            form, warnings, enabled=fill_pa
        )
        return GenerateResponse(form=form, warnings=warnings, diff=None)

    try:
        provider = get_provider()
        fast_provider = get_fast_provider()
    except LLMError as exc:
        # Misconfigured provider (e.g. missing credentials) -> 422 with a clear
        # message rather than a 500.
        raise HTTPException(status_code=422, detail=str(exc))

    result = await run_edit_flow(
        base_json,
        instruction,
        provider,
        target_field_ids=target_field_ids,
        fast_provider=fast_provider,
    )

    if result.status is EditStatus.NEEDS_CLARIFICATION:
        return ClarificationResponse(
            question=result.clarification_question or "Which field did you mean?",
            options=result.clarification,
            allow_all=False,
        )

    if result.status is EditStatus.FAILED:
        raise HTTPException(status_code=422, detail={"errors": result.errors})

    return await _kb_followup_response(
        result.form or {},
        result.warnings,
        result.diff,
        dismissed_kb_recommendations=dismissed_kb_recommendations,
        kb_snapshot=result.kb_snapshot,
        fill_pa=fill_pa,
    )


# ============================================================================
# LEGACY / SUPERSEDED ENDPOINTS — commented out, kept for reference.
# All of these are now handled by POST /form-ai/assist above.
# ============================================================================
#
# def _stub_form(note: str) -> dict:
#     """A minimal, CONTRACT-shaped placeholder form (sections-first, no metadata)."""
#     return {
#         "sections": [
#             {
#                 "id": "stub_section",
#                 "title": {"en": "Stub Section", "pa": ""},
#                 "fields": [
#                     {"id": "stub_field", "type": "text", "label": {"en": note, "pa": ""}}
#                 ],
#             }
#         ],
#         "crossFieldValidators": [],
#     }
#
#
# @router.post(
#     "/form-ai/generate",
#     response_model=GenerateOutcome,
#     responses={422: {"model": ErrorResponse}},
#     tags=["form-ai"],
# )
# async def generate(
#     mode: GenerationMode = Form(...),
#     prompt: str | None = Form(default=None),
#     base_json: str | None = Form(default=None),
#     file: UploadFile | None = File(default=None),
# ) -> GenerateOutcome:
#     """Multipart entry serving all three modes. Superseded by /form-ai/assist."""
#     if mode == GenerationMode.GENERATE_NL:
#         if not (prompt and prompt.strip()):
#             raise HTTPException(status_code=422, detail="prompt is required for generate_nl")
#     elif mode == GenerationMode.EDIT_JSON:
#         if not (prompt and prompt.strip()):
#             raise HTTPException(status_code=422, detail="prompt is required for edit_json")
#         if not base_json:
#             raise HTTPException(status_code=422, detail="base_json is required for edit_json")
#         try:
#             parsed_base = json.loads(base_json)
#         except (TypeError, ValueError):
#             raise HTTPException(status_code=422, detail="base_json is not valid JSON")
#         return await _run_edit(parsed_base, prompt)
#     elif mode == GenerationMode.GENERATE_DOC:
#         if file is None:
#             raise HTTPException(status_code=422, detail="file is required for generate_doc")
#     warnings = ["STUB response: this mode is not wired yet."]
#     return GenerateResponse(form=_stub_form(f"Stub for mode={mode.value}"), warnings=warnings, diff=None)
#
#
# @router.post(
#     "/form-ai/generate-nl",
#     response_model=GenerateResponse,
#     responses={422: {"model": ErrorResponse}},
#     tags=["form-ai"],
# )
# async def generate_nl(req: GenerateNlRequest) -> GenerateResponse:
#     """Generate from a description (JSON body). Superseded by /form-ai/assist (no base_json)."""
#     if not req.prompt.strip():
#         raise HTTPException(status_code=422, detail="prompt is required")
#     try:
#         provider = get_provider()
#     except LLMError as exc:
#         raise HTTPException(status_code=422, detail=str(exc))
#     result = await run_generate_flow(req.prompt, provider)
#     if result.status is GenerateStatus.FAILED:
#         raise HTTPException(status_code=422, detail={"errors": result.errors})
#     return GenerateResponse(form=result.form or {}, warnings=result.warnings, diff=None)
#
#
# @router.post(
#     "/form-ai/edit",
#     response_model=GenerateOutcome,
#     responses={422: {"model": ErrorResponse}},
#     tags=["form-ai"],
# )
# async def edit(req: EditRequest) -> GenerateOutcome:
#     """Edit an existing form (JSON body). Superseded by /form-ai/assist (with base_json)."""
#     if not req.prompt.strip():
#         raise HTTPException(status_code=422, detail="prompt is required")
#     if not isinstance(req.base_json, dict) or "sections" not in req.base_json:
#         raise HTTPException(
#             status_code=422,
#             detail="base_json must be a form object with a 'sections' array",
#         )
#     return await _run_edit(req.base_json, req.prompt)


# ============================================================================
# WORKFLOW BUILDER ENDPOINTS
# These mirror the /form-ai/* endpoints but are scoped entirely to the
# Workflow Builder (officer action UI schema / actionUiSchema). The URL is
# the only signal that distinguishes a workflow request from a citizen-form
# request — no body field needed. Each route uses its own system prompt,
# validator, and flow functions.
# ============================================================================


@router.post(
    "/workflow-ai/assist",
    response_model=GenerateOutcome,
    responses={422: {"model": ErrorResponse}},
    tags=["workflow-ai"],
)
async def workflow_assist(
    req: WorkflowAssistRequest,
    x_ai_session_id: Annotated[str | None, Header()] = None,
) -> GenerateOutcome:
    """
    Single entry for the Workflow Builder AI Assist chat.

    Body: { "prompt": "...", "base_json"?: <sections obj or flat array> }
      - no base_json   -> GENERATE a new workflow form from the prompt
      - with base_json -> EDIT that workflow form with the prompt

    base_json accepts either:
      - a sections object:  { "sections": [...] }
      - a flat Field array: [ { "id": "...", "type": "...", ... }, ... ]

    Returns a proposal (form + diff + warnings) or a clarification request.
    The response form is always in the same shape as the input base_json.
    """
    if not req.prompt.strip():
        raise HTTPException(status_code=422, detail="prompt is required")

    kind = "workflow_edit" if req.base_json is not None else "workflow_generate"
    begin_trace(logger, "workflow-assist", kind=kind)
    async with track_request(
        api="/workflow-ai/assist",
        kind=kind,
        prompt=req.prompt,
        session_id=x_ai_session_id,
    ) as run:
        if req.base_json is not None:
            # EDIT: a workflow form was provided — normalise shape inside the flow.
            if isinstance(req.base_json, dict):
                if "sections" not in req.base_json:
                    raise HTTPException(
                        status_code=422,
                        detail=(
                            "base_json as an object must contain a 'sections' array. "
                            "For flat workflow forms, send base_json as a JSON array."
                        ),
                    )
            elif not isinstance(req.base_json, list):
                raise HTTPException(
                    status_code=422,
                    detail="base_json must be a sections object or a flat Field array.",
                )
            result = await _run_workflow_edit(
                req.base_json, req.prompt, req.target_field_ids
            )
        else:
            result = await _run_workflow_generate(req.prompt)
        run["outcome"] = (
            "needs_clarification"
            if isinstance(result, ClarificationResponse)
            else "done"
        )
        return result


@router.post(
    "/workflow-ai/assist-document",
    response_model=GenerateOutcome,
    responses={422: {"model": ErrorResponse}},
    tags=["workflow-ai"],
)
async def workflow_assist_document(
    file: UploadFile = File(
        ..., description="Source document (PDF, DOCX, image, or text)."
    ),
    prompt: str | None = Form(
        default=None,
        description="Optional instruction; a server default is used if blank.",
    ),
    x_ai_session_id: Annotated[str | None, Header()] = None,
) -> GenerateOutcome:
    """
    Workflow document-mode entry (multipart/form-data).

    The admin uploads a source document and the AI infers the OFFICER ACTION
    FORM required to process it — not the citizen application form. PDFs,
    images, and plain text are sent natively; DOCX is converted server-side.
    """
    data = await file.read()
    if not data:
        raise HTTPException(status_code=422, detail="The uploaded file is empty.")
    if len(data) > _MAX_UPLOAD_BYTES:
        mb = _MAX_UPLOAD_BYTES // (1024 * 1024)
        raise HTTPException(
            status_code=422, detail=f"File too large (limit {mb} MB)."
        )

    try:
        provider = get_provider()
    except LLMError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    begin_trace(logger, "workflow-assist-document", file=file.filename)
    async with track_request(
        api="/workflow-ai/assist-document",
        kind="workflow_document",
        prompt=prompt,
        file_name=file.filename,
        session_id=x_ai_session_id,
    ) as run:
        result = await run_workflow_document_flow(
            file_bytes=data,
            filename=file.filename or "document",
            content_type=file.content_type,
            instruction=prompt,
            provider=provider,
        )
        if result.status is WorkflowGenerateStatus.FAILED:
            run["outcome"] = "failed"
            raise HTTPException(status_code=422, detail={"errors": result.errors})
        run["outcome"] = "done"
        return GenerateResponse(
            form=result.form or {},
            warnings=result.warnings,
            diff=None,
        )


@router.post("/workflow-ai/assist-document-stream", tags=["workflow-ai"])
async def workflow_assist_document_stream(
    file: UploadFile = File(
        ..., description="Source document (PDF, DOCX, image, or text)."
    ),
    prompt: str | None = Form(
        default=None,
        description="Optional instruction; a server default is used if blank.",
    ),
    x_ai_session_id: Annotated[str | None, Header()] = None,
) -> StreamingResponse:
    """
    Streaming workflow document-mode entry (Server-Sent Events).

    Same input as /workflow-ai/assist-document but the response is an SSE
    stream so the UI can show the form building live. Events:

        {"type": "delta", "text": "..."}   # text fragment as the model writes
        {"type": "done",  "form": {...}}   # validated, apply-ready workflow form
        {"type": "error", "errors": [...]} # unrecoverable failure

    The form from "done" is always a sections object { "sections": [...] }
    since document mode always generates from scratch (no flat input to mirror).
    """
    data = await file.read()

    async def event_source():
        begin_trace(logger, "workflow-assist-document-stream", file=file.filename)
        async with track_request(
            api="/workflow-ai/assist-document-stream",
            kind="workflow_document",
            prompt=prompt,
            file_name=file.filename,
            session_id=x_ai_session_id,
        ) as run:
            if not data:
                yield _sse({"type": "error", "errors": ["The uploaded file is empty."]})
                run["outcome"] = "rejected"
                return
            if len(data) > _MAX_UPLOAD_BYTES:
                mb = _MAX_UPLOAD_BYTES // (1024 * 1024)
                yield _sse(
                    {"type": "error", "errors": [f"File too large (limit {mb} MB)."]}
                )
                run["outcome"] = "rejected"
                return
            try:
                provider = get_provider()
            except LLMError as exc:
                yield _sse({"type": "error", "errors": [str(exc)]})
                run["outcome"] = "rejected"
                return

            try:
                async for event, payload in run_workflow_document_flow_stream(
                    file_bytes=data,
                    filename=file.filename or "document",
                    content_type=file.content_type,
                    instruction=prompt,
                    provider=provider,
                ):
                    if event == "delta":
                        yield _sse({"type": "delta", "text": payload})
                    elif event == "done":
                        run["outcome"] = "done"
                        yield _sse({"type": "done", "form": payload})
                    elif event == "error":
                        run["outcome"] = "failed"
                        yield _sse({"type": "error", "errors": payload})
            except Exception as exc:
                run["outcome"] = "crashed"
                yield _sse({"type": "error", "errors": [f"Streaming failed: {exc}"]})

    return StreamingResponse(
        event_source(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


# ---------------------------------------------------------------------------
# Workflow internal helpers
# ---------------------------------------------------------------------------


async def _run_workflow_generate(description: str) -> GenerateOutcome:
    """Drive the workflow generate pipeline and map to an HTTP response."""
    clarify = assess_generate_prompt_sufficiency(description)
    if clarify:
        return ClarificationResponse(question=clarify, options=[], allow_all=False)

    try:
        provider = get_provider()
    except LLMError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    result = await run_workflow_generate_flow(description, provider)
    if result.status is WorkflowGenerateStatus.FAILED:
        raise HTTPException(status_code=422, detail={"errors": result.errors})

    return GenerateResponse(
        form=result.form or {},
        warnings=result.warnings,
        diff=None,
    )


async def _run_workflow_edit(
    base_json: dict | list,
    instruction: str,
    target_field_ids: list[str] | None = None,
) -> GenerateOutcome:
    """Drive the workflow edit pipeline and map to an HTTP response."""
    try:
        provider = get_provider()
    except LLMError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    result = await run_workflow_edit_flow(
        base_json, instruction, provider, target_field_ids=target_field_ids
    )

    if result.status is WorkflowEditStatus.NEEDS_CLARIFICATION:
        return ClarificationResponse(
            question="Which field did you mean?",
            options=result.clarification,
            allow_all=False,
        )

    if result.status is WorkflowEditStatus.FAILED:
        raise HTTPException(status_code=422, detail={"errors": result.errors})

    # result.form is already denormalized to the original shape by the flow:
    # - flat array input → result.form is a list
    # - sections input   → result.form is a dict
    # GenerateResponse.form accepts both dict and list.
    return GenerateResponse(
        form=result.form or {},
        warnings=result.warnings,
        diff=result.diff,
    )
