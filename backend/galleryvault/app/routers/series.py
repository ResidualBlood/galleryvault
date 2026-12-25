from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from ...db.models import Gallery
from ...db.repositories.galleries import GalleryRepository
from ...db.repositories.series import SeriesRepository
from ...db.session import safe_transaction
from ...services.series import rebuild_series_groups, series_author, series_rebuild_state
from ...services.series_order import sort_series_members

_series_rebuild_state = series_rebuild_state
from ...services.tag_translation import translated_tag
from ..core.task_dispatcher import TaskDispatcher
from ..core.uow import UnitOfWork
from ..dependencies import (
    db_error,
    display_title,
    get_session,
    get_task_dispatcher,
    get_task_manager,
    get_unit_of_work,
    resolve_session,
)

router = APIRouter()


class SeriesCreateRequest(BaseModel):
    name: str


class SeriesItemsRequest(BaseModel):
    gallery_ids: list[int] = Field(default_factory=list)
    gids: list[int] = Field(default_factory=list)


class SeriesAddItemsRequest(BaseModel):
    gallery_ids: list[int]


class SeriesCloudItemsRequest(BaseModel):
    gids: list[int] = Field(default_factory=list)


async def _tags_for_galleries(
    repo: object, gallery_ids: list[int], tags_limit: int | None
) -> dict[int, list[tuple[str, str]]]:
    limit = tags_limit if isinstance(tags_limit, int) else None
    if limit is None:
        return await repo.tags_for_galleries(gallery_ids)
    return await repo.tags_for_galleries(gallery_ids, limit)


def _tag_count(tag_map: dict[int, list[tuple[str, str]]], gallery_id: int) -> int:
    counts = getattr(tag_map, "counts", None) or {}
    if gallery_id in counts:
        return int(counts[gallery_id])
    return len(tag_map.get(gallery_id, []))


def _clip_tags(tags: list[dict[str, Any]], tags_limit: int | None) -> list[dict[str, Any]]:
    limit = tags_limit if isinstance(tags_limit, int) else 4
    return tags if limit <= 0 else tags[:limit]


def _iso(value: Any) -> str | None:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, str):
        return value
    return None


def _member_local_id(m: Any) -> int | None:
    if isinstance(m, Gallery):
        return m.id
    if isinstance(m, dict):
        if m.get("is_local") and m.get("gallery_id"):
            return int(m["gallery_id"])
        return None
    if getattr(m, "id", None) is not None and getattr(m, "is_local", True):
        return int(m.id)
    return None


def _member_cover_url(m: Any) -> str | None:
    if isinstance(m, dict):
        is_local = bool(m.get("is_local"))
        gid = m.get("gid")
        token = m.get("token")
        if is_local:
            return m.get("cover_url")
        return (
            f"/api/favorites/cover?gid={int(gid)}&token={token}"
            if gid and token
            else None
        )
    is_local = getattr(m, "is_local", True)
    g_id = getattr(m, "id", None)
    page_count = getattr(m, "page_count", None) or 0
    if is_local:
        return (
            f"/api/galleries/{g_id}/thumb/0"
            if (g_id and page_count)
            else getattr(m, "cover_url", None)
        )
    gid = getattr(m, "gid", None)
    token = getattr(m, "token", None)
    return (
        f"/api/favorites/cover?gid={int(gid)}&token={token}"
        if gid and token
        else None
    )


def _series_updated_at(row: Any, members: list[Any]) -> datetime | None:
    local_times = [
        ts
        for m in members
        if _member_local_id(m) is not None
        and isinstance((ts := getattr(m, "created_at", None)), datetime)
    ]
    if local_times:
        return max(local_times)
    cloud_times = [
        ts
        for m in members
        if _member_local_id(m) is None
        and isinstance((ts := m.get("posted_at") if isinstance(m, dict) else getattr(m, "posted_at", None)), datetime)
    ]
    if cloud_times:
        return max(cloud_times)
    return getattr(row, "created_at", None)


def _serialize_card(
    m: Any,
    tag_map: dict[int, list[tuple[str, str]]],
    tags_limit: int | None = None,
) -> dict[str, Any]:
    if isinstance(m, dict):
        raw_tags = m.get("tags") or []
        tags = []
        for item in raw_tags:
            if isinstance(item, dict) and "namespace" in item and "name" in item:
                ns, name = str(item["namespace"]), str(item["name"])
                tags.append(
                    {
                        "namespace": ns,
                        "name": name,
                        "display": item.get("display") or translated_tag(ns, name)[1],
                    }
                )
            elif isinstance(item, (list, tuple)) and len(item) == 2:
                ns, name = str(item[0]), str(item[1])
                tags.append(
                    {
                        "namespace": ns,
                        "name": name,
                        "display": translated_tag(ns, name)[1],
                    }
                )
        is_local = m.get("is_local", False)
        gid = m.get("gid")
        token = m.get("token")
        cover_url = (
            f"/api/favorites/cover?gid={int(gid)}&token={token}"
            if (not is_local and gid and token)
            else (m.get("cover_url") if is_local else None)
        )
        return {
            "id": m.get("id"),
            "source": m.get("source", "auto"),
            "gallery_id": m.get("gallery_id"),
            "is_local": is_local,
            "gid": gid,
            "favcat": m.get("favcat"),
            "token": token,
            "url": m.get("url"),
            "title": m.get("title", ""),
            "category": m.get("category") or "other",
            "page_count": m.get("page_count", 0),
            "posted_at": _iso(m.get("posted_at")),
            "cover_url": cover_url,
            "tags": _clip_tags(tags, tags_limit),
            "tag_count": len(tags),
        }

    is_local = getattr(m, "is_local", True)
    g_id = getattr(m, "id", None)
    gallery_id = g_id if is_local else None
    gid = getattr(m, "gid", None)
    token = getattr(m, "token", None)
    category = getattr(m, "category", None) or "other"
    page_count = getattr(m, "page_count", None) or 0
    url = getattr(m, "url", None) or (
        f"https://e-hentai.org/g/{gid}/{token}/" if gid and token else None
    )
    if is_local:
        cover_url = (
            f"/api/galleries/{g_id}/thumb/0"
            if (g_id and page_count)
            else getattr(m, "cover_url", None)
        )
    else:
        cover_url = (
            f"/api/favorites/cover?gid={int(gid)}&token={token}"
            if gid and token
            else None
        )

    tags = []
    if g_id is not None and g_id in tag_map:
        tags = [
            {
                "namespace": ns,
                "name": name,
                "display": translated_tag(ns, name)[1],
            }
            for ns, name in tag_map.get(g_id, [])
        ]

    try:
        title_str = display_title(m) if hasattr(m, "title") else getattr(m, "title", "")
    except Exception:  # noqa: BLE001
        title_str = getattr(m, "title", "") or ""

    return {
        "id": gallery_id,
        "source": getattr(m, "series_source", None) or "auto",
        "gallery_id": gallery_id,
        "is_local": is_local,
        "gid": gid,
        "favcat": getattr(m, "favcat", None),
        "token": token,
        "url": url,
        "title": title_str,
        "category": category,
        "page_count": page_count,
        "posted_at": _iso(getattr(m, "posted_at", None)),
        "cover_url": cover_url,
        "tags": tags,
        "tag_count": _tag_count(tag_map, g_id) if g_id is not None else len(tags),
    }


async def _resolve_repos(
    session: AsyncSession | None,
    uow: UnitOfWork | None,
) -> tuple[SeriesRepository, GalleryRepository, Any]:
    actual_session = await resolve_session(session, fallback_dep=get_session)
    repo = SeriesRepository(actual_session)
    gal_repo = GalleryRepository(actual_session)
    return repo, gal_repo, actual_session


@router.get("/api/series")
async def list_series(
    page: int = 1,
    page_size: int = 25,
    q: str | None = None,
    category: Literal["comics", "other", "all"] | None = None,
    sort: Literal["updated", "count", "name"] = "updated",
    show_all: int = 0,
    session: AsyncSession = Depends(get_session),  # noqa: B008
    uow: UnitOfWork = Depends(get_unit_of_work),  # noqa: B008
) -> dict[str, object]:
    page = max(1, page)
    page_size = max(1, min(200, page_size))
    resolved_category = (
        category if category is not None else ("all" if show_all else "comics")
    )

    try:
        repo, _, _ = await _resolve_repos(session, uow)
        items, total = await repo.list_paged(
            page=page,
            page_size=page_size,
            q=q,
            category=resolved_category,
            sort=sort,
        )
        if items and hasattr(repo, "get_cover_candidates"):
            candidates = await repo.get_cover_candidates([int(item["id"]) for item in items])
            for item in items:
                members = candidates.get(int(item["id"]), [])
                item["author"] = series_author(members) if item.pop("name_shared", False) else None
                if members:
                    ordered = sort_series_members(members)
                    item["cover_url"] = next(
                        (url for m in ordered if (url := _member_cover_url(m))),
                        None,
                    )
    except SQLAlchemyError as exc:
        raise db_error(exc) from exc

    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.post("/api/series", status_code=201)
async def create_series(
    body: SeriesCreateRequest,
    session: AsyncSession = Depends(get_session),  # noqa: B008
    uow: UnitOfWork = Depends(get_unit_of_work),  # noqa: B008
) -> dict[str, object]:
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="name is required")
    try:
        repo, _, s = await _resolve_repos(session, uow)
        async with safe_transaction(s):
            row = await repo.create(name, match_key=None, name_manual=True)
    except SQLAlchemyError as exc:
        raise db_error(exc) from exc
    created_iso = row.created_at.isoformat() if row.created_at else None
    return {
        "id": row.id,
        "name": row.name,
        "match_key": row.match_key,
        "name_manual": row.name_manual,
        "author": None,
        "count": 0,
        "local_count": 0,
        "cloud_count": 0,
        "cover_url": None,
        "created_at": created_iso,
        "updated_at": created_iso,
    }


@router.get("/api/series/tombstones")
async def list_series_tombstones(
    session: AsyncSession = Depends(get_session),  # noqa: B008
    uow: UnitOfWork = Depends(get_unit_of_work),  # noqa: B008
) -> list[dict[str, object]]:
    try:
        repo, _, _ = await _resolve_repos(session, uow)
        rows = await repo.list_tombstones()
    except SQLAlchemyError as exc:
        raise db_error(exc) from exc
    return [
        {
            "id": t.id,
            "match_key": t.match_key,
            "member_gids": list(t.member_gids),
            "deleted_at": t.deleted_at.isoformat(),
        }
        for t in rows
    ]


@router.delete("/api/series/tombstones/{tombstone_id}")
async def delete_series_tombstone(
    tombstone_id: int,
    session: AsyncSession = Depends(get_session),  # noqa: B008
    uow: UnitOfWork = Depends(get_unit_of_work),  # noqa: B008
) -> dict[str, object]:
    try:
        repo, _, s = await _resolve_repos(session, uow)
        async with safe_transaction(s):
            ok = await repo.delete_tombstone(tombstone_id)
    except SQLAlchemyError as exc:
        raise db_error(exc) from exc
    if not ok:
        raise HTTPException(
            status_code=404,
            detail={"code": "tombstone_not_found", "message": "tombstone not found"},
        )
    return {"deleted": True, "id": tombstone_id}


@router.get("/api/series/{series_id}")
async def get_series(
    series_id: int,
    page: int = 1,
    page_size: int = 24,
    tags_limit: Annotated[int | None, Query(ge=0, le=64)] = None,
    session: AsyncSession = Depends(get_session),  # noqa: B008
    uow: UnitOfWork = Depends(get_unit_of_work),  # noqa: B008
) -> dict[str, object]:
    page = max(1, page)
    page_size = max(1, min(200, page_size))

    try:
        repo, gal_repo, _ = await _resolve_repos(session, uow)
        result = await repo.get_with_galleries(series_id)
        if result is None:
            raise HTTPException(status_code=404, detail="series not found")
        row, members = result
        ordered = sort_series_members(members)
        total = len(ordered)
        local_count = sum(1 for m in ordered if _member_local_id(m) is not None)
        cloud_count = total - local_count

        cover_url = next(
            (url for m in ordered if (url := _member_cover_url(m))),
            None,
        )
        updated_at = _series_updated_at(row, ordered)

        offset = (page - 1) * page_size
        page_members = ordered[offset : offset + page_size]
        page_local_ids = [
            local_id
            for m in page_members
            if (local_id := _member_local_id(m)) is not None
        ]
        tag_map = (
            await _tags_for_galleries(gal_repo, page_local_ids, tags_limit)
            if page_local_ids
            else {}
        )
    except HTTPException:
        raise
    except SQLAlchemyError as exc:
        raise db_error(exc) from exc

    return {
        "id": row.id,
        "name": row.name,
        "match_key": row.match_key,
        "name_manual": row.name_manual,
        "count": total,
        "local_count": local_count,
        "cloud_count": cloud_count,
        "cover_url": cover_url,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(updated_at),
        "total": total,
        "page": page,
        "page_size": page_size,
        "galleries": [_serialize_card(m, tag_map, tags_limit) for m in page_members],
    }


@router.patch("/api/series/{series_id}")
async def rename_series(
    series_id: int,
    body: SeriesCreateRequest,
    session: AsyncSession = Depends(get_session),  # noqa: B008
    uow: UnitOfWork = Depends(get_unit_of_work),  # noqa: B008
) -> dict[str, object]:
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="name is required")
    try:
        repo, _, s = await _resolve_repos(session, uow)
        async with safe_transaction(s):
            row = await repo.rename(series_id, name)
    except SQLAlchemyError as exc:
        raise db_error(exc) from exc
    if row is None:
        raise HTTPException(status_code=404, detail="series not found")
    return {"id": row.id, "name": row.name, "name_manual": row.name_manual}


@router.delete("/api/series/{series_id}")
async def delete_series(
    series_id: int,
    session: AsyncSession = Depends(get_session),  # noqa: B008
    uow: UnitOfWork = Depends(get_unit_of_work),  # noqa: B008
) -> dict[str, object]:
    try:
        repo, _, s = await _resolve_repos(session, uow)
        async with safe_transaction(s):
            row = await repo.get(series_id)
            tombstoned = False
            if row is not None and row.match_key is not None:
                tombstoned = await repo.add_tombstone(row)
            ok = await repo.delete_series(series_id)
    except SQLAlchemyError as exc:
        raise db_error(exc) from exc
    if not ok:
        raise HTTPException(status_code=404, detail="series not found")
    return {"deleted": True, "id": series_id, "tombstoned": tombstoned}


@router.post("/api/series/{series_id}/items")
async def add_series_items(
    series_id: int,
    body: SeriesAddItemsRequest,
    session: AsyncSession = Depends(get_session),  # noqa: B008
    uow: UnitOfWork = Depends(get_unit_of_work),  # noqa: B008
) -> dict[str, object]:
    try:
        repo, _, s = await _resolve_repos(session, uow)
        async with safe_transaction(s):
            row = await repo.get(series_id)
            if row is None:
                raise HTTPException(status_code=404, detail="series not found")
            added = await repo.add_items(series_id, body.gallery_ids, source="manual")
    except HTTPException:
        raise
    except SQLAlchemyError as exc:
        raise db_error(exc) from exc
    return {"id": series_id, "added": added}


@router.get("/api/series/{series_id}/cloud-candidates")
async def get_series_cloud_candidates(
    series_id: int,
    q: str | None = None,
    session: AsyncSession = Depends(get_session),  # noqa: B008
    uow: UnitOfWork = Depends(get_unit_of_work),  # noqa: B008
) -> dict[str, object]:
    try:
        repo, _, _ = await _resolve_repos(session, uow)
        series = await repo.get(series_id)
        if series is None:
            raise HTTPException(status_code=404, detail="series not found")
        items = await repo.get_cloud_candidates(series_id, q=q)
        return {"items": items}
    except HTTPException:
        raise
    except SQLAlchemyError as exc:
        raise db_error(exc) from exc


@router.post("/api/series/{series_id}/cloud-items")
async def add_series_cloud_items(
    series_id: int,
    body: SeriesCloudItemsRequest,
    session: AsyncSession = Depends(get_session),  # noqa: B008
    uow: UnitOfWork = Depends(get_unit_of_work),  # noqa: B008
) -> dict[str, object]:
    try:
        repo, _, s = await _resolve_repos(session, uow)
        async with safe_transaction(s):
            row = await repo.get(series_id)
            if row is None:
                raise HTTPException(status_code=404, detail="series not found")
            res = await repo.add_cloud_items_flow(series_id, body.gids)
    except HTTPException:
        raise
    except SQLAlchemyError as exc:
        raise db_error(exc) from exc
    return {"id": series_id, **res}


@router.post("/api/series/{series_id}/cloud-items/remove")
async def remove_series_cloud_items(
    series_id: int,
    body: SeriesCloudItemsRequest,
    session: AsyncSession = Depends(get_session),  # noqa: B008
    uow: UnitOfWork = Depends(get_unit_of_work),  # noqa: B008
) -> dict[str, object]:
    try:
        repo, _, s = await _resolve_repos(session, uow)
        async with safe_transaction(s):
            row = await repo.get(series_id)
            if row is None:
                raise HTTPException(status_code=404, detail="series not found")
            removed = await repo.remove_cloud_items(series_id, body.gids)
    except HTTPException:
        raise
    except SQLAlchemyError as exc:
        raise db_error(exc) from exc
    return {"id": series_id, "removed": removed}


@router.post("/api/series/{series_id}/items/remove")
async def remove_series_items(
    series_id: int,
    body: SeriesItemsRequest,
    session: AsyncSession = Depends(get_session),  # noqa: B008
    uow: UnitOfWork = Depends(get_unit_of_work),  # noqa: B008
) -> dict[str, object]:
    try:
        repo, _, s = await _resolve_repos(session, uow)
        async with safe_transaction(s):
            row = await repo.get(series_id)
            if row is None:
                raise HTTPException(status_code=404, detail="series not found")
            gallery_ids = list(body.gallery_ids)
            if body.gids:
                extra_ids = list(
                    (
                        await s.scalars(
                            select(Gallery.id).where(
                                Gallery.gid.in_(body.gids),
                                Gallery.trashed.is_(False),
                            )
                        )
                    ).all()
                )
                gallery_ids.extend(extra_ids)
            removed = await repo.remove_items(series_id, gallery_ids)
    except HTTPException:
        raise
    except SQLAlchemyError as exc:
        raise db_error(exc) from exc
    return {"id": series_id, "removed": removed}


def _resolve_dispatcher(dispatcher: Any) -> TaskDispatcher:
    if isinstance(dispatcher, TaskDispatcher):
        return dispatcher
    return get_task_dispatcher()


@router.post("/api/series/rebuild")
async def rebuild_series(
    dispatcher: TaskDispatcher = Depends(get_task_dispatcher),  # noqa: B008
) -> dict[str, object]:
    if series_rebuild_state["running"]:
        raise HTTPException(status_code=409, detail="series rebuild already running")
    disp = _resolve_dispatcher(dispatcher)
    tm = disp.task_manager if getattr(disp, "task_manager", None) is not None else get_task_manager()
    started_at = datetime.now(UTC).isoformat()
    series_rebuild_state["running"] = True
    try:
        stats = await rebuild_series_groups()
    except Exception as exc:
        completed_at = datetime.now(UTC).isoformat()
        if tm is not None:
            tm.record_task(
                "series-rebuild",
                started_at,
                completed_at,
                "failed",
                reason=str(exc),
                done=0,
                total=0,
            )
        raise
    finally:
        series_rebuild_state["running"] = False

    completed_at = datetime.now(UTC).isoformat()
    created = int(stats.get("created", 0) or 0)
    merged = int(stats.get("merged", 0) or 0)
    reason = f"created {created} groups, merged {merged} galleries"
    if tm is not None:
        tm.record_task(
            "series-rebuild",
            started_at,
            completed_at,
            "success",
            reason=reason,
            done=merged,
            total=merged,
        )
    return {"rebuilt": True, **stats}
