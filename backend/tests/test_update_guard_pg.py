import asyncio
import uuid
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from galleryvault.app.state import app_state
from galleryvault.config import get_settings
from galleryvault.db.models import (
    DownloadTask,
    FavoriteItem,
    Gallery,
    GalleryMetadata,
    GalleryUpdate,
)
from galleryvault.db.repositories.base import path_hash
from galleryvault.db.repositories.updates import GalleryUpdatesRepository
from galleryvault.services import deletion
from galleryvault.services.download import ingest_pump
from galleryvault.services.favorites_worker import FavoriteDownloadQueue
from galleryvault.services.maintain import updates_finalize
from galleryvault.services.updates_worker import (
    detect_gallery_updates,
    run_gallery_updates,
)


@dataclass
class _Lib:
    factory: async_sessionmaker
    root: Path
    title: str
    base_gid: int

    def old_gid(self, n: int = 0) -> int:
        return self.base_gid + 1 + n

    @property
    def new_gid(self) -> int:
        return self.base_gid

    def make_dir(self, gid: int) -> Path:
        path = self.root / f"{gid}-copy"
        path.mkdir()
        (path / "0001.jpg").write_bytes(b"page")
        return path

    async def add_gallery(self, gid: int) -> Path:
        path = self.make_dir(gid)
        async with self.factory() as session, session.begin():
            session.add(
                Gallery(
                    gid=gid,
                    token="tok",
                    title=self.title,
                    storage_path=str(path),
                    storage_type="folder",
                    path_hash=path_hash(path),
                    storage_signature="sig",
                    page_count=1,
                )
            )
        return path

    async def add_old(self, n: int = 0) -> Path:
        return await self.add_gallery(self.old_gid(n))

    async def favorite_new(self) -> None:
        async with self.factory() as session, session.begin():
            session.add(
                FavoriteItem(
                    favcat=0, gid=self.new_gid, token="tok", title=self.title, url="https://x/g"
                )
            )

    async def official_link(self, n: int = 0) -> None:
        async with self.factory() as session, session.begin():
            session.add(
                GalleryMetadata(
                    gid=self.new_gid,
                    token="tok",
                    title=self.title,
                    parent_gid=self.old_gid(n),
                )
            )

    async def favorites_monitor_download(self) -> None:
        item = SimpleNamespace(gid=self.new_gid, token="tok", title=self.title)
        async with self.factory() as session, session.begin():
            assert await FavoriteDownloadQueue(session).enqueue(item) is True

    async def ingest_new(self) -> Path:
        path = self.make_dir(self.new_gid)
        payload = {
            "path": str(path),
            "quality": "resample",
            "new_files": [],
            "tags": [],
            "file_size": 4,
            "title": self.title,
            "gid": self.new_gid,
            "token": "tok",
            "title_jpn": None,
            "category": "manga",
            "uploader": None,
            "rating": None,
            "pages": 1,
        }
        await ingest_pump.ingest_downloaded_gallery(
            ingest_pump.ingest_result_from_payload(payload), strict=True
        )
        return path

    async def set_task_status(self, status: str) -> None:
        async with self.factory() as session, session.begin():
            await session.execute(
                update(DownloadTask)
                .where(DownloadTask.gid == self.new_gid)
                .values(status=status)
            )

    async def row(self, n: int = 0) -> GalleryUpdate | None:
        async with self.factory() as session:
            return await session.scalar(
                select(GalleryUpdate).where(GalleryUpdate.old_gid == self.old_gid(n))
            )

    async def has_gallery(self, gid: int) -> bool:
        async with self.factory() as session:
            return await session.scalar(select(Gallery.id).where(Gallery.gid == gid)) is not None

    async def assert_kept(self, path: Path, n: int = 0, reason: str = "unconfirmed") -> None:
        assert await self.has_gallery(self.old_gid(n)), "old gallery row was deleted"
        assert (path / "0001.jpg").is_file(), "old files were deleted"
        row = await self.row(n)
        assert row is not None and row.status == "pending"
        assert (row.error_message or "").startswith(reason), row.error_message

    async def assert_replaced(self, path: Path, n: int = 0) -> None:
        assert not await self.has_gallery(self.old_gid(n))
        assert not path.exists()
        assert await self.row(n) is None


@pytest.fixture
async def lib(tmp_path: Path, monkeypatch):
    try:
        engine = create_async_engine(get_settings().database_url)
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Database connection unavailable: {exc}")

    factory = async_sessionmaker(engine, expire_on_commit=False)
    base_gid = 6_000_000 + uuid.uuid4().int % 900_000 * 10
    library = _Lib(factory, tmp_path, f"guard {uuid.uuid4().hex}", base_gid)

    monkeypatch.setattr(app_state, "session_factory", factory)
    monkeypatch.setattr(app_state, "settings", SimpleNamespace(auto_archive_downloads=False))
    monkeypatch.setattr(deletion, "_scan_roots_default", lambda: [str(tmp_path)])
    try:
        yield library
    finally:
        gids = list(range(base_gid, base_gid + 10))
        async with factory() as session, session.begin():
            for model in (Gallery, FavoriteItem, GalleryMetadata, DownloadTask):
                await session.execute(delete(model).where(model.gid.in_(gids)))
        await engine.dispose()


async def _run_finalize_loop_once(monkeypatch) -> None:
    ticks = iter([None])

    async def _sleep(_delay: float) -> None:
        try:
            next(ticks)
        except StopIteration:
            raise RuntimeError("stop-loop") from None

    monkeypatch.setattr(updates_finalize, "asyncio", SimpleNamespace(sleep=_sleep))
    with pytest.raises(RuntimeError, match="stop-loop"):
        await updates_finalize.gallery_updates_finalize_loop()
    monkeypatch.setattr(updates_finalize, "asyncio", asyncio)


@pytest.mark.parametrize("auto", [True, False], ids=["favorites-auto", "manual"])
async def test_title_match_download_keeps_old_copy(lib: _Lib, auto: bool):
    old = await lib.add_old()
    await lib.favorite_new()
    await detect_gallery_updates()
    if auto:
        await lib.favorites_monitor_download()

    await lib.ingest_new()

    await lib.assert_kept(old)


async def test_title_match_auto_download_keeps_old_copy_in_finalize_loop(lib: _Lib, monkeypatch):
    old = await lib.add_old()
    await lib.favorite_new()
    await detect_gallery_updates()
    await lib.favorites_monitor_download()
    await lib.add_gallery(lib.new_gid)
    await lib.set_task_status("success")

    await _run_finalize_loop_once(monkeypatch)

    await lib.assert_kept(old)


async def test_official_link_still_replaces(lib: _Lib):
    old = await lib.add_old()
    await lib.favorite_new()
    await detect_gallery_updates()
    await lib.official_link()
    await lib.favorites_monitor_download()

    new = await lib.ingest_new()

    await lib.assert_replaced(old)
    assert new.is_dir()


@pytest.mark.parametrize("archive", [False, True], ids=["download", "archive"])
async def test_user_update_replaces_after_ingest(lib: _Lib, archive: bool):
    old = await lib.add_old()
    await lib.favorite_new()
    await detect_gallery_updates()
    result = await run_gallery_updates([(await lib.row()).id], archive=archive)
    assert result["started"] == 1

    await lib.ingest_new()

    await lib.assert_replaced(old)


async def test_user_update_replaces_in_finalize_loop(lib: _Lib, monkeypatch):
    old = await lib.add_old()
    await lib.favorite_new()
    await detect_gallery_updates()
    await run_gallery_updates([(await lib.row()).id])
    await lib.add_gallery(lib.new_gid)
    await lib.set_task_status("success")

    await _run_finalize_loop_once(monkeypatch)

    await lib.assert_replaced(old)


async def test_user_update_replaces_when_new_copy_already_local(lib: _Lib):
    old = await lib.add_old()
    await lib.favorite_new()
    await detect_gallery_updates()
    await lib.ingest_new()
    await lib.assert_kept(old)

    result = await run_gallery_updates([(await lib.row()).id])

    assert result["started"] == 1
    await lib.assert_replaced(old)


async def test_many_to_one_replaces_only_the_officially_linked(lib: _Lib):
    linked = await lib.add_old(0)
    other = await lib.add_old(1)
    await lib.favorite_new()
    await detect_gallery_updates()
    await lib.official_link(0)

    await lib.ingest_new()

    await lib.assert_replaced(linked, 0)
    await lib.assert_kept(other, 1, reason="ambiguous")


async def test_many_to_one_replaces_only_the_row_the_user_forced(lib: _Lib):
    chosen = await lib.add_old(0)
    other = await lib.add_old(1)
    await lib.favorite_new()
    await detect_gallery_updates()
    result = await run_gallery_updates([(await lib.row(0)).id], force=True)
    assert result["started"] == 1
    await detect_gallery_updates()

    await lib.ingest_new()

    await lib.assert_replaced(chosen, 0)
    await lib.assert_kept(other, 1, reason="ambiguous")


async def test_rescan_after_chosen_is_trashed_does_not_enrol_new_match_into_user_download(lib: _Lib):
    await lib.add_old(0)
    await lib.favorite_new()
    await detect_gallery_updates()
    await run_gallery_updates([(await lib.row(0)).id])
    async with lib.factory() as session, session.begin():
        await session.execute(
            update(Gallery).where(Gallery.gid == lib.old_gid(0)).values(trashed=True)
        )
    late = await lib.add_old(1)
    await detect_gallery_updates()

    await lib.ingest_new()

    await lib.assert_kept(late, 1, reason="ambiguous")


async def test_ignore_withdraws_the_user_update(lib: _Lib):
    old = await lib.add_old()
    await lib.favorite_new()
    await detect_gallery_updates()
    update_id = (await lib.row()).id
    await run_gallery_updates([update_id])
    async with lib.factory() as session, session.begin():
        repo = GalleryUpdatesRepository(session)
        assert await repo.mark_ignored([update_id]) == 1
        assert await repo.unignore([update_id]) == 1

    await lib.ingest_new()

    await lib.assert_kept(old)
