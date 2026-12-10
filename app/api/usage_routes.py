"""AI Assist usage APIs (`/api/form-ai/usage`). Separate from `/form-ai/reports`."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import PlainTextResponse

from app.db import mongo
from app.usage import service
from app.usage.schemas import UsageRunDetail, UsageRunListResult, UsageSummary

router = APIRouter(tags=["form-ai-usage"])


def _db():
    if not mongo.is_configured():
        raise HTTPException(
            status_code=503,
            detail=["MongoDB is not configured. Set MONGO_URI in the AI backend .env."],
        )
    try:
        return mongo.get_db()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=[str(exc)]) from exc


@router.get("/form-ai/usage/summary", response_model=UsageSummary)
async def usage_summary(
    fromTs: str | None = None,
    toTs: str | None = None,
    path: str | None = None,
    api: str | None = None,
    sessionId: str | None = None,
) -> UsageSummary:
    return await service.summarize(
        _db(),
        from_ts=fromTs,
        to_ts=toTs,
        path=path,
        api=api,
        session_id=sessionId,
    )


@router.get("/form-ai/usage/runs", response_model=UsageRunListResult)
async def list_usage_runs(
    fromTs: str | None = None,
    toTs: str | None = None,
    path: str | None = None,
    api: str | None = None,
    sessionId: str | None = None,
    search: str | None = None,
    page: int = Query(default=1, ge=1),
    pageSize: int = Query(default=20, ge=1, le=100),
) -> UsageRunListResult:
    return await service.list_runs(
        _db(),
        from_ts=fromTs,
        to_ts=toTs,
        path=path,
        api=api,
        session_id=sessionId,
        search=search,
        page=page,
        page_size=pageSize,
    )


@router.get("/form-ai/usage/runs.csv")
async def usage_runs_csv(
    fromTs: str | None = None,
    toTs: str | None = None,
    path: str | None = None,
    api: str | None = None,
    sessionId: str | None = None,
    search: str | None = None,
) -> PlainTextResponse:
    text = await service.runs_csv(
        _db(),
        from_ts=fromTs,
        to_ts=toTs,
        path=path,
        api=api,
        session_id=sessionId,
        search=search,
    )
    return PlainTextResponse(
        text,
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="ai-assist-usage.csv"'},
    )


@router.get("/form-ai/usage/runs/{run_id}", response_model=UsageRunDetail)
async def get_usage_run(run_id: str) -> UsageRunDetail:
    found = await service.get_run(_db(), run_id)
    if found is None:
        raise HTTPException(status_code=404, detail=["Usage run not found."])
    return found
