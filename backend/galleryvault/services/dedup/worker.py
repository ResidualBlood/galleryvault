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
    raise_if_database_lost,
    refresh_fingerprints,
)
from .links import recompute_cloud, recompute_pending, refresh_common_looks

logger = logging.getLogger(f"{__package__}.worker")

TASK_NAME = "dedup-compute"
_TASK_HISTORY = 200

DEDUP_WORKER_POLL_SECONDS = 60
DEDUP_FOLDER_BATCH = 20
DEDUP_WORKER_FULL_CHECK_SECONDS = 3600
DEDUP_WORKER_NICE = 19
DEDUP_WORKER_MEMORY_LIMIT_MB = 2048
DEDUP_WORKER_STATEMENT_TIMEOUT_MS = 120_000
DEDUP_WORKER_HEARTBEAT_SECONDS = 10
DEDUP_WORKER_RESTART_SECONDS = 60
DEDUP_WORKER_RESTART_MAX_SECONDS = 3600
DEDUP_WORKER_HEALTHY_SECONDS = 600
DEDUP_WORKER_SUPERVISE_SECONDS = 5
_STOP_SECONDS = 5
_LOCK_KEY = 0x67766465


def _backoff(base: int, failures: int) -> int:
    return min(base * 2 ** min(failures - 1, 16), DEDUP_WORKER_RESTART_MAX_SECONDS)


def restart_delay(failures: int) -> int:
    return _backoff(DEDUP_WORKER_RESTART_SECONDS, failures)


class Worker:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        thumbs_root: Path,
        clock: Callable[[], float] = time.monotonic,
        check_alive: Callable[[], None] = lambda: None,
    ) -> None:
        self._factory = session_factory
        self._thumbs = thumbs_root
        self._clock = clock
        self._check_alive = check_alive
        self._inputs: str | None = None
        self._full_at = 0.0
        self._stalls = 0
        self._retry_at = 0.0
        self._unfinished = False
        self._looks_error = ""
        self._looks_failures = 0
        self._looks_retry_at = 0.0
        self._run_id: str | None = None
        self._stage = "fingerprints"
        self._beat_at = 0.0

    async def run_round(self) -> bool:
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
        recount = bool(self._looks_error) and now >= self._looks_retry_at
        due = probe.links_stale or probe.cloud_unsettled or queued
        if not (full or recount or (ready and due)):
            await self._finish("failed" if self._looks_error else "success", self._looks_error)
            return False
        if sum(await self._pending()):
            await self._open_run()
        failing = bool(self._looks_error)
        with paced(self._after_gallery):
            computed = await self._compute(probe, full=full, ready=ready, now=now)
        recovered = failing and not self._looks_error
        await self._settle(computed, full=full, ready=ready, recovered=recovered, now=now)
        return computed > 0

    async def _compute(self, probe: Any, *, full: bool, ready: bool, now: float) -> int:
        refreshed = linked = filled = 0
        if full:
            self._stage = "fingerprints"
            refreshed = await refresh_fingerprints(self._factory, thumbs_root=self._thumbs)
            self._inputs, self._full_at = probe.inputs, now
        await self._count_looks()
        _, _, links_stale = await self._counts()
        if ready and links_stale:
            self._stage = "links"
            linked = await recompute_pending(self._factory)
        if full or linked or (ready and probe.cloud_unsettled):
            self._stage = "links"
            await recompute_cloud(self._factory)
        if ready:
            self._stage = "folders"
            filled = await fill_folder_checksums(
                self._factory, thumbs_root=self._thumbs, limit=DEDUP_FOLDER_BATCH
            )
        return refreshed + linked + filled

    async def _count_looks(self) -> None:
        if self._clock() < self._looks_retry_at:
            return
        try:
            await refresh_common_looks(self._factory)
        except Exception as exc:
            await raise_if_database_lost(self._factory, exc)
            self._looks_failures += 1
            delay = _backoff(DEDUP_WORKER_POLL_SECONDS, self._looks_failures)
            self._looks_retry_at = self._clock() + delay
            cause = str(getattr(exc, "orig", None) or exc).strip().split("\n", 1)[0]
            self._looks_error = mask_sensitive(
                f"boilerplate pages not counted: {cause or type(exc).__name__}"
            )
            logger.error(
                "Boilerplate pages could not be counted",
                exc_info=exc,
                extra=log_extra(failures=self._looks_failures, retry_in=delay),
            )
        else:
            self._looks_error, self._looks_failures, self._looks_retry_at = "", 0, 0.0

    async def _settle(
        self, computed: int, *, full: bool, ready: bool, recovered: bool, now: float
    ) -> None:
        unfinished, links_stale, queued = await self._pending()
        self._unfinished = unfinished > 0
        async with self._factory() as session:
            cloud_unsettled = await DedupLinkRepository(session).cloud_signature() is None
        left = unfinished or links_stale or queued or cloud_unsettled
        if left and computed:
            return
        reasons = [self._looks_error] if self._looks_error else []
        if not left:
            self._stalls = 0
        else:
            if full or ready:
                self._stalls += 1
                self._retry_at = now + _backoff(DEDUP_WORKER_POLL_SECONDS, self._stalls)
            reasons.append(
                f"left uncomputed: {unfinished} fingerprints, {links_stale} relations"
            )
        if reasons:
            await self._finish("failed", "; ".join(reasons), record=bool(self._looks_error))
        else:
            await self._finish("success", record=full or recovered)

    def _retry_before(self) -> datetime:
        return datetime.now(UTC) - timedelta(seconds=DEDUP_ERROR_RETRY_SECONDS)

    async def _probe(self) -> Any:
        async with self._factory() as session:
            return await DedupFingerprintRepository(session).change_probe(
                folder_types=FOLDER_TYPES,
                retry_errors=_RETRIED_ERRORS,
                retry_before=self._retry_before(),
            )

    async def _queued(self) -> bool:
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

    async def _open_run(self) -> None:
        if self._run_id is not None:
            return
        done, total = await self._done_total()
        async with self._factory() as session, session.begin():
            repo = TaskRunRepository(session)
            self._run_id = await repo.start(TASK_NAME, stage=self._stage)
            await repo.heartbeat(TASK_NAME, done, total, run_id=self._run_id)

    async def _finish(self, status: str, reason: str = "", *, record: bool = False) -> None:
        if self._run_id is None and not record:
            return
        self._stage = "fingerprints"
        done, total = await self._done_total()
        async with self._factory() as session, session.begin():
            repo = TaskRunRepository(session)
            if self._run_id is None:
                latest = await repo.latest(TASK_NAME)
                if latest is not None and (latest.status, latest.reason) == (status, reason or None):
                    return
                await repo.record(
                    TASK_NAME,
                    status,
                    done=done,
                    total=total,
                    reason=reason,
                    last_error=reason or None,
                )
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
    os.nice(DEDUP_WORKER_NICE)
    if ionice := shutil.which("ionice"):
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
            await lock.execute(select(1))
            if not await worker.run_round():
                await asyncio.sleep(DEDUP_WORKER_POLL_SECONDS)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="GalleryVault dedup worker")
    parser.add_argument("--parent", type=int, help="exit once this process is gone")
    args = parser.parse_args(argv)
    settings = get_settings()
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


@dataclass
class WorkerState:
    alive: bool = False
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
        except ValueError:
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
