"""Request/response for SOP → workflow intent extract."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.graph_agent.models import GraphSnapshot
from app.workflow_intent import policy


class CatalogItem(BaseModel):
    id: int
    label: str
    extra: dict[str, Any] | None = None


class CatalogsPayload(BaseModel):
    phases: list[CatalogItem] = Field(default_factory=list)
    statuses: list[CatalogItem] = Field(default_factory=list)
    actions: list[CatalogItem] = Field(default_factory=list)
    roles: list[CatalogItem] = Field(default_factory=list)
    departments: list[CatalogItem] = Field(default_factory=list)
    step_types: list[CatalogItem] = Field(default_factory=list, alias="stepTypes")

    model_config = ConfigDict(populate_by_name=True, serialize_by_alias=True)


class IntentStage(BaseModel):
    key: str
    step_name: str = Field(alias="stepName")
    sla_working_days: float | None = Field(default=None, alias="slaWorkingDays")
    phase_label: str | None = Field(default=None, alias="phaseLabel")
    officer_status_label: str | None = Field(
        default=None, alias="officerStatusLabel"
    )
    citizen_status_label: str | None = Field(
        default=None, alias="citizenStatusLabel"
    )
    is_initial: bool = Field(default=False, alias="isInitial")
    is_final: bool = Field(default=False, alias="isFinal")
    kind: str | None = None
    origin_key: str | None = Field(default=None, alias="originKey")

    model_config = ConfigDict(populate_by_name=True, serialize_by_alias=True)

    @field_validator("step_name", mode="before")
    @classmethod
    def _name(cls, v: Any) -> str:
        return str(v or "").strip() or "Untitled"


class IntentMove(BaseModel):
    from_key: str = Field(alias="from")
    to_key: str = Field(alias="to")
    action_label: str = Field(alias="actionLabel")
    role_label: str | None = Field(default=None, alias="roleLabel")
    side_effect: str | None = Field(default=None, alias="sideEffect")

    model_config = ConfigDict(populate_by_name=True, serialize_by_alias=True)


class IntentPolicies(BaseModel):
    send_back_to_citizen_only_for: list[str] = Field(
        default_factory=list, alias="sendBackToCitizenOnlyFor"
    )
    on_citizen_resubmit: str | None = Field(
        default=None, alias="onCitizenResubmit"
    )
    no_send_back_to_citizen_on: list[str] = Field(
        default_factory=list, alias="noSendBackToCitizenOn"
    )

    model_config = ConfigDict(populate_by_name=True, serialize_by_alias=True)


class IntentQuestion(BaseModel):
    key: str
    prompt: str
    options: list[str] = Field(default_factory=list)


class WorkflowIntent(BaseModel):
    stages: list[IntentStage] = Field(default_factory=list)
    moves: list[IntentMove] = Field(default_factory=list)
    policies: IntentPolicies = Field(default_factory=IntentPolicies)
    questions: list[IntentQuestion] = Field(default_factory=list)
    portal_initial_step_id: int | None = Field(
        default=None, alias="portalInitialStepId"
    )
    portal_initial_key: str = Field(
        default=policy.PORTAL_INITIAL_KEY, alias="portalInitialKey"
    )

    model_config = ConfigDict(populate_by_name=True, serialize_by_alias=True)


class WorkflowIntentExtractRequest(BaseModel):
    session_id: str | None = Field(default=None, alias="sessionId")
    workflow_id: int = Field(alias="workflowId")
    text: str
    workflow_type_id: int | None = Field(default=None, alias="workflowTypeId")
    department_id: int | None = Field(default=None, alias="departmentId")
    catalogs: CatalogsPayload = Field(default_factory=CatalogsPayload)
    graph: GraphSnapshot = Field(default_factory=GraphSnapshot)

    model_config = ConfigDict(populate_by_name=True, serialize_by_alias=True)


class IntentIssue(BaseModel):
    severity: Literal["error", "warning"]
    code: str
    message: str


class WorkflowIntentExtractResponse(BaseModel):
    status: Literal["ok", "error"]
    session_id: str = Field(alias="sessionId")
    message: str = ""
    intent: WorkflowIntent | None = None
    issues: list[IntentIssue] = Field(default_factory=list)
    can_apply: bool = Field(default=False, alias="canApply")

    model_config = ConfigDict(populate_by_name=True, serialize_by_alias=True)
