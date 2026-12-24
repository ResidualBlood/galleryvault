"""The dedup worker: the only writer of fingerprints and relations.

``supervise`` runs in the backend and keeps one subprocess alive while the
worker is enabled; ``main`` is that subprocess (docs/specs/dedup-series.md
§5.1, §5.5).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import resource
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from gallery_dedup import ALGO_VERSION, DENSE_COMPLETE, DENSE_MAX_PAGES
from sqlalchemy import event, func, select
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool
from sqlalchemy.util import await_only

from ...config import get_settings
from ...db.repositories.dedup_decisions import import_dismissed_groups
from ...db.repositories.dedup_fingerprints import DedupFingerprintRepository
from ...db.repositories.dedup_links import DedupLinkRepository
from ...db.repositories.task_runs import TaskRunRepository
from ...logging import configure_logging, log_extra
from ...redaction import mask_sensitive
from .fingerprints import (
    _RETRIED_ERRORS,
    DEDUP_ERROR_RETRY_SECONDS,
    FOLDER_TYPES,
    fill_folder_checksums,
    paced,
    refresh_fingerprints,
)
from .links import recompute_cloud, recompute_pending

# Not ``__name__``: the subprocess runs this module as ``__main__``.
logger = logging.getLogger(f"{__package__}.worker")

TASK_NAME = "dedup-compute"
_TASK_HISTORY = 200

DEDUP_WORKER_POLL_SECONDS = 60
DEDUP_FOLDER_BATCH = 20
#: Without a change in the database everything is still compared this often, for
#: what the database does not show: new thumbnails, files that came back.
DEDUP_WORKER_FULL_CHECK_SECONDS = 3600
#: Share of the time spent computing; the rest is slept after each gallery.
DEDUP_WORKER_DUTY = 0.5
DEDUP_WORKER_NICE = 19
DEDUP_WORKER_MEMORY_LIMIT_MB = 2048
DEDUP_WORKER_STATEMENT_TIMEOUT_MS = 120_000
DEDUP_WORKER_HEARTBEAT_SECONDS = 10
#: Delay after the first crash; it doubles with every further one in a row.
DEDUP_WORKER_RESTART_SECONDS = 60
DEDUP_WORKER_RESTART_MAX_SECONDS = 3600
#: A process that ran this long starts the count of crashes over.
DEDUP_WORKER_HEALTHY_SECONDS = 600
DEDUP_WORKER_SUPERVISE_SECONDS = 5
_STOP_SECONDS = 5
#: ``pg_advisory_lock`` key held by the running worker: there is one writer.
_LOCK_KEY = 0x67766465


def _backoff(base: int, failures: int) -> int:
    return min(base * 2 ** min(failures - 1, 16), DEDUP_WORKER_RESTART_MAX_SECONDS)


def restart_delay(failures: int) -> int:
    """Seconds before the restart after the ``failures``-th crash in a row."""
    return _backoff(DEDUP_WORKER_RESTART_SECONDS, failures)


# -- inside the subprocess ---------------------------------------------------------


class Worker:
    """One round after another over "what is now" against "what was computed"."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        thumbs_root: Path,
        duty: float = DEDUP_WORKER_DUTY,
        clock: Callable[[], float] = time.monotonic,
        check_alive: Callable[[], None] = lambda: None,
    ) -> None:
        self._factory = session_factory
        self._thumbs = thumbs_root
        self._duty = duty
        self._clock = clock
        self._check_alive = check_alive
        self._inputs: str | None = None
        self._full_at = 0.0
        self._stalls = 0
        self._retry_at = 0.0
        #: fingerprints the last round that did anything left uncomputed
        self._unfinished = False
        self._run_id: str | None = None
        self._stage = "fingerprints"
        self._beat_at = 0.0

    async def run_round(self) -> bool:
        """Do what is pending; ``True`` when the next round should start at once."""
        self._check_alive()
        async with self._factory() as session, session.begin():
            await import_dismissed_groups(session)
        probe, queued = await self._probe(), await self._queued()
        now = self._clock()
        if probe.inputs != self._inputs:
            self._stalls, self._retry_at = 0, 0.0
        ready = now >= self._retry_at
        full = (
            probe.inputs != self._inputs
            or now - self._full_at >= DEDUP_WORKER_FULL_CHECK_SECONDS
            or (ready and (probe.retry_due or self._unfinished))
        )
        if not (full or (ready and (probe.links_stale or probe.cloud_unsettled or queued))):
            await self._finish("success")  # a run left open has nothing left to do
            return False
        if sum(await self._pending()):
            await self._open_run()
        with paced(self._after_gallery):
            computed = await self._compute(probe, full=full, ready=ready, now=now)
        await self._settle(computed, full=full, now=now)
        return computed > 0

    async def _compute(self, probe: Any, *, full: bool, ready: bool, now: float) -> int:
        """Steps 1 to 5 of §5.1; returns how many galleries were computed.

        Cloud favorites are left out of the count: one that keeps failing must
        not make the rounds follow each other without a pause.
        """
        refreshed = linked = filled = 0
        if full:
            self._stage = "fingerprints"
            refreshed = await refresh_fingerprints(self._factory, thumbs_root=self._thumbs)
            self._inputs, self._full_at = probe.inputs, now
        _, _, links_stale = await self._counts()
        if ready and links_stale:
            self._stage = "links"
            linked = await recompute_pending(self._factory)
        if full or linked or (ready and probe.cloud_unsettled):
            await recompute_cloud(self._factory)
        if ready:
            self._stage = "folders"
            filled = await fill_folder_checksums(
                self._factory, thumbs_root=self._thumbs, limit=DEDUP_FOLDER_BATCH
            )
        return refreshed + linked + filled

    async def _settle(self, computed: int, *, full: bool, now: float) -> None:
        """Close the run record, or back off from what cannot be computed."""
        unfinished, links_stale, queued = await self._pending()
        self._unfinished = unfinished > 0
        async with self._factory() as session:
            cloud_unsettled = await DedupLinkRepository(session).cloud_signature() is None
        if not (unfinished or links_stale or queued or cloud_unsettled):
            self._stalls = 0
            await self._finish("success", record=full)
        elif not computed:
            self._stalls += 1
            self._retry_at = now + _backoff(DEDUP_WORKER_POLL_SECONDS, self._stalls)
            await self._finish(
                "failed",
                f"left uncomputed: {unfinished} fingerprints, {links_stale} relations",
            )

    def _retry_before(self) -> datetime:
        return datetime.now(UTC) - timedelta(seconds=DEDUP_ERROR_RETRY_SECONDS)

    async def _probe(self) -> Any:
        """The one query over everything; run once a round."""
        async with self._factory() as session:
            return await DedupFingerprintRepository(session).change_probe(
                folder_types=FOLDER_TYPES,
                retry_errors=_RETRIED_ERRORS,
                retry_before=self._retry_before(),
            )

    async def _queued(self) -> bool:
        """Are folders waiting for their page checksums?"""
        async with self._factory() as session:
            found = await DedupFingerprintRepository(session).checksum_queue(
                storage_types=sorted(FOLDER_TYPES),
                algo=ALGO_VERSION,
                retry_before=self._retry_before(),
                limit=1,
            )
        return bool(found)

    async def _counts(self) -> tuple[Any, int, int]:
        async with self._factory() as session:
            repo = DedupFingerprintRepository(session)
            counts = await repo.progress(
                algo=ALGO_VERSION,
                dense_max_pages=DENSE_MAX_PAGES,
                dense_complete=DENSE_COMPLETE,
                folder_types=FOLDER_TYPES,
            )
            rows, stale = await repo.links_progress()
        return counts, rows, stale

    async def _pending(self) -> tuple[int, int, int]:
        """``(galleries without a current fingerprint, stale relations, folders to read)``."""
        counts, _, stale = await self._counts()
        unfinished = counts.galleries - counts.fingerprints + counts.fingerprints_stale
        return unfinished, stale, int(await self._queued())

    async def _done_total(self) -> tuple[int, int]:
        counts, rows, stale = await self._counts()
        if self._stage == "links":
            return rows - stale, rows
        if self._stage == "folders":
            return counts.folders_exact, counts.folders
        return counts.fingerprints - counts.fingerprints_stale, counts.galleries

    # -- the dedup-compute run record ------------------------------------------

    async def _open_run(self) -> None:
        if self._run_id is not None:
            return
        done, total = await self._done_total()
        async with self._factory() as session, session.begin():
            repo = TaskRunRepository(session)
            self._run_id = await repo.start(TASK_NAME, stage=self._stage)
            await repo.heartbeat(TASK_NAME, done, total, run_id=self._run_id)

    async def _finish(self, status: str, reason: str = "", *, record: bool = False) -> None:
        """Close the open run.  With ``record``, note a success that needed no run,
        so that "has computed everything once" shows after a crash or on an empty
        library."""
        if self._run_id is None and not record:
            return
        self._stage = "fingerprints"  # a run ends counting the whole library
        done, total = await self._done_total()
        async with self._factory() as session, session.begin():
            repo = TaskRunRepository(session)
            if self._run_id is None:
                latest = await repo.latest(TASK_NAME)
                if latest is not None and latest.status == "success":
                    return
                await repo.record(TASK_NAME, status, done=done, total=total)
            else:
                await repo.finish(
                    TASK_NAME, status, reason, run_id=self._run_id, done=done, total=total
                )
            await repo.prune(keep_per_name=_TASK_HISTORY)
        self._run_id = None

    async def _after_gallery(self, seconds: float) -> None:
        self._check_alive()
        if self._clock() - self._beat_at >= DEDUP_WORKER_HEARTBEAT_SECONDS:
            self._beat_at = self._clock()
            await self._open_run()
            done, total = await self._done_total()
            async with self._factory() as session, session.begin():
                await TaskRunRepository(session).heartbeat(
                    TASK_NAME, done, total, stage=self._stage, run_id=self._run_id
                )
        await asyncio.sleep(seconds * (1 - self._duty) / self._duty)


class LockLost(BaseException):
    pass


def _require_lock_on_commit(engine: AsyncEngine, lock: AsyncConnection) -> None:
    def require(_: Connection) -> None:
        try:
            await_only(lock.execute(select(1)))
        except Exception as exc:
            raise LockLost("the lock connection is gone") from exc

    event.listen(engine.sync_engine, "commit", require)


def _lower_priority() -> None:
    """Before any thread starts: Linux keeps niceness and IO class per thread."""
    os.nice(DEDUP_WORKER_NICE)
    if ionice := shutil.which("ionice"):
        # Idle IO class; only the BFQ scheduler honours it.
        subprocess.run([ionice, "-c", "3", "-p", str(os.getpid())], check=False)


def _limit_memory() -> None:
    limit = DEDUP_WORKER_MEMORY_LIMIT_MB * 1024 * 1024
    _, hard = resource.getrlimit(resource.RLIMIT_AS)
    if hard != resource.RLIM_INFINITY:
        limit = min(limit, hard)
    resource.setrlimit(resource.RLIMIT_AS, (limit, hard))


async def _serve(database_url: str, thumbs_root: Path, parent: int | None) -> None:
    def check_parent() -> None:
        if parent is not None and os.getppid() != parent:
            raise SystemExit(0)

    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=1))
    engine = create_async_engine(
        database_url,
        pool_size=1,
        max_overflow=0,
        pool_pre_ping=True,
        connect_args={
            "server_settings": {
                "application_name": "galleryvault-dedup",
                "statement_timeout": str(DEDUP_WORKER_STATEMENT_TIMEOUT_MS),
            }
        },
    )
    # A second, idle connection holds the lock for as long as the process lives.
    guard = create_async_engine(database_url, poolclass=NullPool, isolation_level="AUTOCOMMIT")
    async with guard.connect() as lock:
        if not await lock.scalar(select(func.pg_try_advisory_lock(_LOCK_KEY))):
            logger.error("Another dedup worker is running on this database")
            raise SystemExit(3)
        _require_lock_on_commit(engine, lock)
        worker = Worker(
            async_sessionmaker(engine, expire_on_commit=False),
            thumbs_root=thumbs_root,
            check_alive=check_parent,
        )
        logger.info("Dedup worker started")
        while True:
            # Losing this connection loses the lock: fail, and be restarted.
            await lock.execute(select(1))
            if not await worker.run_round():
                await asyncio.sleep(DEDUP_WORKER_POLL_SECONDS)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="GalleryVault dedup worker")
    parser.add_argument("--parent", type=int, help="exit once this process is gone")
    args = parser.parse_args(argv)
    settings = get_settings()
    # Standard output only: the backend forwards it into its own log file.
    configure_logging(settings.log_level, as_json=True)
    _lower_priority()
    _limit_memory()
    try:
        asyncio.run(
            _serve(settings.database_url, Path(settings.thumbnail_cache_dir), args.parent)
        )
    except (Exception, LockLost):
        logger.exception("Dedup worker crashed")
        raise SystemExit(1) from None


# -- inside the backend ------------------------------------------------------------


@dataclass
class WorkerState:
    """What the status page says about the subprocess."""

    alive: bool = False
    #: crashes in a row
    failures: int = 0
    last_error: str | None = None
    retry_at: datetime | None = None


worker_state = WorkerState()


def state_snapshot() -> dict[str, Any]:
    values = asdict(worker_state)
    if worker_state.retry_at is not None:
        values["retry_at"] = worker_state.retry_at.isoformat()
    return values


def _forward(line: str) -> str | None:
    """Log one line of the subprocess here; returns it when it explains a failure."""
    try:
        data = json.loads(line)
        level = logging.getLevelNamesMapping()[data.pop("level")]
        name, message = data.pop("logger"), data.pop("message")
    except (ValueError, KeyError, TypeError, AttributeError):
        logger.warning("Dedup worker output", extra=log_extra(line=line))
        return mask_sensitive(line)
    data.pop("time", None)
    logging.getLogger(name).log(level, message, extra=log_extra(**data))
    if level < logging.ERROR:
        return None
    cause = str(data.get("exception") or "").strip().rsplit("\n", 1)[-1]
    return mask_sensitive(f"{message}: {cause}" if cause else message)


async def _drain(stream: asyncio.StreamReader, errors: list[str]) -> None:
    while True:
        try:
            raw = await stream.readline()
        except ValueError:  # a line longer than the buffer; it has been dropped
            continue
        if not raw:
            return
        if error := _forward(raw.decode(errors="replace").rstrip()):
            errors[:] = [error]


class _Process:
    def __init__(self, process: asyncio.subprocess.Process, started: float) -> None:
        self.process = process
        self.started = started
        self.errors: list[str] = []
        self.reader = asyncio.create_task(_drain(process.stdout, self.errors))

    @classmethod
    async def spawn(cls, command: Sequence[str]) -> _Process:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            limit=1 << 20,
            env={**os.environ, "GALLERYVAULT_LOG_FORMAT": "json", "MALLOC_ARENA_MAX": "2"},
        )
        return cls(process, asyncio.get_running_loop().time())

    async def wait(self, seconds: float) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.process.wait(), seconds)

    async def exit_reason(self) -> str:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.reader, _STOP_SECONDS)
        code = f"exit code {self.process.returncode}"
        return f"{self.errors[0]} ({code})" if self.errors else code

    async def stop(self) -> None:
        if self.process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self.process.terminate()
            await self.wait(_STOP_SECONDS)
        if self.process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self.process.kill()
            await self.process.wait()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.reader, _STOP_SECONDS)


async def _close_run(
    session_factory: async_sessionmaker[AsyncSession], status: str, reason: str
) -> None:
    """End the run a stopped process left behind; a crash is recorded even without one."""
    try:
        async with session_factory() as session, session.begin():
            repo = TaskRunRepository(session)
            closed = await repo.finish(TASK_NAME, status, reason)
            if not closed and status == "failed":
                await repo.record(TASK_NAME, status, reason=reason, last_error=reason)
    except Exception:
        logger.warning("Cannot record the end of the dedup run", exc_info=True)


async def supervise(
    enabled: Callable[[], bool],
    session_factory: async_sessionmaker[AsyncSession],
    *,
    command: Sequence[str] | None = None,
    tick: float = DEDUP_WORKER_SUPERVISE_SECONDS,
) -> None:
    """Keep one worker subprocess running while ``enabled()``; never returns."""
    command = command or [sys.executable, "-m", __name__, "--parent", str(os.getpid())]
    loop = asyncio.get_running_loop()
    child: _Process | None = None
    restart_at = 0.0
    try:
        while True:
            if not enabled():
                if child is not None:
                    await child.stop()
                    child = None
                    await _close_run(session_factory, "cancelled", "dedup worker disabled")
                # Switching it off and on again retries at once.
                restart_at = 0.0
                worker_state.failures, worker_state.retry_at = 0, None
            elif child is None:
                if loop.time() >= restart_at:
                    child = await _Process.spawn(command)
                    worker_state.retry_at = None
            elif child.process.returncode is not None:
                reason = await child.exit_reason()
                child = None
                worker_state.failures += 1
                delay = restart_delay(worker_state.failures)
                restart_at = loop.time() + delay
                worker_state.last_error = reason
                worker_state.retry_at = datetime.now(UTC) + timedelta(seconds=delay)
                logger.error(
                    "Dedup worker exited",
                    extra=log_extra(
                        error=reason, failures=worker_state.failures, retry_in=delay
                    ),
                )
                await _close_run(session_factory, "failed", reason)
            elif loop.time() - child.started >= DEDUP_WORKER_HEALTHY_SECONDS:
                worker_state.failures = 0
            worker_state.alive = child is not None and child.process.returncode is None
            if child is None:
                await asyncio.sleep(tick)
            else:
                await child.wait(tick)
    finally:
        worker_state.alive = False
        if child is not None:
            await child.stop()


if __name__ == "__main__":
    main()
