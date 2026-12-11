"""Starter workflow Knowledge Base entries (Additional Fields / officer forms)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from app.kb.catalog import KbCatalog
from app.kb.logic import snap

DEFAULT_ACTOR = "System (workflow seed)"


def _days_ago(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


def build_workflow_seed_documents() -> tuple[
    list[dict[str, Any]], dict[str, list[dict[str, Any]]], dict[str, Any]
]:
    catalog = KbCatalog.workflow.value

    def mk(
        base: dict[str, Any],
        *,
        version: int = 1,
        live_version: int | None = 1,
        updated_at: str | None = None,
    ) -> dict[str, Any]:
        return {
            **base,
            "catalog": catalog,
            "version": version,
            "liveVersion": live_version,
            "archived": False,
            "updatedBy": DEFAULT_ACTOR,
            "updatedAt": updated_at or _days_ago(10),
        }

    entries: list[dict[str, Any]] = [
        mk(
            {
                "key": "policy.workflow_schema_guard",
                "kind": "policy",
                "title": "Workflow builder — allowed field types",
                "body": (
                    "You are building an officer workflow form (Additional Fields Builder), "
                    "not a citizen application form. Never use citizen-only types such as "
                    "applying_for, declaration, aadhaar eKYC, otp, or verification. "
                    "Use enableTransliteration (boolean) with transliterationField — not "
                    "'transliteration'. activity_timeline, previous_history, and "
                    "role_wise_history may each appear at most once per form."
                ),
                "appliesTo": {"modes": [], "fieldTypes": [], "keywords": []},
                "payload": None,
            }
        ),
        mk(
            {
                "key": "policy.workflow_table_vs_table_view",
                "kind": "policy",
                "title": "Editable table vs read-only table_view",
                "body": (
                    "Use type 'table' with 'columns' for editable grids. Use type 'table_view' "
                    "with 'tableViewColumns' for read-only display of API data (fees, line items). "
                    "table_view must be readonly."
                ),
                "appliesTo": {
                    "modes": [],
                    "fieldTypes": ["table", "table_view"],
                    "keywords": ["fee", "table", "grid"],
                },
                "payload": None,
            }
        ),
        mk(
            {
                "key": "std.pincode",
                "kind": "template",
                "title": "PIN code (workflow)",
                "body": "Standard Indian PIN code field for workflow forms.",
                "appliesTo": {
                    "modes": [],
                    "fieldTypes": ["pincode"],
                    "keywords": ["pin", "pincode", "postal"],
                },
                "payload": {
                    "type": "pincode",
                    "validators": [
                        {
                            "type": "regex",
                            "pattern": "^[1-9][0-9]{5}$",
                            "message": "Invalid PIN code",
                        }
                    ],
                },
            }
        ),
        mk(
            {
                "key": "std.officer_remarks",
                "kind": "template",
                "title": "Officer remarks (textarea)",
                "body": "Internal remarks field for approve/forward actions.",
                "appliesTo": {
                    "modes": [],
                    "fieldTypes": ["textarea"],
                    "keywords": ["remark", "comment", "note", "forward"],
                },
                "payload": {
                    "type": "textarea",
                    "required": False,
                },
            }
        ),
        mk(
            {
                "key": "std.activity_timeline",
                "kind": "template",
                "title": "Activity timeline (singleton)",
                "body": "Officer activity timeline widget — at most one per form.",
                "appliesTo": {
                    "modes": [],
                    "fieldTypes": ["activity_timeline"],
                    "keywords": ["timeline", "activity", "history"],
                },
                "payload": {
                    "type": "activity_timeline",
                    "readonly": True,
                },
            }
        ),
    ]

    versions: dict[str, list[dict[str, Any]]] = {}
    for rec in entries:
        versions[rec["key"]] = [snap(rec).model_dump()]

    live_set = {e["key"]: e["version"] for e in entries}
    changes = [
        {
            "key": e["key"],
            "title": e["title"],
            "kind": e["kind"],
            "change": "added",
            "fromVersion": None,
            "toVersion": 1,
        }
        for e in entries
    ]

    release = {
        "id": "rel_workflow_1",
        "catalog": catalog,
        "number": 1,
        "note": "Initial workflow / Additional Fields builder rules",
        "publishedBy": DEFAULT_ACTOR,
        "publishedAt": _days_ago(10),
        "liveSet": live_set,
        "changes": changes,
    }
    return entries, versions, release