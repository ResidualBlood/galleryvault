from __future__ import annotations

import asyncio
import logging
import os
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Self

import pytest
from PIL import Image

from galleryvault.app.state import app_state
from galleryvault.services import thumbnail_worker
from galleryvault.services.thumbnails import ThumbnailService


@pytest.mark.parametrize(
    ("kind", "missing_index"),
    [("valid", None), ("link", None), ("broken", 0), ("absent", 2),
     ("empty", 0), ("directory", 2), ("denied", 1)],
)
def test_has_missing_pages_matches_cached_and_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, missing_index: int | None
) -> None:
    service = ThumbnailService(tmp_path)
    gallery_id = 1
    paths = [service.cache_path(gallery_id, index) for index in range(3)]
    paths[0].parent.mkdir()
    target = tmp_path / "real.jpg"
    target.write_bytes(b"image")
    for index, path in enumerate(paths):
        if index != missing_index:
            if kind == "link":
                path.symlink_to(target)
            else:
                path.write_bytes(b"page")
        elif kind == "broken":
            path.symlink_to(tmp_path / "missing")
        elif kind == "empty":
            path.touch()
        elif kind == "directory":
            path.mkdir()
        elif kind == "denied":
            path.write_bytes(b"unreadable")

    called: list[Path] = []
    real_stat = os.stat

    def record_stat(path, *args, **kwargs):
        if isinstance(path, (Path, str)) and (checked := Path(path)) in paths:
            called.append(checked)
            if kind == "denied" and checked == paths[missing_index]:
                raise PermissionError(checked)
        return real_stat(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "stat", record_stat)
        assert service.missing_pages(gallery_id, len(paths)) == (
            [] if missing_index is None else [missing_index]
        )
        called.clear()
        found = service.has_missing_pages(gallery_id, len(paths))
    assert found is (missing_index is not None)
    assert called == (paths if missing_index is None else paths[:missing_index + 1])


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
    return SimpleNamespace(
        source=source, service=service, enqueued=enqueued, gallery=gallery, pages=pages
    )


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
    assert await thumbnail_worker.thumbnail_gallery(1) == (1, 1, 0)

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
    assert await thumbnail_worker.thumbnail_gallery(1) == (1, 0, 0)
    assert await _seed(library) == []


@pytest.mark.asyncio
async def test_manual_seed_retries_undecodable_pages(library: SimpleNamespace) -> None:
    await thumbnail_worker.thumbnail_gallery(1)

    assert await _seed(library, retry_failed=True) == [1]
    assert await thumbnail_worker.thumbnail_gallery(1) == (0, 1, 0)


@pytest.mark.asyncio
async def test_read_error_stays_eligible_for_retry(library: SimpleNamespace) -> None:
    (library.source / "0002.jpg").unlink()
    assert await thumbnail_worker.thumbnail_gallery(1) == (1, 1, 1)

    assert await _seed(library) == [1]


@pytest.mark.asyncio
async def test_known_bad_page_is_skipped_when_another_page_is_missing(
    library: SimpleNamespace,
) -> None:
    (library.source / "0001.jpg").unlink()
    assert await thumbnail_worker.thumbnail_gallery(1) == (0, 2, 1)

    assert await _seed(library) == [1]
    assert await thumbnail_worker.thumbnail_gallery(1) == (0, 1, 1)


@pytest.mark.asyncio
async def test_zero_byte_placeholder_from_old_version_is_retried(
    library: SimpleNamespace,
) -> None:
    placeholder = library.service.cache_path(1, 1)
    placeholder.parent.mkdir(parents=True)
    placeholder.touch()

    assert await _seed(library) == [1]


@pytest.mark.asyncio
async def test_failure_does_not_follow_the_page_index(library: SimpleNamespace) -> None:
    await thumbnail_worker.thumbnail_gallery(1)
    library.service.cache_path(1, 0).unlink()
    library.pages[0].member_name, library.pages[1].member_name = "0002.jpg", "0001.jpg"

    assert await _seed(library) == [1]
    assert await thumbnail_worker.thumbnail_gallery(1) == (1, 1, 0)


@pytest.mark.asyncio
async def test_replaced_cbz_with_preserved_mtime_is_reread(
    library: SimpleNamespace, tmp_path: Path
) -> None:
    good = (library.source / "0001.jpg").read_bytes()
    archive = tmp_path / "gallery.cbz"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("0001.jpg", good)
        zf.writestr("0002.jpg", b"not an image")
    library.gallery.storage_path = str(archive)
    assert await thumbnail_worker.thumbnail_gallery(1) == (1, 1, 0)
    assert await _seed(library) == []

    before = archive.stat()
    replacement = tmp_path / "replacement.cbz"
    with zipfile.ZipFile(replacement, "w") as zf:
        zf.writestr("0001.jpg", good)
        zf.writestr("0002.jpg", good)
    os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
    replacement.replace(archive)

    assert await _seed(library) == [1]
    assert await thumbnail_worker.thumbnail_gallery(1) == (1, 0, 0)


@pytest.mark.asyncio
async def test_corrupt_cbz_member_is_logged_and_later_pages_still_run(
    library: SimpleNamespace, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    good = (library.source / "0001.jpg").read_bytes()
    archive = tmp_path / "crc.cbz"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("0001.jpg", b"A" * 64)
        zf.writestr("0002.jpg", good)
    archive.write_bytes(archive.read_bytes().replace(b"A" * 64, b"B" * 64))
    library.gallery.storage_path = str(archive)
    caplog.set_level(logging.WARNING, logger="galleryvault.services.thumbnail_worker")

    assert await thumbnail_worker.thumbnail_gallery(1) == (1, 1, 0)
    assert any("thumbnail page failed" in r.getMessage() for r in caplog.records)
    assert await _seed(library) == []


@pytest.mark.asyncio
async def test_unreadable_marker_does_not_abort_seeding(
    library: SimpleNamespace,
) -> None:
    await thumbnail_worker.thumbnail_gallery(1)
    marker = library.service.failure_path(1, 1)
    marker.unlink()
    marker.mkdir()

    assert await _seed(library) == [1]


@pytest.mark.asyncio
async def test_run_is_not_recorded_while_a_gallery_is_in_flight(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reasons: list[str] = []
    queue: list[tuple[int, int]] = [(2, 0), (1, 0)]
    release = asyncio.Event()

    async def _gallery(gallery_id: int) -> tuple[int, int, int]:
        if gallery_id == 1:
            return 1, 0, 0
        await release.wait()
        return 0, 1, 0

    _patch_worker(monkeypatch, reasons, queue, _gallery, workers=2)
    worker = asyncio.create_task(thumbnail_worker.thumbnail_worker_loop())
    try:
        await asyncio.sleep(0.1)
        assert reasons == []
        release.set()
        async with asyncio.timeout(5):
            while not reasons:
                await asyncio.sleep(0.01)
    finally:
        worker.cancel()

    assert reasons == ["ok 1 fail 1"]


def _patch_worker(
    monkeypatch: pytest.MonkeyPatch,
    reasons: list[str],
    queue: list[tuple[int, int]],
    gallery: Any,
    workers: int = 1,
) -> None:
    class _Tasks:
        def __init__(self) -> None:
            self.thumb_state: dict[str, Any] = {"running": False}

        def is_cancelled(self, _name: str) -> bool:
            return False

        def record_task(self, *_args: Any, reason: str, **_kwargs: Any) -> None:
            reasons.append(reason)

    async def _claim(_job_type: str, _limit: int) -> list[tuple[int, int]]:
        return [queue.pop()] if queue else []

    async def _noop(*_args: Any, **_kwargs: Any) -> int:
        return 0

    monkeypatch.setattr(app_state, "task_manager", _Tasks())
    monkeypatch.setattr(app_state, "session_factory", lambda: _Session(None, []))
    monkeypatch.setattr(app_state, "settings", SimpleNamespace(thumbnail_workers=workers))
    monkeypatch.setattr(thumbnail_worker, "claim_jobs", _claim)
    for name in ("complete_job", "requeue_job", "jobs_count"):
        monkeypatch.setattr(thumbnail_worker, name, _noop)
    monkeypatch.setattr(thumbnail_worker, "thumbnail_gallery", gallery)
    monkeypatch.setattr(thumbnail_worker, "_THUMB_IDLE_SECONDS", 0.0)
    monkeypatch.setattr(thumbnail_worker, "_THUMB_POLL_INTERVAL", 0.01)


@pytest.mark.asyncio
async def test_run_counters_do_not_accumulate(monkeypatch: pytest.MonkeyPatch) -> None:
    reasons: list[str] = []
    queue: list[tuple[int, int]] = []

    async def _one_failed_page(_gallery_id: int) -> tuple[int, int, int]:
        return 0, 1, 0

    _patch_worker(monkeypatch, reasons, queue, _one_failed_page)
    worker = asyncio.create_task(thumbnail_worker.thumbnail_worker_loop())
    try:
        for expected_runs in (1, 2):
            await asyncio.sleep(0.05)
            queue.append((expected_runs, 0))
            async with asyncio.timeout(5):
                while len(reasons) < expected_runs:
                    await asyncio.sleep(0.01)
    finally:
        worker.cancel()

    assert reasons == ["ok 0 fail 1", "ok 0 fail 1"]
