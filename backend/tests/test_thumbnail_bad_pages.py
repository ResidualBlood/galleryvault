"""Undecodable source pages must not be re-seeded forever.

A gallery holding one zero-byte page used to be re-queued by every hourly seed,
fail again, and report an ever-growing ``fail N``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Self

import pytest
from PIL import Image

from galleryvault.app.state import app_state
from galleryvault.services import thumbnail_worker
from galleryvault.services.thumbnails import ThumbnailService


class _Session:
    def __init__(self, gallery: Any, pages: list[Any]) -> None:
        self.gallery = gallery
        self.pages = pages

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False

    def begin(self) -> Self:
        return self

    async def get(self, _model: object, _pk: int) -> Any:
        return self.gallery

    async def execute(self, _stmt: object) -> list[tuple[int, int]]:
        return [(self.gallery.id, self.gallery.page_count)]

    async def scalars(self, stmt: Any) -> list[Any]:
        column = stmt.column_descriptions[0]["name"]
        if column == "gallery_id":
            return [self.gallery.id]
        return list(self.pages)


@pytest.fixture
def library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A folder gallery with one good page and one zero-byte page."""
    source = tmp_path / "12345-broken"
    source.mkdir()
    Image.new("RGB", (32, 32), "red").save(source / "0001.jpg")
    (source / "0002.jpg").touch()

    fields = dict.fromkeys(
        (
            "title_jpn",
            "category",
            "uploader",
            "file_size",
            "storage_size",
            "rating",
            "posted_at",
            "storage_signature",
            "storage_mtime_ns",
            "token",
        )
    )
    gallery = SimpleNamespace(
        id=1,
        gid=12345,
        title="broken",
        storage_path=str(source),
        storage_type="folder",
        page_count=2,
        expunged=False,
        **fields,
    )
    pages = [
        SimpleNamespace(page_index=i, member_name=f"{i + 1:04d}.jpg", media_type="jpg")
        for i in range(2)
    ]
    session = _Session(gallery, pages)
    service = ThumbnailService(tmp_path / "thumbs")
    enqueued: list[int] = []

    class _Jobs:
        def __init__(self, _session: object) -> None:
            pass

        async def enqueue_many(self, _job_type: str, gallery_ids: list[int]) -> int:
            enqueued.extend(gallery_ids)
            return len(gallery_ids)

    async def _jobs_count(_job_type: str) -> int:
        return 0

    monkeypatch.setattr(app_state, "session_factory", lambda: session)
    monkeypatch.setattr(thumbnail_worker, "BackgroundJobsRepository", _Jobs)
    monkeypatch.setattr(thumbnail_worker, "jobs_count", _jobs_count)
    monkeypatch.setattr(thumbnail_worker, "_thumb_service", lambda: service)
    return SimpleNamespace(source=source, service=service, enqueued=enqueued)


async def _seed(library: SimpleNamespace, **kwargs: Any) -> list[int]:
    library.enqueued.clear()
    await thumbnail_worker.seed_thumbnails(**kwargs)
    return list(library.enqueued)


@pytest.mark.asyncio
async def test_undecodable_page_is_logged_and_not_reseeded(
    library: SimpleNamespace, caplog: pytest.LogCaptureFixture
) -> None:
    assert await _seed(library) == [1]
    caplog.set_level(logging.WARNING, logger="galleryvault.services.thumbnail_worker")
    assert await thumbnail_worker.thumbnail_gallery(1) == (1, 1)

    assert await _seed(library) == []
    assert any("thumbnail page failed" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_replaced_source_page_is_retried(library: SimpleNamespace) -> None:
    await thumbnail_worker.thumbnail_gallery(1)
    page = library.source / "0002.jpg"
    Image.new("RGB", (32, 32), "blue").save(page)
    future = time.time() + 60
    os.utime(page, (future, future))

    assert await _seed(library) == [1]
    assert await thumbnail_worker.thumbnail_gallery(1) == (1, 0)
    assert await _seed(library) == []


@pytest.mark.asyncio
async def test_manual_seed_retries_undecodable_pages(library: SimpleNamespace) -> None:
    await thumbnail_worker.thumbnail_gallery(1)

    assert await _seed(library, retry_failed=True) == [1]


@pytest.mark.asyncio
async def test_read_error_stays_eligible_for_retry(library: SimpleNamespace) -> None:
    """A missing file may come back, so it must not be remembered as undecodable."""
    (library.source / "0002.jpg").unlink()
    assert await thumbnail_worker.thumbnail_gallery(1) == (1, 1)

    assert await _seed(library) == [1]


@pytest.mark.asyncio
async def test_run_counters_do_not_accumulate(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each recorded run reports only its own galleries."""
    reasons: list[str] = []
    queue: list[tuple[int, int]] = []
    state: dict[str, Any] = {"running": False}

    class _Tasks:
        thumb_state = state

        def is_cancelled(self, _name: str) -> bool:
            return False

        def record_task(self, *_args: Any, reason: str, **_kwargs: Any) -> None:
            reasons.append(reason)

    async def _claim(_job_type: str, _limit: int) -> list[tuple[int, int]]:
        return [queue.pop()] if queue else []

    async def _noop(*_args: Any, **_kwargs: Any) -> int:
        return 0

    async def _one_failed_page(_gallery_id: int) -> tuple[int, int]:
        return 0, 1

    monkeypatch.setattr(app_state, "task_manager", _Tasks())
    monkeypatch.setattr(app_state, "session_factory", lambda: _Session(None, []))
    monkeypatch.setattr(app_state, "settings", SimpleNamespace(thumbnail_workers=1))
    for name in ("claim_jobs", "complete_job", "requeue_job", "jobs_count"):
        monkeypatch.setattr(thumbnail_worker, name, _claim if name == "claim_jobs" else _noop)
    monkeypatch.setattr(thumbnail_worker, "thumbnail_gallery", _one_failed_page)
    monkeypatch.setattr(thumbnail_worker, "_THUMB_IDLE_SECONDS", 0.0)
    monkeypatch.setattr(thumbnail_worker, "_THUMB_POLL_INTERVAL", 0.01)

    worker = asyncio.create_task(thumbnail_worker.thumbnail_worker_loop())
    try:
        for expected_runs in (1, 2):
            await asyncio.sleep(0.05)
            queue.append((expected_runs, 3))
            async with asyncio.timeout(5):
                while len(reasons) < expected_runs:
                    await asyncio.sleep(0.01)
    finally:
        worker.cancel()

    assert reasons == ["ok 0 fail 1", "ok 0 fail 1"]
