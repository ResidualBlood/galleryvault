"""Delete duplicates the user chose, judged by the files as they are now.

docs/specs/dedup-series.md §13.  Nothing stored about relations, fingerprints or what
the page showed is consulted: a request only says which gallery goes and which stays.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from sqlalchemy import select, update

from ...app.state import app_state
from ...config import get_settings
from ...db.models import Gallery
from ...db.repositories import dedup_transfer
from ...db.repository import FavoritesRepository, GalleryRepository
from ...db.session import release_session
from ...logging import log_extra
from ..deletion import (
    DeleteLock,
    LocalDeleteLockLost,
    _scan_roots_default,
    delete_galleries_local,
    delete_local_copy,
    local_delete_lock,
)
from ..favorites_mutations import MutationDeps, remove_favorites
from .copies import (
    CopyReading,
    missing_pages,
    read_copy,
    shares_files,
    unaccounted_files,
    unsupported,
)

logger = logging.getLogger(__name__)

MAX_ITEMS = 20
MAX_NAMED_FILES = 5


class InvalidDeleteRequest(ValueError):
    """The request is refused as a whole; nothing was looked at or deleted."""


@dataclass(frozen=True)
class DeleteResult:
    gid: int
    keeper_gid: int
    status: str  # deleted / rejected / failed
    reason: str | None = None
    detail: dict[str, object] | None = None


@dataclass(frozen=True)
class _Local:
    id: int
    path: Path
    storage_type: str


def _check_items(items: Sequence[tuple[int, int]]) -> None:
    if not 1 <= len(items) <= MAX_ITEMS:
        raise InvalidDeleteRequest(f"between 1 and {MAX_ITEMS} items are required")
    doomed = [gid for gid, _ in items]
    if len(set(doomed)) != len(doomed):
        raise InvalidDeleteRequest("a gallery is listed for deletion twice")
    # Covers gid == keeper_gid, mutual pairs and chains (§13.3).
    if set(doomed) & {keeper for _, keeper in items}:
        raise InvalidDeleteRequest("a gallery cannot be both deleted and kept")


async def delete_redundant(
    session_factory: Callable[[], Any],
    items: Sequence[tuple[int, int]],
    *,
    remove_favorite: bool,
) -> list[DeleteResult]:
    """Review and delete ``(gid, keeper_gid)`` pairs one by one under the delete lock.

    Raises :class:`InvalidDeleteRequest` or ``LocalDeleteBusy`` with nothing touched.
    """
    _check_items(items)
    keepers: dict[_Local, CopyReading | None] = {}
    results: list[DeleteResult] = []
    async with local_delete_lock() as lock:
        for gid, keeper_gid in items:
            done: dict[str, object] = {}  # steps that cannot be taken back
            try:
                status, reason, detail = await _delete_one(
                    lock, session_factory, gid, keeper_gid, keepers, remove_favorite, done
                )
            except LocalDeleteLockLost:
                status, reason, detail = "failed", "lock_lost", None
            except Exception:  # one broken item must not hide what was already deleted
                logger.exception("duplicate deletion failed", extra=log_extra(gid=gid))
                status, reason, detail = "failed", "delete_failed", None
            if status == "failed" and done:
                detail = {**done, **(detail or {})}
            results.append(DeleteResult(gid, keeper_gid, status, reason, detail))
    return results


async def _local_gallery(session_factory: Callable[[], Any], gid: int) -> _Local | None:
    async with session_factory() as session:
        row = await session.scalar(
            select(Gallery).where(
                Gallery.gid == gid,
                Gallery.expunged.is_(False),
                Gallery.trashed.is_(False),
            )
        )
    if row is None or not row.storage_path or not Path(row.storage_path).exists():
        return None
    return _Local(row.id, Path(row.storage_path), row.storage_type)


def _confirmed_gone(path: Path) -> bool:
    """Is there really nothing at ``path``?  An unmounted disk also says "not found".

    So only a directory under a scan root that still has content can vouch for it.
    An offline disk whose mount point still holds files passes too: accepted, since no
    file is lost and the copy is only ingested again once the disk is back (§13.1).
    """
    try:
        os.lstat(path)
        return False
    except FileNotFoundError:
        pass
    except OSError:
        return False
    for parent in path.parents:
        try:
            with os.scandir(parent) as entries:
                populated = next(entries, None) is not None
        except FileNotFoundError:
            continue
        except OSError:
            return False
        roots = [Path(root).resolve() for root in _scan_roots_default()]
        return populated and any(parent.resolve().is_relative_to(root) for root in roots)
    return False


async def _has_other_copies(
    session_factory: Callable[[], Any], gid: int, main: Path
) -> bool:
    async with session_factory() as session:
        copies = await GalleryRepository(session).duplicate_copies_for_gid(gid)
    others = (Path(str(copy.get("path") or "")) for copy in copies)
    return any(
        path.resolve() != main.resolve() and not _confirmed_gone(path) for path in others
    )


async def _delete_one(
    lock: DeleteLock,
    session_factory: Callable[[], Any],
    gid: int,
    keeper_gid: int,
    keepers: dict[_Local, CopyReading | None],
    remove_favorite: bool,
    done: dict[str, object],
) -> tuple[str, str | None, dict[str, object] | None]:
    await lock.ensure_held()
    doomed = await _local_gallery(session_factory, gid)
    if doomed is None:
        return "rejected", "gallery_missing", None
    keeper = await _local_gallery(session_factory, keeper_gid)
    if keeper is None:
        return "rejected", "keeper_missing", None
    if await _has_other_copies(session_factory, gid, doomed.path):
        return "rejected", "has_copies", None
    for local, reason in ((keeper, "keeper_unreadable"), (doomed, "gallery_unreadable")):
        if message := await asyncio.to_thread(unsupported, local.path, local.storage_type):
            return "rejected", reason, {"message": message}

    if keeper not in keepers:
        keepers[keeper] = await asyncio.to_thread(
            read_copy, keeper.path, keeper.storage_type, keeper=True
        )
    kept = keepers[keeper]
    if kept is None:
        return "rejected", "keeper_unreadable", None
    gone = await asyncio.to_thread(read_copy, doomed.path, doomed.storage_type, keeper=False)
    if gone is None:
        return "rejected", "gallery_unreadable", None
    if await asyncio.to_thread(shares_files, keeper.path, doomed.path):
        return "rejected", "same_file", None
    if missing := missing_pages(kept, gone):
        return "rejected", "not_contained", {"missing_pages": missing}
    if extra := unaccounted_files(kept, gone):
        return "rejected", "extra_files", {"files": list(extra[:MAX_NAMED_FILES])}

    async def stale() -> str | None:
        """The review can take minutes: is everything still what was reviewed?"""
        if await _local_gallery(session_factory, keeper_gid) != keeper:
            return "keeper_missing"
        if await _local_gallery(session_factory, gid) != doomed:
            return "gallery_missing"
        if await _has_other_copies(session_factory, gid, doomed.path):
            return "has_copies"
        if not await asyncio.to_thread(kept.unchanged):
            return "keeper_unreadable"
        if not await asyncio.to_thread(gone.unchanged):
            return "gallery_unreadable"
        return None

    if reason := await stale():
        return "rejected", reason, None
    # The review ran unguarded for minutes; the cloud is changed only while still holding.
    await lock.ensure_held()
    if remove_favorite:
        cloud_failure = await _remove_from_cloud(session_factory, gid)
        if cloud_failure != "cloud_failed":
            done.update(cloud_removed=True, favorite_synced=cloud_failure is None)
        if cloud_failure:
            return "failed", cloud_failure, None
    try:
        async with session_factory() as session, session.begin():
            await dedup_transfer.transfer_to_keeper(
                session,
                redundant_id=doomed.id,
                keeper_id=keeper.id,
                # Page numbers only carry over when the order is the same too.
                same_bytes=gone.pages == kept.pages,
                page_count=len(kept.pages),
            )
    except Exception:  # whatever it was, the doomed copy stays
        logger.exception("user data transfer failed", extra=log_extra(gid=gid))
        return "failed", "transfer_failed", None

    # Last look before the step that cannot be undone.
    if reason := await stale():
        logger.warning(
            "duplicate deletion stopped: files changed after the review",
            extra=log_extra(gid=gid, keeper_gid=keeper_gid, reason=reason),
        )
        return "failed", "delete_failed", None
    refused = False

    def delete_reviewed(path: Path) -> bool:
        nonlocal refused
        if path != doomed.path or not (kept.unchanged() and gone.unchanged()):
            refused = True
            logger.warning(
                "duplicate kept: path or files changed after the review",
                extra=log_extra(gid=gid, path=str(path)),
            )
            return False
        return delete_local_copy(path)

    outcomes: list[dict] = []
    try:
        outcomes = await delete_galleries_local(
            [doomed.id],
            session_factory=session_factory,
            delete_files=True,
            delete_all_copies=False,
            delete_fn=delete_reviewed,
        )
    except Exception:  # what is left on disk decides what happens next
        logger.exception("duplicate file removal failed", extra=log_extra(gid=gid))
    if outcomes and outcomes[0]["db_removed"] and not outcomes[0]["failed_paths"]:
        return "deleted", None, None
    detail = await _after_failed_delete(session_factory, doomed, gone, refused=refused)
    detail["failed_paths"] = outcomes[0]["failed_paths"] if outcomes else [str(doomed.path)]
    return "failed", "lock_lost" if lock.lost else "delete_failed", detail


async def _after_failed_delete(
    session_factory: Callable[[], Any], doomed: _Local, gone: CopyReading, *, refused: bool
) -> dict[str, object]:
    """What a failed removal left behind; an untouched gallery goes back to how it was.

    The ordinary delete leaves it in the recycle bin, where a retry would not find it.
    """
    if refused or await asyncio.to_thread(gone.unchanged):
        async with session_factory() as session, session.begin():
            await session.execute(
                update(Gallery)
                .where(Gallery.id == doomed.id)
                .values(trashed=False, trashed_at=None)
            )
        return {"files": "kept"}
    if doomed.path.is_dir():
        left = sorted(
            item.relative_to(doomed.path).as_posix()
            for item in doomed.path.rglob("*")
            if not item.is_dir()
        )
    else:
        left = [doomed.path.name] if doomed.path.exists() else []
    if not left:
        return {"files": "gone"}
    return {"files": "partial", "remaining": left[:MAX_NAMED_FILES], "remaining_count": len(left)}


async def _remove_from_cloud(session_factory: Callable[[], Any], gid: int) -> str | None:
    """The ordinary favorites removal; ``None``, or the step that failed."""
    from ...app.dependencies import get_eh_client_manager

    body = SimpleNamespace(gids=[gid], delete_local=False, delete_files=False)
    deps = MutationDeps(
        favorites_repo=FavoritesRepository,
        gallery_repo=GalleryRepository,
        delete_local=delete_galleries_local,
        release_session=release_session,
        logger=logger,
    )
    try:
        async with session_factory() as session:
            result = await remove_favorites(
                body,
                session=session,
                eh_client_mgr=get_eh_client_manager(),
                settings=app_state.settings or get_settings(),
                deps=deps,
            )
    except Exception as exc:  # either way nothing is deleted
        logger.exception("favorite removal failed", extra=log_extra(gid=gid))
        confirmed = gid in getattr(exc, "cloud_removed", ())
        return "favorite_sync_failed" if confirmed else "cloud_failed"
    return None if result["cloud_ok"] else "cloud_failed"
