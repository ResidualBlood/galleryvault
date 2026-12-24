"""Safe local gallery and file deletion service."""

from __future__ import annotations

import asyncio
import logging
import shutil
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from ..config import get_settings
from ..logging import log_extra
from ..observability import measure_duration
from ..scanners.ehviewer import IMAGE_EXTENSIONS
from .duplicate_groups import remove_group_copies
from .storage_usage import safe_stat_size, storage_tracker

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

    from ..db.models import Gallery

logger = logging.getLogger(__name__)

# docs/specs/dedup-series.md §13.4
DEDUP_DELETE_LOCK_TIMEOUT_S = 30
DEDUP_DELETE_LOCK_POLL_S = 0.25
_LOCK_KEY = 0x6776_6465_6C65_7465
# The holder sits idle while whole archives are verified.
_LOCK_SERVER_SETTINGS = {"idle_session_timeout": "0"}


class LocalDeleteBusy(Exception):
    """Another deletion held the lock for longer than the wait allows."""


class LocalDeleteLockLost(Exception):
    """The lock is no longer held, so nothing more may be deleted under it."""


class DeleteLock:
    """One held instance of the delete lock, living on its own connection."""

    def __init__(self, connection: AsyncConnection) -> None:
        self._connection = connection
        self._loop = asyncio.get_running_loop()
        self.released = False
        self.lost = False

    async def ensure_held(self) -> None:
        """Ask the server whether this connection still owns the lock."""
        if self.released or self.lost:
            raise LocalDeleteLockLost
        try:
            held = await self._connection.scalar(
                text(
                    "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND granted "
                    "AND pid = pg_backend_pid() AND objsubid = 1 "
                    "AND classid::bigint = :high AND objid::bigint = :low"
                ),
                {"high": _LOCK_KEY >> 32, "low": _LOCK_KEY & 0xFFFFFFFF},
            )
        except Exception as exc:
            self.lost = True
            raise LocalDeleteLockLost from exc
        if not held:
            self.lost = True
            raise LocalDeleteLockLost

    def ensure_held_from_thread(self) -> None:
        asyncio.run_coroutine_threadsafe(self.ensure_held(), self._loop).result()

    async def _release(self) -> None:
        self.released = True
        try:
            await self._connection.execute(
                text("SELECT pg_advisory_unlock(:key)"), {"key": _LOCK_KEY}
            )
        except Exception as exc:  # noqa: BLE001 - closing the session frees it anyway
            logger.warning("delete lock unlock failed", extra=log_extra(error=str(exc)))


# Keyed by the owning task: a child task copies the context but holds nothing.
_held: ContextVar[tuple[asyncio.Task[Any] | None, DeleteLock] | None] = ContextVar(
    "gv_local_delete_lock", default=None
)


def _lock_engine() -> AsyncEngine:
    from ..app.state import app_state

    url = app_state.engine.url if app_state.engine is not None else get_settings().database_url
    return create_async_engine(
        url,
        poolclass=NullPool,
        isolation_level="AUTOCOMMIT",
        connect_args={"server_settings": dict(_LOCK_SERVER_SETTINGS)},
    )


@asynccontextmanager
async def local_delete_lock(
    *, timeout: float = DEDUP_DELETE_LOCK_TIMEOUT_S
) -> AsyncIterator[DeleteLock]:
    """Serialize local deletions across the process and its database (§13.4).

    Re-entrant within one task.  Raises :class:`LocalDeleteBusy` after ``timeout``.
    """
    task = asyncio.current_task()
    holder = _held.get()
    if holder is not None and holder[0] is task and not holder[1].released:
        yield holder[1]
        return

    engine = _lock_engine()
    try:
        async with engine.connect() as connection:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + timeout
            while not await connection.scalar(
                text("SELECT pg_try_advisory_lock(:key)"), {"key": _LOCK_KEY}
            ):
                if loop.time() >= deadline:
                    raise LocalDeleteBusy
                await asyncio.sleep(DEDUP_DELETE_LOCK_POLL_S)
            lock = DeleteLock(connection)
            token = _held.set((task, lock))
            try:
                yield lock
            finally:
                _held.reset(token)
                await lock._release()
    finally:
        await engine.dispose()


def in_scan_roots(path: Path, roots: list[str]) -> bool:
    """True when ``path`` (resolved) sits strictly under one of the configured scan roots.

    A configured root itself is never a valid deletion target: ``is_relative_to``
    returns True for equal paths, so a single bad ``storage_path`` pointing at a
    root would otherwise wipe the whole library.  The filesystem root is refused
    for the same reason.
    """
    try:
        resolved = path.resolve()
    except (ValueError, TypeError, OSError):
        return False
    if resolved == Path(resolved.anchor):
        return False
    for root in roots:
        try:
            root_resolved = Path(root).resolve()
        except (ValueError, TypeError, OSError):
            continue
        if resolved == root_resolved:
            continue
        if resolved.is_relative_to(root_resolved):
            return True
    return False


def _is_in_download_root(path: Path) -> bool:
    try:
        resolved = path.resolve()
    except (ValueError, TypeError, OSError):
        return False

    # 1. 首选通过 get_settings().download_root 判定
    try:
        from ..config import get_settings

        settings = get_settings()
        dl_root_raw = getattr(settings, "download_root", None)
        if dl_root_raw:
            dl_root = Path(dl_root_raw).resolve()
            if resolved.is_relative_to(dl_root):
                return True
    except (AttributeError, ValueError, TypeError, OSError):
        pass

    # 2. 优雅动态兜底回退：安全尝试检查 app_state.downloader.root
    # 兼容测试用例注入与动态配置场景，绝不反向硬依赖抛错
    try:
        from ..app.state import app_state

        downloader = getattr(app_state, "downloader", None)
        if downloader is not None:
            downloader_root = getattr(downloader, "root", None)
            if downloader_root:
                dl_root = Path(downloader_root).resolve()
                if resolved.is_relative_to(dl_root):
                    return True
    except (ImportError, AttributeError, ValueError, TypeError, OSError):
        pass

    return False


def delete_local_copy(path: Path, roots: list[str] | None = None) -> bool:
    """Delete one on-disk copy (directory or single file) with scan root boundary check."""
    scan_roots = roots if roots is not None else _scan_roots_default()
    if not in_scan_roots(path, scan_roots):
        logger.error(
            "SECURITY_ALERT: refusal to delete file outside configured scan roots",
            extra={"path": str(path)},
        )
        return False
    in_dl = _is_in_download_root(path)
    size_to_subtract = safe_stat_size(path) if in_dl else 0
    try:
        with measure_duration("gv_disk_io_duration_seconds", {"op": "delete_copy"}):
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink(missing_ok=True)
        if size_to_subtract > 0:
            storage_tracker.record_download_delta(-size_to_subtract)
        return True
    except OSError:
        logger.warning("gallery file removal failed", extra={"path": str(path)})
        return False


def prune_merged_stale_pages(path: Path, new_files: tuple[str, ...] = ()) -> int:
    """Prune superseded images when an original quality download merges in-place."""
    if not path.is_dir():
        return 0

    fresh = set(new_files)
    by_stem: dict[str, list[Path]] = {}
    for item in path.iterdir():
        if (
            item.is_file()
            and not item.name.startswith(".")
            and item.suffix.casefold() in IMAGE_EXTENSIONS
        ):
            by_stem.setdefault(item.stem, []).append(item)
    removed = 0
    for siblings in by_stem.values():
        if not any(sib.name in fresh for sib in siblings):
            continue
        for stale in siblings:
            if stale.name in fresh:
                continue
            in_dl = _is_in_download_root(stale)
            stale_sz = safe_stat_size(stale) if in_dl else 0
            try:
                if stale.is_dir():
                    shutil.rmtree(stale)
                else:
                    stale.unlink()
                if stale_sz > 0:
                    storage_tracker.record_download_delta(-stale_sz)
                removed += 1
            except OSError:
                pass
    if removed:
        logger.info(
            "pruned stale pages after in-place original upgrade",
            extra=log_extra(path=str(path), removed=removed),
        )
    return removed


_COLLAPSE_ORIGINAL_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".avif"}


def collapse_same_stem_pages(path: Path) -> int:
    """Collapse same-stem image variants in a gallery directory.

    Keeps the first non-empty original format (.jpg/.jpeg/.png/.gif/.avif), or
    the largest file if no original format is valid, unlinking any duplicates.
    """
    if not path.is_dir():
        return 0

    by_stem: dict[str, list[Path]] = {}
    for item in path.iterdir():
        if (
            item.is_file()
            and not item.name.startswith(".")
            and item.suffix.casefold() in IMAGE_EXTENSIONS
        ):
            by_stem.setdefault(item.stem, []).append(item)

    removed = 0
    for siblings in by_stem.values():
        if len(siblings) < 2:
            continue
        sorted_sibs = sorted(siblings, key=lambda p: p.name)
        keeper: Path | None = None
        for sib in sorted_sibs:
            try:
                if sib.suffix.casefold() in _COLLAPSE_ORIGINAL_SUFFIXES and sib.stat().st_size > 0:
                    keeper = sib
                    break
            except OSError:
                continue

        if keeper is None:
            def _file_size(p: Path) -> int:
                try:
                    return p.stat().st_size
                except OSError:
                    return -1

            keeper = max(sorted_sibs, key=_file_size)

        for stale in sorted_sibs:
            if stale == keeper:
                continue
            in_dl = _is_in_download_root(stale)
            stale_sz = safe_stat_size(stale) if in_dl else 0
            try:
                stale.unlink()
                if stale_sz > 0:
                    storage_tracker.record_download_delta(-stale_sz)
                removed += 1
            except OSError:
                pass

    if removed:
        logger.info(
            "collapsed same-stem duplicate pages",
            extra=log_extra(path=str(path), removed=removed),
        )
    return removed


def _scan_roots_default() -> list[str]:
    """Roots where a deletion target is allowed to live.

    Besides the library and download roots, archive/cold-storage roots are valid
    deletion targets: a gallery archived into cold storage must still be
    removable.  They are resolved through ``cold_archive.resolve_archive_roots``
    so deletion shares the archive writer's notion of configured archive roots
    (``archive_roots``, falling back to ``cold_storage_root``).
    """
    from ..app.dependencies import get_scan_roots

    roots = list(get_scan_roots())

    from .cold_archive import resolve_archive_roots

    for root in resolve_archive_roots():
        value = str(root)
        if value not in roots:
            roots.append(value)
    return roots


async def delete_galleries_local(
    gallery_ids: list[int] | list[Gallery] | AsyncSession,
    galleries: list[Gallery] | list[int] | None = None,
    *,
    session: AsyncSession | None = None,
    session_factory: Callable[[], Any] | None = None,
    scan_roots: list[str] | None = None,
    delete_files: bool,
    delete_all_copies: bool,
    delete_fn: Callable[[Path], bool] | None = None,
    trash: bool | None = None,
) -> list[dict]:
    """Delete galleries (DB rows + optional on-disk copies) with safety boundary checks.

    Phase 1: Query metadata and targets in a short read session with security pre-check.
    Phase 2: Persist DB status (trash/delete) in a write transaction first.
    Phase 3: Perform disk I/O outside of the DB write transaction; log failures.
    Phase 4: Finalize multi-copy staged items if any copy failed disk deletion.
    """
    async with local_delete_lock() as lock:
        return await _delete_galleries_locked(
            lock,
            gallery_ids,
            galleries,
            session=session,
            session_factory=session_factory,
            scan_roots=scan_roots,
            delete_files=delete_files,
            delete_all_copies=delete_all_copies,
            delete_fn=delete_fn,
            trash=trash,
        )


async def _delete_galleries_locked(
    lock: DeleteLock,
    gallery_ids: list[int] | list[Gallery] | AsyncSession,
    galleries: list[Gallery] | list[int] | None,
    *,
    session: AsyncSession | None,
    session_factory: Callable[[], Any] | None,
    scan_roots: list[str] | None,
    delete_files: bool,
    delete_all_copies: bool,
    delete_fn: Callable[[Path], bool] | None,
    trash: bool | None,
) -> list[dict]:
    from datetime import UTC, datetime

    from sqlalchemy import select

    from ..db.models import Gallery
    from ..db.repositories.base import path_hash
    from ..db.repositories.galleries_ingest import sync_storage_tier
    from ..db.repository import GalleryRepository, _chunked

    provided_session: AsyncSession | None = None
    if galleries is not None and not isinstance(gallery_ids, (list, tuple, set)):
        provided_session = gallery_ids  # type: ignore[assignment]
        raw_items = galleries
    elif isinstance(gallery_ids, (list, tuple, set)):
        provided_session = session
        raw_items = gallery_ids
    else:
        provided_session = gallery_ids  # type: ignore[assignment]
        raw_items = galleries or []

    raw_ids = [item.id if hasattr(item, "id") else int(item) for item in raw_items]
    ids = list(dict.fromkeys(raw_ids))
    if not ids:
        return []

    if session_factory is not None:
        get_cm = session_factory
    elif provided_session is not None:
        @asynccontextmanager
        async def _provided_cm():
            yield provided_session

        get_cm = _provided_cm
    else:
        from ..app.state import app_state

        get_cm = app_state.session_factory
        if get_cm is None:
            raise RuntimeError("Database session factory is not configured")

    deleter_fn = delete_local_copy
    scan_roots_list = scan_roots if scan_roots is not None else _scan_roots_default()

    def _deleter(p: Path) -> bool:
        if delete_fn is not None:
            return delete_fn(p)
        try:
            return deleter_fn(p, scan_roots)
        except TypeError:
            return deleter_fn(p)

    # Phase 1: Query metadata and duplicate targets in a short read session
    items_meta: list[dict[str, Any]] = []
    galleries_map: dict[int, Gallery] = {}
    async with get_cm() as sess:
        repo = GalleryRepository(sess)
        for chunk in _chunked(ids):
            stmt = select(Gallery).where(Gallery.id.in_(chunk))
            rows = (await sess.scalars(stmt)).all()
            for g in rows:
                galleries_map[g.id] = g

        for item in raw_items:
            if hasattr(item, "id") and item.id not in galleries_map:
                galleries_map[item.id] = item

        for gid_val in ids:
            gallery = galleries_map.get(gid_val)
            if gallery is None:
                continue
            gid = gallery.gid
            targets = [Path(gallery.storage_path)] if gallery.storage_path else []
            if delete_all_copies and gid is not None:
                copies = await repo.duplicate_copies_for_gid(gid)
                for copy in copies:
                    p = Path(str(copy.get("path") or ""))
                    if p not in targets:
                        targets.append(p)

            blocked_paths: list[str] = []
            if delete_files:
                for t in targets:
                    if not in_scan_roots(t, scan_roots_list):
                        logger.error(
                            "SECURITY_ALERT: refusal to delete file outside configured scan roots",
                            extra={"path": str(t)},
                        )
                        blocked_paths.append(str(t))

            items_meta.append({
                "gallery_id": gallery.id,
                "gid": gid,
                "storage_path": gallery.storage_path,
                "targets": targets,
                "blocked_paths": blocked_paths,
            })

    if not items_meta:
        return []

    # Phase 2: Persist DB status (trash/delete) in a write transaction first
    auto_trash = trash
    async with get_cm() as sess:
        begin_ctx = sess.begin() if hasattr(sess, "begin") and callable(sess.begin) else None
        if begin_ctx is not None and hasattr(begin_ctx, "__aenter__"):
            cm_begin = begin_ctx
        else:
            @asynccontextmanager
            async def _noop_begin():
                yield sess

            cm_begin = _noop_begin()

        async with cm_begin:
            repo = GalleryRepository(sess)
            for item in items_meta:
                gallery_id = item["gallery_id"]
                gid = item["gid"]
                targets = item["targets"]
                blocked_paths = item.get("blocked_paths") or []

                gallery = await sess.get(Gallery, gallery_id)
                if gallery is None and galleries_map.get(gallery_id) is not None:
                    gallery = galleries_map[gallery_id]

                should_trash = auto_trash
                if should_trash is None:
                    should_trash = not delete_files

                if blocked_paths:
                    item["db_removed"] = False
                    item["trashed"] = False
                    item["staged"] = False
                elif should_trash:
                    if gallery is not None:
                        gallery.trashed = True
                        gallery.trashed_at = datetime.now(UTC)
                        gallery.updated_at = datetime.now(UTC)
                    item["db_removed"] = False
                    item["trashed"] = True
                    item["staged"] = False
                else:
                    if delete_files:
                        if gallery is not None:
                            gallery.trashed = True
                            gallery.trashed_at = datetime.now(UTC)
                            gallery.updated_at = datetime.now(UTC)
                        item["db_removed"] = False
                        item["trashed"] = True
                        item["staged"] = True
                    else:
                        if gallery is not None:
                            await sess.delete(gallery)
                        if delete_all_copies and gid is not None:
                            await repo.delete_duplicate(gid)
                        item["db_removed"] = True
                        item["trashed"] = False
                        item["staged"] = False
                        # Hard delete without file removal (purge with
                        # delete_files=false): the on-disk copies are kept but no
                        # longer tracked by any row, so report them instead of
                        # dropping the paths silently.
                        if targets:
                            orphan_paths = [str(t) for t in targets]
                            item["orphan_paths"] = orphan_paths
                            logger.warning(
                                "gallery rows purged without deleting files; copies are now orphaned",
                                extra=log_extra(
                                    gallery_id=gallery_id, orphan_paths=orphan_paths
                                ),
                            )
            await sess.flush()

    # Phase 3: Perform disk I/O outside of the write transaction
    for item in items_meta:
        targets = item["targets"]
        deleted_paths: list[str] = []
        failed_paths: list[str] = list(item.get("blocked_paths") or [])

        if delete_files:
            if item.get("blocked_paths"):
                item["deleted_paths"] = deleted_paths
                item["failed_paths"] = failed_paths
                continue

            for target in targets:
                if str(target) in failed_paths:
                    continue
                try:
                    await lock.ensure_held()
                except LocalDeleteLockLost:
                    logger.error(
                        "delete lock lost; file kept", extra=log_extra(path=str(target))
                    )
                    failed_paths.append(str(target))
                    continue
                try:
                    if _deleter(target):
                        deleted_paths.append(str(target))
                    else:
                        failed_paths.append(str(target))
                        logger.warning("gallery file removal failed", extra={"path": str(target)})
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "gallery file removal failed with exception",
                        extra={"path": str(target), "error": str(exc)},
                    )
                    failed_paths.append(str(target))

        item["deleted_paths"] = deleted_paths
        item["failed_paths"] = failed_paths

    # Phase 4: Finalize multi-copy staged items if any copy failed disk deletion
    staged_items = [it for it in items_meta if it.get("staged")]
    if staged_items:
        async with get_cm() as sess:
            begin_ctx = sess.begin() if hasattr(sess, "begin") and callable(sess.begin) else None
            if begin_ctx is not None and hasattr(begin_ctx, "__aenter__"):
                cm_begin = begin_ctx
            else:
                @asynccontextmanager
                async def _noop_begin():
                    yield sess

                cm_begin = _noop_begin()

            async with cm_begin:
                repo = GalleryRepository(sess)
                for item in staged_items:
                    gallery_id = item["gallery_id"]
                    gid = item["gid"]
                    storage_path = item["storage_path"]
                    targets = item["targets"]
                    deleted_paths = item["deleted_paths"]
                    failed_paths = item["failed_paths"]

                    gallery = await sess.get(Gallery, gallery_id)
                    if gallery is None and galleries_map.get(gallery_id) is not None:
                        gallery = galleries_map[gallery_id]

                    if not failed_paths:
                        if gallery is not None:
                            await sess.delete(gallery)
                        if delete_all_copies and gid is not None:
                            await repo.delete_duplicate(gid)
                        item["db_removed"] = True
                        item["trashed"] = False
                    else:
                        item["db_removed"] = False
                        item["trashed"] = True
                        if delete_all_copies and deleted_paths and gid is not None:
                            # T5.3: the multi-copy group lives in
                            # ``duplicate_groups``; dropping the deleted copies
                            # from its payload keeps the cleanup page honest.
                            await remove_group_copies(
                                sess, "same_gid", str(gid), deleted_paths
                            )

                        if storage_path and gallery is not None:
                            gallery_resolved = Path(storage_path).resolve()
                            deleted_resolved = {Path(p).resolve() for p in deleted_paths}
                            if gallery_resolved in deleted_resolved:
                                failed_resolved = [Path(p).resolve() for p in failed_paths]
                                surviving = [p for p in targets if p.resolve() in failed_resolved]
                                if not surviving and failed_paths:
                                    surviving = [Path(failed_paths[0])]
                                if surviving:
                                    new_path = surviving[0]
                                    gallery.storage_path = str(new_path)
                                    gallery.path_hash = path_hash(new_path)
                                    # The surviving copy defines the tier again:
                                    # a recovered pointer may leave the cold root.
                                    sync_storage_tier(gallery, new_path)
                                    gallery.trashed = False
                                    gallery.trashed_at = None
                                    gallery.updated_at = datetime.now(UTC)
                                    item["trashed"] = False
                await sess.flush()

    return [
        {
            "gallery_id": item["gallery_id"],
            "gid": item["gid"],
            "db_removed": item["db_removed"],
            "trashed": item["trashed"],
            "deleted_paths": item["deleted_paths"],
            "failed_paths": item["failed_paths"],
            "orphan_paths": item.get("orphan_paths") or [],
        }
        for item in items_meta
    ]


async def remove_superseded_copy(
    result: Any,
    old_path: Any,
    old_pages: int,
    *,
    scan_roots: list[str] | None = None,
) -> None:
    """Delete a previous physical copy of the same gid after a successful download."""
    import asyncio

    if hasattr(old_path, "storage_path"):
        target_path = Path(str(old_path.storage_path or ""))
    else:
        target_path = Path(str(old_path))

    new_path = Path(result.path)
    try:
        if target_path.resolve() == new_path.resolve():
            return
        if not target_path.exists():
            return
        if scan_roots is not None and not in_scan_roots(target_path, scan_roots):
            logger.error(
                "SECURITY_ALERT: refusal to remove superseded copy outside configured scan roots",
                extra=log_extra(gid=result.gid, path=str(target_path)),
            )
            return
        if (result.pages or 0) != old_pages:
            logger.warning(
                "page count mismatch; keeping old copy",
                extra=log_extra(gid=result.gid, old=old_pages, new=result.pages),
            )
            return
        in_dl = _is_in_download_root(target_path)
        sz = safe_stat_size(target_path) if in_dl else 0
        if target_path.is_dir():
            await asyncio.to_thread(shutil.rmtree, target_path)
        else:
            target_path.unlink()
        if sz > 0:
            storage_tracker.record_download_delta(-sz)
        logger.info(
            "removed superseded copy",
            extra=log_extra(gid=result.gid, path=str(target_path)),
        )
    except OSError as exc:
        logger.warning(
            "failed to remove superseded copy",
            extra=log_extra(gid=result.gid, path=str(target_path), error=str(exc)),
        )
