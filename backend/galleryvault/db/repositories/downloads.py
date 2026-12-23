import asyncio
import html
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import DownloadAttempt, DownloadTask, Gallery, GalleryMetadata

_LEADING_NUMBER = re.compile(r"^\s*\d+[\s\-]+")


class DownloadTaskRow(dict):
    """Row mapping representing a DownloadTask with joined metadata."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError:
            raise AttributeError(f"'DownloadTaskRow' object has no attribute '{name}'") from None

    def __setattr__(self, name: str, value: Any) -> None:
        self[name] = value


def _clean_download_title(val: str | None) -> str | None:
    if not val:
        return val
    t = html.unescape(val).strip()
    stripped = _LEADING_NUMBER.sub("", t).lstrip("-").strip()
    if not stripped or stripped.isdigit():
        return t
    return stripped


class DownloadRepository:
    def __init__(
        self,
        session: AsyncSession,
        *,
        on_new_task: Callable[[], None] | None = None,
    ) -> None:
        self.session = session
        self._on_new_task = on_new_task

    async def create(
        self,
        gid: int,
        token: str,
        title: str | None = None,
        mode: str | None = None,
        max_pages: int | None = None,
        quality: str | None = None,
        title_jpn: str | None = None,
    ) -> DownloadTask | None:
        active = await self.session.scalar(
            select(DownloadTask).where(
                DownloadTask.gid == gid, DownloadTask.status.in_(["pending", "downloading"])
            )
        )
        if active:
            return None
        title = _clean_download_title(title)
        title_jpn = _clean_download_title(title_jpn)
        task = DownloadTask(
            gid=gid,
            token=token,
            title=title,
            title_jpn=title_jpn,
            mode=mode,
            status="pending",
            retry_count=0,
            max_retries=10,
            max_pages=max_pages,
            quality=quality,
        )
        self.session.add(task)
        await self.session.flush()
        if self._on_new_task is not None:
            try:
                self._on_new_task()
            except Exception:  # noqa: BLE001, S110
                pass
        return task

    async def retarget(
        self,
        task_id: int,
        new_gid: int,
        new_token: str,
        title: str | None = None,
        title_jpn: str | None = None,
    ) -> bool:
        """Point an active task at a newer gid/token. False if the new gid is already queued."""
        row = await self.session.get(DownloadTask, task_id)
        if row is None:
            return False
        active = await self.session.scalar(
            select(DownloadTask).where(
                DownloadTask.gid == new_gid,
                DownloadTask.status.in_(["pending", "downloading"]),
                DownloadTask.id != task_id,
            )
        )
        if active is not None:
            row.status = "cancelled"
            row.error_message = f"newer version {new_gid} already queued"
            row.updated_at = datetime.now(UTC)
            return False
        row.gid = new_gid
        row.token = new_token
        if title:
            row.title = title
        if title_jpn:
            row.title_jpn = title_jpn
        row.updated_at = datetime.now(UTC)
        return True

    async def recover_orphans(self) -> int:
        # Rows waiting for ingest (ingest_status='pending') are owned by the
        # DB-driven ingest pump and must keep their ``downloading`` status;
        # resetting them would re-download a gallery that is already on disk.
        result = await self.session.execute(
            update(DownloadTask)
            .where(
                DownloadTask.status == "downloading",
                DownloadTask.ingest_status.is_(None),
            )
            .values(status="pending", updated_at=datetime.now(UTC))
        )
        return int(result.rowcount or 0)

    async def next_pending_ingest(self) -> dict[str, Any] | None:
        """Oldest download whose files are on disk but not yet ingested."""
        row = await self.session.scalar(
            select(DownloadTask)
            .where(
                DownloadTask.status == "downloading",
                DownloadTask.ingest_status == "pending",
            )
            .order_by(DownloadTask.id)
            .limit(1)
        )
        if row is None:
            return None
        return {
            "id": row.id,
            "gid": row.gid,
            "title": row.title,
            "ingest_payload": row.ingest_payload,
        }

    async def mark_ingest_done(self, task_id: int) -> bool:
        """Commit ``success`` only after the gallery is in the library."""
        now = datetime.now(UTC)
        result = await self.session.execute(
            update(DownloadTask)
            .where(
                DownloadTask.id == task_id,
                DownloadTask.status == "downloading",
            )
            .values(
                status="success",
                ingest_status="done",
                ingest_payload=None,
                error_message=None,
                finished_at=now,
                updated_at=now,
            )
        )
        return bool(result.rowcount or 0)

    async def mark_ingest_failed(self, task_id: int, error: str) -> bool:
        """Terminal ``failed`` for an ingest that could not import the files.

        ``ingest_payload`` is kept so a later retry can re-run only the ingest
        step without downloading the gallery again.
        """
        now = datetime.now(UTC)
        result = await self.session.execute(
            update(DownloadTask)
            .where(
                DownloadTask.id == task_id,
                DownloadTask.status == "downloading",
                DownloadTask.ingest_status == "pending",
            )
            .values(
                status="failed",
                ingest_status="failed",
                error_message=f"ingest: {error}"[:2000],
                retry_at=None,
                finished_at=now,
                updated_at=now,
            )
        )
        return bool(result.rowcount or 0)

    async def release_parked(self, error_prefix: str) -> None:
        """Make pending tasks whose message starts with ``error_prefix`` due now."""
        await self.session.execute(
            update(DownloadTask)
            .where(
                DownloadTask.status == "pending",
                DownloadTask.error_message.startswith(error_prefix),
            )
            .values(retry_at=None)
        )

    async def claim_pending(self) -> DownloadTask | None:
        now = datetime.now(UTC)
        # SKIP LOCKED is not supported on SQLite (tests) — omit locking there to avoid
        # silent duplication or errors.
        dialect = ""
        try:
            bind = self.session.get_bind()
            dialect = getattr(getattr(bind, "dialect", None), "name", "") or ""
        except Exception:  # noqa: BLE001
            dialect = ""
        if dialect == "sqlite":
            stmt = (
                select(DownloadTask)
                .where(
                    DownloadTask.status == "pending",
                    DownloadTask.retry_count < DownloadTask.max_retries,
                    (DownloadTask.retry_at.is_(None)) | (DownloadTask.retry_at <= now),
                )
                .order_by(DownloadTask.id)
                .limit(1)
            )
        else:
            stmt = (
                select(DownloadTask)
                .where(
                    DownloadTask.status == "pending",
                    DownloadTask.retry_count < DownloadTask.max_retries,
                    (DownloadTask.retry_at.is_(None)) | (DownloadTask.retry_at <= now),
                )
                .order_by(DownloadTask.id)
                .with_for_update(skip_locked=True)
                .limit(1)
            )
        row = await self.session.scalar(stmt)
        if row is not None:
            row.status = "downloading"
            row.started_at = datetime.now(UTC)
            row.updated_at = row.started_at
        return row

    async def next_retry_at(self) -> datetime | None:
        """Earliest scheduled ``retry_at`` among pending tasks, if any.

        Workers use this to bound their idle wait: a due retry must be claimed
        even when nobody enqueues a new task or wakes the worker (report 01
        P1-4). Returns ``None`` when no pending task has a retry scheduled.
        """
        return await self.session.scalar(
            select(func.min(DownloadTask.retry_at)).where(
                DownloadTask.status == "pending",
                DownloadTask.retry_at.is_not(None),
            )
        )

    async def count_active(self) -> int:
        """Number of download tasks still pending or in progress."""
        return int(
            await self.session.scalar(
                select(func.count())
                .select_from(DownloadTask)
                .where(DownloadTask.status.in_(["pending", "downloading"]))
            )
            or 0
        )

    async def record_attempt(
        self, task_id: int, attempt: int, status: str, error: str | None = None
    ) -> None:
        self.session.add(
            DownloadAttempt(task_id=task_id, attempt=attempt, status=status, error_message=error)
        )
        await self.session.flush()

    async def progress(
        self,
        task_id: int,
        current_page: int,
        total_pages: int,
        archive_fallback: bool | None = None,
    ) -> None:
        row = await self.session.get(DownloadTask, task_id)
        if row is not None:
            row.current_page = current_page
            row.total_pages = total_pages
            if archive_fallback is not None:
                row.archive_fallback = archive_fallback
            row.updated_at = datetime.now(UTC)
        await self.session.flush()

    async def list_page(
        self, page: int, page_size: int, status: str | None = None
    ) -> tuple[int, list[dict]]:
        count_query = select(func.count()).select_from(DownloadTask)
        if status:
            count_query = count_query.where(DownloadTask.status == status)
        total = int(await self.session.scalar(count_query) or 0)

        effective_title = func.coalesce(
            func.nullif(DownloadTask.title, ""),
            func.nullif(GalleryMetadata.title, ""),
            Gallery.title,
        ).label("effective_title")
        effective_title_jpn = func.coalesce(
            func.nullif(DownloadTask.title_jpn, ""),
            func.nullif(GalleryMetadata.title_jpn, ""),
            Gallery.title_jpn,
        ).label("effective_title_jpn")

        # ``Gallery.id`` and size come from the same outer join, so every page
        # needs a single query: no per-row lookup for the local gallery.
        effective_size = func.coalesce(Gallery.file_size, Gallery.storage_size).label("size_bytes")
        query = (
            select(
                DownloadTask,
                effective_title,
                effective_title_jpn,
                Gallery.id.label("gallery_id"),
                effective_size,
            )
            .outerjoin(GalleryMetadata, GalleryMetadata.gid == DownloadTask.gid)
            .outerjoin(Gallery, Gallery.gid == DownloadTask.gid)
        )
        if status:
            query = query.where(DownloadTask.status == status)
        query = (
            query.order_by(DownloadTask.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        res = await self.session.execute(query)
        items: list[dict] = []
        for task, eff_title, eff_title_jpn, gallery_id, size_bytes in res.all():
            items.append(
                DownloadTaskRow(
                    id=task.id,
                    gid=task.gid,
                    token=task.token,
                    gallery_id=gallery_id,
                    size_bytes=size_bytes,
                    title=eff_title,
                    title_jpn=eff_title_jpn,
                    status=task.status,
                    mode=task.mode,
                    category=task.category,
                    quality=task.quality,
                    archive_fallback=getattr(task, "archive_fallback", False),
                    archive_status=task.archive_status,
                    archive_error=task.archive_error,
                    ingest_status=task.ingest_status,
                    retry_count=task.retry_count,
                    max_retries=task.max_retries,
                    retry_at=task.retry_at,
                    current_page=task.current_page,
                    total_pages=task.total_pages,
                    error_message=task.error_message,
                    target_path=task.target_path,
                    created_at=task.created_at,
                    updated_at=task.updated_at,
                    started_at=task.started_at,
                    finished_at=task.finished_at,
                )
            )
        return total, items

    async def status_counts(self) -> dict[str, int]:
        """Aggregate live download counts by status and ingest phase in one query."""
        stmt = select(
            DownloadTask.status,
            DownloadTask.ingest_status,
            func.count().label("cnt"),
        ).group_by(DownloadTask.status, DownloadTask.ingest_status)
        res = await self.session.execute(stmt)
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
        for row_status, ingest_status, cnt in res.all():
            n = int(cnt or 0)
            counts["all"] += n
            if row_status == "pending":
                counts["pending"] += n
            elif row_status == "downloading":
                counts["downloading"] += n
                if ingest_status == "pending":
                    counts["ingesting"] += n
            elif row_status == "success":
                counts["completed"] += n
                counts["success"] += n
            elif row_status == "failed":
                counts["failed"] += n
                if ingest_status == "failed":
                    counts["ingest_failed"] += n
            elif row_status == "cancelled":
                counts["cancelled"] += n
        return counts

    async def cancel(self, task_id: int) -> str | None:
        """Cancel an active task and return its real terminal status.

        Returns ``None`` when the task does not exist. Terminal tasks are left
        untouched and their current status is returned so callers can surface
        it instead of pretending the cancel took effect.
        """
        task = await self.session.get(DownloadTask, task_id)
        if task is None:
            return None
        if task.status in {"pending", "downloading"}:
            task.status = "cancelled"
        return task.status

    async def delete(self, task_id: int) -> bool:
        """Permanently remove a download task (and its attempt log)."""
        task = await self.session.get(DownloadTask, task_id)
        if task is None:
            return False
        await self.session.delete(task)
        return True

    async def delete_success(self) -> int:
        result = await self.session.execute(
            delete(DownloadTask).where(DownloadTask.status == "success")
        )
        return int(result.rowcount or 0)

    async def update_archive_status(
        self,
        gid_or_id: int,
        status: str,
        error: str | None = None,
        *,
        by_task_id: bool = False,
    ) -> bool:
        """Update archive_status and archive_error for a download task."""
        if by_task_id:
            row = await self.session.get(DownloadTask, gid_or_id)
        else:
            row = await self.session.scalar(
                select(DownloadTask)
                .where(DownloadTask.gid == gid_or_id)
                .order_by(DownloadTask.id.desc())
                .limit(1)
            )
        if row is None:
            return False
        row.archive_status = status
        row.archive_error = error
        row.updated_at = datetime.now(UTC)
        await self.session.flush()
        return True

    async def retry_all(self, statuses: list[str] | None = None) -> list[int]:
        """Reset matching download tasks to a healthy state.

        When ``statuses`` is omitted, keeps the legacy default
        ``["pending", "failed", "cancelled"]``. When provided (e.g.
        ``["failed"]``), only tasks in those statuses are touched so user-
        cancelled or pending tasks remain intact.

        A task whose previous failure was an *ingest* failure and whose files
        are still on disk goes back to ``downloading + ingest_status='pending'``
        so only the import is re-run (no re-download). Everything else is
        requeued for a normal download. De-duplicates by gid to respect the
        unique active constraint.
        """
        allowed = {"pending", "failed", "cancelled"}
        target_statuses = (
            ["pending", "failed", "cancelled"]
            if statuses is None
            else [s for s in statuses if s in allowed]
        )
        if not target_statuses:
            return []

        now = datetime.now(UTC)
        # Exclude any gid that already holds an active slot (`downloading`, or
        # also `pending` when `pending` rows are not being updated in place) so
        # flipping a failed/cancelled row back to active never collides with
        # the partial unique index ``idx_download_tasks_active_gid``.
        active_excluded_statuses = (
            ("downloading",) if "pending" in target_statuses else ("downloading", "pending")
        )
        active_subquery = select(DownloadTask.gid).where(
            DownloadTask.status.in_(active_excluded_statuses)
        )
        stmt = (
            select(
                DownloadTask.id,
                DownloadTask.gid,
                DownloadTask.status,
                DownloadTask.ingest_status,
                DownloadTask.target_path,
            )
            .where(
                DownloadTask.status.in_(target_statuses),
                DownloadTask.gid.not_in(active_subquery),
            )
            .order_by(DownloadTask.id.desc())
        )
        res = await self.session.execute(stmt)
        candidates = res.all()
        if not candidates:
            return []

        by_gid: dict[int, list[tuple[int, str, Any, Any]]] = {}
        for row in candidates:
            tid, gid, status = int(row[0]), int(row[1]), str(row[2])
            ingest_status = row[3] if len(row) > 3 else None
            target_path = row[4] if len(row) > 4 else None
            by_gid.setdefault(gid, []).append((tid, status, ingest_status, target_path))

        plain_ids: list[int] = []
        ingest_ids: list[int] = []
        for items in by_gid.values():
            pending_item = next((item for item in items if item[1] == "pending"), None)
            target = pending_item or items[0]
            tid, status, ingest_status, target_path = target
            if (
                status == "failed"
                and ingest_status == "failed"
                and await self._files_present(target_path)
            ):
                ingest_ids.append(tid)
            else:
                plain_ids.append(tid)

        if plain_ids:
            await self.session.execute(
                update(DownloadTask)
                .where(DownloadTask.id.in_(plain_ids))
                .values(
                    status="pending",
                    ingest_status=None,
                    ingest_payload=None,
                    retry_at=None,
                    retry_count=0,
                    max_retries=10,
                    error_message=None,
                    finished_at=None,
                    updated_at=now,
                )
            )
        if ingest_ids:
            await self.session.execute(
                update(DownloadTask)
                .where(DownloadTask.id.in_(ingest_ids))
                .values(
                    status="downloading",
                    ingest_status="pending",
                    retry_at=None,
                    retry_count=0,
                    max_retries=10,
                    error_message=None,
                    finished_at=None,
                    updated_at=now,
                )
            )
        return sorted(plain_ids + ingest_ids)

    @staticmethod
    async def _files_present(target_path: Any) -> bool:
        """Whether a task target still exists (filesystem check off the loop)."""
        if not target_path:
            return False
        try:
            return await asyncio.to_thread(lambda: Path(str(target_path)).exists())
        except (OSError, ValueError):
            return False

    async def can_rerun_ingest(self, task: DownloadTask) -> bool:
        """A failed ingest whose files survived can be retried without re-downloading."""
        if getattr(task, "status", None) != "failed":
            return False
        if getattr(task, "ingest_status", None) != "failed":
            return False
        return await self._files_present(getattr(task, "target_path", None))

    async def reset_for_retry(self, task: DownloadTask) -> str:
        """Move a terminal task back to the queue and return the new status.

        Ingest failures with the downloaded directory still on disk become
        ``downloading + ingest_status='pending'``: the ingest pump picks the row
        up and no network request or GP is spent. Otherwise the task goes back
        to ``pending`` with the ingest state cleared for a normal re-download.
        Shared by the API endpoint, ``/retry-all`` and the Telegram bot.
        """
        now = datetime.now(UTC)
        if await self.can_rerun_ingest(task):
            task.status = "downloading"
            task.ingest_status = "pending"
            new_status = "downloading"
        else:
            task.status = "pending"
            task.ingest_status = None
            task.ingest_payload = None
            new_status = "pending"
        task.retry_count = 0
        task.retry_at = None
        task.error_message = None
        task.finished_at = None
        task.max_retries = 10
        task.updated_at = now
        return new_status




