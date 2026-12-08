"""AI Assist report API models — keep in sync with admin `aiAssistReport.types.ts`."""

from __future__ import annotations

from typing import Any, Literal

WorkStatus = Literal["not_done", "in_progress", "done"]

from pydantic import BaseModel, Field


class ConversationTurn(BaseModel):
    role: Literal["user", "ai"]
    text: str = ""


class CreateReportRequest(BaseModel):
    description: str = Field(default="", description="Officer note: what they expected.")
    mode: Literal["formBuilder", "workflowBuilder"] = "formBuilder"
    reporter: str = Field(default="admin")
    serviceCode: str | None = None
    formTitle: str | None = None
    failingPrompt: str = Field(..., min_length=1)
    aiResponseText: str = ""
    outcomeStatus: str = "proposal"
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    diff: Any = None
    jsonBefore: Any = None
    jsonAfter: Any = None
    appliedToCanvas: bool = False
    conversation: list[ConversationTurn] = Field(default_factory=list)


class PatchReportRequest(BaseModel):
    devStatus: WorkStatus | None = None
    qaStatus: WorkStatus | None = None
    devNotes: str | None = None
    qaNotes: str | None = None
    actor: str = "admin"


class CreateReportResponse(BaseModel):
    reportId: str


class ReportSummary(BaseModel):
    reportId: str
    createdAt: str
    reporter: str
    mode: str
    serviceCode: str | None = None
    formTitle: str | None = None
    description: str = ""
    failingPrompt: str = ""
    jsonUnchanged: bool
    outcomeStatus: str
    appliedToCanvas: bool = False
    hasErrors: bool = False
    devStatus: WorkStatus = "not_done"
    qaStatus: WorkStatus = "not_done"


class ReportDetail(ReportSummary):
    aiResponseText: str = ""
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    diff: Any = None
    jsonBefore: Any = None
    jsonAfter: Any = None
    conversation: list[ConversationTurn] = Field(default_factory=list)
    devNotes: str = ""
    qaNotes: str = ""
    devUpdatedBy: str | None = None
    devUpdatedAt: str | None = None
    qaUpdatedBy: str | None = None
    qaUpdatedAt: str | None = None


class ReportListResult(BaseModel):
    items: list[ReportSummary]
    total: int
    page: int
    pageSize: int
