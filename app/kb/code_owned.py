"""KB entries whose canonical content is owned by Python builders in this repo.

Published Mongo snapshots may lag behind code until an admin runs
``python -m app.kb.core_pack --publish-address-sections``. Assist always applies
the in-repo definitions for these keys so form inserts match the latest rules.
"""

from __future__ import annotations

from typing import Any

from app.kb.address_blocks import (
    ADDRESS_BUNDLE_KEY,
    ADDRESS_POLICY_KEY,
    correspondence_address_section,
    permanent_address_section,
)


def apply_code_owned_overrides(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return a new list with code-owned policy/bundle bodies refreshed from builders."""
    if not entries:
        return entries

    perm = permanent_address_section()
    corr = correspondence_address_section()

    policy_body: str | None = None
    try:
        from app.kb.core_pack import POLICIES

        for p in POLICIES:
            if p.key == ADDRESS_POLICY_KEY:
                policy_body = p.body
                break
    except Exception:  # noqa: BLE001
        policy_body = None

    out: list[dict[str, Any]] = []
    for entry in entries:
        key = entry.get("key")
        if key == ADDRESS_BUNDLE_KEY:
            payload = dict(entry.get("payload") or {})
            payload["sections"] = [perm, corr]
            entry = {**entry, "payload": payload}
        elif key == ADDRESS_POLICY_KEY and policy_body:
            entry = {**entry, "body": policy_body}
        out.append(entry)
    return out