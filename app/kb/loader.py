"""Load the live Knowledge Base snapshot for AI generation.

Performance & scalability:
- Replaces N+1 per-entry MongoDB queries with 2 batched queries ($or / $in).
- Caches the immutable published release snapshot in memory with TTL check
  (invalidated immediately on publish / rollback via `invalidate_kb_cache()`).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

from app.config import get_settings
from app.db import mongo
from app.kb import repository as repo

logger = logging.getLogger("app.kb.loader")

RELEASES = repo.RELEASES
VERSIONS = repo.VERSIONS
ENTRIES = repo.ENTRIES


@dataclass
class _KbCache:
    release_id: str
    entries: list[dict[str, Any]]
    fetched_at: float


_cache: _KbCache | None = None


def invalidate_kb_cache() -> None:
    """Drop the in-memory live KB snapshot (call after publish or rollback)."""
    global _cache
    _cache = None


async def _load_release_entries(db, live_set: dict[str, int]) -> list[dict[str, Any]]:
    """Fetch all live version docs and entry kinds in 2 batched queries."""
    if not live_set:
        return []

    keys = list(live_set.keys())
    version_filter = {
        "$or": [{"key": key, "version": ver} for key, ver in live_set.items()]
    }

    vdocs_cursor = db[VERSIONS].find(version_filter)
    vdocs_by_key: dict[str, dict[str, Any]] = {}
    async for vdoc in vdocs_cursor:
        k = vdoc.get("key")
        if k in live_set and vdoc.get("version") == live_set[k]:
            vdocs_by_key[k] = vdoc

    edocs_cursor = db[ENTRIES].find(
        {"key": {"$in": keys}},
        {"key": 1, "kind": 1},
    )
    kind_by_key: dict[str, str] = {}
    async for edoc in edocs_cursor:
        k = edoc.get("key")
        if k:
            kind_by_key[k] = edoc.get("kind") or "policy"

    out: list[dict[str, Any]] = []
    for key, ver in live_set.items():
        vdoc = vdocs_by_key.get(key)
        if not vdoc:
            logger.warning("KB live entry %s v%s missing in versions", key, ver)
            continue
        out.append(
            {
                "key": key,
                "kind": kind_by_key.get(key) or "policy",
                "title": vdoc.get("title", key),
                "body": vdoc.get("body", ""),
                "appliesTo": vdoc.get("appliesTo")
                or {"modes": [], "fieldTypes": [], "keywords": []},
                "payload": vdoc.get("payload"),
            }
        )
    return out


async def fetch_live_kb(*, force_refresh: bool = False) -> list[dict[str, Any]]:
    """Published entries from the current release, or [] if Mongo/KB unavailable."""
    global _cache

    if not mongo.is_configured():
        logger.warning("KB snapshot EMPTY: MONGO_URI is not configured (KB features inactive)")
        return []
    try:
        db = mongo.get_db()
    except RuntimeError:
        logger.warning("KB snapshot EMPTY: Mongo is not connected (KB features inactive)")
        return []

    ttl = max(0.0, float(get_settings().kb_cache_ttl_seconds))
    now = time.monotonic()

    if not force_refresh and ttl > 0 and _cache is not None and (now - _cache.fetched_at) < ttl:
        return _cache.entries

    try:
        current_id = await repo.current_release_id(db)
        if not current_id:
            _cache = None
            logger.warning("KB snapshot EMPTY: no published release (publish KB entries in the admin)")
            return []

        # Published releases are immutable: if the release id hasn't changed,
        # refresh the TTL without re-fetching versions/entries.
        if not force_refresh and ttl > 0 and _cache is not None and _cache.release_id == current_id:
            _cache.fetched_at = now
            return _cache.entries

        release = await db[RELEASES].find_one({"id": current_id})
        if not release:
            _cache = None
            logger.warning("KB snapshot EMPTY: release %s not found", current_id)
            return []

        live_set: dict[str, int] = release.get("liveSet") or {}
        started = time.monotonic()
        out = await _load_release_entries(db, live_set)

        by_kind: dict[str, int] = {}
        for e in out:
            by_kind[e["kind"]] = by_kind.get(e["kind"], 0) + 1
        logger.info(
            "KB snapshot loaded: release=%s entries=%d %s (%.0fms, batched)",
            current_id,
            len(out),
            by_kind,
            (time.monotonic() - started) * 1000,
        )
        if ttl > 0:
            _cache = _KbCache(release_id=current_id, entries=out, fetched_at=now)
        return out
    except Exception:  # noqa: BLE001 — generation must continue if KB read fails
        logger.exception("KB live snapshot read failed")
        return []
