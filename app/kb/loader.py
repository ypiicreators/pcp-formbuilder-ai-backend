"""Load the live Knowledge Base snapshot for AI generation."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

from app.config import get_settings
from app.db import mongo
from app.kb import repository as repo
from app.kb.catalog import KbCatalog, normalize_catalog
from app.kb.code_owned import apply_code_owned_overrides

logger = logging.getLogger("app.kb.loader")

RELEASES = repo.RELEASES
VERSIONS = repo.VERSIONS
ENTRIES = repo.ENTRIES


@dataclass
class _KbCache:
    catalog: str
    release_id: str
    entries: list[dict[str, Any]]
    fetched_at: float


_cache_by_catalog: dict[str, _KbCache] = {}


def invalidate_kb_cache(catalog: KbCatalog | str | None = None) -> None:
    """Drop in-memory live KB snapshot(s)."""
    global _cache_by_catalog
    if catalog is None:
        _cache_by_catalog = {}
        return
    cat = normalize_catalog(catalog).value
    _cache_by_catalog.pop(cat, None)


async def _load_release_entries(
    db, live_set: dict[str, int], catalog: KbCatalog
) -> list[dict[str, Any]]:
    """Fetch all live version docs and entry kinds in 2 batched queries."""
    if not live_set:
        return []

    keys = list(live_set.keys())
    version_filter: dict[str, Any] = {
        "catalog": catalog.value,
        "$or": [{"key": key, "version": ver} for key, ver in live_set.items()],
    }

    vdocs_by_key: dict[str, dict[str, Any]] = {}
    vdocs_cursor = db[VERSIONS].find(version_filter)
    async for vdoc in vdocs_cursor:
        k = vdoc.get("key")
        if k in live_set and vdoc.get("version") == live_set[k]:
            vdocs_by_key[k] = vdoc

    if catalog is KbCatalog.form and len(vdocs_by_key) < len(live_set):
        legacy_filter = {
            "catalog": {"$exists": False},
            "$or": [{"key": key, "version": ver} for key, ver in live_set.items()],
        }
        async for vdoc in db[VERSIONS].find(legacy_filter):
            k = vdoc.get("key")
            if k in live_set and k not in vdocs_by_key:
                if vdoc.get("version") == live_set[k]:
                    vdocs_by_key[k] = vdoc

    edocs_cursor = db[ENTRIES].find(
        {"catalog": catalog.value, "key": {"$in": keys}},
        {"key": 1, "kind": 1},
    )
    kind_by_key: dict[str, str] = {}
    async for edoc in edocs_cursor:
        k = edoc.get("key")
        if k:
            kind_by_key[k] = edoc.get("kind") or "policy"

    if catalog is KbCatalog.form:
        async for edoc in db[ENTRIES].find(
            {"key": {"$in": keys}, "catalog": {"$exists": False}},
            {"key": 1, "kind": 1},
        ):
            k = edoc.get("key")
            if k and k not in kind_by_key:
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
                "catalog": catalog.value,
                "kind": kind_by_key.get(key) or "policy",
                "title": vdoc.get("title", key),
                "body": vdoc.get("body", ""),
                "appliesTo": vdoc.get("appliesTo")
                or {"modes": [], "fieldTypes": [], "keywords": []},
                "payload": vdoc.get("payload"),
            }
        )
    return out


async def fetch_live_kb(
    *,
    catalog: KbCatalog | str = KbCatalog.form,
    force_refresh: bool = False,
) -> list[dict[str, Any]]:
    """Published entries from the current release for `catalog`, or []."""
    cat = normalize_catalog(catalog)
    cat_key = cat.value

    global _cache_by_catalog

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
    cached = _cache_by_catalog.get(cat_key)

    if (
        not force_refresh
        and ttl > 0
        and cached is not None
        and (now - cached.fetched_at) < ttl
    ):
        return cached.entries

    try:
        current_id = await repo.current_release_id(db, cat)
        if not current_id:
            _cache_by_catalog.pop(cat_key, None)
            logger.warning(
                "KB snapshot EMPTY: no published release for catalog=%s", cat_key
            )
            return []

        if (
            not force_refresh
            and ttl > 0
            and cached is not None
            and cached.release_id == current_id
        ):
            cached.fetched_at = now
            return cached.entries

        release = await db[RELEASES].find_one({"id": current_id})
        if not release:
            _cache_by_catalog.pop(cat_key, None)
            logger.warning("KB snapshot EMPTY: release %s not found", current_id)
            return []

        live_set: dict[str, int] = release.get("liveSet") or {}
        started = time.monotonic()
        out = apply_code_owned_overrides(await _load_release_entries(db, live_set, cat))

        by_kind: dict[str, int] = {}
        for e in out:
            by_kind[e["kind"]] = by_kind.get(e["kind"], 0) + 1
        logger.info(
            "KB snapshot loaded: catalog=%s release=%s entries=%d %s (%.0fms)",
            cat_key,
            current_id,
            len(out),
            by_kind,
            (time.monotonic() - started) * 1000,
        )
        if ttl > 0:
            _cache_by_catalog[cat_key] = _KbCache(
                release_id=current_id,
                catalog=cat_key,
                entries=out,
                fetched_at=now,
            )
        return out
    except Exception:  # noqa: BLE001
        logger.exception("KB live snapshot read failed catalog=%s", cat_key)
        return []