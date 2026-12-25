import asyncio
import io
import json
import uuid
import zipfile
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from PIL import Image
from sqlalchemy import select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from galleryvault.app.routers.downloads import (
    cancel_download,
    clear_success_downloads,
    create_download,
    delete_download_task,
    retry_download,
)
from galleryvault.app.schemas import DownloadRequest as EnqueueBody
from galleryvault.app.state import app_state
from galleryvault.config import get_settings
from galleryvault.db.models import (
    Base,
    DownloadTask,
    FavoriteItem,
    Gallery,
    GalleryMetadata,
    GalleryUpdate,
)
from galleryvault.db.repositories.base import path_hash
from galleryvault.db.repositories.downloads import DownloadRepository
from galleryvault.db.repositories.updates import GalleryUpdatesRepository
from galleryvault.scanners.base import GalleryMeta, PageInfo
from galleryvault.services import deletion
from galleryvault.services.download import ingest_pump
from galleryvault.services.download.attempt import run_download
from galleryvault.services.download_prepare import prepare_galleries
from galleryvault.services.downloader import Downloader
from galleryvault.services.downloader import DownloadTask as DownloadRequest
from galleryvault.services.eh_client import EhClient, GalleryGoneError, GalleryPageData
from galleryvault.services.eh_metadata import enrich_html_newer
from galleryvault.services.favorites_worker import FavoriteDownloadQueue
from galleryvault.services.ingest import GalleryIngestService
from galleryvault.services.maintain import updates_detect, updates_finalize
from galleryvault.services.updates_worker import (
    detect_gallery_updates,
    finalize_updates_for_new_gid,
    run_gallery_updates,
)

NEW_GID = 1000
OTHER_GID = 3000
PAID_URL = "https://e-hentai.org/paid.zip"
NEWEST_GID = 2000
TITLE = "guard title"


def _old_gid(n: int) -> int:
    return NEW_GID + 1 + n


def _gallery_html(gid: int, newer: list[int]) -> str:
    links = "".join(
        f'<a href="https://e-hentai.org/g/{n}/{n:010x}/">newer</a>, added<br />' for n in newer
    )
    notice = f'<div id="gnd">{links}</div>' if newer else ""
    page = f"https://e-hentai.org/s/{'a' * 10}/{gid}-1"
    return f'<h1 id="gn">{TITLE}</h1>{notice}<a href="{page}">1</a>'


class _Site(EhClient):
    def __init__(self, settings, newer: dict[int, list[int]]) -> None:
        super().__init__(settings, transport=httpx.MockTransport(self._serve))
        self.newer = newer
        self.expunged = False
        self.gdata_failures = 0
        self.purchases: list[str] = []
        self.zip_downloads: list[str] = []

    def _serve(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api.php":
            if self.gdata_failures:
                self.gdata_failures -= 1
                return httpx.Response(500)
            found = [
                {
                    "gid": gid,
                    "token": token,
                    "title": TITLE,
                    "filecount": "1",
                    "expunged": self.expunged,
                }
                for gid, token in json.loads(request.content)["gidlist"]
            ]
            return httpx.Response(200, json={"gmetadata": found})
        gid = int(request.url.path.split("/")[2])
        return httpx.Response(200, text=_gallery_html(gid, self.newer.get(gid, [])))

    async def resolve_page(self, gid, page, showkey=None, *, skip_hath=False):
        return GalleryPageData(page.index, page.url, page.token, "https://img.test/1.jpg")

    async def download_image_with_metadata(self, url: str) -> tuple[bytes, str]:
        return b"\xff\xd8\xff\xe0" + b"\x00" * 20, "image/jpeg"

    async def fetch_archive_info(self, gid: int, token: str):
        self.purchases.append(f"info {gid}")
        return SimpleNamespace(
            funds=1000, resample_cost=10, resample_url="https://e-hentai.org/archiver.php?or=k"
        )

    async def request_archive(self, url: str, dltype: str) -> str:
        self.purchases.append(url)
        return "https://e-hentai.org/charged-again.zip"

    async def download_archive(self, url: str, dest: Path, cb=None) -> int:
        self.zip_downloads.append(url)
        image, archive = io.BytesIO(), io.BytesIO()
        Image.new("RGB", (8, 8)).save(image, "JPEG")
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("1.jpg", image.getvalue())
        dest.write_bytes(archive.getvalue())
        return len(archive.getvalue())


@dataclass
class _Lib:
    factory: async_sessionmaker
    root: Path

    def make_dir(self, name: str) -> Path:
        path = self.root / name
        path.mkdir()
        (path / "0001.jpg").write_bytes(b"page")
        return path

    async def add_gallery(self, gid: int, path: Path | None = None) -> Path:
        path = path or self.make_dir(f"{gid}-copy")
        async with self.factory() as session, session.begin():
            session.add(
                Gallery(
                    gid=gid,
                    token="tok",
                    title=TITLE,
                    storage_path=str(path),
                    storage_type="folder",
                    path_hash=path_hash(path) if gid != NEW_GID else path_hash(path / str(gid)),
                    storage_signature="sig",
                    page_count=1,
                )
            )
        return path

    async def add_old(self, n: int = 0) -> Path:
        return await self.add_gallery(_old_gid(n))

    async def favorite_new(self) -> None:
        async with self.factory() as session, session.begin():
            session.add(
                FavoriteItem(favcat=0, gid=NEW_GID, token="tok", title=TITLE, url="https://x/g")
            )

    async def link(self, *, parent_of_new: int | None = None, newer_of_old: int | None = None):
        async with self.factory() as session, session.begin():
            if parent_of_new is not None:
                session.add(
                    GalleryMetadata(gid=NEW_GID, token="tok", title=TITLE, parent_gid=parent_of_new)
                )
            if newer_of_old is not None:
                session.add(
                    GalleryMetadata(gid=newer_of_old, token="tok", title=TITLE, newer_gid=NEW_GID)
                )

    async def detected(self, *olds: int) -> list[Path]:
        paths = [await self.add_old(n) for n in olds or (0,)]
        await self.favorite_new()
        await detect_gallery_updates()
        return paths

    async def favorites_monitor_download(self) -> None:
        item = SimpleNamespace(gid=NEW_GID, token="tok", title=TITLE)
        async with self.factory() as session, session.begin():
            assert await FavoriteDownloadQueue(session).enqueue(item) is True

    async def manual_download(self) -> None:
        async with self.factory() as session, session.begin():
            assert await DownloadRepository(session).create(NEW_GID, "tok", TITLE, "favorite")

    async def ingest_new(self) -> Path:
        path = self.make_dir(f"{NEW_GID}-download")
        payload = {
            "path": str(path),
            "quality": "resample",
            "new_files": [],
            "tags": [],
            "file_size": 4,
            "title": TITLE,
            "gid": NEW_GID,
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

    async def rescan(self, path: Path, gid: int) -> None:
        meta = GalleryMeta(
            title="another work",
            path=path,
            storage_type="folder",
            pages=[PageInfo(0, "0001.jpg", "jpg", 4, 1)],
            gid=gid,
            token="tok",
            storage_signature=f"sig-{gid}",
        )
        async with self.factory() as session, session.begin():
            await GalleryIngestService(session).ingest([meta])

    def settings(self, monkeypatch):
        settings = get_settings().model_copy(
            update={"download_root": str(self.root / "downloads"), "auto_archive_downloads": False}
        )
        monkeypatch.setattr(app_state, "settings", settings)
        return settings

    def site(self, monkeypatch) -> _Site:
        settings = self.settings(monkeypatch)
        site = _Site(settings, {NEW_GID: [NEWEST_GID]})
        monkeypatch.setattr(app_state, "eh_client", site)
        monkeypatch.setattr(app_state, "downloader", Downloader(site, settings.download_root))
        return site

    async def download(self, mode: str) -> DownloadTask:
        async with self.factory() as session, session.begin():
            task = await session.scalar(select(DownloadTask).where(DownloadTask.gid == NEW_GID))
            if task is None:
                task = await DownloadRepository(session).create(NEW_GID, "tok", TITLE, mode)
        await run_download(
            DownloadRequest(NEW_GID, "tok", TITLE, task.id, task.max_retries, task.mode)
        )
        await ingest_pump.run_pending_ingest_once()
        async with self.factory() as session:
            return await session.get(DownloadTask, task.id)

    async def stored_newer(self) -> tuple[int | None, bool]:
        async with self.factory() as session:
            stored = await session.get(GalleryMetadata, NEW_GID)
            return stored.newer_gid, stored.is_replaced

    async def apply(self, monkeypatch, event: str) -> None:
        async with self.factory() as session:
            task_ids = list(
                await session.scalars(
                    select(DownloadTask.id)
                    .where(DownloadTask.gid == NEW_GID)
                    .order_by(DownloadTask.id)
                )
            )
        routes = {
            "cancel_task": (cancel_download, -1),
            "delete_task": (delete_download_task, -1),
            "delete_replaced_task": (delete_download_task, 0),
            "retry_task": (retry_download, -1),
        }
        if event in routes:
            route, which = routes[event]
            async with self.factory() as session:
                await route(task_ids[which], session)
        elif event == "clear_success":
            async with self.factory() as session:
                await clear_success_downloads(session)
        elif event == "restart":
            async with self.factory() as session, session.begin():
                assert await DownloadRepository(session).recover_orphans() == 1
        elif event.startswith("task_"):
            await self.set_task_status(event.removeprefix("task_"))
        elif event == "loop":
            await _run_finalize_loop_once(monkeypatch)
        elif event == "click":
            await self.click()
        elif event == "auto_download":
            await self.favorites_monitor_download()
        elif event == "ignore":
            await self.ignore()
        elif event == "restore":
            update_id = (await self.row()).id
            async with self.factory() as session, session.begin():
                assert await GalleryUpdatesRepository(session).unignore([update_id]) == 1
        else:
            raise AssertionError(event)

    async def set_task_status(self, status: str) -> None:
        async with self.factory() as session, session.begin():
            await session.execute(
                update(DownloadTask).where(DownloadTask.gid == NEW_GID).values(status=status)
            )

    async def set_row(self, n: int = 0, **values) -> None:
        async with self.factory() as session, session.begin():
            await session.execute(
                update(GalleryUpdate).where(GalleryUpdate.old_gid == _old_gid(n)).values(**values)
            )

    async def row(self, n: int = 0) -> GalleryUpdate | None:
        async with self.factory() as session:
            return await session.scalar(
                select(GalleryUpdate).where(GalleryUpdate.old_gid == _old_gid(n))
            )

    async def click(self, *olds: int, **options) -> dict[str, int]:
        ids = [(await self.row(n)).id for n in olds or (0,)]
        return await run_gallery_updates(ids, **options)

    async def ignore(self, n: int = 0) -> None:
        update_id = (await self.row(n)).id
        async with self.factory() as session, session.begin():
            assert await GalleryUpdatesRepository(session).mark_ignored([update_id]) == 1

    async def has_gallery(self, gid: int) -> bool:
        async with self.factory() as session:
            return await session.scalar(select(Gallery.id).where(Gallery.gid == gid)) is not None

    async def assert_kept(
        self, path: Path, n: int = 0, *, status: str = "pending", reason: str = "unconfirmed"
    ) -> None:
        assert await self.has_gallery(_old_gid(n)), "old gallery row was deleted"
        assert (path / "0001.jpg").is_file(), "old files were deleted"
        row = await self.row(n)
        assert row is not None and row.status == status, row and row.status
        assert (row.error_message or "").startswith(reason), row.error_message

    async def assert_replaced(self, path: Path, n: int = 0) -> None:
        assert not await self.has_gallery(_old_gid(n))
        assert not path.exists()
        assert await self.row(n) is None


@pytest.fixture
async def lib(tmp_path: Path, monkeypatch):
    server = make_url(get_settings().database_url)
    admin = create_async_engine(server, isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        await admin.dispose()
        pytest.skip(f"Database connection unavailable: {exc}")

    database = f"gv_update_guard_{uuid.uuid4().hex[:12]}"
    async with admin.connect() as conn:
        await conn.execute(text(f"CREATE DATABASE {database}"))
    engine = create_async_engine(server.set(database=database))
    try:
        async with engine.begin() as conn:
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
            await conn.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        monkeypatch.setattr(app_state, "session_factory", factory)
        monkeypatch.setattr(app_state, "worker_engine", None)
        monkeypatch.setattr(app_state, "worker_session_factory", None)
        monkeypatch.setattr(app_state.task_manager, "session_factory", factory)
        monkeypatch.setattr(app_state.task_manager, "_cancelled_tasks", set())
        monkeypatch.setattr(app_state.task_manager, "_cancelled_order", deque())
        monkeypatch.setattr(app_state, "settings", SimpleNamespace(auto_archive_downloads=False))
        monkeypatch.setattr(deletion, "_scan_roots_default", lambda: [str(tmp_path)])
        yield _Lib(factory, tmp_path)
    finally:
        await engine.dispose()
        async with admin.connect() as conn:
            await conn.execute(text(f"DROP DATABASE {database} WITH (FORCE)"))
        await admin.dispose()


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


def _ignore_right_before_finalize(monkeypatch, lib: _Lib, module) -> None:
    finalize = updates_finalize.finalize_gallery_update

    async def _finalize(row, **kwargs):
        await lib.ignore()
        return await finalize(row, **kwargs)

    monkeypatch.setattr(module, "finalize_gallery_update", _finalize)


@pytest.mark.parametrize("auto", [True, False], ids=["favorites-auto", "manual"])
async def test_title_match_download_keeps_old_copy(lib: _Lib, auto: bool):
    (old,) = await lib.detected()
    if auto:
        await lib.favorites_monitor_download()

    await lib.ingest_new()

    await lib.assert_kept(old)


async def test_title_match_auto_download_keeps_old_copy_in_finalize_loop(lib: _Lib, monkeypatch):
    (old,) = await lib.detected()
    await lib.favorites_monitor_download()
    await lib.add_gallery(NEW_GID)
    await lib.set_task_status("success")

    await _run_finalize_loop_once(monkeypatch)

    await lib.assert_kept(old)


async def test_official_parent_link_still_replaces(lib: _Lib):
    (old,) = await lib.detected()
    await lib.link(parent_of_new=_old_gid(0))
    await lib.favorites_monitor_download()

    new = await lib.ingest_new()

    await lib.assert_replaced(old)
    assert new.is_dir()


async def test_official_link_replaces_at_once_when_new_copy_is_local(lib: _Lib):
    old = await lib.add_old()
    await lib.add_gallery(NEW_GID)
    await lib.favorite_new()
    await lib.link(parent_of_new=_old_gid(0))

    await detect_gallery_updates()

    await lib.assert_replaced(old)


async def test_page_parsed_newer_gid_alone_does_not_replace(lib: _Lib):
    (old,) = await lib.detected()
    await lib.link(newer_of_old=_old_gid(0))

    await lib.ingest_new()

    await lib.assert_kept(old)


async def test_gone_gallery_forgets_page_parsed_newer_gid(lib: _Lib):
    await lib.link(newer_of_old=_old_gid(0))

    class _Gone:
        async def fetch_gallery_metadata(self, gid, token):
            raise GalleryGoneError("gone")

        async def fetch_gmetadata(self, pairs):
            return {int(gid): {"expunged": True} for gid, _ in pairs}

    async with lib.factory() as session:
        with pytest.raises(GalleryGoneError):
            await enrich_html_newer(session, _old_gid(0), "tok", client=_Gone())
    async with lib.factory() as session:
        metadata = await session.get(GalleryMetadata, _old_gid(0))

    assert metadata.expunged is True
    assert metadata.newer_gid is None


@pytest.mark.parametrize("archive", [False, True], ids=["download", "archive"])
async def test_user_update_replaces_after_ingest(lib: _Lib, archive: bool):
    (old,) = await lib.detected()
    assert (await lib.click(archive=archive))["started"] == 1

    await lib.ingest_new()

    await lib.assert_replaced(old)


async def test_user_update_replaces_in_finalize_loop(lib: _Lib, monkeypatch):
    (old,) = await lib.detected()
    await lib.click()
    await lib.add_gallery(NEW_GID)
    await lib.set_task_status("success")

    await _run_finalize_loop_once(monkeypatch)

    await lib.assert_replaced(old)


async def test_user_update_replaces_when_new_copy_already_local(lib: _Lib):
    (old,) = await lib.detected()
    await lib.ingest_new()
    await lib.assert_kept(old)

    assert (await lib.click())["started"] == 1

    await lib.assert_replaced(old)


async def test_many_to_one_replaces_only_the_officially_linked(lib: _Lib):
    linked, other = await lib.detected(0, 1)
    await lib.link(parent_of_new=_old_gid(0))

    await lib.ingest_new()

    await lib.assert_replaced(linked, 0)
    await lib.assert_kept(other, 1, reason="ambiguous")


async def test_many_to_one_replaces_only_the_row_the_user_forced(lib: _Lib):
    chosen, other = await lib.detected(0, 1)
    assert (await lib.click(0, force=True))["started"] == 1
    await detect_gallery_updates()

    await lib.ingest_new()

    await lib.assert_replaced(chosen, 0)
    await lib.assert_kept(other, 1, reason="ambiguous")


@pytest.mark.parametrize("auto", [True, False], ids=["auto-attached", "manual-task"])
async def test_click_during_an_existing_download_confirms_only_that_row(lib: _Lib, auto: bool):
    chosen, other = await lib.detected(0, 1)
    if auto:
        await lib.favorites_monitor_download()
    else:
        await lib.manual_download()

    assert (await lib.click(0, force=True))["started"] == 1
    await lib.ingest_new()

    await lib.assert_replaced(chosen, 0)
    await lib.assert_kept(other, 1, reason="ambiguous")


async def test_second_click_on_a_running_update_is_skipped(lib: _Lib):
    await lib.detected()
    await lib.click()

    assert await lib.click() == {"started": 0, "skipped": 1, "skipped_ambiguous": 0}


async def test_old_directory_replaced_by_another_work_during_download(lib: _Lib):
    (old,) = await lib.detected()
    await lib.click()
    await lib.rescan(old, OTHER_GID)

    await lib.ingest_new()

    assert await lib.has_gallery(OTHER_GID), "the other work was deleted"
    assert (old / "0001.jpg").is_file()


async def test_identity_change_withdraws_the_click_even_if_it_changes_back(lib: _Lib):
    (old,) = await lib.detected()
    await lib.click()
    await lib.rescan(old, OTHER_GID)
    await lib.rescan(old, _old_gid(0))

    await lib.ingest_new()

    await lib.assert_kept(old)


async def test_click_on_a_stale_row_never_deletes_the_other_work(lib: _Lib):
    (old,) = await lib.detected()
    await lib.add_gallery(NEW_GID)
    await lib.rescan(old, OTHER_GID)

    await lib.click()

    assert await lib.has_gallery(OTHER_GID), "the other work was deleted"
    assert (old / "0001.jpg").is_file()


async def test_new_copy_inside_the_old_directory_is_not_deleted(lib: _Lib):
    (old,) = await lib.detected()
    nested = old / "nested"
    nested.mkdir()
    (nested / "0001.jpg").write_bytes(b"new")
    await lib.add_gallery(NEW_GID, nested)
    await lib.link(parent_of_new=_old_gid(0))

    await finalize_updates_for_new_gid(NEW_GID)

    assert (nested / "0001.jpg").is_file()
    assert await lib.has_gallery(_old_gid(0))


@pytest.mark.parametrize("linked", [True, False], ids=["official-link", "title-only"])
async def test_ignore_between_read_and_finalize_is_respected(
    lib: _Lib, monkeypatch, linked: bool
):
    (old,) = await lib.detected()
    if linked:
        await lib.link(parent_of_new=_old_gid(0))
    await lib.add_gallery(NEW_GID)
    _ignore_right_before_finalize(monkeypatch, lib, updates_finalize)

    await finalize_updates_for_new_gid(NEW_GID)

    assert await lib.has_gallery(_old_gid(0))
    assert (old / "0001.jpg").is_file()
    assert (await lib.row()).status == "ignored"


async def test_ignore_between_click_and_finalize_is_respected(lib: _Lib, monkeypatch):
    (old,) = await lib.detected()
    await lib.add_gallery(NEW_GID)
    _ignore_right_before_finalize(monkeypatch, lib, updates_detect)

    await lib.click()

    assert await lib.has_gallery(_old_gid(0))
    assert (old / "0001.jpg").is_file()
    assert (await lib.row()).status == "ignored"


async def test_late_failure_report_does_not_revive_an_ignored_row(lib: _Lib):
    await lib.detected()
    await lib.ignore()

    async with lib.factory() as session, session.begin():
        await GalleryUpdatesRepository(session).mark_failed((await lib.row()).id, "late")

    assert (await lib.row()).status == "ignored"


async def test_ignore_and_restore_withdraw_the_click(lib: _Lib):
    (old,) = await lib.detected()
    await lib.click()
    await lib.ignore()
    update_id = (await lib.row()).id
    async with lib.factory() as session, session.begin():
        assert await GalleryUpdatesRepository(session).unignore([update_id]) == 1

    await lib.ingest_new()

    await lib.assert_kept(old)


async def test_deleting_the_update_download_withdraws_the_click(lib: _Lib):
    (old,) = await lib.detected()
    await lib.click()
    async with lib.factory() as session, session.begin():
        task_id = await session.scalar(select(DownloadTask.id))
        await GalleryUpdatesRepository(session).mark_failed_by_task(task_id, "removed")
        await DownloadRepository(session).delete(task_id)
    await lib.favorites_monitor_download()

    await lib.ingest_new()

    await lib.assert_kept(old)


async def test_failed_row_can_be_retried(lib: _Lib):
    (old,) = await lib.detected()
    await lib.set_row(status="failed", error_message="boom")

    assert await lib.click() == {"started": 1, "skipped": 0, "skipped_ambiguous": 0}
    assert (await lib.row()).status == "downloading"
    await lib.ingest_new()

    await lib.assert_replaced(old)


async def test_failed_ambiguous_row_still_needs_the_per_row_confirmation(lib: _Lib):
    await lib.detected(0, 1)
    await lib.set_row(status="failed")

    assert await lib.click() == {"started": 0, "skipped": 1, "skipped_ambiguous": 1}


async def test_only_real_deletions_are_counted(lib: _Lib):
    await lib.detected()
    await lib.add_gallery(NEW_GID)

    assert await finalize_updates_for_new_gid(NEW_GID) == 0

    await lib.link(parent_of_new=_old_gid(0))
    assert await finalize_updates_for_new_gid(NEW_GID) == 1


@pytest.mark.parametrize("mode", ["page", "gallery"])
async def test_page_download_takes_the_requested_gallery_despite_a_newer_version(
    lib: _Lib, monkeypatch, mode: str
):
    (old,) = await lib.detected()
    lib.site(monkeypatch)

    task = await lib.download(mode)

    assert (task.status, task.gid) == ("success", NEW_GID), task.error_message
    assert await lib.has_gallery(NEW_GID)
    assert not await lib.has_gallery(NEWEST_GID)
    await lib.assert_kept(old)


async def test_archive_download_keeps_the_paid_link_despite_a_newer_version(
    lib: _Lib, monkeypatch
):
    site = lib.site(monkeypatch)
    temp = lib.root / "downloads" / f".gv-{NEW_GID}"
    temp.mkdir(parents=True)
    (temp / ".archive.json").write_text(json.dumps({"quality": "resample", "zip_url": PAID_URL}))

    task = await lib.download("archive")

    assert (task.status, task.gid) == ("success", NEW_GID), task.error_message
    assert (site.purchases, site.zip_downloads) == ([], [PAID_URL])
    assert await lib.has_gallery(NEW_GID)


@pytest.mark.parametrize("clicked", [False, True], ids=["title-match", "clicked"])
async def test_favorite_auto_download_takes_the_favorited_gallery(
    lib: _Lib, monkeypatch, clicked: bool
):
    (old,) = await lib.detected()
    await lib.favorites_monitor_download()
    if clicked:
        await lib.click()
    lib.site(monkeypatch)

    task = await lib.download("favorite")
    await _run_finalize_loop_once(monkeypatch)

    assert (task.status, task.gid) == ("success", NEW_GID), task.error_message
    if clicked:
        await lib.assert_replaced(old)
    else:
        await lib.assert_kept(old)


async def test_enqueue_does_not_follow_a_newer_version(lib: _Lib, monkeypatch):
    lib.site(monkeypatch)
    async with lib.factory() as session, session.begin():
        session.add(
            GalleryMetadata(
                gid=NEW_GID, token="tok", title=TITLE, newer_gid=NEWEST_GID, is_replaced=True
            )
        )

    (prepared,) = await prepare_galleries([(NEW_GID, "tok")])

    assert (prepared.gid, prepared.gone) == (NEW_GID, False)
    assert await lib.stored_newer() == (None, False)


async def test_enqueue_reports_an_expunged_gallery_gone_despite_the_notice(
    lib: _Lib, monkeypatch
):
    site = lib.site(monkeypatch)
    site.expunged = True

    with pytest.raises(HTTPException) as refused:
        async with lib.factory() as session:
            await create_download(
                EnqueueBody(gid=NEW_GID, token="tok", mode="archive", quality="original"), session
            )

    assert refused.value.status_code == 404
    async with lib.factory() as session:
        assert list(await session.scalars(select(DownloadTask.gid))) == []
    assert await lib.stored_newer() == (None, False)


async def test_enqueue_after_a_failed_gdata_lookup_keeps_the_requested_gid(
    lib: _Lib, monkeypatch
):
    site = lib.site(monkeypatch)
    site.gdata_failures = 1
    (first,) = await prepare_galleries([(NEW_GID, "tok")])

    async with lib.factory() as session:
        queued = await create_download(
            EnqueueBody(gid=NEW_GID, token="tok", mode="archive", quality="original"), session
        )

    assert (first.gid, queued["gid"], queued["old_gid"]) == (NEW_GID, NEW_GID, None)
    assert await lib.stored_newer() == (None, False)


@pytest.mark.parametrize(
    ("events", "replaced"),
    [
        (("task_failed", "loop"), True),
        (("cancel_task", "loop"), True),
        (("delete_task",), False),
        (("task_failed", "delete_task"), False),
        (("task_failed", "loop", "delete_task"), False),
        (("cancel_task", "delete_task"), False),
        (("cancel_task", "loop", "delete_task"), False),
        (("task_failed", "loop", "delete_task", "auto_download"), False),
        (("task_downloading", "restart", "loop"), True),
        (("task_failed", "loop", "retry_task", "loop"), True),
        (("cancel_task", "loop", "retry_task", "loop"), True),
        (("task_failed", "loop", "click"), True),
        (("task_failed", "loop", "delete_task", "click"), True),
        (("task_failed", "loop", "auto_download"), True),
        (("task_failed", "loop", "auto_download", "delete_replaced_task"), True),
        (("task_success", "clear_success", "loop"), True),
        (("ignore",), False),
        (("ignore", "restore"), False),
        (("ignore", "restore", "click"), True),
    ],
    ids=lambda value: "-".join(value) if isinstance(value, tuple) else f"replaced={value}",
)
async def test_click_confirmation_lifecycle(
    lib: _Lib, monkeypatch, events: tuple[str, ...], replaced: bool
):
    lib.settings(monkeypatch)
    (old,) = await lib.detected()
    await lib.click()

    for event in events:
        await lib.apply(monkeypatch, event)
    confirmed = (await lib.row()).confirmed_at is not None
    await lib.ingest_new()

    assert confirmed == replaced
    if replaced:
        await lib.assert_replaced(old)
    elif events == ("ignore",):
        await lib.assert_kept(old, status="ignored", reason="")
    else:
        await lib.assert_kept(old)
