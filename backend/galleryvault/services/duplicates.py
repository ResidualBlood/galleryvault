from __future__ import annotations

import asyncio
import logging
from typing import Any

from gallery_dedup import (
    DUP_CORE_MIN_EFFECTIVE_LEN,
    DUP_SCORE_ARTIST_ONE_EMPTY,
    DUP_SCORE_ARTIST_SAME,
    DUP_SCORE_CORE_EXACT,
    DUP_SCORE_THRESHOLD,
    _CandidateItem,
    _cluster_duplicate_candidates,
    _core_effective_length,
    artist_from_title,
    calculate_duplicate_score,
    duplicate_group_is_ignored,
    extract_duplicate_artist_and_core,
    find_duplicate_groups,
    find_gallery_duplicate_groups,
    normalize_title,
)

from ..db.repositories.duplicates import DuplicateGroupRepository
from ..db.session import safe_transaction
from .duplicate_groups import mark_kind_scanned

logger = logging.getLogger(__name__)

cross_gid_scan_lock = asyncio.Lock()


async def scan_library_cross_gid_groups_locked(
    session_factory: Any = None, *, wait: bool
) -> list[dict[str, Any]] | None:
    if not wait and cross_gid_scan_lock.locked():
        return None
    async with cross_gid_scan_lock:
        return await scan_library_cross_gid_groups(session_factory)


def _gallery_candidate(row: Any) -> dict[str, Any]:
    return {
        "id": row.id,
        "gid": row.gid,
        "title": row.title,
        "title_jpn": row.title_jpn,
        "file_size": row.file_size,
        "pages": getattr(row, "pages", None),
        "page_count": row.page_count,
        "file_count": row.file_count,
        "category": row.category,
        "storage_path": row.storage_path,
        "storage_type": row.storage_type,
        "token": row.token,
    }


async def _artist_tag_map(fav_repo: Any, gallery_ids: list[int]) -> dict[int, list[tuple[str, str]]]:
    load_tags = getattr(fav_repo, "artist_tags_for_gallery_ids", None)
    if load_tags is None:
        load_tags = fav_repo.tags_for_gallery_ids
    return await load_tags(gallery_ids)


async def scan_library_cross_gid_groups(
    session_factory: Any = None,
) -> list[dict[str, Any]]:
    from ..app.dependencies import get_current_settings

    if get_current_settings().active_dedup_engine == "content":
        return []
    if session_factory is None:
        from ..app.state import app_state

        if not app_state.session_factory:
            session_factory = None
        else:
            session_factory = app_state.background_session_factory or app_state.session_factory
    if not session_factory:
        return []

    from sqlalchemy import select
    from sqlalchemy.orm import load_only

    from ..db.models import FavoriteItem, Gallery
    from ..db.repository import FavoritesRepository

    async with session_factory() as session:
        gallery_stmt = (
            select(Gallery)
            .options(
                load_only(
                    Gallery.id,
                    Gallery.gid,
                    Gallery.title,
                    Gallery.title_jpn,
                    Gallery.file_size,
                    Gallery.page_count,
                    Gallery.file_count,
                    Gallery.category,
                    Gallery.storage_path,
                    Gallery.storage_type,
                    Gallery.token,
                )
            )
            .where(
                Gallery.expunged.is_(False),
                Gallery.trashed.is_(False),
                Gallery.gid.is_not(None),
            )
            .order_by(Gallery.id.asc())
        )
        gallery_rows = list((await session.scalars(gallery_stmt)).all())
        ids = [int(g.id) for g in gallery_rows]
        galleries = [_gallery_candidate(g) for g in gallery_rows]
        fav_repo = FavoritesRepository(session)
        tag_map = await _artist_tag_map(fav_repo, ids)

        fav_stmt = (
            select(FavoriteItem)
            .options(
                load_only(
                    FavoriteItem.gid,
                    FavoriteItem.title,
                    FavoriteItem.url,
                    FavoriteItem.token,
                    FavoriteItem.file_size,
                    FavoriteItem.thumb,
                    FavoriteItem.favcat,
                )
            )
            .order_by(FavoriteItem.gid.asc())
        )
        fav_rows = list((await session.scalars(fav_stmt)).all())
        fav_items = [
            {
                "gid": f.gid,
                "title": f.title,
                "url": f.url,
                "token": f.token,
                "file_size": f.file_size,
                "thumb": f.thumb,
                "favcat": f.favcat,
            }
            for f in fav_rows
        ]

    fav_gids = {int(f["gid"]) for f in fav_items if f["gid"] is not None}
    local_gids = {int(g["gid"]) for g in galleries if g["gid"] is not None}
    seen_fav_gids: set[int] = set()
    cloud_candidates: list[dict[str, Any]] = []
    for f in fav_items:
        if f["gid"] is None:
            continue
        gid = int(f["gid"])
        if gid in local_gids:
            continue
        if gid in seen_fav_gids:
            continue
        seen_fav_gids.add(gid)
        title = f["title"].strip() if f["title"] else ""
        if not title:
            continue
        cloud_category = f.get("category")
        cloud_favcat = f.get("favcat")
        cloud_candidates.append(
            {
                "gallery_id": None,
                "gid": gid,
                "title": title,
                "title_jpn": None,
                "url": f["url"],
                "token": f["token"],
                "file_size": f["file_size"],
                "thumb": f["thumb"],
                "favorited": True,
                "category": (
                    cloud_category
                    if isinstance(cloud_category, str) and cloud_category.strip()
                    else None
                ),
                "favcat": (
                    cloud_favcat
                    if isinstance(cloud_favcat, int) and not isinstance(cloud_favcat, bool)
                    else None
                ),
            }
        )

    all_candidates: list[Any] = list(galleries) + cloud_candidates
    groups = await asyncio.to_thread(
        find_gallery_duplicate_groups,
        all_candidates,
        tag_map=tag_map,
        fav_gids=fav_gids,
    )

    try:
        async with session_factory() as session, safe_transaction(session):
            await DuplicateGroupRepository(session).sync("cross_gid", groups)
            await mark_kind_scanned(session, "cross_gid")
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "cross-gid duplicate persistence failed",
            extra={"error": type(exc).__name__},
        )

    return groups

async def run_cross_gid_scan(session_factory: Any = None) -> list[dict[str, Any]]:
    from ..app.dependencies import get_task_manager

    tm = get_task_manager()
    async with tm.track_task("duplicates-cross-gid") as tracker:
        tracker.update(stage="scanning", done=0, total=0, last_error=None)
        groups = await scan_library_cross_gid_groups_locked(session_factory, wait=True)
        groups = groups or []
        tracker.update(stage="done", done=len(groups), total=len(groups))
        return groups


__all__ = [
    "DUP_CORE_MIN_EFFECTIVE_LEN",
    "DUP_SCORE_ARTIST_ONE_EMPTY",
    "DUP_SCORE_ARTIST_SAME",
    "DUP_SCORE_CORE_EXACT",
    "DUP_SCORE_THRESHOLD",
    "_CandidateItem",
    "_cluster_duplicate_candidates",
    "_core_effective_length",
    "artist_from_title",
    "calculate_duplicate_score",
    "cross_gid_scan_lock",
    "duplicate_group_is_ignored",
    "extract_duplicate_artist_and_core",
    "find_duplicate_groups",
    "find_gallery_duplicate_groups",
    "normalize_title",
    "run_cross_gid_scan",
    "scan_library_cross_gid_groups",
    "scan_library_cross_gid_groups_locked",
]
