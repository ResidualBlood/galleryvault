"""Progress of the dedup computation and the conditions for switching engines.

docs/specs/dedup-series.md §7.2 and §8.2.  Read only: asking never computes.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from gallery_dedup import (
    ALGO_VERSION,
    AUTHOR_BLOCK_LIMIT,
    DENSE_COMPLETE,
    DENSE_MAX_PAGES,
)
from sqlalchemy.ext.asyncio import AsyncSession

from ...db.repositories.dedup_decisions import count_missing_dismissed_pairs
from ...db.repositories.dedup_fingerprints import DedupFingerprintRepository
from ...db.repositories.duplicates import DuplicateGroupRepository
from ...db.repositories.task_runs import TaskRunRepository
from .fingerprints import FOLDER_TYPES
from .verify import TASK_NAME as VERIFY_TASK_NAME
from .verify import verify_blocker, verify_summary
from .worker import TASK_NAME, state_snapshot

#: More missing or unreadable galleries than this share points at the storage,
#: not at a few broken files.
DEDUP_SWITCH_MAX_ERROR_RATIO = 0.01
DEDUP_SWITCH_MIN_LOOK_COVERAGE = 0.95
_HISTORY = 200


async def _counts(session: AsyncSession) -> Any:
    return await DedupFingerprintRepository(session).progress(
        algo=ALGO_VERSION,
        dense_max_pages=DENSE_MAX_PAGES,
        dense_complete=DENSE_COMPLETE,
        folder_types=FOLDER_TYPES,
    )


async def switch_blockers(session: AsyncSession, *, worker_enabled: bool) -> list[str]:
    """What still forbids ``dedup_engine=content``; empty when it may be switched."""
    counts = await _counts(session)
    _, links_stale = await DedupFingerprintRepository(session).links_progress()
    verify = await verify_blocker(session)
    found = {
        "worker_disabled": not worker_enabled,
        "fingerprints_missing": counts.fingerprints < counts.galleries,
        "fingerprints_stale": counts.fingerprints_stale > 0,
        "links_stale": links_stale > 0,
        "errors_high": counts.errors_retrying > counts.galleries * DEDUP_SWITCH_MAX_ERROR_RATIO,
        "look_coverage_low": counts.look_dense_complete
        < counts.look_dense * DEDUP_SWITCH_MIN_LOOK_COVERAGE,
        "import_pending": await count_missing_dismissed_pairs(session) > 0,
        "verify_missing": verify == "verify_missing",
        "verify_failed": verify == "verify_failed",
    }
    return [name for name, blocks in found.items() if blocks]


async def relations_computed(session: AsyncSession) -> bool:
    return await DedupFingerprintRepository(session).links_ever_computed()


async def relations_ready(session: AsyncSession) -> bool:
    computed = await relations_computed(session)
    return computed and await DuplicateGroupRepository(session).task_succeeded(TASK_NAME)


async def startup_fallback(session: AsyncSession) -> tuple[str, ...]:
    counts = await _counts(session)
    computed = await relations_computed(session)
    runs = await TaskRunRepository(session).history(_HISTORY, name=VERIFY_TASK_NAME)
    found = {
        "relations_missing": counts.galleries > 0 and not computed,
        "never_verified": not any(run.status == "success" for run in runs),
    }
    return tuple(name for name, blocks in found.items() if blocks)


async def engine_status(
    session: AsyncSession,
    *,
    engine: str,
    worker_enabled: bool,
    saved_engine: str | None = None,
    fallback_reasons: Sequence[str] = (),
) -> dict[str, Any]:
    """The body of ``GET /api/library/duplicates/engine``.

    ``worker`` is the state of the subprocess: whether it runs, and how often
    in a row it has crashed.
    """
    repo = DedupFingerprintRepository(session)
    counts = await _counts(session)
    _, links_stale = await repo.links_progress()
    skipped, authors = await repo.skipped_summary()
    runs = await TaskRunRepository(session).history(_HISTORY, name=TASK_NAME)
    return {
        "engine": engine,
        "saved_engine": saved_engine or engine,
        "fallback_reasons": list(fallback_reasons),
        "worker_enabled": worker_enabled,
        "ready": await relations_ready(session),
        "blockers": await switch_blockers(session, worker_enabled=worker_enabled),
        "progress": {
            "galleries": counts.galleries,
            "fingerprints": counts.fingerprints,
            "fingerprints_stale": counts.fingerprints_stale,
            "links_stale": links_stale,
            "errors": counts.errors,
            "errors_retrying": counts.errors_retrying,
            "look_complete": counts.look_complete,
            "running": any(run.status == "running" for run in runs),
        },
        "nomination": {
            "author_block_limit": AUTHOR_BLOCK_LIMIT,
            "skipped_galleries": skipped,
            "skipped_authors": [{"author": a, "galleries": n} for a, n in authors],
        },
        "verify": await verify_summary(session),
        "imported": await count_missing_dismissed_pairs(session) == 0,
        "worker": state_snapshot(),
    }
