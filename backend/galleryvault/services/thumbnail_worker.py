"""Background worker loop for generating cached gallery thumbnails."""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import time as _time
import zipfile
import zlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from ..app.state import app_state
from ..config import get_settings
from ..db.models import Gallery, GalleryPage
from ..db.repository import BackgroundJobsRepository
from ..logging import bind_log_context, log_extra
from ..scanners import registry
from ..scanners.base import GalleryMeta, PageInfo
from .storage_usage import safe_stat_size, storage_tracker
from .tag_sync_worker import (
    claim_jobs,
    complete_job,
    finalize_cancelled_run,
    jobs_count,
    requeue_job,
)
from .thumbnails import ThumbnailError, ThumbnailService

logger = logging.getLogger(__name__)

JOB_THUMB = BackgroundJobsRepository.JOB_THUMB
_THUMB_POLL_INTERVAL = 1.0
_THUMB_IDLE_SECONDS = 5.0


def _get_background_session_factory() -> Any:
    return getattr(app_state, "background_session_factory", None) or app_state.session_factory


def _thumb_service() -> ThumbnailService:
    if app_state.thumbnail_service is not None:
        return app_state.thumbnail_service
    settings = app_state.settings or get_settings()
    service = ThumbnailService(settings.thumbnail_cache_dir)
    app_state.thumbnail_service = service
    return service


def _meta(gallery: Gallery, pages: list[GalleryPage]) -> GalleryMeta:
    return GalleryMeta(
        title=gallery.title or "",
        path=Path(gallery.storage_path or ""),
        storage_type=gallery.storage_type or "ehviewer_dir",
        pages=[
            PageInfo(
                p.page_index,
                p.member_name or f"{p.page_index:04d}",
                p.media_type or "jpg",
            )
            for p in pages
        ],
        gid=gallery.gid,
        token=gallery.token,
        title_jpn=gallery.title_jpn,
        category=gallery.category,
        uploader=gallery.uploader,
        file_count=gallery.page_count or 0,
        file_size=gallery.file_size or gallery.storage_size or 0,
        rating=gallery.rating,
        posted_at=gallery.posted_at,
        tags=[],
        storage_signature=gallery.storage_signature or "",
        storage_mtime_ns=gallery.storage_mtime_ns,
        storage_size=gallery.storage_size or 0,
    )


def _source_signature(storage_path: str, member_name: str) -> bytes | None:
    """Identity of a page's source file, or ``None`` when it cannot be read."""
    try:
        source = Path(storage_path)
        if source.is_dir():
            source = source / member_name
        stat = source.stat()
    except OSError:
        return None
    version = f"{stat.st_ino}:{stat.st_size}:{stat.st_mtime_ns}:{stat.st_ctime_ns}"
    return os.fsencode(f"{source}\0{member_name}\0{version}")


def _read_marker(marker: Path) -> bytes | None:
    try:
        return marker.read_bytes()
    except OSError:
        return None


def _write_marker(marker: Path, signature: bytes) -> None:
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_bytes(signature)


def _inspect_source(marker: Path, storage_path: str, member_name: str) -> tuple[bytes | None, bool]:
    """Return the source signature and whether this exact source already failed."""
    signature = _source_signature(storage_path, member_name)
    return signature, signature is not None and _read_marker(marker) == signature


async def thumbnail_gallery(gallery_id: int) -> tuple[int, int, int]:
    """Generate missing thumbnails; return ``(generated, failed, retryable)``."""
    session_factory = _get_background_session_factory()
    if not session_factory:
        return 0, 0, 0
    generated = 0
    failed_pages = 0
    retryable = 0
    tm = app_state.task_manager
    thumb_state = tm.thumb_state if tm else {}

    async with session_factory() as session:
        row = await session.get(Gallery, gallery_id)
        if row is None or not row.page_count:
            return 0, 0, 0
        pages = list(
            await session.scalars(
                select(GalleryPage)
                .where(GalleryPage.gallery_id == gallery_id)
                .order_by(GalleryPage.page_index)
            )
        )
    service = _thumb_service()
    if not pages:
        # page_count says the gallery has pages but the gallery_pages rows are
        # missing (legacy databases). Nothing can be generated, so skip instead
        # of succeeding on an empty loop and being re-seeded every hour.
        logger.debug(
            "thumbnail gallery has no page rows; skipping",
            extra=log_extra(gallery_id=gallery_id, page_count=row.page_count),
        )
        return 0, 0, 0
    if not row.storage_path:
        return 0, 0, 0
    scanner = registry.for_path(Path(row.storage_path))
    if scanner is None:
        return 0, 0, 0
    meta = _meta(row, pages)
    for page in pages:
        if service.cached(gallery_id, page.page_index) is not None:
            continue
        marker = service.failure_path(gallery_id, page.page_index)
        # Taken before reading, so a source replaced mid-read is tried again.
        signature, known_bad = await run_in_threadpool(
            _inspect_source, marker, row.storage_path, page.member_name or ""
        )
        if known_bad:
            continue
        stream = None
        try:
            stream = await run_in_threadpool(
                scanner.open_page,
                meta,
                PageInfo(page.page_index, page.member_name or "", page.media_type or "jpg"),
            )
            data = await run_in_threadpool(stream.read)
            await run_in_threadpool(service.get_or_create, gallery_id, page.page_index, data)
            generated += 1
        except (
            ThumbnailError,
            OSError,
            EOFError,
            KeyError,
            ValueError,
            zipfile.BadZipFile,
            zlib.error,
        ) as exc:
            failed_pages += 1
            thumb_state["last_error"] = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "thumbnail page failed",
                extra=log_extra(
                    gallery_id=gallery_id,
                    page_index=page.page_index,
                    error=f"{type(exc).__name__}: {exc}",
                ),
            )
            # Corrupt content stays corrupt until the source changes; read
            # errors may clear up on their own.
            permanent = isinstance(exc, (ThumbnailError, zipfile.BadZipFile, zlib.error))
            if permanent and signature is not None:
                try:
                    await run_in_threadpool(_write_marker, marker, signature)
                except OSError:
                    retryable += 1
            else:
                retryable += 1
        finally:
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        await asyncio.sleep(0.01)
    return generated, failed_pages, retryable


async def _galleries_with_page_rows(session: Any, gallery_ids: list[int]) -> set[int]:
    """Return the subset of ``gallery_ids`` that have at least one gallery_pages row."""
    if not gallery_ids:
        return set()
    rows = await session.scalars(
        select(GalleryPage.gallery_id)
        .where(GalleryPage.gallery_id.in_(gallery_ids))
        .distinct()
    )
    wanted = {int(gid) for gid in gallery_ids}
    return {int(gid) for gid in rows} & wanted


async def _only_known_bad(
    session_factory: Any, service: ThumbnailService, gallery_id: int, page_count: int
) -> bool:
    """Whether every page still missing a thumbnail is known to be undecodable."""

    def _marked() -> dict[int, bytes] | None:
        markers: dict[int, bytes] = {}
        for index in service.missing_pages(gallery_id, page_count):
            # Stop at the first never-failed page: no database query needed.
            content = _read_marker(service.failure_path(gallery_id, index))
            if content is None:
                return None
            markers[index] = content
        return markers

    markers = await asyncio.to_thread(_marked)
    if markers is None:
        return False
    async with session_factory() as session:
        row = await session.get(Gallery, gallery_id)
        if row is None or not row.storage_path:
            return False
        pages = list(
            await session.scalars(
                select(GalleryPage).where(
                    GalleryPage.gallery_id == gallery_id,
                    GalleryPage.page_index.in_(list(markers)),
                )
            )
        )
    names = {p.page_index: p.member_name or "" for p in pages}
    return await asyncio.to_thread(
        lambda: all(
            index in names and _source_signature(row.storage_path, names[index]) == content
            for index, content in markers.items()
        )
    )


async def seed_thumbnails(*, retry_failed: bool = False) -> None:
    """Queue galleries with missing thumbnails.

    Pages that could not be decoded are left alone until their source changes.
    ``retry_failed`` (a manual request) forgets those failures first.
    """
    session_factory = _get_background_session_factory()
    if not session_factory:
        return
    with bind_log_context(worker="thumbnails"):
        async with session_factory() as session:
            rows = await session.execute(
                select(Gallery.id, Gallery.page_count).where(
                    Gallery.page_count.is_not(None), Gallery.expunged.is_(False)
                )
            )
            pairs = [(int(row[0]), int(row[1])) for row in rows if row[1]]
        service = _thumb_service()
        missing: list[int] = []

        def _check_missing(chunk: list[tuple[int, int]]) -> list[int]:
            return [gid for gid, count in chunk if service.has_missing_pages(gid, count)]

        for start in range(0, len(pairs), 500):
            chunk = pairs[start : start + 500]
            missing.extend(await asyncio.to_thread(_check_missing, chunk))
            await asyncio.sleep(0.01)

        counts = dict(pairs)
        added = 0
        pending_total = 0
        skipped_without_pages = 0
        for start in range(0, len(missing), 500):
            chunk = missing[start : start + 500]
            async with session_factory() as session:
                with_pages = await _galleries_with_page_rows(session, chunk)
            chunk_with_pages = [gid for gid in chunk if gid in with_pages]
            skipped_without_pages += len(chunk) - len(chunk_with_pages)
            if retry_failed:
                await asyncio.to_thread(
                    lambda ids: [service.clear_failures(gid) for gid in ids], chunk_with_pages
                )
            else:
                chunk_with_pages = [
                    gid
                    for gid in chunk_with_pages
                    if not await _only_known_bad(session_factory, service, gid, counts[gid])
                ]
            pending_total += len(chunk_with_pages)
            if not chunk_with_pages:
                continue
            async with session_factory() as session, session.begin():
                added += await BackgroundJobsRepository(session).enqueue_many(
                    JOB_THUMB, chunk_with_pages
                )
        if skipped_without_pages:
            # gallery_pages rows are missing, so a job would only spin on an empty
            # page list and be re-seeded every hour. Log once per seed run instead.
            logger.debug(
                "thumbnail seeding skipped galleries without page rows",
                extra=log_extra(galleries=skipped_without_pages),
            )
        tm = app_state.task_manager
        thumb_state = tm.thumb_state if tm else {}
        thumb_state["total"] = pending_total
        thumb_state["queued"] = await jobs_count(JOB_THUMB)
        if added:
            thumb_state["running"] = True
            thumb_state["completed_at"] = None
        logger.info(
            "thumbnail seeding complete", extra=log_extra(queued=added, pending=pending_total)
        )


async def thumbnail_worker_loop() -> None:
    session_factory = _get_background_session_factory()
    if not session_factory:
        return
    settings = app_state.settings or get_settings()
    concurrency = settings.thumbnail_workers
    tm = app_state.task_manager
    thumb_state = tm.thumb_state if tm else {}
    thumb_state["running"] = True
    last_activity = [_time.monotonic()]
    in_flight = [0]
    counted_run: list[str | None] = [None]

    try:
        async with session_factory() as session, session.begin():
            await BackgroundJobsRepository(session).mark_stale()
    except Exception as exc:  # noqa: BLE001
        logger.warning("thumbnail stale-recovery failed", extra=log_extra(error=type(exc).__name__))

    async def _worker() -> None:
        while True:
            if tm and tm.is_cancelled("thumbs"):
                # Finish this run as cancelled, then keep polling: only shutdown
                # (CancelledError) may stop the resident worker.
                finalize_cancelled_run(tm, thumb_state, "thumbs")
                tm.clear_cancelled("thumbs")
                last_activity[0] = _time.monotonic()
                await asyncio.sleep(_THUMB_POLL_INTERVAL)
                continue
            claimed = await claim_jobs(JOB_THUMB, 1)
            if not claimed:
                if (
                    not in_flight[0]
                    and _time.monotonic() - last_activity[0] >= _THUMB_IDLE_SECONDS
                    and thumb_state.get("running")
                ):
                    queued = await jobs_count(JOB_THUMB)
                    if in_flight[0]:
                        continue
                    thumb_state["completed_at"] = datetime.now(UTC).isoformat()
                    thumb_state["queued"] = queued
                    thumb_state["running"] = False
                    if thumb_state.get("started_at") and not thumb_state.get("history_recorded"):
                        thumb_state["history_recorded"] = True
                        if tm:
                            tm.record_task(
                                "thumbs",
                                thumb_state.get("started_at"),
                                thumb_state["completed_at"],
                                "success",
                                reason=f"ok {thumb_state.get('succeeded', 0)} fail {thumb_state.get('failed', 0)}",
                                done=int(thumb_state.get("processed") or 0),
                                total=int(thumb_state.get("total") or 0),
                            )
                await asyncio.sleep(_THUMB_POLL_INTERVAL)
                continue

            last_activity[0] = _time.monotonic()
            # Seeding and the router may have set ``running`` already, so also
            # start a new run when the previous one has been recorded.
            if (
                not thumb_state.get("running")
                or thumb_state.get("history_recorded")
                or not thumb_state.get("started_at")
            ):
                thumb_state["running"] = True
                thumb_state["started_at"] = datetime.now(UTC).isoformat()
                thumb_state["completed_at"] = None
                thumb_state["history_recorded"] = False
            if counted_run[0] != thumb_state["started_at"]:
                counted_run[0] = thumb_state["started_at"]
                thumb_state.update(processed=0, succeeded=0, failed=0)

            gallery_id, attempts = claimed[0]
            # The run must not be recorded while this gallery is still running.
            in_flight[0] += 1
            try:
                thumb_state["queued"] = await jobs_count(JOB_THUMB)
                _generated, failed_pages, retryable = await thumbnail_gallery(gallery_id)
                if failed_pages:
                    thumb_state["failed"] = thumb_state.get("failed", 0) + 1
                    if retryable and attempts < 3:
                        delay = min(300, 10 * (2 ** max(0, attempts - 1)))
                        next_retry = datetime.now(UTC) + timedelta(seconds=delay)
                        await requeue_job(JOB_THUMB, gallery_id, next_attempt_at=next_retry)
                    else:
                        await complete_job(JOB_THUMB, gallery_id)
                else:
                    thumb_state["succeeded"] = thumb_state.get("succeeded", 0) + 1
                    await complete_job(JOB_THUMB, gallery_id)
            except Exception as exc:  # noqa: BLE001
                thumb_state["failed"] = thumb_state.get("failed", 0) + 1
                thumb_state["last_error"] = f"{type(exc).__name__}: {exc}"
                logger.warning(
                    "thumbnail gallery failed",
                    extra=log_extra(gallery_id=gallery_id, error=f"{type(exc).__name__}: {exc}"),
                )
                if attempts < 3:
                    delay = min(300, 10 * (2 ** max(0, attempts - 1)))
                    next_retry = datetime.now(UTC) + timedelta(seconds=delay)
                    await requeue_job(JOB_THUMB, gallery_id, next_attempt_at=next_retry)
                else:
                    await complete_job(JOB_THUMB, gallery_id)
            finally:
                in_flight[0] -= 1
                last_activity[0] = _time.monotonic()
            thumb_state["processed"] = (
                thumb_state.get("succeeded", 0) + thumb_state.get("failed", 0)
            )
            thumb_state["queued"] = await jobs_count(JOB_THUMB)

    workers = [asyncio.create_task(_worker()) for _ in range(concurrency)]
    try:
        await asyncio.gather(*workers)
    finally:
        pass


async def orphan_thumbnail_cleanup_loop() -> None:
    while True:
        try:
            await asyncio.sleep(86400)
            session_factory = _get_background_session_factory()
            if not session_factory:
                continue
            settings = app_state.settings or get_settings()
            cache_dir = Path(settings.thumbnail_cache_dir)
            if not cache_dir.exists():
                continue
            disk_ids: set[int] = {
                int(p.name) for p in cache_dir.iterdir() if p.is_dir() and p.name.isdigit()
            }
            if not disk_ids:
                continue
            from ..app.dependencies import get_task_manager

            tm = get_task_manager()
            async with tm.track_task("orphan-thumbnail-cleanup") as tracker:
                async with session_factory() as session:
                    rows = await session.scalars(select(Gallery.id))
                    db_ids = set(rows)
                orphan_ids = disk_ids - db_ids
                for gid in orphan_ids:
                    folder = cache_dir / str(gid)
                    if folder.exists() and folder.is_dir():
                        sz = safe_stat_size(folder)
                        shutil.rmtree(folder, ignore_errors=True)
                        if sz > 0:
                            storage_tracker.record_cache_delta(-sz)
                tracker.update(done=len(orphan_ids), total=len(disk_ids))
        except asyncio.CancelledError:
            break
        except Exception as exc:  # noqa: BLE001
            logger.warning("orphan thumbnail cleanup failed", extra=log_extra(error=type(exc).__name__))


async def thumbnail_periodic_seed_loop() -> None:
    while True:
        try:
            await asyncio.sleep(3600)
            settings = app_state.settings or get_settings()
            if settings.generate_thumbnails:
                from ..app.dependencies import get_task_manager

                tm = get_task_manager()
                if tm.thumb_state.get("running"):
                    continue
                async with tm.track_task("thumbnail-periodic-seed"):
                    await seed_thumbnails()
        except asyncio.CancelledError:
            break
        except Exception as exc:  # noqa: BLE001
            logger.warning("periodic thumbnail seeding failed", extra=log_extra(error=type(exc).__name__))

