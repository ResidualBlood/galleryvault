"""Favourite duplicate review endpoints.

Under the content engine the groups are the stored relations between
favourites (docs/specs/dedup-series.md §3.5, §8.6).

The handlers were moved out of ``favorites`` verbatim; ``favorites`` re-exports
them and includes this router at the position the handlers occupied, so URL
paths, response codes, exceptions and authentication are unchanged.

Test-patched collaborators (``FavoritesRepository``, ``list_groups``,
``set_status_by_key``, ``favorites_metadata``) stay on the ``favorites``
module and are resolved at call time through :func:`_fav`.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from gallery_dedup import DISTINCT
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from ....db.repositories.dedup_links import DedupLinkRepository
from ....db.repositories.duplicates import DuplicateGroupRepository
from ....db.session import safe_transaction
from ....metadata.sidecar import normalize_posted, normalize_tags
from ....services.duplicate_groups import (
    content_groups,
    content_page,
    content_progress,
    decide_pairs,
    group_lead,
    revoke_pairs,
)
from ....services.favorites_worker import run_duplicates_scan
from ....services.tag_translation import translated_tag
from ...dependencies import db_error, get_current_settings, get_session
from ...schemas import DuplicateIgnoreRequest
from ..duplicates import content_engine, group_not_found, worker_disabled

# Keep the pre-split logger name so log records stay attributed to the router.
logger = logging.getLogger("galleryvault.app.routers.favorites")
router = APIRouter()


def _fav() -> Any:
    """Return the ``favorites`` module for runtime attribute lookup (no cycle)."""
    from .. import favorites

    return favorites


@router.post("/api/favorites/duplicates/scan", status_code=202)
async def duplicates_scan(
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    if content_engine():
        await _request_cloud_step(session)
        return {"started": True}
    tm = _fav().get_task_manager()
    if tm.duplicates_state.get("running"):
        raise HTTPException(status_code=409, detail="scan already running")
    _fav().spawn_task(run_duplicates_scan(), "duplicates scan")
    return {"started": True}


async def _request_cloud_step(session: AsyncSession) -> None:
    """The worker is the only writer of relations: ask it for another round."""
    fav = _fav()
    if not get_current_settings().dedup_worker_enabled:
        raise worker_disabled()
    session = await fav.resolve_session(session, fallback_dep=fav.get_session)
    try:
        async with safe_transaction(session):
            await DedupLinkRepository(session).clear_cloud_signature()
    except SQLAlchemyError as exc:
        raise db_error(exc) from exc


async def _content_status(session: AsyncSession, **query: Any) -> dict[str, object]:
    try:
        view = await content_page(session, scope="favorites", status="open", **query)
        progress = await content_progress(session, stale=view["stale"])
    except SQLAlchemyError as exc:
        raise db_error(exc) from exc
    groups = view["groups"]
    return {
        **progress,
        **view,
        "engine": "content",
        "group_count": len(groups),
        "item_count": sum(len(group["items"]) for group in groups),
        "ignored": [],
        "page": query["page"],
        "page_size": query["page_size"],
    }


@router.get("/api/favorites/duplicates/status")
async def duplicates_status(
    tier: Annotated[Literal["deletable", "version", "review"] | None, Query()] = None,
    q: Annotated[str | None, Query()] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int | None, Query(ge=1, le=200)] = None,
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    """Progress from the task manager, groups from ``kind='favorites'`` rows.

    Under the content engine both come from the worker's state.
    """
    fav = _fav()
    tm = fav.get_task_manager()
    session = await fav.resolve_session(session, fallback_dep=fav.get_session)
    if content_engine():
        return await _content_status(
            session, tier=tier, q=q, page=page, page_size=page_size
        )
    try:
        rows = await fav.list_groups(session, "favorites", status="open")
    except SQLAlchemyError as exc:
        raise db_error(exc) from exc
    groups = [
        {
            "key": row.group_key,
            "artist": row.artist,
            "items": list((row.payload or {}).get("items") or []),
        }
        for row in rows
    ]
    # Keep the scan order the page used before the groups became persistent.
    groups.sort(key=lambda group: -len(group["items"]))
    total_groups = len(groups)
    if page_size:
        groups = groups[(page - 1) * page_size : page * page_size]
    total_items = sum(len(g["items"]) for g in groups)
    return {
        "running": bool(tm.duplicates_state.get("running")),
        "stage": tm.duplicates_state.get("stage"),
        "done": tm.duplicates_state.get("done", 0),
        "total": tm.duplicates_state.get("total", 0),
        "last_error": tm.duplicates_state.get("last_error"),
        "groups": groups,
        "group_count": len(groups),
        "item_count": total_items,
        "ignored": [],
        "engine": "title",
        "total_groups": total_groups,
        "page": page,
        "page_size": page_size,
        "counts": None,
        "stale": False,
    }


async def _title_ignores(session: AsyncSession) -> list[dict[str, Any]]:
    rows = await _fav().list_groups(session, "favorites", status="dismissed")
    rows.sort(
        key=lambda row: row.dismissed_at
        or row.created_at
        or datetime.min.replace(tzinfo=UTC),
        reverse=True,
    )
    return [
        {
            "key": row.group_key,
            "title": row.title,
            "gids": list(row.member_gids or []),
        }
        for row in rows
    ]


async def _content_ignores(session: AsyncSession) -> list[dict[str, Any]]:
    """Dismissed groups of favourites, titled after their first member (§8.6)."""
    from ...dependencies import resolve_display_title

    groups = await content_groups(session, scope="favorites", status="dismissed")
    leads = {group.key: group_lead(group) for group in groups}
    details = await DuplicateGroupRepository(session).member_details(leads.values())
    entries = []
    for group in groups:
        lead = details[leads[group.key]]
        title = resolve_display_title(lead["title"], lead["title_jpn"]) or lead["title"]
        gids = sorted(group.members, key=lambda gid: (gid != leads[group.key], gid))
        entries.append({"key": group.key, "title": title, "gids": gids})
    return entries


@router.get("/api/favorites/duplicates/ignored")
async def duplicates_ignored_list(
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> list[dict[str, object]]:
    fav = _fav()
    session = await fav.resolve_session(session, fallback_dep=fav.get_session)
    try:
        read = _content_ignores if content_engine() else _title_ignores
        ignores = await read(session)
        all_gids = [gid for entry in ignores for gid in (entry.get("gids") or [])]
        items: dict[int, dict] = {}
        if all_gids:
            items = await fav.FavoritesRepository(session).favorite_items_detail_by_gids(all_gids)
            cloud_pairs = [
                (gid, str(detail.get("token") or ""))
                for gid, detail in items.items()
                if detail.get("gallery_id") is None and detail.get("token")
            ]
            gmeta = await fav.favorites_metadata(cloud_pairs) if cloud_pairs else {}
            for gid, detail in items.items():
                tags = detail.get("tags") or []
                if tags:
                    detail["tags"] = [
                        {
                            "namespace": tag.get("namespace"),
                            "name": tag.get("name"),
                            "display": translated_tag(tag.get("namespace"), tag.get("name"))[1],
                        }
                        for tag in tags
                    ]
                if detail.get("gallery_id") is not None:
                    continue
                meta = gmeta.get(gid, {})
                token = str(detail.get("token") or "")
                detail["cover_url"] = (
                    f"/api/favorites/cover?gid={int(gid)}&token={token}" if token else None
                )
                detail["cover_data"] = None
                detail["file_size"] = detail.get("file_size") or meta.get("file_size")
                detail["posted_at"] = detail.get("posted_at") or normalize_posted(meta.get("posted"))
                if meta.get("tags"):
                    detail["tags"] = [
                        {
                            "namespace": t["namespace"],
                            "name": t["name"],
                            "display": translated_tag(t["namespace"], t["name"])[1],
                        }
                        for t in normalize_tags(meta.get("tags", []))
                    ]
        return [
            {**entry, "items": [items.get(gid) for gid in (entry.get("gids") or []) if gid in items]}
            for entry in ignores
        ]
    except SQLAlchemyError as exc:
        raise db_error(exc) from exc


async def _content_members(
    session: AsyncSession, key: str, status: Literal["open", "dismissed"]
) -> list[int]:
    groups = await content_groups(session, scope="favorites", status=status)
    group = next((g for g in groups if g.key == key), None)
    if group is None:
        raise group_not_found()
    return group.members


async def _ignore_in_content(session: AsyncSession, key: str, gids: list[int]) -> None:
    """The named pairs, or every pair of the group listed under ``key``."""
    named = sorted({gid for gid in gids if gid > 0})
    async with safe_transaction(session):
        if len(named) < 2:
            named = await _content_members(session, key, "open")
        await decide_pairs(session, named, DISTINCT)


async def _restore_in_content(session: AsyncSession, key: str) -> None:
    async with safe_transaction(session):
        await revoke_pairs(session, await _content_members(session, key, "dismissed"))


@router.post("/api/favorites/duplicates/ignore")
async def duplicates_ignore(
    body: DuplicateIgnoreRequest,
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    fav = _fav()
    session = await fav.resolve_session(session, fallback_dep=fav.get_session)
    key = body.key.strip()
    if not key:
        raise HTTPException(status_code=422, detail="invalid key")
    try:
        if content_engine():
            await _ignore_in_content(session, key, body.gids)
            return {"ok": True, "key": key}
        async with safe_transaction(session):
            await fav.set_status_by_key(
                session,
                "favorites",
                key,
                "dismissed",
                title=body.title,
                member_gids=body.gids,
            )
    except SQLAlchemyError as exc:
        raise db_error(exc) from exc
    return {"ok": True, "key": key}


@router.delete("/api/favorites/duplicates/ignore")
@router.post("/api/favorites/duplicates/unignore")
async def duplicates_unignore(
    key: str = "",
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    fav = _fav()
    session = await fav.resolve_session(session, fallback_dep=fav.get_session)
    key = key.strip()
    if not key:
        raise HTTPException(status_code=422, detail="invalid key")
    try:
        if content_engine():
            await _restore_in_content(session, key)
            return {"ok": True, "key": key}
        async with safe_transaction(session):
            await fav.set_status_by_key(session, "favorites", key, "open")
    except SQLAlchemyError as exc:
        raise db_error(exc) from exc
    return {"ok": True, "key": key}
