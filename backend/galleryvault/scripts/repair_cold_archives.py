#!/usr/bin/env python3

from __future__ import annotations

import argparse
import asyncio
import hashlib
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from galleryvault.config import get_settings
from galleryvault.db.models import DuplicateGroup, Gallery, GalleryMetadata
from galleryvault.db.repositories.base import path_hash
from galleryvault.db.repositories.galleries_ingest import sync_storage_tier
from galleryvault.scanners.ehviewer import strip_gid_prefix
from galleryvault.services.cold_archive import (
    compute_cold_path,
    resolve_archive_roots,
    safe_title,
)
from galleryvault.services.downloader import gallery_dirname
from galleryvault.services.eh_client import EhClient
from galleryvault.services.eh_metadata import refresh_gdata

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("repair_cold_archives")

EXHENTAI_API_CHUNK_SIZE = 25
_UNGID_STABLE_RE = re.compile(r"^([0-9a-fA-F]{64})(?:-|$)")


@dataclass(frozen=True)
class _GallerySnap:
    id: int
    gid: int | None
    title: str
    title_jpn: str | None
    storage_path: str
    storage_type: str | None
    path_hash: str | None


def _stable_ungid_key(path_text: str, gallery: Gallery | _GallerySnap) -> str:
    name = Path(path_text).name
    stem = name[:-4] if name.lower().endswith(".cbz") else name
    match = _UNGID_STABLE_RE.match(stem)
    if match:
        return match.group(1).lower()
    if gallery.path_hash:
        return str(gallery.path_hash)
    return hashlib.sha256(f"gallery:{gallery.id}".encode()).hexdigest()


def parse_cold_storage_info(
    storage_path: str,
    configured_cold_roots: list[Path],
    override_cold_root: Path | None = None,
) -> tuple[Path | str, str, bool] | None:
    raw = storage_path.strip()
    if not raw:
        return None

    if raw.startswith("cold:"):
        inner = raw[5:].lstrip("/")
        parts = inner.split("/")
        if len(parts) >= 4 and parts[0] in {"cbz", "dir", "ungid"}:
            if override_cold_root:
                return override_cold_root, inner, True
            for cr in configured_cold_roots:
                if (cr / inner).exists():
                    return cr, inner, True
            if configured_cold_roots:
                return configured_cold_roots[0], inner, True
            return "cold", inner, True
        return None

    p = Path(raw)
    parts = p.parts
    if len(parts) >= 4:
        sub_type = parts[-4]
        if sub_type in {"cbz", "ungid", "dir"}:
            hh, ii = parts[-3], parts[-2]
            if len(hh) == 2 and len(ii) == 2:
                inferred_root = Path(*parts[:-4]) if len(parts) > 4 else Path("/")
                cold_root = override_cold_root or inferred_root
                return cold_root, sub_type, False

    for cr in configured_cold_roots:
        try:
            rel = p.relative_to(cr)
            rel_parts = rel.parts
            if len(rel_parts) >= 4 and rel_parts[0] in {"cbz", "ungid", "dir"}:
                return (override_cold_root or cr), rel_parts[0], False
        except ValueError:
            continue

    return None


async def fetch_gdata_batch(
    pairs: list[tuple[int, str]],
    base_url: str = "https://api.e-hentai.org",
    client: httpx.AsyncClient | None = None,
    semaphore: asyncio.Semaphore | None = None,
) -> dict[int, dict[str, Any]]:
    if not pairs:
        return {}
    settings = get_settings()
    if base_url:
        settings = settings.model_copy(update={"exhentai_base_url": base_url})

    if client is not None and not str(client.base_url):
        client.base_url = httpx.URL(base_url)

    eh_client = EhClient(settings=settings, client=client)
    if semaphore is not None:
        eh_client._semaphore = semaphore

    chunks = [
        pairs[i : i + EXHENTAI_API_CHUNK_SIZE]
        for i in range(0, len(pairs), EXHENTAI_API_CHUNK_SIZE)
    ]

    async def _fetch_chunk(chunk: list[tuple[int, str]]) -> dict[int, dict[str, Any]]:
        try:
            return await eh_client.fetch_gmetadata(chunk)
        except Exception as exc:  # noqa: BLE001
            logger.warning("GData API batch request failed: %s", exc)
            return {}

    tasks = [_fetch_chunk(chunk) for chunk in chunks]
    results_list = await asyncio.gather(*tasks)
    results: dict[int, dict[str, Any]] = {}
    for res in results_list:
        results.update(res)
    return results


def is_title_contaminated(
    title: str | None,
    title_jpn: str | None = None,
    gid: int | None = None,
) -> bool:
    if not title:
        return False
    if strip_gid_prefix(title, gid) != title:
        return True
    if re.match(r"^\d{4,9}[-\s_]", title):
        return True
    if gid is not None and (f"{gid}-{gid}-" in title or f"{gid}_{gid}_" in title):
        return True
    return bool(not title_jpn and re.search(r"[\u3040-\u309f\u30a0-\u30ff]", title))


def fallback_cleanse_titles(
    title: str | None,
    title_jpn: str | None = None,
    gid: int | None = None,
) -> tuple[str, str | None]:
    raw_title = (title or "").strip()
    clean_title = strip_gid_prefix(raw_title, gid).strip()
    if not clean_title:
        clean_title = raw_title

    clean_jpn = (title_jpn or "").strip() or None
    if (
        not clean_jpn
        and re.search(r"[\u3040-\u309f\u30a0-\u30ff]", clean_title)
        and not clean_title.isdigit()
    ):
        clean_jpn = clean_title

    return clean_title, clean_jpn


def _rewrite_copy_paths(
    copies: list[Any], old_path: str, new_path: str, old_key: str, new_key: str
) -> bool:
    touched = False
    for copy in copies:
        if not isinstance(copy, dict):
            continue
        if str(copy.get("path") or "") != old_path:
            continue
        copy["path"] = new_path
        if copy.get("key") == old_key:
            copy["key"] = new_key
        touched = True
    return touched


def _rewrite_duplicate_payload(payload: dict[str, Any], old_path: str, new_path: str) -> bool:
    old_key = path_hash(Path(old_path))
    new_key = path_hash(Path(new_path))
    copies = list(payload.get("copies") or [])
    touched = _rewrite_copy_paths(copies, old_path, new_path, old_key, new_key)
    if payload.get("winner_path") == old_path:
        payload["winner_path"] = new_path
        touched = True
    if touched:
        payload["copies"] = copies
    return touched


async def update_duplicate_groups_for_rename(
    session: AsyncSession,
    old_path: str,
    new_path: str,
    updated_rows: list[Any] | None = None,
) -> int:
    if updated_rows is None:
        if session is None or not hasattr(session, "scalars"):
            return 0
        updated_rows = list(
            (
                await session.scalars(
                    select(DuplicateGroup).where(DuplicateGroup.kind == "same_gid")
                )
            ).all()
        )

    changed = 0
    for row in updated_rows:
        payload = getattr(row, "payload", None)
        if isinstance(payload, dict):
            payload = dict(payload)
            if not _rewrite_duplicate_payload(payload, old_path, new_path):
                continue
            row.payload = payload
            changed += 1
            continue

        payload = {
            "copies": list(getattr(row, "copies", None) or []),
            "winner_path": getattr(row, "winner_path", None),
        }
        if not _rewrite_duplicate_payload(payload, old_path, new_path):
            continue
        row.copies = payload["copies"]
        row.winner_path = payload["winner_path"]
        changed += 1
    return changed


update_duplicate_records_for_rename = update_duplicate_groups_for_rename


def _resolve_cold_target(
    raw_path: str,
    cold_root: Path | str,
    sub_or_inner: str,
    is_prefix: bool,
    *,
    gallery: Gallery | _GallerySnap,
    is_cbz: bool,
) -> tuple[Path | None, Path | None, str]:
    disk_root = cold_root.resolve() if isinstance(cold_root, Path) else None
    stable_key = (
        _stable_ungid_key(sub_or_inner if is_prefix else raw_path, gallery)
        if gallery.gid is None
        else None
    )
    compute_root = disk_root if disk_root is not None else Path("/cold_placeholder")
    computed = compute_cold_path(
        compute_root,
        is_cbz=is_cbz,
        gid=gallery.gid,
        title=gallery.title,
        stable=stable_key,
    )
    if is_prefix:
        rel_computed = computed.relative_to(compute_root.resolve()).as_posix()
        expected_storage_path = f"cold:{rel_computed}"
        old_disk_path = (disk_root / sub_or_inner) if disk_root is not None else None
        new_disk_path = computed if disk_root is not None else None
    else:
        expected_storage_path = str(computed)
        old_disk_path = Path(raw_path)
        new_disk_path = computed
    return old_disk_path, new_disk_path, expected_storage_path


async def repair_cold_archives(
    db_url: str | AsyncEngine | async_sessionmaker[AsyncSession] | Any,
    execute: bool = False,
    cold_root_override: Path | None = None,
    limit: int | None = None,
    fix_titles: bool = True,
    fix_cold: bool = True,
    fix_local: bool = True,
    http_client: httpx.AsyncClient | None = None,
    semaphore: asyncio.Semaphore | None = None,
) -> dict[str, int]:
    settings = get_settings()
    configured_roots = resolve_archive_roots()

    should_dispose = False
    if isinstance(db_url, str):
        url = db_url
        if url.startswith("postgresql://"):
            url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
        engine = create_async_engine(url, pool_pre_ping=True)
        session_factory = async_sessionmaker(engine, expire_on_commit=False)
        should_dispose = True
    elif isinstance(db_url, AsyncEngine):
        engine = db_url
        session_factory = async_sessionmaker(engine, expire_on_commit=False)
    else:
        session_factory = db_url

    total_scanned = 0
    cold_archived_count = 0
    double_gid_count = 0
    needs_repair_count = 0
    repaired_count = 0
    skipped_missing_source = 0
    skipped_conflict = 0
    skipped_error = 0

    titles_cleansed = 0
    titles_cache_hits = 0
    titles_gdata_hits = 0
    titles_fallback = 0

    local_needs_repair_count = 0
    local_repaired_count = 0
    local_skipped_missing_source = 0
    local_skipped_conflict = 0
    local_skipped_error = 0

    duplicates_updated = 0

    try:
        async with session_factory() as session:
            query = (
                select(Gallery)
                .where(Gallery.storage_path.isnot(None), Gallery.storage_path != "")
                .order_by(Gallery.id)
            )
            if limit:
                query = query.limit(limit)

            result = await session.execute(query)
            galleries = result.scalars().all()
            total_scanned = len(galleries)

            if fix_titles and galleries:
                contaminated_galleries = [
                    g
                    for g in galleries
                    if is_title_contaminated(g.title, g.title_jpn, g.gid)
                ]

                cached_metadata_by_gid: dict[int, GalleryMetadata] = {}
                candidate_gids = [
                    g.gid for g in contaminated_galleries if g.gid is not None
                ]
                if candidate_gids:
                    try:
                        meta_query = select(GalleryMetadata).where(
                            GalleryMetadata.gid.in_(candidate_gids)
                        )
                        meta_res = await session.execute(meta_query)
                        for m in meta_res.scalars().all():
                            cached_metadata_by_gid[m.gid] = m
                    except Exception as exc:  # noqa: BLE001
                        logger.debug(
                            "gallery_metadata query skipped or unsupported: %s", exc
                        )

                cleansed_map: dict[int, tuple[str, str | None, str]] = {}
                need_gdata_pairs: list[tuple[int, str]] = []
                need_gdata_galleries: list[Gallery] = []

                for g in contaminated_galleries:
                    gid = g.gid
                    cached_m = cached_metadata_by_gid.get(gid) if gid else None
                    c_hit_title: str | None = None
                    c_hit_jpn: str | None = None

                    if cached_m and cached_m.title:
                        raw_c_title = cached_m.title.strip()
                        if (
                            raw_c_title
                            and strip_gid_prefix(raw_c_title, gid) == raw_c_title
                            and not re.match(r"^\d{4,9}[-\s_]", raw_c_title)
                        ):
                            c_hit_title = raw_c_title
                            c_hit_jpn = (
                                cached_m.title_jpn.strip()
                                if cached_m.title_jpn
                                else None
                            )
                            if not c_hit_jpn:
                                _, fb_j = fallback_cleanse_titles(
                                    g.title, g.title_jpn, gid
                                )
                                c_hit_jpn = fb_j

                    if c_hit_title:
                        cleansed_map[g.id] = (c_hit_title, c_hit_jpn, "cache")
                    else:
                        token = g.token or (cached_m.token if cached_m else None)
                        if gid and token:
                            need_gdata_pairs.append((gid, token))
                            need_gdata_galleries.append(g)
                        else:
                            fb_t, fb_j = fallback_cleanse_titles(
                                g.title, g.title_jpn, gid
                            )
                            cleansed_map[g.id] = (fb_t, fb_j, "fallback")

                if need_gdata_pairs:
                    base_url = (
                        settings.exhentai_base_url
                        if hasattr(settings, "exhentai_base_url")
                        else "https://api.e-hentai.org"
                    )
                    gdata_results = {}
                    if hasattr(session, "scalars"):
                        eh_client = EhClient(settings=settings, client=http_client)
                        if semaphore is not None:
                            eh_client._semaphore = semaphore
                        try:
                            gdata_results = await refresh_gdata(
                                session,
                                need_gdata_pairs,
                                client=eh_client,
                            )
                        except Exception as exc:  # noqa: BLE001
                            logger.warning(
                                "refresh_gdata failed, falling back to fetch_gdata_batch: %s",
                                exc,
                            )
                            gdata_results = {}
                    if not gdata_results:
                        gdata_results = await fetch_gdata_batch(
                            need_gdata_pairs,
                            base_url=base_url,
                            client=http_client,
                            semaphore=semaphore,
                        )
                else:
                    gdata_results = {}

                for g in need_gdata_galleries:
                    gm = gdata_results.get(g.gid) if g.gid else None
                    if gm and gm.get("title"):
                        clean_api_title = strip_gid_prefix(gm["title"], g.gid).strip()
                        if clean_api_title:
                            cleansed_map[g.id] = (
                                clean_api_title,
                                gm.get("title_jpn"),
                                "gdata",
                            )
                            continue
                    fb_t, fb_j = fallback_cleanse_titles(g.title, g.title_jpn, g.gid)
                    cleansed_map[g.id] = (fb_t, fb_j, "fallback")

                for g in contaminated_galleries:
                    if g.id not in cleansed_map:
                        continue
                    new_t, new_j, src = cleansed_map[g.id]
                    if new_t == g.title and new_j == g.title_jpn:
                        continue

                    titles_cleansed += 1
                    if src == "cache":
                        titles_cache_hits += 1
                    elif src == "gdata":
                        titles_gdata_hits += 1
                    else:
                        titles_fallback += 1

                    logger.info(
                        "[TITLE CLEANSED: %s] Gallery ID %d | GID %s\n  Old: %r (jpn: %r)\n  New: %r (jpn: %r)",
                        src.upper(),
                        g.id,
                        g.gid,
                        g.title,
                        g.title_jpn,
                        new_t,
                        new_j,
                    )

                    g.title = new_t
                    g.title_jpn = new_j

                    if execute and g.gid:
                        try:
                            m_rec = cached_metadata_by_gid.get(g.gid)
                            if not m_rec and hasattr(session, "get"):
                                m_rec = await session.get(GalleryMetadata, g.gid)
                            if m_rec:
                                m_rec.title = new_t
                                if new_j:
                                    m_rec.title_jpn = new_j
                                if g.gid in gdata_results:
                                    gr = gdata_results[g.gid]
                                    if gr.get("category"):
                                        m_rec.category = gr["category"]
                                    if gr.get("tags"):
                                        m_rec.tags = gr["tags"]
                                    if gr.get("file_count"):
                                        m_rec.file_count = gr["file_count"]
                                    if gr.get("file_size"):
                                        m_rec.file_size = gr["file_size"]
                            elif g.gid in gdata_results and hasattr(session, "add"):
                                gr = gdata_results[g.gid]
                                new_meta = GalleryMetadata(
                                    gid=g.gid,
                                    token=gr.get("token") or g.token,
                                    title=new_t,
                                    title_jpn=new_j,
                                    category=gr.get("category"),
                                    tags=gr.get("tags"),
                                    file_count=gr.get("file_count"),
                                    file_size=gr.get("file_size"),
                                )
                                session.add(new_meta)
                                cached_metadata_by_gid[g.gid] = new_meta
                        except Exception as exc:  # noqa: BLE001
                            logger.warning(
                                "Failed to update gallery_metadata for GID %s: %s",
                                g.gid,
                                exc,
                            )

                if execute and titles_cleansed > 0:
                    await session.commit()

            snapshots = [
                _GallerySnap(
                    id=int(g.id),
                    gid=int(g.gid) if g.gid is not None else None,
                    title=str(g.title or ""),
                    title_jpn=str(g.title_jpn) if g.title_jpn is not None else None,
                    storage_path=str(g.storage_path or ""),
                    storage_type=str(g.storage_type) if g.storage_type is not None else None,
                    path_hash=str(g.path_hash) if g.path_hash is not None else None,
                )
                for g in galleries
            ]
            fallback_by_id = {int(g.id): g for g in galleries}

        for snap in snapshots:
            raw_path = snap.storage_path
            if not raw_path:
                continue

            cold_info = parse_cold_storage_info(
                raw_path,
                configured_roots,
                override_cold_root=cold_root_override,
            )

            if cold_info:
                if not fix_cold:
                    continue
                cold_archived_count += 1
                cold_root, sub_or_inner, is_prefix = cold_info
                is_cbz = (
                    raw_path.lower().endswith(".cbz")
                    or snap.storage_type == "cbz"
                )

                try:
                    old_p, new_p, expected_storage_path = _resolve_cold_target(
                        raw_path,
                        cold_root,
                        sub_or_inner,
                        is_prefix,
                        gallery=snap,
                        is_cbz=is_cbz,
                    )
                except (ValueError, TypeError, OSError) as exc:
                    logger.warning(
                        "Failed to compute cold path for Gallery ID %d (gid=%s): %s",
                        snap.id,
                        snap.gid,
                        exc,
                    )
                    continue

                filename = Path(sub_or_inner if is_prefix else raw_path).name
                has_double_gid = False
                if snap.gid is not None:
                    gid_s = str(snap.gid)
                    if (
                        filename.startswith(f"{gid_s}-{gid_s}-")
                        or f"{gid_s}_{gid_s}_" in filename
                        or re.match(r"^\d+-\d+-", filename)
                    ):
                        has_double_gid = True
                        double_gid_count += 1

                if expected_storage_path == raw_path:
                    continue

                needs_repair_count += 1

                tag_log = "[DOUBLE GID]" if has_double_gid else "[PATH MISMATCH]"
                logger.info(
                    "%s Gallery ID %d | GID %s\n  Old: %s\n  New: %s",
                    tag_log,
                    snap.id,
                    snap.gid,
                    raw_path,
                    expected_storage_path,
                )

                if not execute:
                    continue

                if old_p is None or new_p is None or not old_p.exists():
                    logger.warning(
                        "[SKIP: SOURCE MISSING] Gallery ID %d: source file not found on disk: %s",
                        snap.id,
                        old_p if old_p is not None else raw_path,
                    )
                    skipped_missing_source += 1
                    continue

                if new_p.exists() and new_p != old_p:
                    logger.error(
                        "[SKIP: CONFLICT] Gallery ID %d: target file already exists on disk: %s",
                        snap.id,
                        new_p,
                    )
                    skipped_conflict += 1
                    continue

                try:
                    new_p.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(old_p, new_p)
                except OSError as exc:
                    logger.error(
                        "[ERROR] Failed to rename on disk for Gallery ID %d (%s -> %s): %s",
                        snap.id,
                        old_p,
                        new_p,
                        exc,
                    )
                    skipped_error += 1
                    continue

                async with session_factory() as item_session:
                    uses_real_get = hasattr(item_session, "get")
                    target = (
                        await item_session.get(Gallery, snap.id)
                        if uses_real_get
                        else fallback_by_id.get(snap.id)
                    )
                    if target is None:
                        try:
                            os.replace(new_p, old_p)
                        except OSError as revert_exc:
                            logger.error(
                                "[ERROR] Failed to revert rename for missing Gallery ID %d (%s -> %s): %s",
                                snap.id,
                                new_p,
                                old_p,
                                revert_exc,
                            )
                        skipped_error += 1
                        continue
                    orig_storage_path = snap.storage_path
                    orig_path_hash = snap.path_hash
                    orig_storage_tier = (
                        None if uses_real_get else getattr(target, "storage_tier", None)
                    )
                    orig_cold_at = (
                        None if uses_real_get else getattr(target, "cold_at", None)
                    )
                    try:
                        target.storage_path = expected_storage_path
                        target.path_hash = path_hash(new_p)
                        sync_storage_tier(
                            target,
                            new_p,
                            cold_roots=[cold_root] if isinstance(cold_root, Path) else None,
                        )
                        dup_delta = await update_duplicate_groups_for_rename(
                            item_session, raw_path, expected_storage_path
                        )
                        await item_session.commit()
                        duplicates_updated += dup_delta
                        repaired_count += 1
                        logger.info(
                            "[SUCCESS] Renamed on disk and committed DB for Gallery ID %d",
                            snap.id,
                        )
                    except Exception as exc:  # noqa: BLE001
                        try:
                            os.replace(new_p, old_p)
                        except OSError as revert_exc:
                            logger.error(
                                "[ERROR] Failed to revert rename for Gallery ID %d (%s -> %s): %s",
                                snap.id,
                                new_p,
                                old_p,
                                revert_exc,
                            )
                        if hasattr(item_session, "rollback"):
                            await item_session.rollback()
                        if not uses_real_get:
                            target.storage_path = orig_storage_path
                            target.path_hash = orig_path_hash
                            target.storage_tier = orig_storage_tier
                            target.cold_at = orig_cold_at
                        logger.error(
                            "[ERROR] DB commit failed after rename for Gallery ID %d; reverted disk rename: %s",
                            snap.id,
                            exc,
                        )
                        skipped_error += 1

            else:
                if not fix_local or snap.gid is None:
                    continue

                old_p = Path(raw_path)
                is_cbz = (
                    raw_path.lower().endswith(".cbz")
                    or snap.storage_type == "cbz"
                )
                download_mode = getattr(settings, "download_title", "japanese")

                if is_cbz:
                    expected_name = f"{snap.gid}-{safe_title(strip_gid_prefix(snap.title, snap.gid))}.cbz"
                else:
                    expected_name = gallery_dirname(
                        snap.gid,
                        snap.title_jpn,
                        snap.title,
                        mode=download_mode,
                    )

                has_double_gid = False
                gid_s = str(snap.gid)
                if (
                    old_p.name.startswith(f"{gid_s}-{gid_s}-")
                    or f"{gid_s}_{gid_s}_" in old_p.name
                    or re.match(r"^\d+-\d+-", old_p.name)
                ):
                    has_double_gid = True

                new_p = old_p.parent / expected_name
                expected_storage_path = str(new_p)

                needs_local_repair = has_double_gid or (
                    expected_storage_path != raw_path
                    and (
                        strip_gid_prefix(old_p.name, snap.gid) != old_p.name
                        or re.match(r"^\d{4,9}[-\s_]", old_p.name)
                    )
                )

                if not needs_local_repair or expected_storage_path == raw_path:
                    continue

                local_needs_repair_count += 1
                tag_log = (
                    "[LOCAL DOUBLE GID]"
                    if has_double_gid
                    else "[LOCAL PATH MISMATCH]"
                )
                logger.info(
                    "%s Gallery ID %d | GID %s\n  Old: %s\n  New: %s",
                    tag_log,
                    snap.id,
                    snap.gid,
                    raw_path,
                    expected_storage_path,
                )

                if not execute:
                    continue

                if not old_p.exists():
                    logger.warning(
                        "[SKIP: SOURCE MISSING] Local Gallery ID %d: source not found on disk: %s",
                        snap.id,
                        old_p,
                    )
                    local_skipped_missing_source += 1
                    continue

                if new_p.exists() and new_p != old_p:
                    logger.error(
                        "[SKIP: CONFLICT] Local Gallery ID %d: target already exists on disk: %s",
                        snap.id,
                        new_p,
                    )
                    local_skipped_conflict += 1
                    continue

                try:
                    new_p.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(old_p, new_p)
                except OSError as exc:
                    logger.error(
                        "[ERROR] Failed to rename local path for Gallery ID %d (%s -> %s): %s",
                        snap.id,
                        old_p,
                        new_p,
                        exc,
                    )
                    local_skipped_error += 1
                    continue

                async with session_factory() as item_session:
                    uses_real_get = hasattr(item_session, "get")
                    target = (
                        await item_session.get(Gallery, snap.id)
                        if uses_real_get
                        else fallback_by_id.get(snap.id)
                    )
                    if target is None:
                        try:
                            os.replace(new_p, old_p)
                        except OSError as revert_exc:
                            logger.error(
                                "[ERROR] Failed to revert local rename for missing Gallery ID %d (%s -> %s): %s",
                                snap.id,
                                new_p,
                                old_p,
                                revert_exc,
                            )
                        local_skipped_error += 1
                        continue
                    orig_storage_path = snap.storage_path
                    orig_path_hash = snap.path_hash
                    orig_storage_tier = (
                        None if uses_real_get else getattr(target, "storage_tier", None)
                    )
                    orig_cold_at = (
                        None if uses_real_get else getattr(target, "cold_at", None)
                    )
                    try:
                        target.storage_path = expected_storage_path
                        target.path_hash = path_hash(new_p)
                        sync_storage_tier(target, new_p)
                        dup_delta = await update_duplicate_groups_for_rename(
                            item_session, raw_path, expected_storage_path
                        )
                        await item_session.commit()
                        duplicates_updated += dup_delta
                        local_repaired_count += 1
                        logger.info(
                            "[SUCCESS] Renamed local path and committed DB for Gallery ID %d",
                            snap.id,
                        )
                    except Exception as exc:  # noqa: BLE001
                        try:
                            os.replace(new_p, old_p)
                        except OSError as revert_exc:
                            logger.error(
                                "[ERROR] Failed to revert local rename for Gallery ID %d (%s -> %s): %s",
                                snap.id,
                                new_p,
                                old_p,
                                revert_exc,
                            )
                        if hasattr(item_session, "rollback"):
                            await item_session.rollback()
                        if not uses_real_get:
                            target.storage_path = orig_storage_path
                            target.path_hash = orig_path_hash
                            target.storage_tier = orig_storage_tier
                            target.cold_at = orig_cold_at
                        logger.error(
                            "[ERROR] DB commit failed after local rename for Gallery ID %d; reverted disk rename: %s",
                            snap.id,
                            exc,
                        )
                        local_skipped_error += 1
    finally:
        if should_dispose:
            await engine.dispose()

    summary = {
        "total_scanned": total_scanned,
        "cold_archived": cold_archived_count,
        "double_gid_detected": double_gid_count,
        "needs_repair": needs_repair_count,
        "repaired": repaired_count,
        "skipped_missing_source": skipped_missing_source,
        "skipped_conflict": skipped_conflict,
        "skipped_error": skipped_error,
        "titles_cleansed": titles_cleansed,
        "titles_cache_hits": titles_cache_hits,
        "titles_gdata_hits": titles_gdata_hits,
        "titles_fallback": titles_fallback,
        "local_needs_repair": local_needs_repair_count,
        "local_repaired": local_repaired_count,
        "local_skipped_missing_source": local_skipped_missing_source,
        "local_skipped_conflict": local_skipped_conflict,
        "local_skipped_error": local_skipped_error,
        "duplicate_records_updated": duplicates_updated,
    }

    logger.info("================ Summary ================")
    logger.info("Total galleries scanned:    %d", summary["total_scanned"])
    logger.info("Titles cleansed:            %d", summary["titles_cleansed"])
    logger.info("  - Cache hits:             %d", summary["titles_cache_hits"])
    logger.info("  - GData API hits:         %d", summary["titles_gdata_hits"])
    logger.info("  - Fallback stripped:      %d", summary["titles_fallback"])
    logger.info("Cold archived galleries:    %d", summary["cold_archived"])
    logger.info("Double GID detected (cold): %d", summary["double_gid_detected"])
    logger.info("Cold CBZ needing repair:    %d", summary["needs_repair"])
    logger.info("Local items needing repair: %d", summary["local_needs_repair"])
    if execute:
        logger.info("Cold CBZ repaired:          %d", summary["repaired"])
        logger.info("Local items repaired:       %d", summary["local_repaired"])
        logger.info(
            "Skipped (source missing):   %d",
            summary["skipped_missing_source"]
            + summary["local_skipped_missing_source"],
        )
        logger.info(
            "Skipped (target conflict):  %d",
            summary["skipped_conflict"] + summary["local_skipped_conflict"],
        )
        logger.info(
            "Skipped (disk error):       %d",
            summary["skipped_error"] + summary["local_skipped_error"],
        )
    else:
        logger.info("Run with --execute to perform atomic rename and update DB.")
    logger.info("=========================================")

    return summary


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Repair gallery titles, cold archive CBZ files, and local directories."
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--execute",
        action="store_true",
        help="Execute disk rename and commit DB changes. Without this flag, runs in dry-run mode.",
    )
    group.add_argument(
        "--dry-run",
        action="store_true",
        default=True,
        help="Preview changes without modifying disk or DB (default).",
    )
    parser.add_argument(
        "--fix-titles",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Cleanse and update contaminated titles using cache, GData API, or strip_gid_prefix.",
    )
    parser.add_argument(
        "--fix-cold",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Repair cold archive CBZ files with double GID or path mismatch.",
    )
    parser.add_argument(
        "--fix-local",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Repair local non-cold archive directories or files.",
    )
    parser.add_argument(
        "--db-url",
        type=str,
        default=None,
        help="Database URL (defaults to DATABASE_URL env var or Settings.database_url).",
    )
    parser.add_argument(
        "--cold-root",
        type=str,
        default=None,
        help="Override cold archive root path.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Limit number of galleries to process.",
    )

    args = parser.parse_args()
    execute = bool(args.execute)

    settings = get_settings()
    db_url = args.db_url or os.environ.get("DATABASE_URL") or settings.database_url

    cold_root_override = Path(args.cold_root).resolve() if args.cold_root else None

    asyncio.run(
        repair_cold_archives(
            db_url=db_url,
            execute=execute,
            cold_root_override=cold_root_override,
            limit=args.limit,
            fix_titles=args.fix_titles,
            fix_cold=args.fix_cold,
            fix_local=args.fix_local,
        )
    )


if __name__ == "__main__":
    main()
