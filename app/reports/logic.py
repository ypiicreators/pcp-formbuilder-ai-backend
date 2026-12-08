"""Pure helpers for AI Assist reports (no I/O)."""

from __future__ import annotations

import json
from typing import Any


def format_report_id(day: str, seq: int) -> str:
    """Human id: FAI-YYYYMMDD-NNNN."""
    return f"FAI-{day}-{seq:04d}"


def canonicalize(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str, ensure_ascii=False)


WORK_STATUSES = ("not_done", "in_progress", "done")


def normalize_work_status(value: Any) -> str:
    if value in WORK_STATUSES:
        return str(value)
    return "not_done"


def json_unchanged(json_before: Any, json_after: Any) -> bool:
    """True when the model returned nothing usable, or the form is identical."""
    if json_after is None:
        return True
    return canonicalize(json_before) == canonicalize(json_after)
