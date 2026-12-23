"""Download task endpoints."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from ...db.models import DownloadTask as DownloadTaskModel
from ...db.repository import DownloadRepository, GalleryUpdatesRepository
from ...db.session import safe_transaction
from ...logging import log_extra
from ...services.download_prepare import PreparedGallery, prepare_galleries
from ...services.download_worker import (
    clear_download_cancelled,
    mark_download_cancelled,
    notify_new_task,
    reset_challenge_count,
)
from ...services.messages import GONE_DETAIL
from ..dependencies import (
    db_error,
    get_current_settings,
    get_session,
    get_task_manager,
    resolve_display_title,
    resolve_session,
)
from ..schemas import (
    DownloadBatchRequest,
    DownloadListResponse,
    DownloadRequest,
    DownloadRetryAllRequest,
    DownloadTaskItem,
)
from ..state import app_state

router = APIRouter()

logger = logging.getLogger(__name__)


class _DownloadTaskItemOut(DownloadTaskItem):
    """B2/T2.1: expose the ingest phase until T2.3 updates the shared schema."""

    ingest_status: str | None = None


class _DownloadListResponseOut(DownloadListResponse):
    items: list[_DownloadTaskItemOut]

# How long the delete endpoint waits for a cancelled worker to stop writing
# before giving up on removing `.gv-<gid>` itself.
_CANCEL_IDLE_TIMEOUT = 30.0


async def _create_from_prepared(
    prepared: PreparedGallery,
    *,
    mode: str | None,
    max_pages: int | None,
    quality: str | None,
    fallback_title: str | None = None,
    session: AsyncSession | None = None,
) -> tuple[str, dict[str, object]]:
    if prepared.gone:
        return "gone", {
            "gid": prepared.gid,
            "old_gid": prepared.old_gid,
            "title": prepared.title or str(prepared.gid),
            "detail": GONE_DETAIL,
        }
    if prepared.already_local:
        return "skipped", {
            "gid": prepared.gid,
            "old_gid": prepared.old_gid,
            "title": prepared.title or str(prepared.gid),
            "detail": "newer version already in library",
        }
    title = prepared.title or fallback_title
    if not quality:
        quality = get_current_settings().download_quality or "resample"
    if session is None:
        if not app_state.session_factory:
            raise HTTPException(status_code=503, detail="Database session factory not initialized")
        async with app_state.session_factory() as s:
            return await _create_from_prepared(
                prepared,
                mode=mode,
                max_pages=max_pages,
                quality=quality,
                fallback_title=fallback_title,
                session=s,
            )
    try:
        async with safe_transaction(session):
            task = await DownloadRepository(session, on_new_task=notify_new_task).create(
                prepared.gid,
                prepared.token,
                title,
                mode,
                max_pages,
                quality,
                title_jpn=prepared.title_jpn,
            )
            if task is None:
                return "skipped", {
                    "gid": prepared.gid,
                    "old_gid": prepared.old_gid,
                    "title": title or str(prepared.gid),
                    "detail": "already queued",
                }
            payload = {
                "id": task.id,
                "gid": task.gid,
                "old_gid": prepared.old_gid,
                "title": resolve_display_title(task.title, task.title_jpn) or str(task.gid),
                "status": "pending",
            }
    except IntegrityError:
        return "skipped", {
            "gid": prepared.gid,
            "old_gid": prepared.old_gid,
            "title": title or str(prepared.gid),
            "detail": "already queued",
        }
    except Exception as exc:
        raise db_error(exc) from exc
    status = "updated" if prepared.old_gid else "queued"
    return status, payload


@router.post("/api/downloads", status_code=202)
async def create_download(
    body: DownloadRequest,
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    session = await resolve_session(session, fallback_dep=get_session)
    if app_state.downloader is None:
        raise HTTPException(status_code=503, detail="Downloader is unavailable")
    prepared = (
        await prepare_galleries([(int(body.gid), str(body.token))])
    )[0]
    if body.title and not prepared.title:
        prepared.title = body.title
    status, payload = await _create_from_prepared(
        prepared,
        mode=body.mode,
        max_pages=body.max_pages,
        quality=body.quality,
        fallback_title=body.title,
        session=session,
    )
    if status == "gone":
        raise HTTPException(status_code=404, detail=GONE_DETAIL)
    if status == "skipped":
        raise HTTPException(
            status_code=409,
            detail=str(payload.get("detail") or "An active download already exists for this gid"),
        )
    return payload


@router.post("/api/downloads/batch", status_code=202)
async def create_downloads_batch(
    body: DownloadBatchRequest,
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    session = await resolve_session(session, fallback_dep=get_session)
    if app_state.downloader is None:
        raise HTTPException(status_code=503, detail="Downloader is unavailable")
    pairs = [(int(item.gid), str(item.token)) for item in body.items]
    prepared_list = await prepare_galleries(pairs)
    queued = skipped = gone = updated = failed = 0
    results: list[dict[str, object]] = []
    for item, prepared in zip(body.items, prepared_list, strict=True):
        mode = body.mode or item.mode
        quality = body.quality if body.quality is not None else item.quality
        max_pages = body.max_pages if body.max_pages is not None else item.max_pages
        if item.title and not prepared.title:
            prepared.title = item.title
        try:
            status, payload = await _create_from_prepared(
                prepared,
                mode=mode,
                max_pages=max_pages,
                quality=quality,
                fallback_title=item.title,
                session=session,
            )
        except Exception:  # noqa: BLE001
            failed += 1
            results.append({"gid": prepared.gid, "status": "failed"})
            continue
        payload["status"] = status
        results.append(payload)
        if status == "queued":
            queued += 1
        elif status == "updated":
            updated += 1
            queued += 1
        elif status == "gone":
            gone += 1
        else:
            skipped += 1
    now = datetime.now(UTC).isoformat()
    tm = get_task_manager()
    tm.record_task(
        "download-enqueue",
        now,
        now,
        "success" if not failed else "failed",
        reason=f"queued {queued}, updated {updated}, gone {gone}, skipped {skipped}",
        done=queued,
        total=len(body.items),
    )
    return {
        "queued": queued,
        "skipped": skipped,
        "gone": gone,
        "updated": updated,
        "failed": failed,
        "items": results,
    }


_DOWNLOAD_STATUSES = frozenset({"pending", "downloading", "success", "failed", "cancelled"})
_RETRYABLE_STATUSES = frozenset({"pending", "failed", "cancelled"})


def _row_val(row: Any, key: str, default: Any = None) -> Any:
    if isinstance(row, dict):
        return row.get(key, default)
    return getattr(row, key, default)


def _fallback_counts(rows: list[Any]) -> dict[str, int]:
    counts = {
        "all": 0,
        "pending": 0,
        "downloading": 0,
        "completed": 0,
        "success": 0,
        "failed": 0,
        "cancelled": 0,
        "ingesting": 0,
        "ingest_failed": 0,
    }
    for row in rows:
        st = _row_val(row, "status")
        ingest = _row_val(row, "ingest_status")
        counts["all"] += 1
        if st == "pending":
            counts["pending"] += 1
        elif st == "downloading":
            counts["downloading"] += 1
            if ingest == "pending":
                counts["ingesting"] += 1
        elif st == "success":
            counts["completed"] += 1
            counts["success"] += 1
        elif st == "failed":
            counts["failed"] += 1
            if ingest == "failed":
                counts["ingest_failed"] += 1
        elif st == "cancelled":
            counts["cancelled"] += 1
    return counts


@router.get("/api/downloads", response_model=_DownloadListResponseOut)
async def list_downloads(
    page: int = 1,
    page_size: int = 24,
    status: str | None = None,
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    session = await resolve_session(session, fallback_dep=get_session)
    if page < 1 or not 1 <= page_size <= 500:
        raise HTTPException(status_code=422, detail="invalid pagination")
    if status is not None and status not in _DOWNLOAD_STATUSES:
        raise HTTPException(
            status_code=422,
            detail=f"invalid status; expected one of {sorted(_DOWNLOAD_STATUSES)}",
        )
    try:
        repo = DownloadRepository(session)
        total, rows = await repo.list_page(page, page_size, status)
        if hasattr(repo, "status_counts"):
            counts = await repo.status_counts()
        else:
            counts = _fallback_counts(rows)
    except SQLAlchemyError as exc:
        raise db_error(exc) from exc
    downloader = app_state.downloader
    items: list[dict[str, Any]] = []
    for x in rows:
        title = _row_val(x, "title")
        title_jpn = _row_val(x, "title_jpn")
        gid = _row_val(x, "gid")
        token = _row_val(x, "token")
        gallery_id = _row_val(x, "gallery_id")
        is_fallback = bool(_row_val(x, "archive_fallback", False))
        if gallery_id is not None:
            cover_url = f"/api/galleries/{int(gallery_id)}/thumb/0"
        elif gid and token:
            cover_url = f"/api/favorites/cover?gid={int(gid)}&token={token}"
        else:
            cover_url = None
        item: dict[str, Any] = {
            "id": _row_val(x, "id"),
            "gid": gid,
            "gallery_id": gallery_id,
            "cover_url": cover_url,
            "title": resolve_display_title(title, title_jpn) or title,
            "status": _row_val(x, "status"),
            "retry_count": _row_val(x, "retry_count", 0),
            "max_retries": _row_val(x, "max_retries", 10),
            "current_page": _row_val(x, "current_page", 0) or 0,
            "total_pages": _row_val(x, "total_pages"),
            "error_message": _row_val(x, "error_message"),
            "mode": _row_val(x, "mode"),
            "quality": _row_val(x, "quality"),
            "archive_fallback": is_fallback,
            "archive_status": _row_val(x, "archive_status"),
            "archive_error": _row_val(x, "archive_error"),
            "ingest_status": _row_val(x, "ingest_status"),
            "retry_at": _row_val(x, "retry_at"),
            "finished_at": _row_val(x, "finished_at"),
            "size_bytes": _row_val(x, "size_bytes"),
        }
        items.append(item)

    downloading_items = [item for item in items if item.get("status") == "downloading"]
    if downloading_items and downloader is not None:
        async def _fetch_speed(target_item: dict[str, Any]) -> None:
            try:
                stats = await downloader.speed_stats(
                    target_item["gid"],
                    current_page=target_item.get("current_page", 0),
                    total_pages=target_item.get("total_pages"),
                )
                if stats:
                    target_item["speed"] = stats.get("speed")
                    target_item["eta_seconds"] = stats.get("eta_seconds")
            except Exception:  # noqa: BLE001, S110
                pass

        await asyncio.gather(*(_fetch_speed(it) for it in downloading_items))

    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "items": items,
        "counts": counts,
    }


@router.post("/api/downloads/clear-success")
async def clear_success_downloads(
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    session = await resolve_session(session, fallback_dep=get_session)
    deleted = 0
    try:
        async with safe_transaction(session):
            deleted = await DownloadRepository(session).delete_success()
    except SQLAlchemyError as exc:
        raise db_error(exc) from exc
    now = datetime.now(UTC).isoformat()
    tm = get_task_manager()
    tm.record_task(
        "download-clear-success",
        now,
        now,
        "success",
        reason=f"cleared {deleted} successful download tasks",
        done=deleted,
        total=deleted,
    )
    return {"deleted": deleted}


@router.post("/api/downloads/retry-all")
async def retry_all_downloads(
    body: DownloadRetryAllRequest | None = Body(default=None),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    session = await resolve_session(session, fallback_dep=get_session)
    req = body if isinstance(body, DownloadRetryAllRequest) else None
    statuses: list[str] | None = req.statuses if req is not None else None
    if statuses is not None:
        invalid = [s for s in statuses if s not in _RETRYABLE_STATUSES]
        if invalid:
            raise HTTPException(
                status_code=422,
                detail=f"invalid retry statuses; expected subset of {sorted(_RETRYABLE_STATUSES)}",
            )
    try:
        async with safe_transaction(session):
            repo = DownloadRepository(session)
            if statuses is not None:
                retried_ids = await repo.retry_all(statuses=statuses)
            else:
                retried_ids = await repo.retry_all()
    except SQLAlchemyError as exc:
        raise db_error(exc) from exc

    for task_id in retried_ids:
        clear_download_cancelled(task_id)
        reset_challenge_count(task_id)
    if retried_ids:
        notify_new_task()

    return {
        "retried_count": len(retried_ids),
        "count": len(retried_ids),
        "task_ids": retried_ids,
    }


async def _active_task_exists_for_gid(
    session: AsyncSession,
    gid: int,
    *,
    exclude_id: int,
) -> bool:
    """Whether another pending/downloading task already holds ``gid``.

    The partial unique index ``idx_download_tasks_active_gid`` enforces this;
    checking first turns a raw IntegrityError into a clear 409. Focused unit
    tests may pass a fake session without ``scalar``; a real AsyncSession
    always provides it.
    """
    scalar = getattr(session, "scalar", None)
    if scalar is None:
        return False
    stmt = (
        select(DownloadTaskModel.id)
        .where(
            DownloadTaskModel.gid == gid,
            DownloadTaskModel.id != exclude_id,
            DownloadTaskModel.status.in_(["pending", "downloading"]),
        )
        .limit(1)
    )
    return await scalar(stmt) is not None


@router.post("/api/downloads/{task_id}/retry")
async def retry_download(
    task_id: int,
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    session = await resolve_session(session, fallback_dep=get_session)
    try:
        async with safe_transaction(session):
            row = await session.get(DownloadTaskModel, task_id)
            if row is None:
                raise HTTPException(status_code=404, detail="Download task not found")
            if row.status not in {"failed", "cancelled", "success"}:
                raise HTTPException(status_code=409, detail="Task is still active")
            gid = getattr(row, "gid", None)
            if gid is not None and await _active_task_exists_for_gid(
                session, gid, exclude_id=task_id
            ):
                raise HTTPException(
                    status_code=409,
                    detail="An active download already exists for this gid",
                )
            new_status = await DownloadRepository(session).reset_for_retry(row)
    except HTTPException:
        raise
    except IntegrityError as exc:
        # Concurrent insert won the race after the pre-check; report the same
        # conflict instead of a generic database outage.
        raise db_error(exc) from exc
    except SQLAlchemyError as exc:
        raise db_error(exc) from exc

    clear_download_cancelled(task_id)
    reset_challenge_count(task_id)
    notify_new_task()
    return {"id": task_id, "status": new_status}


@router.post("/api/downloads/{task_id}/cancel")
async def cancel_download(
    task_id: int,
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> dict[str, object]:
    session = await resolve_session(session, fallback_dep=get_session)
    was_active = False
    try:
        async with safe_transaction(session):
            row = await session.get(DownloadTaskModel, task_id)
            if row is None:
                raise HTTPException(status_code=404, detail="Download task not found")
            was_active = row.status in {"pending", "downloading"}
            status = await DownloadRepository(session).cancel(task_id)
            if status is None:
                raise HTTPException(status_code=404, detail="Download task not found")
            if not was_active:
                raise HTTPException(
                    status_code=409,
                    detail={"status": status, "message": "task already finished"},
                )
    except HTTPException:
        raise
    except SQLAlchemyError as exc:
        raise db_error(exc) from exc

    if was_active:
        mark_download_cancelled(task_id)
    return {"id": task_id, "status": "cancelled"}


@router.delete("/api/downloads/{task_id}", status_code=204)
async def delete_download_task(
    task_id: int,
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> None:
    session = await resolve_session(session, fallback_dep=get_session)
    gid: int | None = None
    was_downloading = False
    try:
        async with safe_transaction(session):
            row = await session.get(DownloadTaskModel, task_id)
            if row is None:
                raise HTTPException(status_code=404, detail="Download task not found")
            gid = row.gid
            was_downloading = row.status == "downloading"
            # Fail linked update rows *before* deleting the task. The FK is
            # ON DELETE SET NULL, so deleting first (with autoflush) would clear
            # gallery_updates.download_task_id and the follow-up UPDATE would
            # match zero rows, leaving the update stuck in "downloading".
            await GalleryUpdatesRepository(session).mark_failed_by_task(
                task_id, "download task removed"
            )
            if not await DownloadRepository(session).delete(task_id):
                raise HTTPException(status_code=404, detail="Download task not found")
    except HTTPException:
        raise
    except SQLAlchemyError as exc:
        raise db_error(exc) from exc

    if was_downloading:
        mark_download_cancelled(task_id)
    else:
        clear_download_cancelled(task_id)
    if gid is not None:
        await _cleanup_download_temp(gid)


async def _cleanup_download_temp(gid: int) -> None:
    """Remove a partial download directory (.gv-{gid}) if present.

    Cancellation is cooperative, so a still-running worker may be mid-write.
    Wait for the gid to become idle first; if it does not, leave the directory
    to the worker's own cancel handler instead of deleting it under a writer.
    """
    import shutil

    downloader = app_state.downloader
    wait_idle = getattr(downloader, "wait_idle", None)
    if callable(wait_idle) and not await wait_idle(gid, timeout=_CANCEL_IDLE_TIMEOUT):
        logger.warning(
            "download temp cleanup skipped; worker still active",
            extra=log_extra(gid=gid),
        )
        return
    try:
        settings = get_current_settings()
        temp = Path(settings.download_root) / f".gv-{gid}"
        if temp.exists():
            shutil.rmtree(temp, ignore_errors=True)
    except OSError:
        pass
