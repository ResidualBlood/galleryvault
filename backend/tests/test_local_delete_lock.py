"""The global local-delete lock (docs/specs/dedup-series.md §13.4, assertion 24).

Every file touched here is created by the test under ``tmp_path``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import threading
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from galleryvault.app.main import app
from galleryvault.app.routers import galleries as galleries_package
from galleryvault.app.routers.galleries import delete as delete_routes
from galleryvault.app.routers.galleries import listing as listing_routes
from galleryvault.app.schemas import BulkDeleteRequest, FilteredDeleteRequest
from galleryvault.app.state import app_state
from galleryvault.config import Settings, get_settings
from galleryvault.db.models import FavoriteItem, Gallery, GalleryUpdate
from galleryvault.db.repository import FavoritesRepository, GalleryRepository
from galleryvault.db.session import release_session
from galleryvault.services import deletion
from galleryvault.services.cold import orchestrate
from galleryvault.services.deletion import (
    LocalDeleteBusy,
    LocalDeleteLockLost,
    local_delete_lock,
)
from galleryvault.services.favorites_mutations import MutationDeps, remove_favorites
from galleryvault.services.library import LibraryDeps, run_filtered_delete
from galleryvault.services.library import deletion as filtered_module
from galleryvault.services.maintain import updates_finalize

SHORT = 0.3


@pytest.fixture
def private_lock_key(monkeypatch) -> None:
    # xdist workers share one database, and these tests count and kill lock holders.
    monkeypatch.setattr(deletion, "_LOCK_KEY", deletion._LOCK_KEY + os.getpid())


@pytest.fixture
async def admin(private_lock_key):
    engine = create_async_engine(get_settings().database_url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as conn:
            yield conn
    except OSError as exc:
        pytest.skip(f"Database connection unavailable: {exc}")
    finally:
        await engine.dispose()


async def _lock_holders(conn) -> list[tuple[int, str]]:
    rows = await conn.execute(
        text(
            "SELECT a.pid, a.state FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid "
            "WHERE l.locktype = 'advisory' AND l.granted AND l.objsubid = 1 "
            "AND l.classid::bigint = :high AND l.objid::bigint = :low "
            "AND a.datname = current_database()"
        ),
        {"high": deletion._LOCK_KEY >> 32, "low": deletion._LOCK_KEY & 0xFFFFFFFF},
    )
    return [(row.pid, row.state) for row in rows]


async def _try_in_other_task() -> None:
    async def attempt() -> None:
        async with local_delete_lock(timeout=SHORT):
            pass

    await asyncio.create_task(attempt())


async def test_same_task_reenters_without_a_second_connection(admin) -> None:
    async with local_delete_lock() as outer:
        async with local_delete_lock(timeout=SHORT) as inner:
            assert inner is outer
        await outer.ensure_held()
        assert len(await _lock_holders(admin)) == 1
    assert await _lock_holders(admin) == []


async def test_another_task_is_refused_until_release(admin) -> None:
    held = asyncio.Event()
    release = asyncio.Event()

    async def holder() -> None:
        async with local_delete_lock():
            held.set()
            await release.wait()

    task = asyncio.create_task(holder())
    await held.wait()
    with pytest.raises(LocalDeleteBusy):
        async with local_delete_lock(timeout=SHORT):
            pass
    release.set()
    await task
    async with local_delete_lock(timeout=SHORT):
        pass


async def test_child_task_does_not_inherit_the_lock(admin) -> None:
    async with local_delete_lock():
        with pytest.raises(LocalDeleteBusy):
            await _try_in_other_task()
    await _try_in_other_task()


async def test_child_task_outliving_the_holder_takes_its_own_lock(admin) -> None:
    released = asyncio.Event()
    seen: list[int] = []

    async def late() -> None:
        await released.wait()
        async with local_delete_lock(timeout=SHORT) as lock:
            await lock.ensure_held()
            seen.append(len(await _lock_holders(admin)))

    async with local_delete_lock():
        task = asyncio.create_task(late())
    released.set()
    await task
    assert seen == [1]


async def test_holder_stays_outside_a_transaction(admin, monkeypatch) -> None:
    # Holding for minutes must not trip the server's idle-in-transaction reaper.
    monkeypatch.setitem(deletion._LOCK_SERVER_SETTINGS, "idle_in_transaction_session_timeout", "100")
    async with local_delete_lock() as lock:
        await asyncio.sleep(0.5)
        await lock.ensure_held()
        assert [state for _, state in await _lock_holders(admin)] == ["idle"]
        with pytest.raises(LocalDeleteBusy):
            await _try_in_other_task()


async def test_dropped_connection_is_noticed(admin) -> None:
    async with local_delete_lock() as lock:
        ((pid, _),) = await _lock_holders(admin)
        await admin.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": pid})
        await asyncio.sleep(0.2)
        with pytest.raises(LocalDeleteLockLost):
            await lock.ensure_held()
        assert lock.lost
    async with local_delete_lock(timeout=SHORT):
        pass


async def test_live_connection_without_the_lock_is_noticed(admin) -> None:
    async with local_delete_lock() as lock:
        await lock._connection.execute(text("SELECT pg_advisory_unlock_all()"))
        with pytest.raises(LocalDeleteLockLost):
            await lock.ensure_held()


async def test_released_lock_does_not_claim_to_be_held(admin) -> None:
    async with local_delete_lock() as lock:
        pass
    with pytest.raises(LocalDeleteLockLost):
        await lock.ensure_held()


# --- the entries of the §13.4 table -------------------------------------


class World:
    """Real rows in the test database pointing at files this test created."""

    def __init__(self, tmp_path: Path, factory) -> None:
        self.factory = factory
        self.root = tmp_path
        self.library = tmp_path / "library"
        self.library.mkdir()
        self.uploader = f"lock-test-{uuid.uuid4().hex[:10]}"
        self._next_gid = 1_000_000_000 + uuid.uuid4().int % 500_000_000
        self.gallery_ids: list[int] = []
        self.gids: list[int] = []

    def new_gid(self) -> int:
        self._next_gid += 1
        self.gids.append(self._next_gid)
        return self._next_gid

    def write(self, name: str, pages: list[bytes], kind: str) -> Path:
        if kind == "folder":
            path = self.library / name
            path.mkdir()
            for index, data in enumerate(pages, 1):
                (path / f"{index:03}.jpg").write_bytes(data)
        else:
            path = self.library / f"{name}.cbz"
            with zipfile.ZipFile(path, "w") as archive:
                for index, data in enumerate(pages, 1):
                    archive.writestr(f"{index:03}.jpg", data)
        return path

    async def gallery(
        self,
        pages: list[bytes] | None = None,
        *,
        kind: str = "cbz",
        path: Path | None = None,
        storage_type: str | None = None,
        **fields,
    ) -> SimpleNamespace:
        gid = self.new_gid()
        pages = pages if pages is not None else [f"page-{gid}-{i}".encode() for i in range(3)]
        path = path or self.write(str(gid), pages, kind)
        row = Gallery(
            gid=gid,
            token="tok",
            title=f"made-up {gid}",
            uploader=self.uploader,
            storage_type=storage_type or ("folder" if path.is_dir() else "cbz"),
            storage_path=str(path),
            path_hash=uuid.uuid4().hex,
            storage_signature="sig",
            page_count=len(pages),
            expunged=False,
            trashed=False,
            **fields,
        )
        async with self.factory() as session, session.begin():
            session.add(row)
        self.gallery_ids.append(row.id)
        return SimpleNamespace(id=row.id, gid=gid, path=path, pages=pages)

    async def row(self, gallery_id: int) -> Gallery | None:
        async with self.factory() as session:
            return await session.get(Gallery, gallery_id)

    async def cleanup(self) -> None:
        async with self.factory() as session, session.begin():
            await session.execute(delete(GalleryUpdate).where(GalleryUpdate.old_gid.in_(self.gids)))
            await session.execute(delete(FavoriteItem).where(FavoriteItem.gid.in_(self.gids)))
            await session.execute(delete(Gallery).where(Gallery.gid.in_(self.gids)))


@pytest.fixture
async def world(private_lock_key, admin, tmp_path):
    engine = create_async_engine(get_settings().database_url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    made = World(tmp_path, factory)
    app_state.settings = Settings(
        auth_required=False,
        auth_secret="lock-test-secret",
        library_roots=[str(made.library)],
        download_root=str(tmp_path / "downloads"),
        cold_storage_root="",
        archive_roots=[],
    )
    app_state.session_factory = factory
    try:
        yield made
    finally:
        await made.cleanup()
        await engine.dispose()


@pytest.fixture
def short_wait(monkeypatch):
    monkeypatch.setitem(local_delete_lock.__wrapped__.__kwdefaults__, "timeout", SHORT)


@contextlib.asynccontextmanager
async def held_elsewhere():
    """Another request owns the delete lock for the duration of the block."""
    held, release = asyncio.Event(), asyncio.Event()

    async def holder() -> None:
        async with local_delete_lock(timeout=10):
            held.set()
            await release.wait()

    task = asyncio.create_task(holder())
    await held.wait()
    try:
        yield
    finally:
        release.set()
        await task


async def _assert_untouched(world: World, *galleries) -> None:
    for gallery in galleries:
        row = await world.row(gallery.id)
        assert row is not None and not row.trashed
        assert gallery.path.exists()


async def _delete_single(world, galleries):
    async with world.factory() as session:
        await delete_routes.delete_gallery(galleries[0].id, delete_files=True, session=session)


async def _delete_trash(world, galleries):
    async with world.factory() as session:
        await delete_routes.delete_gallery(galleries[0].id, delete_files=False, session=session)


async def _delete_bulk(world, galleries):
    await delete_routes.delete_galleries_bulk(
        BulkDeleteRequest(ids=[g.id for g in galleries], delete_files=True)
    )


async def _purge(world, galleries):
    await listing_routes.purge_galleries(
        BulkDeleteRequest(ids=[g.id for g in galleries], delete_files=True)
    )


async def _delete_filtered(world, galleries):
    deps = LibraryDeps(
        repo_factory=GalleryRepository,
        delete_local=deletion.delete_galleries_local,
        record_delete_log=lambda *_: None,
    )
    async with world.factory() as session:
        await run_filtered_delete(
            deps, session, FilteredDeleteRequest(uploader=world.uploader, delete_files=True)
        )


GALLERY_ENTRIES = [_delete_single, _delete_trash, _delete_bulk, _purge, _delete_filtered]


@pytest.mark.parametrize("entry", GALLERY_ENTRIES)
async def test_busy_gallery_deletion_touches_nothing(world, short_wait, entry) -> None:
    galleries = [await world.gallery(), await world.gallery()]
    async with held_elsewhere():
        with pytest.raises(LocalDeleteBusy):
            await entry(world, galleries)
    await _assert_untouched(world, *galleries)


@pytest.mark.parametrize("entry", [_delete_bulk, _purge, _delete_filtered])
async def test_multi_chunk_request_keeps_one_lock(world, monkeypatch, short_wait, entry) -> None:
    galleries = [await world.gallery(), await world.gallery()]

    def one_by_one(values):
        return [[value] for value in values]

    for module in (delete_routes, listing_routes, filtered_module):
        monkeypatch.setattr(module, "_chunked", one_by_one)

    real = deletion.delete_galleries_local
    between: list[bool] = []

    async def spy(ids, **kwargs):
        result = await real(ids, **kwargs)
        try:
            await _try_in_other_task()
            between.append(False)
        except LocalDeleteBusy:
            between.append(True)
        return result

    monkeypatch.setattr(galleries_package, "delete_galleries_local", spy)
    monkeypatch.setattr(deletion, "delete_galleries_local", spy)
    await entry(world, galleries)
    assert between == [True, True]
    assert not any(g.path.exists() for g in galleries)


async def test_busy_is_answered_with_409_delete_busy(world, short_wait) -> None:
    gallery = await world.gallery()
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as client,
        held_elsewhere(),
    ):
        response = await client.post(
            "/api/galleries/delete-bulk", json={"ids": [gallery.id], "delete_files": True}
        )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "delete_busy"
    await _assert_untouched(world, gallery)


class _Cloud:
    """Stands in for the EH client manager; records what reaches the cloud."""

    def __init__(self, during=None) -> None:
        self.removed: list[int] = []
        self.during = during

    @contextlib.asynccontextmanager
    async def client_context(self, settings=None):
        yield self

    async def remove_favorites(self, gids):
        self.removed.extend(gids)
        if self.during is not None:
            await self.during()
        return []


async def _remove_favorite(world, cloud, gid: int, **flags):
    body = SimpleNamespace(
        gids=[gid], delete_local=False, delete_files=False, delete_all_copies=False
    )
    vars(body).update(flags)
    deps = MutationDeps(
        favorites_repo=FavoritesRepository,
        gallery_repo=GalleryRepository,
        delete_local=deletion.delete_galleries_local,
        release_session=release_session,
        logger=logging.getLogger(__name__),
    )
    async with world.factory() as session:
        return await remove_favorites(
            body, session=session, eh_client_mgr=cloud, settings=app_state.settings, deps=deps
        )


async def test_busy_favorite_removal_never_reaches_the_cloud(world, short_wait) -> None:
    gallery = await world.gallery()
    cloud = _Cloud()
    async with held_elsewhere():
        for flag in ("delete_local", "delete_files"):
            with pytest.raises(LocalDeleteBusy):
                await _remove_favorite(world, cloud, gallery.gid, **{flag: True})
        assert cloud.removed == []
        # Removing from the cloud alone deletes nothing and needs no lock.
        await _remove_favorite(world, cloud, gallery.gid)
    assert cloud.removed == [gallery.gid]
    await _assert_untouched(world, gallery)


async def test_favorite_removal_holds_the_lock_across_the_cloud_call(world, short_wait) -> None:
    gallery = await world.gallery()

    async def during() -> None:
        with pytest.raises(LocalDeleteBusy):
            await _try_in_other_task()

    await _remove_favorite(world, _Cloud(during), gallery.gid, delete_local=True)


async def _pending_update(world) -> tuple[SimpleNamespace, SimpleNamespace, int]:
    old = await world.gallery()
    new = await world.gallery()
    async with world.factory() as session, session.begin():
        row = GalleryUpdate(
            gallery_id=old.id,
            old_gid=old.gid,
            new_gid=new.gid,
            new_token="tok",
            title="made-up",
            favcat=1,
            status="downloading",
        )
        session.add(row)
    return old, new, row.id


async def test_finalize_loop_retries_an_update_that_never_had_a_download(
    world, short_wait, monkeypatch
) -> None:
    monkeypatch.setattr(updates_finalize, "record_gallery_update_log", lambda *_: None)
    old, new, update_id = await _pending_update(world)
    ref = SimpleNamespace(id=update_id, gallery_id=old.id, new_gid=new.gid)
    async with held_elsewhere():
        with pytest.raises(LocalDeleteBusy):
            await updates_finalize.finalize_gallery_update(ref)
    real_sleep, rounds = asyncio.sleep, []

    async def one_round(seconds, *args):
        if seconds != 30:
            return await real_sleep(seconds, *args)
        rounds.append(seconds)
        if len(rounds) > 1:
            raise RuntimeError("stop-loop")

    monkeypatch.setattr(updates_finalize.asyncio, "sleep", one_round)
    with pytest.raises(RuntimeError, match="stop-loop"):
        await updates_finalize.gallery_updates_finalize_loop()
    assert not old.path.exists() and new.path.exists()


async def test_busy_update_finalize_stays_downloading(world, short_wait, monkeypatch) -> None:
    monkeypatch.setattr(updates_finalize, "record_gallery_update_log", lambda *_: None)
    old, new, update_id = await _pending_update(world)
    ref = SimpleNamespace(id=update_id, gallery_id=old.id, new_gid=new.gid)
    async with held_elsewhere():
        with pytest.raises(LocalDeleteBusy):
            await updates_finalize.finalize_gallery_update(ref)
    await _assert_untouched(world, old, new)
    async with world.factory() as session:
        update = await session.get(GalleryUpdate, update_id)
    assert update.status == "downloading"
    assert update.error_message

    assert await updates_finalize.finalize_gallery_update(ref) is None
    assert not old.path.exists() and new.path.exists()


async def test_update_finalize_keeps_the_old_file_once_the_lock_is_lost(
    world, monkeypatch
) -> None:
    logged: list[dict] = []
    monkeypatch.setattr(updates_finalize, "record_gallery_update_log", logged.extend)
    old, new, update_id = await _pending_update(world)
    real = deletion.DeleteLock.ensure_held
    checks = 0

    async def lost_after_commit(self):
        nonlocal checks
        checks += 1
        if checks > 1:
            self.lost = True
        await real(self)

    monkeypatch.setattr(deletion.DeleteLock, "ensure_held", lost_after_commit)
    await updates_finalize.finalize_gallery_update(
        SimpleNamespace(id=update_id, gallery_id=old.id, new_gid=new.gid)
    )
    assert old.path.exists()
    assert logged[0]["failed_paths"] == [str(old.path)]


def _terminate_lock_holder() -> None:
    async def run() -> None:
        engine = create_async_engine(get_settings().database_url, isolation_level="AUTOCOMMIT")
        async with engine.connect() as conn:
            for pid, _ in await _lock_holders(conn):
                await conn.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": pid})
        await engine.dispose()

    with ThreadPoolExecutor(1) as pool:
        pool.submit(asyncio.run, run()).result()
    time.sleep(0.2)


async def test_no_file_is_deleted_after_the_lock_connection_drops(world) -> None:
    first, second = await world.gallery(), await world.gallery()

    def delete_then_drop(path: Path) -> bool:
        path.unlink()
        _terminate_lock_holder()
        return True

    results = await deletion.delete_galleries_local(
        [first.id, second.id], delete_files=True, delete_all_copies=False, delete_fn=delete_then_drop
    )
    assert not first.path.exists()
    assert second.path.exists()
    assert results[1]["failed_paths"] == [str(second.path)]
    row = await world.row(second.id)
    assert row is not None and row.trashed


async def _archive(world, gallery, cold: Path) -> Path:
    dest = await orchestrate.archive_one(
        gallery.id, cold_root=cold, delete_source=True, session_factory=world.factory
    )
    assert dest is not None and dest.exists()
    return dest


@pytest.fixture
def cold(world, tmp_path) -> Path:
    root = tmp_path / "cold"
    root.mkdir()
    app_state.settings.cold_storage_root = str(root)
    return root


async def test_busy_lock_keeps_the_archived_source_for_good(
    world, cold, short_wait, caplog
) -> None:
    first, second = await world.gallery(kind="cbz"), await world.gallery(kind="cbz")
    async with held_elsewhere():
        with caplog.at_level(logging.WARNING):
            await asyncio.wait_for(_archive(world, first, cold), timeout=10)
    assert first.path.exists()
    assert str(first.path) in caplog.text
    # Nothing is queued: whatever is at that path later is never deleted on its behalf.
    await _archive(world, second, cold)
    assert first.path.exists() and not second.path.exists()


async def test_archive_verification_runs_off_the_event_loop(world, cold, monkeypatch) -> None:
    threads: list[threading.Thread] = []
    real = orchestrate.may_delete_copy

    def spy(*args, **kwargs):
        threads.append(threading.current_thread())
        return real(*args, **kwargs)

    monkeypatch.setattr(orchestrate, "may_delete_copy", spy)
    gallery = await world.gallery(kind="cbz")
    await _archive(world, gallery, cold)
    assert not gallery.path.exists()
    assert threads and threading.main_thread() not in threads


async def _leftover(world, cold: Path, source_pages: list[bytes]) -> tuple[Path, Path]:
    """A source folder left in the library although its gallery now lives in cold storage."""
    pages = [b"cold page one", b"cold page two"]
    packed = world.write("packed", pages, "cbz").replace(cold / "packed.cbz")
    gallery = await world.gallery(pages, path=packed)
    source = world.library / f"{gallery.gid}-left"
    source.mkdir()
    for index, data in enumerate(source_pages, 1):
        (source / f"{index:03}.jpg").write_bytes(data)
    return source, packed


async def test_batch_purge_takes_the_delete_lock(world, cold, short_wait) -> None:
    source, _ = await _leftover(world, cold, [b"cold page one", b"cold page two"])
    async with held_elsewhere():
        assert await orchestrate.purge_archived_sources_internal(world.factory) == 0
    assert source.exists()
    assert await orchestrate.purge_archived_sources_internal(world.factory) == 1
    assert not source.exists()


async def test_changed_source_is_not_covered_by_an_equal_page_count(world, cold) -> None:
    source, packed = await _leftover(world, cold, [b"cold page one", b"a better scan"])
    assert not orchestrate.may_delete_copy(packed, source)
    assert await orchestrate.purge_archived_sources_internal(world.factory) == 0
    assert (source / "002.jpg").read_bytes() == b"a better scan"


async def test_a_nested_page_the_cold_copy_lacks_keeps_the_source(world, cold) -> None:
    source, packed = await _leftover(world, cold, [b"cold page one", b"cold page two"])
    (source / "extra").mkdir()
    (source / "extra" / "003.jpg").write_bytes(b"only here")
    assert not orchestrate.may_delete_copy(packed, source)


async def test_purge_rechecks_that_no_gallery_took_the_folder(world, cold, monkeypatch) -> None:
    source, _ = await _leftover(world, cold, [b"cold page one", b"cold page two"])
    real = orchestrate.local_delete_lock

    @contextlib.asynccontextmanager
    async def restored_meanwhile():
        await world.gallery(path=source)
        async with real() as lock:
            yield lock

    monkeypatch.setattr(orchestrate, "local_delete_lock", restored_meanwhile)
    assert await orchestrate.purge_archived_sources_internal(world.factory) == 0
    assert source.exists()
