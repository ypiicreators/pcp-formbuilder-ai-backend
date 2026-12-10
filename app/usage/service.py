"""Persist and query AI Assist usage runs (not quality reports)."""

from __future__ import annotations

import csv
import io
from datetime import datetime, timezone
from typing import Any

from motor.motor_asyncio import AsyncIOMotorDatabase
from pymongo import DESCENDING

from app.usage.pricing import rates_payload
from app.usage.schemas import (
    LlmCall,
    UsageByDay,
    UsageByPath,
    UsageRunDetail,
    UsageRunListResult,
    UsageRunSummary,
    UsageSummary,
)

COLLECTION = "ai_assist_usage_runs"

_SUMMARY_PROJECTION = {"calls": 0}


def _summary_from_doc(doc: dict[str, Any]) -> UsageRunSummary:
    return UsageRunSummary(
        runId=doc["runId"],
        sessionId=doc.get("sessionId"),
        createdAt=doc.get("createdAt") or "",
        finishedAt=doc.get("finishedAt"),
        api=doc.get("api") or "",
        kind=doc.get("kind") or "",
        path=doc.get("path") or "",
        promptPreview=doc.get("promptPreview") or "",
        fileName=doc.get("fileName"),
        outcome=doc.get("outcome") or "",
        durationMs=int(doc.get("durationMs") or 0),
        callCount=int(doc.get("callCount") or 0),
        haikuInputTokens=int(doc.get("haikuInputTokens") or 0),
        haikuOutputTokens=int(doc.get("haikuOutputTokens") or 0),
        sonnetInputTokens=int(doc.get("sonnetInputTokens") or 0),
        sonnetOutputTokens=int(doc.get("sonnetOutputTokens") or 0),
        cacheReadTokens=int(doc.get("cacheReadTokens") or 0),
        cacheWriteTokens=int(doc.get("cacheWriteTokens") or 0),
        totalInputTokens=int(doc.get("totalInputTokens") or 0),
        totalOutputTokens=int(doc.get("totalOutputTokens") or 0),
        estimatedUsd=float(doc.get("estimatedUsd") or 0),
    )


def _detail_from_doc(doc: dict[str, Any]) -> UsageRunDetail:
    base = _summary_from_doc(doc)
    calls = []
    for raw in doc.get("calls") or []:
        if isinstance(raw, dict):
            calls.append(LlmCall.model_validate(raw))
    return UsageRunDetail(**base.model_dump(), calls=calls)


def _match(
    *,
    from_ts: str | None,
    to_ts: str | None,
    path: str | None,
    api: str | None,
    session_id: str | None,
    search: str | None,
) -> dict[str, Any]:
    q: dict[str, Any] = {}
    created: dict[str, Any] = {}
    if from_ts:
        created["$gte"] = from_ts
    if to_ts:
        created["$lte"] = to_ts
    if created:
        q["createdAt"] = created
    if path:
        q["path"] = path
    if api:
        q["api"] = api
    if session_id:
        q["sessionId"] = session_id
    if search and search.strip():
        term = search.strip()
        q["$or"] = [
            {"runId": {"$regex": term, "$options": "i"}},
            {"fileName": {"$regex": term, "$options": "i"}},
            {"promptPreview": {"$regex": term, "$options": "i"}},
            {"sessionId": {"$regex": term, "$options": "i"}},
        ]
    return q


async def insert_run(db: AsyncIOMotorDatabase, doc: dict[str, Any]) -> None:
    coll = db[COLLECTION]
    await coll.create_index("runId", unique=True)
    await coll.create_index([("createdAt", DESCENDING)])
    await coll.create_index("path")
    await coll.insert_one(doc)


async def list_runs(
    db: AsyncIOMotorDatabase,
    *,
    from_ts: str | None = None,
    to_ts: str | None = None,
    path: str | None = None,
    api: str | None = None,
    session_id: str | None = None,
    search: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> UsageRunListResult:
    coll = db[COLLECTION]
    q = _match(
        from_ts=from_ts,
        to_ts=to_ts,
        path=path,
        api=api,
        session_id=session_id,
        search=search,
    )
    total = await coll.count_documents(q)
    skip = max(page - 1, 0) * page_size
    cursor = (
        coll.find(q, _SUMMARY_PROJECTION)
        .sort("createdAt", DESCENDING)
        .skip(skip)
        .limit(page_size)
    )
    items = [_summary_from_doc(d) async for d in cursor]
    return UsageRunListResult(items=items, total=total, page=page, pageSize=page_size)


async def get_run(db: AsyncIOMotorDatabase, run_id: str) -> UsageRunDetail | None:
    doc = await db[COLLECTION].find_one({"runId": run_id})
    if not doc:
        return None
    return _detail_from_doc(doc)


async def summarize(
    db: AsyncIOMotorDatabase,
    *,
    from_ts: str | None = None,
    to_ts: str | None = None,
    path: str | None = None,
    api: str | None = None,
    session_id: str | None = None,
) -> UsageSummary:
    coll = db[COLLECTION]
    q = _match(
        from_ts=from_ts,
        to_ts=to_ts,
        path=path,
        api=api,
        session_id=session_id,
        search=None,
    )
    pipeline = [
        {"$match": q} if q else {"$match": {}},
        {
            "$facet": {
                "totals": [
                    {
                        "$group": {
                            "_id": None,
                            "runs": {"$sum": 1},
                            "estimatedUsd": {"$sum": "$estimatedUsd"},
                            "haikuInputTokens": {"$sum": "$haikuInputTokens"},
                            "haikuOutputTokens": {"$sum": "$haikuOutputTokens"},
                            "sonnetInputTokens": {"$sum": "$sonnetInputTokens"},
                            "sonnetOutputTokens": {"$sum": "$sonnetOutputTokens"},
                            "cacheReadTokens": {"$sum": "$cacheReadTokens"},
                            "totalInputTokens": {"$sum": "$totalInputTokens"},
                            "totalOutputTokens": {"$sum": "$totalOutputTokens"},
                        }
                    }
                ],
                "byPath": [
                    {
                        "$group": {
                            "_id": "$path",
                            "runs": {"$sum": 1},
                            "estimatedUsd": {"$sum": "$estimatedUsd"},
                            "inputTokens": {"$sum": "$totalInputTokens"},
                            "outputTokens": {"$sum": "$totalOutputTokens"},
                        }
                    },
                    {"$sort": {"estimatedUsd": -1}},
                ],
                "byDay": [
                    {
                        "$group": {
                            "_id": {"$substr": ["$createdAt", 0, 10]},
                            "runs": {"$sum": 1},
                            "estimatedUsd": {"$sum": "$estimatedUsd"},
                            "inputTokens": {"$sum": "$totalInputTokens"},
                            "outputTokens": {"$sum": "$totalOutputTokens"},
                        }
                    },
                    {"$sort": {"_id": 1}},
                ],
            }
        },
    ]
    rows = await coll.aggregate(pipeline).to_list(1)
    facet = rows[0] if rows else {"totals": [], "byPath": [], "byDay": []}
    tot = (facet.get("totals") or [{}])[0] if facet.get("totals") else {}
    runs = int(tot.get("runs") or 0)
    usd = float(tot.get("estimatedUsd") or 0)
    return UsageSummary(
        fromTs=from_ts,
        toTs=to_ts,
        runs=runs,
        estimatedUsd=round(usd, 6),
        haikuInputTokens=int(tot.get("haikuInputTokens") or 0),
        haikuOutputTokens=int(tot.get("haikuOutputTokens") or 0),
        sonnetInputTokens=int(tot.get("sonnetInputTokens") or 0),
        sonnetOutputTokens=int(tot.get("sonnetOutputTokens") or 0),
        cacheReadTokens=int(tot.get("cacheReadTokens") or 0),
        totalInputTokens=int(tot.get("totalInputTokens") or 0),
        totalOutputTokens=int(tot.get("totalOutputTokens") or 0),
        avgUsdPerRun=round(usd / runs, 6) if runs else 0.0,
        byPath=[
            UsageByPath(
                path=r.get("_id") or "unknown",
                runs=int(r.get("runs") or 0),
                estimatedUsd=round(float(r.get("estimatedUsd") or 0), 6),
                inputTokens=int(r.get("inputTokens") or 0),
                outputTokens=int(r.get("outputTokens") or 0),
            )
            for r in facet.get("byPath") or []
        ],
        byDay=[
            UsageByDay(
                day=r.get("_id") or "",
                runs=int(r.get("runs") or 0),
                estimatedUsd=round(float(r.get("estimatedUsd") or 0), 6),
                inputTokens=int(r.get("inputTokens") or 0),
                outputTokens=int(r.get("outputTokens") or 0),
            )
            for r in facet.get("byDay") or []
        ],
        rates=rates_payload(),
    )


async def runs_csv(
    db: AsyncIOMotorDatabase,
    *,
    from_ts: str | None = None,
    to_ts: str | None = None,
    path: str | None = None,
    api: str | None = None,
    session_id: str | None = None,
    search: str | None = None,
    limit: int = 2000,
) -> str:
    coll = db[COLLECTION]
    q = _match(
        from_ts=from_ts,
        to_ts=to_ts,
        path=path,
        api=api,
        session_id=session_id,
        search=search,
    )
    cursor = coll.find(q, _SUMMARY_PROJECTION).sort("createdAt", DESCENDING).limit(limit)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "runId",
            "createdAt",
            "api",
            "kind",
            "path",
            "outcome",
            "fileName",
            "durationMs",
            "callCount",
            "haikuInput",
            "haikuOutput",
            "sonnetInput",
            "sonnetOutput",
            "cacheRead",
            "totalInput",
            "totalOutput",
            "estimatedUsd",
            "promptPreview",
        ]
    )
    async for doc in cursor:
        writer.writerow(
            [
                doc.get("runId"),
                doc.get("createdAt"),
                doc.get("api"),
                doc.get("kind"),
                doc.get("path"),
                doc.get("outcome"),
                doc.get("fileName") or "",
                doc.get("durationMs") or 0,
                doc.get("callCount") or 0,
                doc.get("haikuInputTokens") or 0,
                doc.get("haikuOutputTokens") or 0,
                doc.get("sonnetInputTokens") or 0,
                doc.get("sonnetOutputTokens") or 0,
                doc.get("cacheReadTokens") or 0,
                doc.get("totalInputTokens") or 0,
                doc.get("totalOutputTokens") or 0,
                doc.get("estimatedUsd") or 0,
                (doc.get("promptPreview") or "").replace("\n", " "),
            ]
        )
    return buf.getvalue()


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
