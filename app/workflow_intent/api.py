"""HTTP API for SOP → workflow intent."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.workflow_intent.extract import extract_intent, looks_like_sop
from app.workflow_intent.models import (
    WorkflowIntentExtractRequest,
    WorkflowIntentExtractResponse,
)

router = APIRouter(prefix="/workflow-intent", tags=["workflow-intent"])


@router.post("/extract", response_model=WorkflowIntentExtractResponse)
async def workflow_intent_extract(
    req: WorkflowIntentExtractRequest,
) -> WorkflowIntentExtractResponse:
    if not (req.text or "").strip():
        raise HTTPException(status_code=422, detail="Process description is required.")
    return await extract_intent(req)


@router.post("/looks-like-sop")
async def workflow_intent_looks_like_sop(body: dict) -> dict:
    text = str((body or {}).get("text") or "")
    return {"looksLikeSop": looks_like_sop(text)}
