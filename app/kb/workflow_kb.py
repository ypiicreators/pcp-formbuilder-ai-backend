"""Apply live workflow KB onto generated / edited workflow forms."""

from __future__ import annotations

from typing import Any

from app.kb.binder import bind_kb_to_form


def _as_sections_form(form: dict[str, Any] | list[dict[str, Any]]) -> tuple[dict[str, Any], bool]:
    if isinstance(form, list):
        return (
            {
                "sections": [
                    {
                        "id": "default_section",
                        "title": {"en": ""},
                        "fields": form,
                    }
                ]
            },
            True,
        )
    if isinstance(form, dict) and isinstance(form.get("sections"), list):
        return form, False
    return {"sections": []}, False


def _restore_shape(
    wrapped: dict[str, Any], was_flat: bool, original: dict[str, Any] | list[dict[str, Any]]
) -> dict[str, Any] | list[dict[str, Any]]:
    if not was_flat:
        return wrapped
    sections = wrapped.get("sections") or []
    if sections and isinstance(sections[0], dict):
        fields = sections[0].get("fields") or []
        return fields if isinstance(fields, list) else []
    return original if isinstance(original, list) else []


def apply_workflow_kb(
    form: dict[str, Any] | list[dict[str, Any]],
    entries: list[dict[str, Any]],
    user_text: str,
) -> tuple[dict[str, Any] | list[dict[str, Any]], list[str]]:
    if not entries:
        return form, []
    wrapped, was_flat = _as_sections_form(form)
    bound, warnings = bind_kb_to_form(wrapped, entries, user_text)
    return _restore_shape(bound, was_flat, form), warnings