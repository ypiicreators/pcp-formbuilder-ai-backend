"""Per-request usage buffer (LLM calls) flushed to Mongo at the end of the run."""

from __future__ import annotations

import logging
import time
import uuid
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any, AsyncIterator

from app.core.doc_trace import current_stage, current_trace
from app.usage.pricing import estimate_usd, model_tier

logger = logging.getLogger("app.usage")

_run_id: ContextVar[str] = ContextVar("usage_run_id", default="")
_run_meta: ContextVar[dict[str, Any] | None] = ContextVar("usage_run_meta", default=None)
_calls: ContextVar[list[dict[str, Any]] | None] = ContextVar("usage_calls", default=None)
_started: ContextVar[float] = ContextVar("usage_started", default=0.0)


def current_run_id() -> str:
    return _run_id.get()


def start_run(
    *,
    api: str,
    kind: str,
    prompt: str | None = None,
    file_name: str | None = None,
    session_id: str | None = None,
) -> str:
    rid = current_trace() or uuid.uuid4().hex[:8]
    _run_id.set(rid)
    _calls.set([])
    _started.set(time.monotonic())
    preview = (prompt or "").strip().replace("\n", " ")
    _run_meta.set(
        {
            "runId": rid,
            "sessionId": (session_id or "").strip() or None,
            "api": api,
            "kind": kind,
            "promptPreview": preview[:240],
            "fileName": file_name,
            "createdAt": datetime.now(timezone.utc).isoformat(),
        }
    )
    return rid


def record_llm_usage(
    *,
    model: str,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    latency_ms: int = 0,
    stop_reason: str | None = None,
    streamed: bool = False,
) -> None:
    buf = _calls.get()
    if buf is None:
        return
    usd = estimate_usd(
        model=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read_tokens,
        cache_write_tokens=cache_write_tokens,
    )
    buf.append(
        {
            "stage": current_stage() or ("llm.stream" if streamed else "llm.generate"),
            "model": model,
            "tier": model_tier(model),
            "inputTokens": int(input_tokens or 0),
            "outputTokens": int(output_tokens or 0),
            "cacheReadTokens": int(cache_read_tokens or 0),
            "cacheWriteTokens": int(cache_write_tokens or 0),
            "latencyMs": int(latency_ms or 0),
            "stopReason": stop_reason,
            "streamed": bool(streamed),
            "estimatedUsd": usd,
        }
    )


def infer_path(kind: str, calls: list[dict[str, Any]]) -> str:
    """Stable path keys (UI maps these to plain-language labels)."""
    stages = " ".join(c.get("stage") or "" for c in calls).lower()
    if "screenshot" in stages:
        return "screenshot"
    if kind in ("document", "workflow_document"):
        return "table" if calls else "document_no_llm"
    if kind in ("edit", "workflow_edit"):
        return "fast_path" if not calls else "chat"
    if kind in ("generate", "workflow_generate"):
        return "kb" if not calls else "chat"
    return kind or "unknown"


def build_run_document(outcome: str) -> dict[str, Any] | None:
    meta = _run_meta.get()
    if not meta:
        return None
    calls = list(_calls.get() or [])
    started = _started.get()
    duration_ms = int((time.monotonic() - started) * 1000) if started else 0
    haiku_in = haiku_out = sonnet_in = sonnet_out = 0
    cache_read = cache_write = 0
    usd = 0.0
    for c in calls:
        usd += float(c.get("estimatedUsd") or 0)
        cache_read += int(c.get("cacheReadTokens") or 0)
        cache_write += int(c.get("cacheWriteTokens") or 0)
        if c.get("tier") == "haiku":
            haiku_in += int(c.get("inputTokens") or 0)
            haiku_out += int(c.get("outputTokens") or 0)
        else:
            sonnet_in += int(c.get("inputTokens") or 0)
            sonnet_out += int(c.get("outputTokens") or 0)
    path = infer_path(str(meta.get("kind") or ""), calls)
    return {
        **meta,
        "finishedAt": datetime.now(timezone.utc).isoformat(),
        "outcome": outcome,
        "durationMs": duration_ms,
        "path": path,
        "callCount": len(calls),
        "haikuInputTokens": haiku_in,
        "haikuOutputTokens": haiku_out,
        "sonnetInputTokens": sonnet_in,
        "sonnetOutputTokens": sonnet_out,
        "cacheReadTokens": cache_read,
        "cacheWriteTokens": cache_write,
        "totalInputTokens": haiku_in + sonnet_in,
        "totalOutputTokens": haiku_out + sonnet_out,
        "estimatedUsd": round(usd, 6),
        "calls": calls,
    }


async def persist_run(outcome: str) -> None:
    doc = build_run_document(outcome)
    if not doc:
        return
    try:
        from app.db import mongo
        from app.usage import service

        if not mongo.is_configured():
            logger.info(
                "USAGE skip persist runId=%s (Mongo off) path=%s usd=%.4f calls=%d",
                doc["runId"],
                doc["path"],
                doc["estimatedUsd"],
                doc["callCount"],
            )
            return
        await service.insert_run(mongo.get_db(), doc)
        logger.info(
            "USAGE persisted runId=%s path=%s outcome=%s usd=%.4f calls=%d in=%d out=%d",
            doc["runId"],
            doc["path"],
            outcome,
            doc["estimatedUsd"],
            doc["callCount"],
            doc["totalInputTokens"],
            doc["totalOutputTokens"],
        )
    except Exception:
        logger.exception("USAGE persist failed runId=%s", doc.get("runId"))


@asynccontextmanager
async def track_request(
    *,
    api: str,
    kind: str,
    prompt: str | None = None,
    file_name: str | None = None,
    session_id: str | None = None,
) -> AsyncIterator[dict[str, str]]:
    """Buffer LLM usage for one HTTP/SSE request and persist at the end."""
    start_run(
        api=api,
        kind=kind,
        prompt=prompt,
        file_name=file_name,
        session_id=session_id,
    )
    state: dict[str, str] = {"outcome": "ok"}
    try:
        yield state
    except Exception:
        if state.get("outcome") in (None, "ok"):
            state["outcome"] = "failed"
        raise
    finally:
        await persist_run(state.get("outcome") or "ok")
