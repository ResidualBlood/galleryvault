from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from galleryvault.app.state import app_state
from galleryvault.services import tag_sync_worker, thumbnail_worker
from galleryvault.services.tasks import TaskManager


def test_restored_thumbs_row_marks_history_recorded() -> None:
    tm = TaskManager()
    old_start = datetime(2026, 12, 24, 17, 40, tzinfo=UTC)
    old_end = old_start + timedelta(seconds=9)
    row = SimpleNamespace(
        started_at=old_start,
        completed_at=old_end,
        last_error=None,
        done=20,
        total=20,
    )

    tm._apply_restored_row("thumbs", row)

    assert tm.thumb_state["running"] is False
    assert tm.thumb_state["history_recorded"] is True


@pytest.mark.asyncio
async def test_thumbnail_worker_idle_startup_does_not_record_phantom_duration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tm = TaskManager()
    old_start = datetime(2026, 12, 24, 17, 40, tzinfo=UTC)
    old_end = old_start + timedelta(seconds=9)
    tm._apply_restored_row(
        "thumbs",
        SimpleNamespace(
            started_at=old_start,
            completed_at=old_end,
            last_error=None,
            done=20,
            total=20,
        ),
    )

    monkeypatch.setattr(app_state, "task_manager", tm)
    monkeypatch.setattr(
        app_state,
        "settings",
        SimpleNamespace(thumbnail_workers=1),
    )

    class _DummySession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        def begin(self):
            return self

    monkeypatch.setattr(app_state, "session_factory", lambda: _DummySession())
    monkeypatch.setattr(thumbnail_worker, "BackgroundJobsRepository", lambda _s: SimpleNamespace(mark_stale=AsyncMock()))
    monkeypatch.setattr(thumbnail_worker, "claim_jobs", AsyncMock(return_value=[]))
    monkeypatch.setattr(thumbnail_worker, "jobs_count", AsyncMock(return_value=0))
    monkeypatch.setattr(thumbnail_worker, "_THUMB_IDLE_SECONDS", 0.0)
    monkeypatch.setattr(thumbnail_worker, "_THUMB_POLL_INTERVAL", 0.01)

    task = asyncio.create_task(thumbnail_worker.thumbnail_worker_loop())
    try:
        await asyncio.sleep(0.05)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert tm.task_history == []
    assert tm.thumb_state["running"] is False


@pytest.mark.asyncio
async def test_tag_sync_idle_startup_does_not_record_phantom_zero_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tm = TaskManager()
    monkeypatch.setattr(app_state, "task_manager", tm)
    monkeypatch.setattr(
        app_state,
        "settings",
        SimpleNamespace(tag_sync_interval_seconds=0.1, tag_sync_concurrency=1),
    )

    class _DummySession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        def begin(self):
            return self

    monkeypatch.setattr(app_state, "session_factory", lambda: _DummySession())
    monkeypatch.setattr(
        tag_sync_worker,
        "BackgroundJobsRepository",
        lambda _s: SimpleNamespace(mark_stale=AsyncMock()),
    )
    monkeypatch.setattr(
        tag_sync_worker,
        "GalleryRepository",
        lambda _s: SimpleNamespace(pending_tag_sync_ids=AsyncMock(return_value=[])),
    )
    monkeypatch.setattr(tag_sync_worker, "jobs_count", AsyncMock(return_value=0))
    monkeypatch.setattr(tag_sync_worker, "claim_jobs", AsyncMock(return_value=[]))
    monkeypatch.setattr(tag_sync_worker, "proxy_usable", MagicMock(return_value=True))
    monkeypatch.setattr(tag_sync_worker, "_TAG_SYNC_IDLE_SECONDS", 0.0)
    monkeypatch.setattr(tag_sync_worker, "_worker_tasks", [])

    task = asyncio.create_task(tag_sync_worker.tag_sync_worker_loop())
    try:
        await asyncio.sleep(0.05)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        for worker in list(tag_sync_worker._worker_tasks):
            worker.cancel()
        await asyncio.gather(*tag_sync_worker._worker_tasks, return_exceptions=True)
        tag_sync_worker._worker_tasks.clear()

    assert tm.task_history == []
    assert tm.tag_sync_state["running"] is False
