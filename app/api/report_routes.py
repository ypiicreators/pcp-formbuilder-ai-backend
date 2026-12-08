"""AI Assist report APIs (`/api/form-ai/reports`)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app.db import mongo
from app.reports import service
from app.reports.schemas import (
    CreateReportRequest,
    CreateReportResponse,
    PatchReportRequest,
    ReportDetail,
    ReportListResult,
)

router = APIRouter(tags=["form-ai-reports"])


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


@router.post("/form-ai/reports", response_model=CreateReportResponse, status_code=201)
async def create_report(body: CreateReportRequest) -> CreateReportResponse:
    db = _db()
    report_id = await service.create_report(db, body)
    return CreateReportResponse(reportId=report_id)


@router.get("/form-ai/reports", response_model=ReportListResult)
async def list_reports(
    search: str | None = None,
    jsonUnchanged: bool | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    pageSize: int = Query(default=10, ge=1, le=100),
) -> ReportListResult:
    db = _db()
    return await service.list_reports(
        db,
        search=search,
        json_unchanged_filter=jsonUnchanged,
        page=page,
        page_size=pageSize,
    )


@router.get("/form-ai/reports/{report_id}", response_model=ReportDetail)
async def get_report(report_id: str) -> ReportDetail:
    db = _db()
    found = await service.get_report(db, report_id)
    if found is None:
        raise HTTPException(status_code=404, detail=["Report not found."])
    return found


@router.patch("/form-ai/reports/{report_id}", response_model=ReportDetail)
async def patch_report(report_id: str, body: PatchReportRequest) -> ReportDetail:
    db = _db()
    try:
        return await service.update_report(db, report_id, body)
    except service.ReportUpdateError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.messages) from exc
