"""Compatibility wrapper — split logic is generic in split_field_groups."""

from app.core.split_field_groups import (
    CORR_SECTION_ID,
    PERM_SECTION_ID,
    try_apply_split_address_groups,
    try_apply_split_field_groups,
)

__all__ = [
    "CORR_SECTION_ID",
    "PERM_SECTION_ID",
    "try_apply_split_address_groups",
    "try_apply_split_field_groups",
]
