from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class LlmCall(BaseModel):
    stage: str = ""
    model: str = ""
    tier: str = ""
    inputTokens: int = 0
    outputTokens: int = 0
    cacheReadTokens: int = 0
    cacheWriteTokens: int = 0
    latencyMs: int = 0
    stopReason: str | None = None
    streamed: bool = False
    estimatedUsd: float = 0.0


class UsageRunSummary(BaseModel):
    runId: str
    sessionId: str | None = None
    createdAt: str
    finishedAt: str | None = None
    api: str = ""
    kind: str = ""
    path: str = ""
    promptPreview: str = ""
    fileName: str | None = None
    outcome: str = ""
    durationMs: int = 0
    callCount: int = 0
    haikuInputTokens: int = 0
    haikuOutputTokens: int = 0
    sonnetInputTokens: int = 0
    sonnetOutputTokens: int = 0
    cacheReadTokens: int = 0
    cacheWriteTokens: int = 0
    totalInputTokens: int = 0
    totalOutputTokens: int = 0
    estimatedUsd: float = 0.0


class UsageRunDetail(UsageRunSummary):
    calls: list[LlmCall] = Field(default_factory=list)


class UsageRunListResult(BaseModel):
    items: list[UsageRunSummary]
    total: int
    page: int
    pageSize: int


class UsageByPath(BaseModel):
    path: str
    runs: int
    estimatedUsd: float
    inputTokens: int
    outputTokens: int


class UsageByDay(BaseModel):
    day: str
    runs: int
    estimatedUsd: float
    inputTokens: int
    outputTokens: int


class UsageSummary(BaseModel):
    fromTs: str | None = None
    toTs: str | None = None
    runs: int = 0
    estimatedUsd: float = 0.0
    haikuInputTokens: int = 0
    haikuOutputTokens: int = 0
    sonnetInputTokens: int = 0
    sonnetOutputTokens: int = 0
    cacheReadTokens: int = 0
    totalInputTokens: int = 0
    totalOutputTokens: int = 0
    avgUsdPerRun: float = 0.0
    byPath: list[UsageByPath] = Field(default_factory=list)
    byDay: list[UsageByDay] = Field(default_factory=list)
    rates: dict[str, Any] = Field(default_factory=dict)
