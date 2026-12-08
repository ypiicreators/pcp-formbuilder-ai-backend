"""Persist and fetch AI Assist reports in MongoDB."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from motor.motor_asyncio import AsyncIOMotorDatabase
from pymongo import DESCENDING, ReturnDocument

from app.reports.logic import format_report_id, json_unchanged, normalize_work_status
from app.reports.schemas import (
    CreateReportRequest,
    PatchReportRequest,
    ReportDetail,
    ReportListResult,
    ReportSummary,
)

COLLECTION = "ai_assist_reports"
SEQ_COLLECTION = "ai_assist_report_seq"

_SUMMARY_PROJECTION = {
    "conversation": 0,
    "jsonBefore": 0,
    "jsonAfter": 0,
    "diff": 0,
    "aiResponseText": 0,
    "errors": 0,
    "warnings": 0,
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _day_stamp(now: datetime | None = None) -> str:
    return (now or datetime.now(timezone.utc)).strftime("%Y%m%d")


def _summary_from_doc(doc: dict[str, Any]) -> ReportSummary:
    return ReportSummary(
        reportId=doc["reportId"],
        createdAt=doc["createdAt"],
        reporter=doc.get("reporter") or "admin",
        mode=doc.get("mode") or "formBuilder",
        serviceCode=doc.get("serviceCode"),
        formTitle=doc.get("formTitle"),
        description=doc.get("description") or "",
        failingPrompt=doc.get("failingPrompt") or "",
        jsonUnchanged=bool(doc.get("jsonUnchanged")),
        outcomeStatus=doc.get("outcomeStatus") or "proposal",
        appliedToCanvas=bool(doc.get("appliedToCanvas")),
        hasErrors=bool(doc.get("hasErrors")),
        devStatus=normalize_work_status(doc.get("devStatus")),  # type: ignore[arg-type]
        qaStatus=normalize_work_status(doc.get("qaStatus")),  # type: ignore[arg-type]
    )


def _detail_from_doc(doc: dict[str, Any]) -> ReportDetail:
    base = _summary_from_doc(doc)
    return ReportDetail(
        **base.model_dump(),
        aiResponseText=doc.get("aiResponseText") or "",
        errors=list(doc.get("errors") or []),
        warnings=list(doc.get("warnings") or []),
        diff=doc.get("diff"),
        jsonBefore=doc.get("jsonBefore"),
        jsonAfter=doc.get("jsonAfter"),
        conversation=doc.get("conversation") or [],
        devNotes=doc.get("devNotes") or "",
        qaNotes=doc.get("qaNotes") or "",
        devUpdatedBy=doc.get("devUpdatedBy"),
        devUpdatedAt=doc.get("devUpdatedAt"),
        qaUpdatedBy=doc.get("qaUpdatedBy"),
        qaUpdatedAt=doc.get("qaUpdatedAt"),
    )


async def ensure_indexes(db: AsyncIOMotorDatabase) -> None:
    col = db[COLLECTION]
    await col.create_index("reportId", unique=True)
    await col.create_index([("createdAt", DESCENDING)])


async def next_report_id(db: AsyncIOMotorDatabase, *, now: datetime | None = None) -> str:
    day = _day_stamp(now)
    rec = await db[SEQ_COLLECTION].find_one_and_update(
        {"_id": day},
        {"$inc": {"n": 1}},
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    seq = int((rec or {}).get("n") or 1)
    return format_report_id(day, seq)


async def create_report(db: AsyncIOMotorDatabase, body: CreateReportRequest) -> str:
    await ensure_indexes(db)
    report_id = await next_report_id(db)
    unchanged = json_unchanged(body.jsonBefore, body.jsonAfter)
    doc: dict[str, Any] = {
        "reportId": report_id,
        "createdAt": _now_iso(),
        "reporter": (body.reporter or "admin").strip() or "admin",
        "mode": body.mode,
        "serviceCode": body.serviceCode or None,
        "formTitle": body.formTitle or None,
        "description": (body.description or "").strip(),
        "failingPrompt": body.failingPrompt.strip(),
        "aiResponseText": body.aiResponseText or "",
        "outcomeStatus": body.outcomeStatus or "proposal",
        "errors": body.errors,
        "warnings": body.warnings,
        "diff": body.diff,
        "jsonBefore": body.jsonBefore,
        "jsonAfter": body.jsonAfter,
        "jsonUnchanged": unchanged,
        "appliedToCanvas": body.appliedToCanvas,
        "hasErrors": bool(body.errors) or body.outcomeStatus == "error",
        "conversation": [t.model_dump() for t in body.conversation],
        "devStatus": "not_done",
        "qaStatus": "not_done",
        "devNotes": "",
        "qaNotes": "",
        "devUpdatedBy": None,
        "devUpdatedAt": None,
        "qaUpdatedBy": None,
        "qaUpdatedAt": None,
    }
    await db[COLLECTION].insert_one(doc)
    return report_id


async def list_reports(
    db: AsyncIOMotorDatabase,
    *,
    search: str | None,
    json_unchanged_filter: bool | None,
    page: int,
    page_size: int,
) -> ReportListResult:
    query: dict[str, Any] = {}
    if json_unchanged_filter is not None:
        query["jsonUnchanged"] = json_unchanged_filter
    term = (search or "").strip()
    if term:
        query["$or"] = [
            {"reportId": {"$regex": term, "$options": "i"}},
            {"description": {"$regex": term, "$options": "i"}},
            {"failingPrompt": {"$regex": term, "$options": "i"}},
            {"reporter": {"$regex": term, "$options": "i"}},
            {"formTitle": {"$regex": term, "$options": "i"}},
            {"serviceCode": {"$regex": term, "$options": "i"}},
        ]

    col = db[COLLECTION]
    total = await col.count_documents(query)
    skip = max(0, (page - 1) * page_size)
    cursor = (
        col.find(query, _SUMMARY_PROJECTION)
        .sort("createdAt", DESCENDING)
        .skip(skip)
        .limit(page_size)
    )
    items = [_summary_from_doc(doc) async for doc in cursor]
    return ReportListResult(items=items, total=total, page=page, pageSize=page_size)


async def get_report(db: AsyncIOMotorDatabase, report_id: str) -> ReportDetail | None:
    doc = await db[COLLECTION].find_one({"reportId": report_id})
    if not doc:
        return None
    return _detail_from_doc(doc)


class ReportUpdateError(Exception):
    def __init__(self, status: int, messages: list[str]):
        self.status = status
        self.messages = messages
        super().__init__(messages[0] if messages else "Report update error")


async def update_report(
    db: AsyncIOMotorDatabase,
    report_id: str,
    body: PatchReportRequest,
) -> ReportDetail:
    doc = await db[COLLECTION].find_one({"reportId": report_id})
    if not doc:
        raise ReportUpdateError(404, ["Report not found."])

    next_dev = (
        normalize_work_status(body.devStatus)
        if body.devStatus is not None
        else normalize_work_status(doc.get("devStatus"))
    )
    next_qa = (
        normalize_work_status(body.qaStatus)
        if body.qaStatus is not None
        else normalize_work_status(doc.get("qaStatus"))
    )
    if next_qa == "done" and next_dev == "not_done":
        raise ReportUpdateError(
            422,
            ["Testing cannot be Done until developer status is In progress or Done."],
        )

    actor = (body.actor or "admin").strip() or "admin"
    now = _now_iso()
    patch: dict[str, Any] = {}
    if body.devStatus is not None:
        patch["devStatus"] = next_dev
        patch["devUpdatedBy"] = actor
        patch["devUpdatedAt"] = now
    if body.qaStatus is not None:
        patch["qaStatus"] = next_qa
        patch["qaUpdatedBy"] = actor
        patch["qaUpdatedAt"] = now
    if body.devNotes is not None:
        patch["devNotes"] = body.devNotes.strip()
        patch["devUpdatedBy"] = actor
        patch["devUpdatedAt"] = now
    if body.qaNotes is not None:
        patch["qaNotes"] = body.qaNotes.strip()
        patch["qaUpdatedBy"] = actor
        patch["qaUpdatedAt"] = now

    if patch:
        await db[COLLECTION].update_one({"reportId": report_id}, {"$set": patch})
        doc = await db[COLLECTION].find_one({"reportId": report_id})

    return _detail_from_doc(doc or {})
