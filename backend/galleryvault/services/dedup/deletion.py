"""Delete duplicates the user chose, judged by the files as they are now.

docs/specs/dedup-series.md §13.  Nothing stored about relations, fingerprints or what
the page showed is consulted: a request only says which gallery goes and which stays.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from gallery_dedup import contains
from sqlalchemy import select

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
    delete_galleries_local,
    local_delete_lock,
)
from ..favorites_mutations import MutationDeps, remove_favorites
from .copies import CopyReading, missing_from, read_copy, shares_files
from .fingerprints import ARCHIVE_TYPES, FOLDER_TYPES

logger = logging.getLogger(__name__)

MAX_ITEMS = 20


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
            try:
                status, reason, detail = await _delete_one(
                    lock, session_factory, gid, keeper_gid, keepers, remove_favorite
                )
            except LocalDeleteLockLost:
                status, reason, detail = "failed", "lock_lost", None
            except Exception:  # one broken item must not hide what was already deleted
                logger.exception("duplicate deletion failed", extra=log_extra(gid=gid))
                status, reason, detail = "failed", "delete_failed", None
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


async def _has_other_copies(
    session_factory: Callable[[], Any], gid: int, main: Path
) -> bool:
    async with session_factory() as session:
        copies = await GalleryRepository(session).duplicate_copies_for_gid(gid)
    return any(
        Path(str(copy.get("path") or "")).resolve() != main.resolve() for copy in copies
    )


async def _delete_one(
    lock: DeleteLock,
    session_factory: Callable[[], Any],
    gid: int,
    keeper_gid: int,
    keepers: dict[_Local, CopyReading | None],
    remove_favorite: bool,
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
    readable = ARCHIVE_TYPES | FOLDER_TYPES
    if doomed.storage_type not in readable or keeper.storage_type not in readable:
        return "rejected", "no_checksums", None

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
    if missing := missing_from(kept, gone):
        return "rejected", "not_contained", {"missing_pages": missing}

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
    if remove_favorite and not await _remove_from_cloud(session_factory, gid):
        return "failed", "cloud_failed", None
    try:
        async with session_factory() as session, session.begin():
            await dedup_transfer.transfer_to_keeper(
                session,
                redundant_id=doomed.id,
                keeper_id=keeper.id,
                same_bytes=contains(gone.pages, kept.pages),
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
    await lock.ensure_held()
    outcomes = await delete_galleries_local(
        [doomed.id],
        session_factory=session_factory,
        delete_files=True,
        delete_all_copies=False,
    )
    if outcomes and outcomes[0]["db_removed"] and not outcomes[0]["failed_paths"]:
        return "deleted", None, None
    if lock.lost:
        return "failed", "lock_lost", None
    failed_paths = outcomes[0]["failed_paths"] if outcomes else []
    return "failed", "delete_failed", {"failed_paths": failed_paths}


async def _remove_from_cloud(session_factory: Callable[[], Any], gid: int) -> bool:
    """The ordinary favorites removal, so only a confirmed one counts."""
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
    except Exception:  # not confirmed means nothing local changes
        logger.exception("cloud favorite removal failed", extra=log_extra(gid=gid))
        return False
    return bool(result["cloud_ok"])
