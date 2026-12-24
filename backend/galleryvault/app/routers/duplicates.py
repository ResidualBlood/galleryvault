"""Duplicate endpoints.

Same-gid copies (list, resolve, dismiss, thumbnails), cross-gid groups under
either engine, pair decisions, and the content engine's status and check
(docs/specs/dedup-series.md §8).
"""

from __future__ import annotations

import asyncio
import logging
import shutil
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from gallery_dedup import DISTINCT, SAME
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from ...db.repositories.duplicates import DuplicateGroupRepository
from ...db.repository import GalleryRepository
from ...db.session import safe_transaction
from ...scanners import registry
from ...services.dedup.copies import (
    Stamp,
    files_intact,
    review_copies,
    shares_files,
    stamp_or_none,
    unsupported,
)
from ...services.dedup.links import mark_all_stale
from ...services.dedup.status import engine_status
from ...services.dedup.verify import start_verify
from ...services.deletion import (
    DeleteLock,
    LocalDeleteLockLost,
    _scan_roots_default,
    in_scan_roots,
    local_delete_lock,
)
from ...services.duplicate_groups import (
    COMPUTE_TASK,
    content_groups,
    content_page,
    decide_pairs,
    kind_scanned,
    list_groups,
    revoke_pairs,
    set_group_status,
)
from ...services.ingest import GalleryIngestService
from ...services.tag_translation import translated_tag
from ...services.thumbnails import ThumbnailError, ThumbnailService
from ..dependencies import (
    get_current_settings,
    get_session,
    release_session,
    resolve_display_title,
    resolve_session,
    spawn_task,
)
from ..schemas.dedup import DedupEngineStatus
from ..state import app_state

logger = logging.getLogger(__name__)
router = APIRouter()

DUP_JPEG = "image/jpeg"

#: Most gids one decision request may name (§8.4); whole groups go by key.
_MAX_DECISION_GIDS = 100


def api_error(status: int, code: str, message: str, **extra: Any) -> HTTPException:
    """An error in the shape of §8.1."""
    return HTTPException(
        status_code=status, detail={"code": code, "message": message, **extra}
    )


def worker_disabled() -> HTTPException:
    return api_error(409, "worker_disabled", "The dedup worker is disabled")


def group_not_found() -> HTTPException:
    return api_error(404, "group_not_found", "No group has this key any more")


def content_engine() -> bool:
    # Settings stubbed with only the paths mean the default engine.
    return getattr(get_current_settings(), "active_dedup_engine", "title") == "content"


def _engine_mismatch() -> HTTPException:
    return api_error(
        409, "engine_mismatch", "Not available under the current dedup engine"
    )


class DuplicateResolveRequest(BaseModel):
    path: str
    delete_others: bool = False
    #: Delete copies holding pages the kept one lacks; the user has seen how many.
    confirm_not_contained: bool = False


def _scan_roots() -> list[str]:
    """Deletable roots: library/download plus archive/cold-storage roots.

    Cold-storage copies live outside ``library_roots``; without the archive roots
    the dedupe endpoint refuses every cold copy and the group can never be
    resolved.  Delegating to the deletion service keeps this list identical to
    the boundary used by the actual delete path.
    """
    return _scan_roots_default()


def _in_roots(path: Path) -> bool:
    return in_scan_roots(path, _scan_roots())


def _get_thumb_service() -> ThumbnailService:
    if app_state.thumbnail_service is not None:
        return app_state.thumbnail_service
    settings = get_current_settings()
    service = ThumbnailService(settings.thumbnail_cache_dir)
    app_state.thumbnail_service = service
    return service


async def _scan_copy(path: Path) -> Any:
    scanner = registry.for_path(path)
    if scanner is None:
        raise HTTPException(status_code=422, detail=f"No scanner for {path}")
    try:
        return await run_in_threadpool(scanner.scan, path)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Cannot read copy: {exc}") from exc


def _with_suggestions(groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The stored deletion suggestion is only shown under the content engine (§3.4)."""
    content = content_engine()
    for group in groups:
        group["suggestion"] = group.get("suggestion") if content else None
    return groups


@router.get("/api/scan/duplicates")
async def list_duplicates(
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    session = await resolve_session(session, fallback_dep=get_session)
    groups = _with_suggestions(await GalleryRepository(session).list_duplicates())
    for group in groups:
        for copy in group.get("copies") or []:
            directory = str(Path(str(copy.get("path") or "")).name)
            copy["display_title"] = (
                resolve_display_title(
                    copy.get("title"), copy.get("title_jpn"), directory
                )
                or copy.get("title")
                or str(group.get("gid") or "")
            )
            copy["tags"] = [
                {
                    "namespace": tag.get("namespace"),
                    "name": tag.get("name"),
                    "display": translated_tag(tag.get("namespace"), tag.get("name"))[1],
                }
                for tag in (copy.get("tags") or [])
            ]
    return {"groups": groups, "count": len(groups)}


def _delete_path(path: Path) -> None:
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def _split_copies(
    copies: list[dict[str, Any]], picked: Path, chosen: Path
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The record to keep and the records a deletion would reach.

    Paths stay as stored: resolving them would hide the symlinks looked for.
    """
    paths = [Path(str(copy.get("path"))) for copy in copies]
    index = next((i for i, path in enumerate(paths) if path == picked), None)
    if index is None:
        index = next(i for i, path in enumerate(paths) if path.resolve() == chosen)
    doomed = [
        copy
        for copy, path in zip(copies, paths, strict=True)
        if path != paths[index] and _in_roots(path.resolve())
    ]
    return copies[index], doomed


def _harms(keep: Path, doomed: Path) -> bool:
    """Could deleting ``doomed`` harm ``keep``?  True when that cannot be told."""
    try:
        doomed.lstat()
        keep.lstat()
    except FileNotFoundError:
        # Nothing left to delete, or no keeper, which reading it refuses.
        return False
    except OSError:
        return True
    return shares_files(keep, doomed)


def _same_file(paths: list[str]) -> HTTPException:
    return api_error(
        409,
        "same_file",
        "Deleting these could harm the copy to keep",
        copies=[{"path": path} for path in paths],
    )


async def _require_separate(keep: dict[str, Any], doomed: list[dict[str, Any]]) -> None:
    """Under either engine: no copy to delete may share files with the kept one (§13.4)."""
    kept = Path(str(keep["path"]))

    def shared() -> list[str]:
        return [str(c["path"]) for c in doomed if _harms(kept, Path(str(c["path"])))]

    if found := await run_in_threadpool(shared):
        raise _same_file(found)


async def _require_contained(
    keep: dict[str, Any], doomed: list[dict[str, Any]], *, confirmed: bool
) -> None:
    """Read every copy now and refuse what would lose something (§13.4).

    Nothing overrides an unreadable keeper.
    """
    records = {Path(str(copy["path"])): copy for copy in (keep, *doomed)}

    def typed(copy: dict[str, Any]) -> tuple[Path, str]:
        return Path(str(copy["path"])), str(copy.get("storage_type") or "")

    kept = typed(keep)
    review = await run_in_threadpool(review_copies, kept, [typed(c) for c in doomed])

    def named(path: Path) -> str:
        return str(records[path]["path"])

    if not review.keeper_readable:
        reason = await run_in_threadpool(unsupported, *kept)
        raise api_error(409, "keeper_unreadable", reason or "The copy to keep cannot be read")
    if review.shares_keeper:
        # Changed on disk since the check above.
        raise _same_file([named(path) for path in review.shares_keeper])
    if review.not_contained and not confirmed:
        raise api_error(
            409,
            "not_contained",
            "The copy to keep lacks pages of the others",
            copies=[
                {
                    "path": named(path),
                    # An unreadable copy proves nothing, so all of it counts.
                    "missing_pages": missing
                    if missing is not None
                    else records[path].get("page_count") or 1,
                }
                for path, missing in review.not_contained
            ],
        )


def _stamps(paths: list[Path]) -> dict[Path, Stamp | None]:
    return {path: stamp_or_none(path) for path in paths}


def _delete_if_unchanged(
    target: Path, path: Path, kept: Path, seen: dict[Path, Stamp | None]
) -> bool:
    intact = files_intact(kept, seen[kept])
    current = stamp_or_none(path)
    if current == ():
        return True
    if not intact or seen[path] is None or current != seen[path]:
        return False
    _delete_path(target)
    return True


async def _delete_copies(
    chosen: Path,
    kept: Path,
    doomed: list[dict[str, Any]],
    seen: dict[Path, Stamp | None],
    lock: DeleteLock,
) -> list[str]:
    failed_paths: list[str] = []
    for copy in doomed:
        path = Path(str(copy.get("path")))
        target = path.resolve()
        if target == chosen or not _in_roots(target):
            continue
        try:
            await lock.ensure_held()
            if await run_in_threadpool(_delete_if_unchanged, target, path, kept, seen):
                continue
            logger.warning(
                "duplicate copy kept: files changed since they were compared",
                extra={"path": str(target)},
            )
        except (OSError, LocalDeleteLockLost) as exc:
            logger.warning(
                "duplicate copy deletion failed",
                extra={"path": str(target), "error": str(exc) or type(exc).__name__},
            )
        failed_paths.append(str(target))
    return failed_paths


async def _resolve_copy(
    session: AsyncSession,
    gid: int,
    picked: Path,
    chosen: Path,
    *,
    lock: DeleteLock | None,
    confirmed: bool,
) -> dict[str, object]:
    """Take ``chosen`` into the library; with ``lock`` also delete the other copies."""
    groups = await GalleryRepository(session).list_duplicates()
    group = next((g for g in groups if int(g["gid"]) == gid), None)
    if group is None:
        raise HTTPException(status_code=404, detail="duplicate group not found")
    copies = group["copies"]
    if not any(Path(str(copy.get("path"))).resolve() == chosen for copy in copies):
        raise HTTPException(status_code=422, detail="path is not a copy in this group")

    if lock is not None:
        keep, doomed = _split_copies(copies, picked, chosen)
        kept = Path(str(keep["path"]))
        seen = await run_in_threadpool(
            _stamps, [kept, *(Path(str(copy["path"])) for copy in doomed)]
        )
        await _require_separate(keep, doomed)
        if content_engine():
            # The review reads whole archives; no transaction stays open meanwhile.
            await release_session(session)
            await _require_contained(keep, doomed, confirmed=confirmed)

    meta = await _scan_copy(chosen)
    async with safe_transaction(session):
        await GalleryIngestService(session).ingest([meta])

    failed_paths: list[str] = []
    if lock is not None:
        failed_paths = await _delete_copies(chosen, kept, doomed, seen, lock)
        if failed_paths:
            # Keep the duplicate record when a copy survived on disk: deleting it
            # would leave that copy both untracked and invisible on the dedupe page.
            logger.warning(
                "duplicate group kept because some copies could not be deleted",
                extra={"gid": gid, "failed_paths": failed_paths},
            )
        else:
            async with safe_transaction(session):
                await GalleryRepository(session).delete_duplicate(gid)

    refreshed = _with_suggestions(await GalleryRepository(session).list_duplicates())
    return {
        "groups": refreshed,
        "count": len(refreshed),
        "failed_paths": failed_paths,
    }


@router.post("/api/scan/duplicates/{gid}/resolve")
async def resolve_duplicate(
    gid: int,
    body: DuplicateResolveRequest,
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    session = await resolve_session(session, fallback_dep=get_session)
    picked = Path(body.path)
    chosen = picked.resolve()
    if not _in_roots(chosen):
        raise HTTPException(status_code=422, detail="path is outside the scan roots")
    if not body.delete_others:
        return await _resolve_copy(
            session, gid, picked, chosen, lock=None, confirmed=False
        )
    # §13.4: held from before the group is read until the last copy is gone.
    async with local_delete_lock() as lock:
        return await _resolve_copy(
            session, gid, picked, chosen, lock=lock, confirmed=body.confirm_not_contained
        )


@router.post("/api/scan/duplicates/{gid}/dismiss")
async def dismiss_duplicate(
    gid: int,
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> dict[str, str]:
    session = await resolve_session(session, fallback_dep=get_session)
    async with safe_transaction(session):
        ok = await GalleryRepository(session).set_duplicate_status(gid, "dismissed")
    if not ok:
        raise HTTPException(status_code=404, detail="duplicate group not found")
    return {"status": "dismissed"}


@router.post("/api/scan/duplicates/{gid}/restore")
async def restore_duplicate(
    gid: int,
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> dict[str, str]:
    session = await resolve_session(session, fallback_dep=get_session)
    async with safe_transaction(session):
        ok = await GalleryRepository(session).set_duplicate_status(gid, "open")
    if not ok:
        raise HTTPException(status_code=404, detail="duplicate group not found")
    return {"status": "open"}


@router.post("/api/scan/duplicates/{gid}/{status}")
async def set_duplicate_status_route(
    gid: int,
    status: Literal["open", "dismissed"],
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> dict[str, str]:
    """Set a duplicate group's status through the canonical frontend route.

    Declared after ``/resolve``, ``/dismiss`` and ``/restore`` so those keep
    precedence; B5 collapses the legacy routes into this one.
    """
    session = await resolve_session(session, fallback_dep=get_session)
    async with safe_transaction(session):
        ok = await GalleryRepository(session).set_duplicate_status(gid, status)
    if not ok:
        raise HTTPException(status_code=404, detail="duplicate group not found")
    return {"status": status}


@router.get("/api/scan/duplicates/thumb/{key}")
async def duplicate_thumb(
    key: str,
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> FileResponse:
    if not key or ".." in key or "/" in key or "\\" in key or Path(key).is_absolute():
        raise HTTPException(status_code=404, detail="copy not found")

    session = await resolve_session(session, fallback_dep=get_session)

    service = _get_thumb_service()
    dup_root = (service.root / "dup").resolve()
    try:
        candidate = (service.root / "dup" / key / "0.jpg").resolve()
        if not candidate.is_relative_to(dup_root):
            raise HTTPException(status_code=404, detail="copy not found")
    except (ValueError, TypeError):
        raise HTTPException(status_code=404, detail="copy not found")

    cached = candidate
    if not cached.is_file():
        groups = await GalleryRepository(session).list_duplicates()
        target: Path | None = None
        for group in groups:
            for copy in group.get("copies") or []:
                if copy.get("key") == key:
                    target = Path(str(copy.get("path") or ""))
                    break
        if target is None or not target.exists():
            raise HTTPException(status_code=404, detail="copy not found")
        meta = await _scan_copy(target)
        if not meta.pages:
            raise HTTPException(status_code=422, detail="copy has no pages")
        scanner = registry.for_path(target)
        if scanner is None:
            raise HTTPException(status_code=422, detail=f"No scanner for {target}")
        stream = await run_in_threadpool(scanner.open_page, meta, meta.pages[0])
        try:
            data = await run_in_threadpool(stream.read)
        finally:
            try:
                stream.close()
            except OSError:
                pass
        try:
            cached = await run_in_threadpool(service.get_or_create_dup, key, data)
        except ThumbnailError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    try:
        resolved_cached = cached.resolve()
        if not resolved_cached.is_relative_to(dup_root) or not resolved_cached.is_file():
            raise HTTPException(status_code=404, detail="copy not found")
    except (ValueError, TypeError):
        raise HTTPException(status_code=404, detail="copy not found")

    # The file is served after this handler returns; do not hold the request
    # connection for the whole transfer.
    await release_session(session)
    return FileResponse(
        resolved_cached,
        media_type=DUP_JPEG,
        headers={"Cache-Control": "public, max-age=86400"},
    )


def _serialize_cross_gid_group(
    group: dict[str, Any],
    *,
    group_id: int | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    items = []
    for it in group.get("items") or []:
        it_copy = dict(it)
        it_copy.pop("legacy_keys", None)
        storage_path = it_copy.get("storage_path")
        fallback = str(Path(storage_path).name) if storage_path else ""
        it_copy["display_title"] = (
            resolve_display_title(
                it_copy.get("title"), it_copy.get("title_jpn"), fallback
            )
            or it_copy.get("title")
            or (f"gid {it_copy.get('gid')}" if it_copy.get("gid") is not None else "")
        )
        if (
            it_copy.get("gallery_id") is None
            and it_copy.get("gid") is not None
            and it_copy.get("token")
            and not it_copy.get("cover_url")
        ):
            it_copy["cover_url"] = (
                f"/api/favorites/cover?gid={int(it_copy['gid'])}&token={it_copy['token']}"
            )
        items.append(it_copy)
    serialized: dict[str, Any] = {
        "key": group.get("key"),
        "artist": group.get("artist"),
        "items": items,
    }
    if group_id is not None:
        serialized["id"] = group_id
    if status is not None:
        serialized["status"] = status
    return serialized


def _cross_gid_group_from_row(row: Any) -> dict[str, Any]:
    payload = dict(getattr(row, "payload", None) or {})
    return _serialize_cross_gid_group(
        {
            "key": row.group_key,
            "artist": row.artist,
            "items": payload.get("items") or [],
        },
        group_id=row.id,
        status=row.status,
    )


@router.get("/api/library/duplicates/cross-gid")
async def list_cross_gid_groups(
    status: Literal["open", "dismissed"] = "open",
    tier: Annotated[Literal["deletable", "version", "review"] | None, Query()] = None,
    q: Annotated[str | None, Query()] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int | None, Query(ge=1, le=200)] = None,
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    """Cross-GID groups: stored relations, or the title engine's rows.

    The title engine ignores ``tier`` and ``q`` and lists the persisted
    ``kind='cross_gid'`` rows (T5.3); for those ``ready`` means the scan has completed at least once for this kind.  Rows a
    scan no longer finds keep ``present=false``; dismissed ones stay restorable,
    open ones are dropped by the sync, so ``present`` only hides stale payloads.
    """
    session = await resolve_session(session, fallback_dep=get_session)
    if content_engine():
        view = await content_page(
            session,
            scope="library",
            status=status,
            tier=tier,
            q=q,
            page=page,
            page_size=page_size,
        )
        ready = await DuplicateGroupRepository(session).task_succeeded(COMPUTE_TASK)
        return {
            "ready": ready,
            "count": len(view["groups"]),
            "engine": "content",
            "page": page,
            "page_size": page_size,
            **view,
        }
    rows = await list_groups(session, "cross_gid")
    ready = any(row.last_seen_at is not None for row in rows)
    if not ready:
        ready = await kind_scanned(session, "cross_gid")
    if not ready:
        return {"ready": False, "count": 0, "groups": []}

    visible = [
        row
        for row in rows
        if row.status == status and (row.present or status == "dismissed")
    ]
    total = len(visible)
    if page_size:
        visible = visible[(page - 1) * page_size : page * page_size]
    groups = [_cross_gid_group_from_row(row) for row in visible]
    return {
        "ready": True,
        "count": len(groups),
        "groups": groups,
        "engine": "title",
        "total_groups": total,
        "page": page,
        "page_size": page_size,
        "counts": None,
        "stale": False,
    }


@router.post("/api/library/duplicates/cross-gid/{group_id}/dismiss")
async def dismiss_cross_gid_duplicate(
    group_id: int,
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> dict[str, str]:
    if content_engine():
        raise _engine_mismatch()
    session = await resolve_session(session, fallback_dep=get_session)
    async with safe_transaction(session):
        row = await set_group_status(session, "cross_gid", group_id, "dismissed")
    if row is None:
        raise HTTPException(status_code=404, detail="duplicate group not found")
    return {"status": "dismissed"}


@router.post("/api/library/duplicates/cross-gid/{group_id}/restore")
async def restore_cross_gid_duplicate(
    group_id: int,
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> dict[str, str]:
    if content_engine():
        raise _engine_mismatch()
    session = await resolve_session(session, fallback_dep=get_session)
    async with safe_transaction(session):
        row = await set_group_status(session, "cross_gid", group_id, "open")
    if row is None:
        raise HTTPException(status_code=404, detail="duplicate group not found")
    return {"status": "open"}


async def _recompute_everything(session: AsyncSession) -> None:
    """Mark every relation stale; the worker computes them again (§8.3)."""
    if not get_current_settings().dedup_worker_enabled:
        raise worker_disabled()
    async with safe_transaction(session):
        if await DuplicateGroupRepository(session).links_stale():
            raise api_error(409, "task_running", "Relations are still being computed")
        await mark_all_stale(session)


@router.post("/api/library/duplicates/cross-gid/refresh", status_code=202)
async def refresh_cross_gid_groups(
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    session = await resolve_session(session, fallback_dep=get_session)
    if content_engine():
        await _recompute_everything(session)
        return await list_cross_gid_groups(session=session)
    from ...services.duplicates import cross_gid_scan_lock, run_cross_gid_scan

    session_factory = app_state.session_factory
    if not session_factory:
        raise HTTPException(status_code=503, detail="Database not available")
    if cross_gid_scan_lock.locked():
        raise HTTPException(status_code=409, detail="Cross-GID scan already running")

    # T5.2: the scan moved off the request path.  Spawn it, yield once so the
    # task can take the lock, then answer 202 with the current (possibly stale)
    # view; the next GET/reload shows the persisted result.
    spawn_task(run_cross_gid_scan(session_factory), "duplicates cross-gid scan")
    await asyncio.sleep(0)
    return await list_cross_gid_groups(session=session)


class _DecisionRequest(BaseModel):
    """Either ``gids`` or ``group_key``, ``scope`` and ``member_count`` (§8.4)."""

    model_config = ConfigDict(strict=True)

    verdict: Literal["distinct", "same"] | None = None
    gids: (
        Annotated[
            list[Annotated[int, Field(gt=0, lt=2**63)]],
            Field(min_length=2, max_length=_MAX_DECISION_GIDS),
        ]
        | None
    ) = None
    group_key: Annotated[str, Field(min_length=1)] | None = None
    scope: Literal["library", "favorites"] | None = None
    member_count: Annotated[int, Field(ge=1)] | None = None


def _decision_request(body: dict[str, Any], *, deciding: bool) -> _DecisionRequest:
    invalid = api_error(422, "invalid_request", "Name 2 to 100 gids, or one group")
    try:
        request = _DecisionRequest.model_validate(body)
    except ValidationError as exc:
        raise invalid from exc
    group = (request.group_key, request.scope, request.member_count)
    if request.gids is None:
        valid = None not in group
    else:
        valid = group == (None, None, None) and len(set(request.gids)) == len(request.gids)
    if deciding:
        # A whole group can only be ignored: "same" is a statement about a pair.
        valid = valid and request.verdict is not None
        valid = valid and (request.gids is not None or request.verdict == DISTINCT)
    if not valid:
        raise invalid
    return request


async def _group_members(
    session: AsyncSession, request: _DecisionRequest, status: Literal["open", "dismissed"]
) -> list[int]:
    """Members of the group the user acted on, if it is still what they saw."""
    if not content_engine():
        raise _engine_mismatch()
    groups = await content_groups(session, scope=request.scope, status=status)
    group = next((g for g in groups if g.key == request.group_key), None)
    if group is None:
        raise group_not_found()
    if len(group.members) != request.member_count:
        raise api_error(409, "group_changed", "The group changed since it was listed")
    return group.members


@router.post("/api/library/duplicates/decisions")
async def write_pair_decisions(
    body: Annotated[dict[str, Any], Body()],
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    session = await resolve_session(session, fallback_dep=get_session)
    request = _decision_request(body, deciding=True)
    verdict = SAME if request.verdict == SAME else DISTINCT
    async with safe_transaction(session):
        if request.gids is None:
            gids = await _group_members(session, request, "open")
        else:
            gids = request.gids
            unknown = await DuplicateGroupRepository(session).unknown_gids(gids)
            if unknown:
                raise api_error(
                    422, "unknown_gid", "Not a gallery or favourite here", gids=unknown
                )
        pairs, written = await decide_pairs(session, gids, verdict)
    return {"verdict": verdict, "pairs": pairs, "written": written}


@router.post("/api/library/duplicates/decisions/revoke")
async def revoke_pair_decisions(
    body: Annotated[dict[str, Any], Body()],
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> dict[str, int]:
    session = await resolve_session(session, fallback_dep=get_session)
    request = _decision_request(body, deciding=False)
    async with safe_transaction(session):
        gids = (
            await _group_members(session, request, "dismissed")
            if request.gids is None
            else request.gids
        )
        pairs, removed = await revoke_pairs(session, gids)
    return {"pairs": pairs, "removed": removed}


@router.get("/api/library/duplicates/engine", response_model=DedupEngineStatus)
async def dedup_engine_status(
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> dict[str, Any]:
    session = await resolve_session(session, fallback_dep=get_session)
    settings = get_current_settings()
    return await engine_status(
        session,
        engine=settings.active_dedup_engine,
        saved_engine=settings.dedup_engine,
        fallback_reasons=settings.dedup_fallback,
        worker_enabled=settings.dedup_worker_enabled,
    )


@router.post("/api/library/duplicates/verify", status_code=202)
async def start_dedup_verify() -> dict[str, bool]:
    session_factory = app_state.background_session_factory or app_state.session_factory
    if not session_factory:
        raise HTTPException(status_code=503, detail="Database not available")
    refused = await start_verify(
        session_factory,
        worker_enabled=get_current_settings().dedup_worker_enabled,
        spawn=lambda check: spawn_task(check, "dedup verify"),
    )
    if refused == "worker_disabled":
        raise worker_disabled()
    if refused == "links_stale":
        raise api_error(409, refused, "Relations are still being computed")
    if refused:
        raise api_error(409, refused, "A check is already running")
    return {"started": True}
