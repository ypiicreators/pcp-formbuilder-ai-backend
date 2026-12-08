"""Format live KB entries for LLM user prompts with relevance ranking & token budget."""

from __future__ import annotations

import json
import logging
from typing import Any

from app.config import get_settings
from app.kb.identity import resolve_identity
from app.kb.match import select_kb_entries

logger = logging.getLogger("app.kb.prompt")


class KbPromptContext:
    """Published KB for one request. Builds a prompt block scoped to a given text,
    so each call only carries the entries that match what it is generating."""

    def __init__(self, entries: list[dict[str, Any]], *, mode: str = "document") -> None:
        self.entries = entries
        self.mode = mode

    def block_for(self, text: str) -> str:
        return build_kb_prompt_block(self.entries, text, mode=self.mode)

    def identity_for(self, label: str, field_type: str | None = None):
        """Canonical id/type pinned by a KB template for a field with this label, if any."""
        return resolve_identity(self.entries, label, field_type)


def _format_entry(e: dict[str, Any]) -> str:
    kind = e.get("kind")
    key = e.get("key")
    title = e.get("title", key)
    parts = [f"### [{kind}] {title} (`{key}`)"]
    body = (e.get("body") or "").strip()
    if body:
        parts.append(body)
    payload = e.get("payload")
    if payload is not None:
        parts.append("Payload (use exactly for datasource or field merge):")
        # Compact JSON saves ~25-30% tokens vs indent=2 with zero loss of clarity.
        parts.append(json.dumps(payload, separators=(",", ":"), ensure_ascii=False))
    return "\n".join(parts)


def build_kb_prompt_block(
    entries: list[dict[str, Any]],
    user_text: str,
    *,
    mode: str = "generate",
    max_chars: int | None = None,
    max_entries: int | None = None,
) -> str:
    """Non-empty when at least one live entry applies to this request.

    Enforces configurable entry and character caps (ranked by relevance) so a
    growing KB never causes unbounded prompt growth or latency spikes.
    """
    picked = select_kb_entries(entries, user_text, mode=mode)
    if not picked:
        return ""

    settings = get_settings()
    char_budget = max_chars if max_chars is not None else settings.kb_prompt_max_chars
    entry_limit = max_entries if max_entries is not None else settings.kb_prompt_max_entries

    header_lines = [
        "PUBLISHED KNOWLEDGE BASE (mandatory — overrides generic guesses):",
    ]
    if mode != "edit":
        header_lines.extend(
            [
                "When a rule or API below applies, follow it exactly. For API-backed dropdowns",
                'use "datasource" from the entry — never invent static "options". Set',
                '"kbKey" on the field to the entry key (e.g. geo.district_api).',
            ]
        )
    else:
        header_lines.append(
            "Follow these policies. Do not change datasources, options, or validators "
            "on fields the instruction did not name."
        )
    header = "\n".join(header_lines)

    sections: list[str] = [header]
    used_chars = len(header)
    included = 0

    for e in picked:
        if entry_limit > 0 and included >= entry_limit:
            break
        block = _format_entry(e)
        projected = used_chars + 2 + len(block)
        if char_budget > 0 and included > 0 and projected > char_budget:
            continue
        sections.append(block)
        used_chars = projected
        included += 1

    if included < len(picked):
        logger.info(
            "KB prompt capped: included %d/%d matched entries (%d chars, budget=%d)",
            included,
            len(picked),
            used_chars,
            char_budget,
        )

    return "\n\n".join(sections).strip()
