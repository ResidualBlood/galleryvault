"""The check run before switching to the content engine (docs/specs/dedup-series.md §7.2).

Reads the files of every deletable pair again and checks that no dismissal was
lost.  It changes no relation and no file.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

from gallery_dedup import (
    ALGO_VERSION,
    DELETABLE,
    DENSE_COMPLETE,
    DENSE_MAX_PAGES,
    REVIEW,
    VERSION,
    contains,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ...db.repositories.dedup_decisions import (
    count_missing_dismissed_pairs,
    import_dismissed_groups,
)
from ...db.repositories.dedup_fingerprints import DedupFingerprintRepository
from ...db.repositories.dedup_links import DedupLinkRepository
from ...db.repositories.task_runs import TaskRunRepository
from ...logging import log_extra
from ...redaction import mask_sensitive
from .fingerprints import FOLDER_TYPES, read_page_keys
from .views import load_groups, load_links

logger = logging.getLogger(__name__)

TASK_NAME = "dedup-verify"
DEDUP_SWITCH_MAX_ERROR_RATIO = 0.01
_HEARTBEAT_SECONDS = 2
#: Two requests arriving together must not both find no check running.
_starting = asyncio.Lock()

SessionFactory = async_sessionmaker[AsyncSession]


async def gallery_counts(session: AsyncSession) -> Any:
    return await DedupFingerprintRepository(session).progress(
        algo=ALGO_VERSION,
        dense_max_pages=DENSE_MAX_PAGES,
        dense_complete=DENSE_COMPLETE,
        folder_types=FOLDER_TYPES,
    )


def errors_high(counts: Any) -> bool:
    return counts.errors_retrying > counts.galleries * DEDUP_SWITCH_MAX_ERROR_RATIO


async def start_verify(
    session_factory: SessionFactory,
    *,
    worker_enabled: bool,
    spawn: Callable[[Coroutine[Any, Any, bool]], object],
) -> str | None:
    """Start a check through ``spawn``; returns ``None``, or the §8.2 code refusing it."""
    async with _starting:
        async with session_factory() as session, session.begin():
            runs = TaskRunRepository(session)
            latest = await runs.latest(TASK_NAME)
            if latest is not None and latest.status == "running":
                return "task_running"
            if not worker_enabled:
                return "worker_disabled"
            other_rules = await DedupLinkRepository(session).common_looks_state() is None
            _, stale = await DedupFingerprintRepository(session).links_progress()
            if other_rules or stale:
                return "links_stale"
            run_id = await runs.start(TASK_NAME)
        spawn(run_verify(session_factory, run_id=run_id))
    return None


async def run_verify(session_factory: SessionFactory, *, run_id: str) -> bool:
    """Check, and record the outcome on the run ``start_verify`` opened."""
    try:
        payload = await _check(session_factory, run_id)
    except Exception as exc:
        logger.exception("Dedup check failed to run")
        async with session_factory() as session, session.begin():
            await TaskRunRepository(session).finish(
                TASK_NAME, "failed", mask_sensitive(str(exc) or type(exc).__name__), run_id=run_id
            )
        return False
    failed, missing = payload["deletable_failed"], payload["dismissed_pairs_missing"]
    unreadable = payload["unreadable_over_limit"]
    passed = not (failed or missing or unreadable)
    reason = "" if passed else f"{failed} deletable pairs, {missing} dismissed pairs failed"
    if unreadable:
        reason += f", {unreadable} galleries unreadable"
    async with session_factory() as session, session.begin():
        await TaskRunRepository(session).finish(
            TASK_NAME,
            "success" if passed else "failed",
            reason,
            run_id=run_id,
            payload=payload,
            done=payload["deletable_checked"],
            total=payload["deletable_checked"],
        )
    return passed


def _keys(copies: list[tuple[str, str]]) -> list[tuple[int, ...] | None]:
    return [read_page_keys(Path(path), storage_type) for path, storage_type in copies]


def _still_contained(keeper: list[tuple[str, str]], other: list[tuple[str, str]]) -> bool:
    """Is every copy of ``other``, as read now, in some copy of ``keeper``?"""
    held = [keys for keys in _keys(keeper) if keys]
    wanted = _keys(other)
    return bool(held and wanted) and all(
        keys and any(contains(mine, keys) for mine in held) for keys in wanted
    )


async def _check(session_factory: SessionFactory, run_id: str) -> dict[str, Any]:
    async with session_factory() as session, session.begin():
        await import_dismissed_groups(session)
    async with session_factory() as session:
        repo = DedupFingerprintRepository(session)
        # Relations written after this have not been checked.
        through = await repo.links_computed_at()
        links = [x for x in await load_links(session, scope="library") if x.tier == DELETABLE]
        places = await repo.locations({gid for x in links for gid in (x.a, x.b)})
        counts = await repo.link_counts()
        dismissed = await repo.dismissed_groups()
        missing = await count_missing_dismissed_pairs(session)
        galleries = await gallery_counts(session)
        groups = {
            scope: Counter(
                group.tier for group in await load_groups(session, scope=scope, status="open")
            )
            for scope in ("library", "favorites")
        }

    failed = 0
    beat_at = time.monotonic()
    for checked, link in enumerate(links):
        keeper = link.a if link.redundant == link.b else link.b
        if not await asyncio.to_thread(
            _still_contained, places.get(keeper, []), places.get(link.redundant, [])
        ):
            failed += 1
            logger.warning(
                "Deletable pair no longer holds",
                extra=log_extra(keeper_gid=keeper, redundant_gid=link.redundant),
            )
        if time.monotonic() - beat_at >= _HEARTBEAT_SECONDS:
            beat_at = time.monotonic()
            async with session_factory() as session, session.begin():
                await TaskRunRepository(session).heartbeat(
                    TASK_NAME, checked + 1, len(links), run_id=run_id
                )

    tiers = dict.fromkeys((DELETABLE, VERSION, REVIEW), 0)
    kinds: Counter[str] = Counter()
    for tier, kind, n in counts:
        tiers[tier] += n
        kinds[kind] += n
    return {
        "deletable_checked": len(links),
        "deletable_failed": failed,
        "dismissed_groups": dismissed,
        "dismissed_pairs_missing": missing,
        "unreadable_over_limit": galleries.errors_retrying if errors_high(galleries) else 0,
        "links": tiers,
        "by_kind": dict(kinds),
        "groups": {scope: dict(found) for scope, found in groups.items()},
        "links_through": through.isoformat() if through else None,
    }


async def verify_blocker(session: AsyncSession) -> str | None:
    """``verify_missing``, ``verify_failed``, or ``None`` when the last check still counts."""
    run = await TaskRunRepository(session).latest(TASK_NAME)
    if run is None or run.status == "running":
        return "verify_missing"
    if run.status != "success":
        return "verify_failed"
    newest = await DedupFingerprintRepository(session).links_computed_at()
    if newest is None:
        return None
    through = (run.payload or {}).get("links_through")
    if run.completed_at <= newest or through is None or newest.isoformat() > through:
        return "verify_missing"
    return None


async def verify_summary(session: AsyncSession) -> dict[str, Any]:
    """The ``verify`` object of §8.2."""
    run = await TaskRunRepository(session).latest(TASK_NAME)
    if run is None:
        status, completed, payload = "none", None, {}
    else:
        status = {"running": "running", "success": "passed"}.get(run.status, "failed")
        completed, payload = run.completed_at, run.payload or {}
    return {
        "status": status,
        "completed_at": completed.isoformat() if completed else None,
        "deletable_checked": payload.get("deletable_checked", 0),
        "deletable_failed": payload.get("deletable_failed", 0),
        "dismissed_groups": payload.get("dismissed_groups", 0),
        "dismissed_pairs_missing": payload.get("dismissed_pairs_missing", 0),
        "links": payload.get("links", {DELETABLE: 0, VERSION: 0, REVIEW: 0}),
        "by_kind": payload.get("by_kind", {}),
    }
