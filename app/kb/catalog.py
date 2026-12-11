"""Knowledge Base catalog — separates Form Builder vs Workflow / Additional Fields."""

from __future__ import annotations

from enum import Enum


class KbCatalog(str, Enum):
    form = "form"
    workflow = "workflow"


DEFAULT_CATALOG = KbCatalog.form


def normalize_catalog(value: str | KbCatalog | None) -> KbCatalog:
    if value is None or value == "":
        return DEFAULT_CATALOG
    if isinstance(value, KbCatalog):
        return value
    raw = str(value).strip().lower()
    if raw in ("form", "citizen", "form_builder"):
        return KbCatalog.form
    if raw in ("workflow", "officer", "additional_fields", "workflow_form"):
        return KbCatalog.workflow
    raise ValueError(f'Unknown KB catalog "{value}" (use "form" or "workflow")')


def doc_catalog(doc: dict) -> KbCatalog:
    if not doc:
        return DEFAULT_CATALOG
    try:
        return normalize_catalog(doc.get("catalog"))
    except ValueError:
        return DEFAULT_CATALOG