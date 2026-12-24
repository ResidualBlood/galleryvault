from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import TaskRun

RUNNING = "running"
FINISHED_STATUSES: tuple[str, ...] = ("success", "failed", "cancelled", "interrupted")
STATUSES: tuple[str, ...] = (RUNNING, *FINISHED_STATUSES)

MAX_NAME_LENGTH = 48
MAX_RUN_ID_LENGTH = 36
MAX_PAYLOAD_BYTES = 256 * 1024
SUPERSEDED_REASON = "superseded by new run"
INTERRUPTED_REASON = "interrupted by restart"


def _validate_name(name: str) -> str:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("task run name must be a non-empty string")
    if len(name) > MAX_NAME_LENGTH:
        raise ValueError(f"task run name is longer than {MAX_NAME_LENGTH} characters: {name!r}")
    return name


def _json_size(value: Any) -> int:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        default=str,
        separators=(",", ":"),
        sort_keys=True,
    )
    return len(encoded.encode("utf-8"))


def truncate_payload(payload: Mapping[str, Any] | None) -> dict[str, Any]:
    if payload is None:
        return {}
    if not isinstance(payload, Mapping):
        raise TypeError("task run payload must be a mapping")
    data = dict(payload)
    size = _json_size(data)
    if size <= MAX_PAYLOAD_BYTES:
        return data
    return {"truncated": True, "original_bytes": size}


def _now() -> datetime:
    return datetime.now(UTC)


def _coerce_datetime(value: Any, default: datetime | None = None) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if value:
        try:
            parsed = datetime.fromisoformat(str(value))
        except (TypeError, ValueError):
            return default
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    return default


class TaskRunRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def start(
        self,
        name: str,
        *,
        run_id: str | None = None,
        stage: str | None = None,
        cancellable: bool = False,
        payload: Mapping[str, Any] | None = None,
        started_at: Any = None,
    ) -> str:
        name = _validate_name(name)
        run_id = str(run_id or uuid.uuid4())
        if len(run_id) > MAX_RUN_ID_LENGTH:
            raise ValueError(f"task run id is longer than {MAX_RUN_ID_LENGTH} characters")

        now = _now()
        started = _coerce_datetime(started_at, now) or now
        await self.session.execute(
            update(TaskRun)
            .where(TaskRun.name == name, TaskRun.status == RUNNING)
            .values(
                status="interrupted",
                reason=SUPERSEDED_REASON,
                completed_at=now,
                heartbeat_at=now,
                updated_at=now,
            )
        )
        await self.session.execute(
            pg_insert(TaskRun).values(
                name=name,
                run_id=run_id,
                status=RUNNING,
                stage=stage,
                cancellable=bool(cancellable),
                done=0,
                total=0,
                payload=truncate_payload(payload),
                started_at=started,
                heartbeat_at=started,
            )
        )
        return run_id

    async def heartbeat(
        self,
        name: str,
        done: int = 0,
        total: int = 0,
        stage: str | None = None,
        payload: Mapping[str, Any] | None = None,
        *,
        run_id: str | None = None,
    ) -> bool:
        _validate_name(name)
        now = _now()
        values: dict[str, Any] = {
            "done": int(done),
            "total": int(total),
            "heartbeat_at": now,
            "updated_at": now,
        }
        if stage is not None:
            values["stage"] = stage
        if payload is not None:
            values["payload"] = truncate_payload(payload)

        stmt = update(TaskRun).where(TaskRun.name == name, TaskRun.status == RUNNING)
        if run_id is not None:
            stmt = stmt.where(TaskRun.run_id == run_id)
        result = await self.session.execute(stmt.values(**values))
        return int(result.rowcount or 0) > 0

    async def finish(
        self,
        name: str,
        status: str,
        reason: str = "",
        *,
        run_id: str | None = None,
        payload: Mapping[str, Any] | None = None,
        last_error: str | None = None,
        done: int | None = None,
        total: int | None = None,
        completed_at: Any = None,
    ) -> bool:
        _validate_name(name)
        if status not in FINISHED_STATUSES:
            raise ValueError(f"invalid terminal task status: {status!r}")

        now = _now()
        finished = _coerce_datetime(completed_at, now) or now
        values: dict[str, Any] = {
            "status": status,
            "reason": reason or None,
            "completed_at": finished,
            "heartbeat_at": finished,
            "updated_at": finished,
        }
        if payload is not None:
            values["payload"] = truncate_payload(payload)
        if last_error is not None:
            values["last_error"] = last_error
        elif status == "failed" and reason:
            values["last_error"] = str(reason)
        if done is not None:
            values["done"] = int(done)
        if total is not None:
            values["total"] = int(total)

        stmt = update(TaskRun).where(TaskRun.name == name, TaskRun.status == RUNNING)
        if run_id is not None:
            stmt = stmt.where(TaskRun.run_id == run_id)
        result = await self.session.execute(stmt.values(**values))
        return int(result.rowcount or 0) > 0

    async def record(
        self,
        name: str,
        status: str,
        *,
        run_id: str | None = None,
        started_at: Any = None,
        completed_at: Any = None,
        reason: str = "",
        done: int = 0,
        total: int = 0,
        last_error: str | None = None,
        payload: Mapping[str, Any] | None = None,
    ) -> str:
        name = _validate_name(name)
        if status not in FINISHED_STATUSES:
            raise ValueError(f"invalid terminal task status: {status!r}")
        run_id = str(run_id or uuid.uuid4())
        if len(run_id) > MAX_RUN_ID_LENGTH:
            raise ValueError(f"task run id is longer than {MAX_RUN_ID_LENGTH} characters")

        now = _now()
        started = _coerce_datetime(started_at, now) or now
        completed = _coerce_datetime(completed_at, now) or now
        row = TaskRun(
            name=name,
            run_id=run_id,
            status=status,
            done=int(done),
            total=int(total),
            reason=reason or None,
            last_error=last_error,
            payload=truncate_payload(payload),
            started_at=started,
            completed_at=completed,
            heartbeat_at=completed,
            created_at=now,
            updated_at=now,
        )
        self.session.add(row)
        await self.session.flush()
        return run_id

    async def latest(self, name: str) -> TaskRun | None:
        _validate_name(name)
        stmt = (
            select(TaskRun)
            .where(TaskRun.name == name)
            .order_by(TaskRun.started_at.desc(), TaskRun.id.desc())
            .limit(1)
        )
        return await self.session.scalar(stmt)

    async def history(self, limit: int = 50, *, name: str | None = None) -> list[TaskRun]:
        limit = int(limit)
        if limit <= 0:
            return []
        stmt = select(TaskRun).order_by(
            func.coalesce(TaskRun.completed_at, TaskRun.started_at).desc(),
            TaskRun.id.desc(),
        )
        if name is not None:
            stmt = stmt.where(TaskRun.name == _validate_name(name))
        stmt = stmt.limit(limit)
        rows = await self.session.scalars(stmt)
        return list(rows.all())

    async def mark_interrupted(self, reason: str = INTERRUPTED_REASON) -> int:
        now = _now()
        result = await self.session.execute(
            update(TaskRun)
            .where(TaskRun.status == RUNNING)
            .values(
                status="interrupted",
                reason=reason,
                completed_at=now,
                heartbeat_at=now,
                updated_at=now,
            )
        )
        return int(result.rowcount or 0)

    async def prune(self, keep_per_name: int = 20) -> int:
        keep = int(keep_per_name)
        if keep < 1:
            raise ValueError("keep_per_name must be at least 1")

        ranked = (
            select(
                TaskRun.id,
                func.row_number()
                .over(
                    partition_by=TaskRun.name,
                    order_by=(
                        func.coalesce(TaskRun.completed_at, TaskRun.started_at).desc(),
                        TaskRun.id.desc(),
                    ),
                )
                .label("rn"),
            )
            .where(TaskRun.status != RUNNING)
            .subquery()
        )
        stmt = delete(TaskRun).where(
            TaskRun.id.in_(select(ranked.c.id).where(ranked.c.rn > keep))
        )
        result = await self.session.execute(stmt)
        return int(result.rowcount or 0)
