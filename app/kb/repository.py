"""MongoDB persistence for the Knowledge Base."""

from __future__ import annotations

import logging
from typing import Any

from motor.motor_asyncio import AsyncIOMotorDatabase
from pymongo import UpdateOne

from app.config import get_settings
from app.kb.catalog import KbCatalog, doc_catalog, normalize_catalog
from app.kb.logic import snap
from app.kb.seed import build_seed_documents
from app.kb.workflow_seed import build_workflow_seed_documents

logger = logging.getLogger("app.kb.repository")

ENTRIES = "kb_entries"
VERSIONS = "kb_entry_versions"
RELEASES = "kb_releases"
META = "kb_meta"
META_ID = "singleton"


def _entry_id(catalog: KbCatalog, key: str) -> str:
    return f"{catalog.value}:{key}"


def _version_id(catalog: KbCatalog, key: str, version: int) -> str:
    return f"{catalog.value}:{key}:v{version}"


def _entry_query(catalog: KbCatalog, key: str) -> dict[str, Any]:
    return {"catalog": catalog.value, "key": key}


async def ensure_indexes(db: AsyncIOMotorDatabase) -> None:
    await db[ENTRIES].create_index([("catalog", 1), ("key", 1)], unique=True)
    await db[VERSIONS].create_index(
        [("catalog", 1), ("key", 1), ("version", 1)], unique=True
    )
    await db[RELEASES].create_index("id", unique=True)
    await db[RELEASES].create_index([("catalog", 1), ("number", 1)], unique=True)


async def backfill_catalog_fields(db: AsyncIOMotorDatabase) -> None:
    """One-time style backfill for DBs created before catalog existed."""
    await db[ENTRIES].update_many(
        {"catalog": {"$exists": False}},
        {"$set": {"catalog": KbCatalog.form.value}},
    )
    await db[VERSIONS].update_many(
        {"catalog": {"$exists": False}},
        {"$set": {"catalog": KbCatalog.form.value}},
    )
    await db[RELEASES].update_many(
        {"catalog": {"$exists": False}},
        {"$set": {"catalog": KbCatalog.form.value}},
    )
    meta = await db[META].find_one({"_id": META_ID})
    if meta and meta.get("currentReleaseId") and not meta.get("currentReleaseIdByCatalog"):
        await db[META].update_one(
            {"_id": META_ID},
            {
                "$set": {
                    "currentReleaseIdByCatalog": {
                        KbCatalog.form.value: meta["currentReleaseId"]
                    }
                }
            },
            upsert=True,
        )


async def _catalog_has_release(db: AsyncIOMotorDatabase, catalog: KbCatalog) -> bool:
    n = await db[RELEASES].count_documents({"catalog": catalog.value})
    if n > 0:
        return True
    if catalog is KbCatalog.form:
        legacy = await db[RELEASES].count_documents({"catalog": {"$exists": False}})
        return legacy > 0
    return False


async def _catalog_has_data(db: AsyncIOMotorDatabase, catalog: KbCatalog) -> bool:
    """True when a catalog already has releases or entry rows (skip re-seed)."""
    if await _catalog_has_release(db, catalog):
        return True
    n = await db[ENTRIES].count_documents({"catalog": catalog.value})
    if n > 0:
        return True
    if catalog is KbCatalog.form:
        legacy = await db[ENTRIES].count_documents({"catalog": {"$exists": False}})
        return legacy > 0
    return False


async def _insert_seed_batch(
    db: AsyncIOMotorDatabase,
    catalog: KbCatalog,
    entries: list[dict[str, Any]],
    versions_map: dict[str, list[dict[str, Any]]],
    release: dict[str, Any],
) -> None:
    for rec in entries:
        cid = _entry_id(catalog, rec["key"])
        await db[ENTRIES].insert_one({"_id": cid, **rec})
    for key, vers in versions_map.items():
        for v in vers:
            vid = _version_id(catalog, key, int(v["version"]))
            await db[VERSIONS].insert_one(
                {"_id": vid, "catalog": catalog.value, "key": key, **v}
            )
    await db[RELEASES].insert_one({"_id": release["id"], **release})
    await _set_current_release_id(db, catalog, release["id"])
    logger.info(
        "KB seeded catalog=%s release #%s (%d entries)",
        catalog.value,
        release["number"],
        len(release.get("liveSet") or {}),
    )


async def seed_if_empty(db: AsyncIOMotorDatabase) -> None:
    if not get_settings().kb_seed_on_empty:
        return
    await backfill_catalog_fields(db)

    if not await _catalog_has_data(db, KbCatalog.form):
        entries, versions_map, release = build_seed_documents()
        await _insert_seed_batch(db, KbCatalog.form, entries, versions_map, release)

    if not await _catalog_has_data(db, KbCatalog.workflow):
        entries, versions_map, release = build_workflow_seed_documents()
        await _insert_seed_batch(db, KbCatalog.workflow, entries, versions_map, release)


async def list_entries(
    db: AsyncIOMotorDatabase, catalog: KbCatalog | None = None
) -> list[dict[str, Any]]:
    filt: dict[str, Any] = {}
    if catalog is not None:
        filt["catalog"] = catalog.value
    cursor = db[ENTRIES].find(filt)
    return [doc async for doc in cursor]


async def get_entry(
    db: AsyncIOMotorDatabase, key: str, catalog: KbCatalog = KbCatalog.form
) -> dict[str, Any] | None:
    doc = await db[ENTRIES].find_one(_entry_query(catalog, key))
    if doc:
        return doc
    if catalog is KbCatalog.form:
        legacy = await db[ENTRIES].find_one(
            {"key": key, "catalog": {"$exists": False}}
        )
        return legacy
    return None


async def insert_entry(db: AsyncIOMotorDatabase, rec: dict[str, Any]) -> None:
    catalog = doc_catalog(rec)
    cid = _entry_id(catalog, rec["key"])
    rec = {**rec, "catalog": catalog.value}
    await db[ENTRIES].insert_one({"_id": cid, **rec})
    v = snap(rec).model_dump()
    vid = _version_id(catalog, rec["key"], int(v["version"]))
    await db[VERSIONS].insert_one(
        {"_id": vid, "catalog": catalog.value, "key": rec["key"], **v}
    )


async def replace_entry(db: AsyncIOMotorDatabase, rec: dict[str, Any]) -> None:
    catalog = doc_catalog(rec)
    key = rec["key"]
    existing = await get_entry(db, key, catalog)
    if not existing:
        raise KeyError(f'KB entry "{key}" not found for replace')
    # Keep the document's existing _id (ObjectId legacy vs catalog:key string).
    cid = existing["_id"]
    rec = {**rec, "catalog": catalog.value}
    rec.pop("_id", None)
    await db[ENTRIES].replace_one({"_id": cid}, {"_id": cid, **rec})
    v = snap(rec).model_dump()
    vid = _version_id(catalog, key, int(v["version"]))
    await db[VERSIONS].replace_one(
        {"_id": vid},
        {"_id": vid, "catalog": catalog.value, "key": key, **v},
        upsert=True,
    )


async def entry_versions(
    db: AsyncIOMotorDatabase, key: str, catalog: KbCatalog = KbCatalog.form
) -> list[dict[str, Any]]:
    cursor = (
        db[VERSIONS]
        .find({"catalog": catalog.value, "key": key})
        .sort("version", -1)
    )
    docs = [doc async for doc in cursor]
    if not docs and catalog is KbCatalog.form:
        cursor = db[VERSIONS].find(
            {"key": key, "catalog": {"$exists": False}}
        ).sort("version", -1)
        docs = [doc async for doc in cursor]
    for d in docs:
        d.pop("_id", None)
        d.pop("key", None)
        d.pop("catalog", None)
    return docs


async def list_releases(
    db: AsyncIOMotorDatabase, catalog: KbCatalog | None = None
) -> list[dict[str, Any]]:
    filt: dict[str, Any] = {}
    if catalog is not None:
        filt["catalog"] = catalog.value
    cursor = db[RELEASES].find(filt).sort("number", 1)
    return [doc async for doc in cursor]


async def releases_for_catalog(
    db: AsyncIOMotorDatabase, catalog: KbCatalog
) -> list[dict[str, Any]]:
    releases = await list_releases(db, catalog)
    if releases:
        return releases
    if catalog is KbCatalog.form:
        cursor = db[RELEASES].find({"catalog": {"$exists": False}}).sort("number", 1)
        return [doc async for doc in cursor]
    return []


async def _set_current_release_id(
    db: AsyncIOMotorDatabase, catalog: KbCatalog, release_id: str
) -> None:
    await db[META].update_one(
        {"_id": META_ID},
        {"$set": {f"currentReleaseIdByCatalog.{catalog.value}": release_id}},
        upsert=True,
    )
    if catalog is KbCatalog.form:
        await db[META].update_one(
            {"_id": META_ID},
            {"$set": {"currentReleaseId": release_id}},
            upsert=True,
        )


async def current_release_id(
    db: AsyncIOMotorDatabase, catalog: KbCatalog = KbCatalog.form
) -> str | None:
    meta = await db[META].find_one({"_id": META_ID})
    if not meta:
        return None
    by_cat = meta.get("currentReleaseIdByCatalog") or {}
    rid = by_cat.get(catalog.value)
    if rid:
        return rid
    if catalog is KbCatalog.form:
        return meta.get("currentReleaseId")
    return None


async def append_release(
    db: AsyncIOMotorDatabase, release: dict[str, Any]
) -> None:
    catalog = normalize_catalog(release.get("catalog"))
    await db[RELEASES].insert_one({"_id": release["id"], **release})
    await _set_current_release_id(db, catalog, release["id"])


async def update_entries_live_versions(
    db: AsyncIOMotorDatabase,
    live_set: dict[str, int],
    *,
    catalog: KbCatalog,
    keys: set[str],
) -> None:
    """Sync liveVersion for the given keys in one catalog (rollback)."""
    if not keys:
        return
    ops: list[UpdateOne] = []
    for key in keys:
        lv = live_set.get(key)
        ops.append(
            UpdateOne(_entry_query(catalog, key), {"$set": {"liveVersion": lv}})
        )
        if catalog is KbCatalog.form:
            ops.append(
                UpdateOne(
                    {"key": key, "catalog": {"$exists": False}},
                    {"$set": {"liveVersion": lv}},
                )
            )
    await db[ENTRIES].bulk_write(ops, ordered=False)