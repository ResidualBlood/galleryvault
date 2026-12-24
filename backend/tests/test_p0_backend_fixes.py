from __future__ import annotations

import hashlib
import json
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Self
from urllib.parse import parse_qs

import httpx
import pytest

from galleryvault.app.state import app_state
from galleryvault.config import Settings
from galleryvault.db.models import Gallery
from galleryvault.db.repositories.base import path_hash
from galleryvault.scripts.repair_cold_archives import repair_cold_archives
from galleryvault.services import download_prepare, eh_metadata, tag_sync_worker
from galleryvault.services.cold_archive import compute_cold_path
from galleryvault.services.downloader import (
    ArchiveNotRetryableError,
    Downloader,
    DownloadTask,
)
from galleryvault.services.eh_client import (
    ArchiveExpiredError,
    ArchiveInfo,
    EhClient,
    EhClientError,
    GalleryData,
    GalleryGoneError,
    GalleryPageData,
    _parse_archive_cost,
    _parse_archive_info,
)


@pytest.mark.asyncio
async def test_tag_sync_gone_db_lookup_error_does_not_mark_deleted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deleted_calls: list[tuple[int, str | None]] = []
    not_visible_calls: list[int] = []
    requeued: list[int] = []
    completed: list[int] = []

    class FakeSession:
        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        def begin(self) -> FakeSession:
            return self

    class FakeRepo:
        def __init__(self, _session: Any) -> None:
            pass

        async def get_for_tag_sync(self, gallery_id: int) -> Any:
            raise RuntimeError("transient db error")

        async def mark_tag_synced(self, gallery_id: int, category: str | None = None) -> None:
            deleted_calls.append((gallery_id, category))

        async def mark_tag_not_visible(self, gallery_id: int) -> None:
            not_visible_calls.append(gallery_id)

    class FakeTagSyncService:
        def __init__(self, _client: Any, _repo: Any) -> None:
            pass

        async def fetch_plan(self, gallery_id: int) -> dict[str, Any]:
            raise GalleryGoneError("gallery does not exist on ExHentai")

    async def fake_requeue(_job_type: str, gallery_id: int, **_kwargs: Any) -> None:
        requeued.append(gallery_id)

    async def fake_complete(_job_type: str, gallery_id: int) -> None:
        completed.append(gallery_id)

    orig_factory = app_state.session_factory
    orig_settings = app_state.settings
    orig_tm = app_state.task_manager
    try:
        app_state.session_factory = lambda: FakeSession()
        app_state.settings = Settings(exhentai_base_url="https://exhentai.org")
        app_state.task_manager = SimpleNamespace(
            tag_sync_state={"retries": 0, "failed": 0, "succeeded": 0},
            favorites_check_state={"running": False},
        )
        monkeypatch.setattr(tag_sync_worker, "GalleryRepository", FakeRepo)
        monkeypatch.setattr(tag_sync_worker, "TagSyncService", FakeTagSyncService)
        monkeypatch.setattr(tag_sync_worker, "requeue_job", fake_requeue)
        monkeypatch.setattr(tag_sync_worker, "complete_job", fake_complete)

        await tag_sync_worker._sync_one(42, attempts=1)
    finally:
        app_state.session_factory = orig_factory
        app_state.settings = orig_settings
        app_state.task_manager = orig_tm

    assert deleted_calls == []
    assert not_visible_calls == []
    assert completed == []
    assert requeued == [42]


@pytest.mark.asyncio
async def test_tag_sync_gone_confirmed_true_marks_deleted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deleted_calls: list[tuple[int, str | None]] = []
    completed: list[int] = []

    class FakeSession:
        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        def begin(self) -> FakeSession:
            return self

    class FakeRepo:
        def __init__(self, _session: Any) -> None:
            pass

        async def get_for_tag_sync(self, gallery_id: int) -> Any:
            return SimpleNamespace(gid=1001, token="tok")

        async def mark_tag_synced(self, gallery_id: int, category: str | None = None) -> None:
            deleted_calls.append((gallery_id, category))

        async def mark_tag_not_visible(self, gallery_id: int) -> None:
            raise AssertionError("exhentai.org should mark deleted, not not_visible")

    class FakeTagSyncService:
        def __init__(self, _client: Any, _repo: Any) -> None:
            pass

        async def fetch_plan(self, gallery_id: int) -> dict[str, Any]:
            raise GalleryGoneError("gallery does not exist on ExHentai")

    async def fake_confirm(gid: int, token: str | None) -> bool | None:
        return True

    async def fake_complete(_job_type: str, gallery_id: int) -> None:
        completed.append(gallery_id)

    orig_factory = app_state.session_factory
    orig_settings = app_state.settings
    orig_tm = app_state.task_manager
    try:
        app_state.session_factory = lambda: FakeSession()
        app_state.settings = Settings(exhentai_base_url="https://exhentai.org")
        app_state.task_manager = SimpleNamespace(
            tag_sync_state={"retries": 0, "failed": 0, "succeeded": 0},
            favorites_check_state={"running": False},
        )
        monkeypatch.setattr(tag_sync_worker, "GalleryRepository", FakeRepo)
        monkeypatch.setattr(tag_sync_worker, "TagSyncService", FakeTagSyncService)
        monkeypatch.setattr(tag_sync_worker, "_confirm_gone", fake_confirm)
        monkeypatch.setattr(tag_sync_worker, "complete_job", fake_complete)

        await tag_sync_worker._sync_one(42, attempts=1)
    finally:
        app_state.session_factory = orig_factory
        app_state.settings = orig_settings
        app_state.task_manager = orig_tm

    assert deleted_calls == [(42, "deleted")]
    assert completed == [42]


@pytest.mark.asyncio
async def test_enrich_html_newer_does_not_persist_expunged_without_gdata_confirm_and_propagates_gone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writes: list[Any] = []

    class FakeSession:
        async def execute(self, stmt: Any) -> None:
            writes.append(stmt)

    @asynccontextmanager
    async def fake_tx(_session: Any):
        yield

    class ClientNotExpunged:
        async def fetch_gallery_metadata(self, gid: int, token: str) -> GalleryData:
            raise GalleryGoneError("gallery does not exist on ExHentai")

        async def fetch_gmetadata(self, pairs: list[tuple[int, str]]) -> dict[int, dict[str, Any]]:
            return {101: {"expunged": False}}

    monkeypatch.setattr(eh_metadata, "safe_transaction", fake_tx)
    with pytest.raises(GalleryGoneError):
        await eh_metadata.enrich_html_newer(FakeSession(), 101, "tok", client=ClientNotExpunged())
    assert writes == []


@pytest.mark.asyncio
async def test_enrich_html_newer_persists_expunged_only_when_gdata_confirms_and_propagates_gone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writes: list[Any] = []

    class FakeSession:
        async def execute(self, stmt: Any) -> None:
            writes.append(stmt)

    @asynccontextmanager
    async def fake_tx(_session: Any):
        yield

    class ClientConfirmedExpunged:
        async def fetch_gallery_metadata(self, gid: int, token: str) -> GalleryData:
            raise GalleryGoneError("gallery does not exist on ExHentai")

        async def fetch_gmetadata(self, pairs: list[tuple[int, str]]) -> dict[int, dict[str, Any]]:
            return {102: {"expunged": True}}

    monkeypatch.setattr(eh_metadata, "safe_transaction", fake_tx)
    with pytest.raises(GalleryGoneError):
        await eh_metadata.enrich_html_newer(
            FakeSession(), 102, "tok", client=ClientConfirmedExpunged()
        )
    assert len(writes) == 1


@pytest.mark.asyncio
async def test_download_prepare_hits_html_gone_branch_via_enrich_html_newer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writes: list[Any] = []

    class FakeSession:
        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def execute(self, stmt: Any) -> None:
            writes.append(stmt)

    @asynccontextmanager
    async def fake_tx(_session: Any):
        yield

    class GoneClient:
        async def fetch_gallery_metadata(self, gid: int, token: str) -> GalleryData:
            raise GalleryGoneError("gallery does not exist on ExHentai")

        async def fetch_gmetadata(self, pairs: list[tuple[int, str]]) -> dict[int, dict[str, Any]]:
            return {50: {"expunged": False}}

    async def fake_cache(gids: list[int]) -> dict[int, dict[str, Any]]:
        return {50: {"title": "Cached Title", "expunged": False, "is_replaced": True}}

    async def fake_refresh(_session: Any, _pairs: Any, **_kwargs: Any) -> dict[int, dict[str, Any]]:
        return {}

    async def fake_local(_gids: list[int]) -> set[int]:
        return set()

    orig_factory = app_state.session_factory
    orig_client = app_state.eh_client
    try:
        app_state.session_factory = lambda: FakeSession()
        app_state.eh_client = GoneClient()
        monkeypatch.setattr(eh_metadata, "safe_transaction", fake_tx)
        monkeypatch.setattr(download_prepare, "_cached_map", fake_cache)
        monkeypatch.setattr(download_prepare, "refresh_gdata", fake_refresh)
        monkeypatch.setattr(download_prepare, "_local_gids", fake_local)

        results = await download_prepare.prepare_galleries([(50, "tok")])
    finally:
        app_state.session_factory = orig_factory
        app_state.eh_client = orig_client

    assert len(results) == 1
    assert results[0].gone is True
    assert writes == []


@pytest.mark.asyncio
async def test_fetch_gallery_raises_when_middle_preview_page_has_no_links() -> None:
    gid = 88
    token = "tok88"

    def _page_links(offset: int) -> str:
        base = offset * 20
        return "".join(
            f'<a href="/s/{base + i:010x}/{gid}-{base + i}">p</a>' for i in range(1, 21)
        )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api.php":
            return httpx.Response(
                200,
                json={"gmetadata": [{"gid": gid, "filecount": "200", "token": token, "title": "T"}]},
            )
        if request.url.path == f"/g/{gid}/{token}/":
            p = request.url.params.get("p")
            if p is None:
                return httpx.Response(200, text=f'<h1 class="gm">T</h1>{_page_links(0)}')
            offset = int(p)
            if offset == 3:
                return httpx.Response(200, text="<html><body>empty glitch</body></html>")
            if 1 <= offset <= 9:
                return httpx.Response(200, text=f"<html>{_page_links(offset)}</html>")
            return httpx.Response(200, text="<html>no more</html>")
        raise AssertionError(request.url)

    async with httpx.AsyncClient(
        base_url="https://exhentai.org", transport=httpx.MockTransport(handler)
    ) as http_client:
        client = EhClient(Settings(exhentai_base_url="https://exhentai.org"), client=http_client)
        with pytest.raises(EhClientError):
            await client.fetch_gallery(gid, token, resolve_urls=False)


@pytest.mark.asyncio
async def test_fetch_gallery_retries_transient_middle_page_error_and_recovers() -> None:
    gid = 89
    token = "tok89"
    p3_hits = 0

    def _page_links(offset: int) -> str:
        base = offset * 20
        return "".join(
            f'<a href="/s/{base + i:010x}/{gid}-{base + i}">p</a>' for i in range(1, 21)
        )

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal p3_hits
        if request.url.path == "/api.php":
            return httpx.Response(
                200,
                json={"gmetadata": [{"gid": gid, "filecount": "100", "token": token, "title": "T"}]},
            )
        if request.url.path == f"/g/{gid}/{token}/":
            p = request.url.params.get("p")
            if p is None:
                return httpx.Response(200, text=f'<h1 class="gm">T</h1>{_page_links(0)}')
            offset = int(p)
            if offset == 3:
                p3_hits += 1
                if p3_hits == 1:
                    return httpx.Response(500, text="temporary error")
                return httpx.Response(200, text=f"<html>{_page_links(3)}</html>")
            if 1 <= offset <= 4:
                return httpx.Response(200, text=f"<html>{_page_links(offset)}</html>")
            return httpx.Response(200, text="<html>no more</html>")
        raise AssertionError(request.url)

    async with httpx.AsyncClient(
        base_url="https://exhentai.org", transport=httpx.MockTransport(handler)
    ) as http_client:
        client = EhClient(Settings(exhentai_base_url="https://exhentai.org"), client=http_client)
        gallery = await client.fetch_gallery(gid, token, resolve_urls=False)

    assert len(gallery.pages) == 100
    assert p3_hits == 2


@pytest.mark.asyncio
async def test_fetch_gallery_raises_when_concurrent_page_keeps_failing() -> None:
    gid = 90
    token = "tok90"

    def _page_links(offset: int) -> str:
        base = offset * 20
        return "".join(
            f'<a href="/s/{base + i:010x}/{gid}-{base + i}">p</a>' for i in range(1, 21)
        )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api.php":
            return httpx.Response(
                200,
                json={"gmetadata": [{"gid": gid, "filecount": "100", "token": token, "title": "T"}]},
            )
        if request.url.path == f"/g/{gid}/{token}/":
            p = request.url.params.get("p")
            if p is None:
                return httpx.Response(200, text=f'<h1 class="gm">T</h1>{_page_links(0)}')
            offset = int(p)
            if offset == 2:
                return httpx.Response(500, text="server error")
            if 1 <= offset <= 4:
                return httpx.Response(200, text=f"<html>{_page_links(offset)}</html>")
            return httpx.Response(200, text="<html>no more</html>")
        raise AssertionError(request.url)

    async with httpx.AsyncClient(
        base_url="https://exhentai.org", transport=httpx.MockTransport(handler)
    ) as http_client:
        client = EhClient(Settings(exhentai_base_url="https://exhentai.org"), client=http_client)
        with pytest.raises(EhClientError):
            await client.fetch_gallery(gid, token, resolve_urls=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [404, 410])
async def test_stream_archive_404_and_410_raise_archive_expired_error(
    tmp_path: Path, status_code: int
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code=status_code, text="expired")

    async with httpx.AsyncClient(
        base_url="https://exhentai.org", transport=httpx.MockTransport(handler)
    ) as http_client:
        client = EhClient(Settings(exhentai_base_url="https://exhentai.org"), client=http_client)
        with pytest.raises(ArchiveExpiredError):
            await client.download_archive(
                "https://exhentai.org/dl/expired.zip", tmp_path / "archive.zip"
            )


@pytest.mark.asyncio
async def test_downloader_discards_dead_archive_link_on_410_and_re_requests(
    tmp_path: Path,
) -> None:
    import io
    import zipfile

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (4, 4), "blue").save(buf, "JPEG")
    img_bytes = buf.getvalue()
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w") as zf:
        zf.writestr("001.jpg", img_bytes)
    zip_bytes = zbuf.getvalue()

    dead_url = "https://exhentai.org/dl/dead.zip"
    fresh_url = "https://exhentai.org/dl/fresh.zip"
    requested_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == dead_url:
            return httpx.Response(410, text="gone")
        if str(request.url) == fresh_url:
            return httpx.Response(
                200,
                headers={"content-type": "application/zip", "content-length": str(len(zip_bytes))},
                content=zip_bytes,
            )
        raise AssertionError(request.url)

    async with httpx.AsyncClient(
        base_url="https://exhentai.org", transport=httpx.MockTransport(handler)
    ) as http_client:
        eh = EhClient(
            Settings(
                exhentai_base_url="https://exhentai.org",
                download_quality="resample",
                archive_fallback_pages=False,
            ),
            client=http_client,
        )

        async def fake_fetch_gallery(gid, token, max_pages=None, *, resolve_urls=True):
            return GalleryData(
                int(gid),
                token,
                "Arc",
                [GalleryPageData(0, f"https://exhentai.org/s/a/{gid}-1", "tok0")],
                [],
                "manga",
                "アーカイブ",
            )

        async def fake_fetch_archive_info(gid: int, token: str) -> ArchiveInfo:
            return ArchiveInfo(
                funds=1000,
                original_cost=100,
                original_size=1024,
                original_url="https://exhentai.org/archiver.php?gid=1&token=t&or=k",
                resample_cost=0,
                resample_size=512,
                resample_url="https://exhentai.org/archiver.php?gid=1&token=t&or=k",
            )

        async def fake_request_archive(url: str, dltype: str) -> str:
            requested_urls.append(url)
            return fresh_url

        eh.fetch_gallery = fake_fetch_gallery  # type: ignore[method-assign]
        eh.fetch_archive_info = fake_fetch_archive_info  # type: ignore[method-assign]
        eh.request_archive = fake_request_archive  # type: ignore[method-assign]

        temp = tmp_path / ".gv-1"
        temp.mkdir(parents=True)
        state_file = temp / ".archive.json"
        state_file.write_text(json.dumps({"quality": "resample", "zip_url": dead_url}), encoding="utf-8")
        (temp / "archive.zip").write_bytes(b"partial")

        downloader = Downloader(eh, tmp_path)
        task = DownloadTask(1, "t", "Arc", id=1, mode="archive", quality="resample")
        with pytest.raises(ArchiveNotRetryableError):
            await downloader.execute(task)

        assert not state_file.exists()
        assert not (temp / "archive.zip").exists()
        assert requested_urls == []

        result = await downloader.execute(task)
        assert requested_urls == ["https://exhentai.org/archiver.php?gid=1&token=t&or=k"]
        assert result.pages == 1


def _fav_page() -> str:
    links = "".join(f'<a href="favorites.php?favcat={i}">Fav {i}</a>' for i in range(10))
    return f'<html><body><div class="fp">{links}</div></body></html>'


@pytest.mark.asyncio
async def test_remove_favorites_degrades_on_eh_client_error_and_isolates_bad_gid() -> None:
    calls: list[list[str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        parsed = parse_qs(request.content.decode(errors="replace"))
        gids = parsed.get("modifygids[]", [])
        calls.append(gids)
        if "7" in gids:
            return httpx.Response(500, text="bad gid")
        return httpx.Response(200, text=_fav_page())

    async with httpx.AsyncClient(
        base_url="https://exhentai.org", transport=httpx.MockTransport(handler)
    ) as http_client:
        client = EhClient(Settings(exhentai_base_url="https://exhentai.org"), client=http_client)
        failed = await client.remove_favorites([1, 7, 9])

    assert failed == [7]
    assert calls[0] == ["1", "7", "9"]
    assert calls[1:] == [["1"], ["7"], ["9"]]


@pytest.mark.asyncio
async def test_move_favorites_preserves_prior_chunk_success_on_later_eh_client_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        parsed = parse_qs(request.content.decode(errors="replace"))
        gids = parsed.get("modifygids[]", [])
        if "27" in gids:
            return httpx.Response(500, text="bad gid")
        return httpx.Response(200, text=_fav_page())

    async with httpx.AsyncClient(
        base_url="https://exhentai.org", transport=httpx.MockTransport(handler)
    ) as http_client:
        client = EhClient(Settings(exhentai_base_url="https://exhentai.org"), client=http_client)
        failed = await client.move_favorites(list(range(1, 31)), target_favcat=2)

    assert failed == [27]


@pytest.mark.asyncio
async def test_remove_favorites_preserves_prior_chunk_when_second_chunk_hits_auth_error() -> None:
    chunk_idx = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal chunk_idx
        chunk_idx += 1
        if chunk_idx == 1:
            return httpx.Response(200, text=_fav_page())
        return httpx.Response(401, text="login required")

    async with httpx.AsyncClient(
        base_url="https://exhentai.org", transport=httpx.MockTransport(handler)
    ) as http_client:
        client = EhClient(Settings(exhentai_base_url="https://exhentai.org"), client=http_client)
        failed = await client.remove_favorites(list(range(1, 31)))

    assert failed == [26, 27, 28, 29, 30]


def test_parse_archive_cost_and_info_distinguish_free_from_unmatched() -> None:
    assert _parse_archive_cost("Free!") == 0
    assert _parse_archive_cost("1,250 GP") == 1250
    assert _parse_archive_cost("N/A") is None
    assert _parse_archive_cost("Unknown Layout") is None

    changed_layout_html = """<html><body>
    <div style="font-weight:bold">You have <b>1,250</b> GP</div>
    <div style="width:180px; float:left">
        <div>Price Changed: <strong>9999 Credits</strong></div>
        <form action="https://exhentai.org/archiver.php?gid=1&amp;token=t&amp;or=k" method="post">
            <input type="hidden" name="dltype" value="org"/>
        </form>
        <p>Estimated Size: <strong>18.46 MiB</strong></p>
    </div>
    </body></html>"""
    info = _parse_archive_info(changed_layout_html)
    assert info.original_cost is None
    assert info.original_url is None


@pytest.mark.asyncio
async def test_downloader_refuses_archive_when_cost_is_none(tmp_path: Path) -> None:
    requested: list[tuple[str, str]] = []

    class UnknownCostClient:
        settings = SimpleNamespace(
            download_quality="original",
            download_title="japanese",
            archive_fallback_pages=False,
        )

        async def fetch_gallery(self, gid, token, max_pages=None, *, resolve_urls=True):
            return GalleryData(
                int(gid),
                token,
                "Arc",
                [GalleryPageData(0, f"https://exhentai.org/s/a/{gid}-1", "tok0")],
                [],
                "manga",
                "アーカイブ",
            )

        async def fetch_archive_info(self, gid: int, token: str) -> ArchiveInfo:
            return ArchiveInfo(
                funds=1000,
                original_cost=None,
                original_size=1024,
                original_url="https://exhentai.org/archiver.php?gid=1&token=t&or=k",
                resample_cost=None,
                resample_size=512,
                resample_url=None,
            )

        async def request_archive(self, url: str, dltype: str) -> str:
            requested.append((url, dltype))
            return "https://exhentai.org/dl/archive.zip"

    downloader = Downloader(UnknownCostClient(), tmp_path)  # type: ignore[arg-type]
    with pytest.raises(ArchiveNotRetryableError):
        await downloader.execute(
            DownloadTask(1, "t", "Arc", id=1, mode="archive", quality="original")
        )
    assert requested == []


class _RepairSession:
    def __init__(self, galleries: list[Gallery], *, fail_commit_on: int | None = None) -> None:
        self.galleries = galleries
        self.commit_count = 0
        self.rollback_count = 0
        self.fail_commit_on = fail_commit_on

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def execute(self, query: Any) -> Any:
        q_str = str(query).lower()
        items = [] if "from gallery_metadata" in q_str else list(self.galleries)

        class _Res:
            def scalars(self) -> _Res:
                return self

            def all(self) -> list[Any]:
                return items

        return _Res()

    async def commit(self) -> None:
        self.commit_count += 1
        if self.fail_commit_on is not None and self.commit_count == self.fail_commit_on:
            raise RuntimeError("simulated db commit failure")

    async def rollback(self) -> None:
        self.rollback_count += 1


@pytest.mark.asyncio
async def test_repair_cold_archives_ungid_is_idempotent(tmp_path: Path) -> None:
    cold_root = tmp_path / "cold"
    stable = hashlib.sha256(b"original-local-path").hexdigest()
    old_path = cold_root / "ungid" / stable[:2] / stable[2:4] / f"{stable}-Old.cbz"
    old_path.parent.mkdir(parents=True)
    old_path.write_bytes(b"cbz-data")

    gallery = Gallery(
        id=1,
        gid=None,
        title="Full Restored Title",
        storage_type="cbz",
        storage_path=str(old_path),
        path_hash=path_hash(old_path),
    )
    session = _RepairSession([gallery])

    first = await repair_cold_archives(
        lambda: session,
        execute=True,
        cold_root_override=cold_root,
        fix_titles=False,
        fix_local=False,
    )
    assert first["repaired"] == 1
    after_first = gallery.storage_path
    assert Path(after_first).exists()
    assert Path(after_first).name.startswith(f"{stable}-")

    second = await repair_cold_archives(
        lambda: session,
        execute=True,
        cold_root_override=cold_root,
        fix_titles=False,
        fix_local=False,
    )
    assert second["needs_repair"] == 0
    assert second["repaired"] == 0
    assert gallery.storage_path == after_first
    assert Path(after_first).exists()


@pytest.mark.asyncio
async def test_repair_cold_archives_commits_per_item_and_reverts_on_db_error(
    tmp_path: Path,
) -> None:
    cold_root = tmp_path / "cold"
    cbz_dir = cold_root / "cbz" / "12" / "34"
    cbz_dir.mkdir(parents=True)

    p1 = cbz_dir / "101-101-First.cbz"
    p1.write_bytes(b"one")
    p2 = cbz_dir / "102-102-Second.cbz"
    p2.write_bytes(b"two")

    g1 = Gallery(
        id=1,
        gid=101,
        title="First",
        storage_type="cbz",
        storage_path=str(p1),
        path_hash=path_hash(p1),
    )
    g2 = Gallery(
        id=2,
        gid=102,
        title="Second",
        storage_type="cbz",
        storage_path=str(p2),
        path_hash=path_hash(p2),
    )
    orig_g2_path = g2.storage_path
    orig_g2_hash = g2.path_hash

    session = _RepairSession([g1, g2], fail_commit_on=2)
    summary = await repair_cold_archives(
        lambda: session,
        execute=True,
        cold_root_override=cold_root,
        fix_titles=False,
        fix_local=False,
    )

    assert summary["repaired"] == 1
    assert summary["skipped_error"] == 1
    assert session.commit_count == 2
    assert session.rollback_count == 1
    assert not p1.exists()
    assert Path(g1.storage_path).exists()
    assert p2.exists()
    assert g2.storage_path == orig_g2_path
    assert g2.path_hash == orig_g2_hash


@pytest.mark.asyncio
async def test_repair_cold_archives_handles_cold_prefix_path(tmp_path: Path) -> None:
    cold_root = tmp_path / "cold"
    old_disk = cold_root / "cbz" / "aa" / "bb" / "12345-12345-Old.cbz"
    old_disk.parent.mkdir(parents=True)
    old_disk.write_bytes(b"cold-content")

    gallery = Gallery(
        id=1,
        gid=12345,
        title="Clean Title",
        storage_type="cbz",
        storage_path="cold:cbz/aa/bb/12345-12345-Old.cbz",
        path_hash=path_hash(old_disk),
    )
    session = _RepairSession([gallery])

    summary = await repair_cold_archives(
        lambda: session,
        execute=True,
        cold_root_override=cold_root,
        fix_titles=False,
        fix_local=False,
    )

    expected_disk = compute_cold_path(cold_root, is_cbz=True, gid=12345, title="Clean Title")
    expected_rel = expected_disk.relative_to(cold_root.resolve()).as_posix()

    assert summary["repaired"] == 1
    assert summary["skipped_missing_source"] == 0
    assert not old_disk.exists()
    assert expected_disk.exists()
    assert gallery.storage_path == f"cold:{expected_rel}"
    assert gallery.path_hash == path_hash(expected_disk)
    assert gallery.storage_tier == "cold"

    second = await repair_cold_archives(
        lambda: session,
        execute=True,
        cold_root_override=cold_root,
        fix_titles=False,
        fix_local=False,
    )
    assert second["needs_repair"] == 0
    assert second["repaired"] == 0


def _load_repair_cbz_module() -> Any:
    import importlib.util

    script_path = Path(__file__).resolve().parents[2] / "scripts" / "repair_cbz_filenames.py"
    spec = importlib.util.spec_from_file_location("repair_cbz_filenames", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.asyncio
async def test_repair_cbz_filenames_updates_path_hash_cold_prefix_ungid_and_reverts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_repair_cbz_module()
    cold_root = tmp_path / "cold"

    class _DummyEngine:
        async def dispose(self) -> None:
            return None

    disk1 = cold_root / "cbz" / "12" / "34" / "12345-OldTruncated.cbz"
    disk1.parent.mkdir(parents=True)
    disk1.write_bytes(b"cbz1")
    g1 = Gallery(
        id=1,
        gid=12345,
        title="Full Title One",
        storage_type="cbz",
        storage_path="cold:cbz/12/34/12345-OldTruncated.cbz",
        path_hash=path_hash(disk1),
    )

    stable = hashlib.sha256(b"ungid-cbz-origin").hexdigest()
    disk2 = cold_root / "ungid" / stable[:2] / stable[2:4] / f"{stable}-Short.cbz"
    disk2.parent.mkdir(parents=True)
    disk2.write_bytes(b"cbz2")
    g2 = Gallery(
        id=2,
        gid=None,
        title="Full Ungid Title",
        storage_type="cbz",
        storage_path=str(disk2),
        path_hash=path_hash(disk2),
    )

    disk3 = cold_root / "cbz" / "56" / "78" / "54321-FailCommit.cbz"
    disk3.parent.mkdir(parents=True)
    disk3.write_bytes(b"cbz3")
    g3 = Gallery(
        id=3,
        gid=54321,
        title="Should Revert",
        storage_type="cbz",
        storage_path=str(disk3),
        path_hash=path_hash(disk3),
    )
    orig_g3_path = g3.storage_path
    orig_g3_hash = g3.path_hash

    session = _RepairSession([g1, g2, g3], fail_commit_on=3)
    monkeypatch.setattr(mod, "create_async_engine", lambda *a, **k: _DummyEngine())
    monkeypatch.setattr(mod, "async_sessionmaker", lambda *a, **k: (lambda: session))
    await mod.repair_cbz_filenames(
        "postgresql+asyncpg://user:pass@localhost/gv",
        execute=True,
        cold_root_override=cold_root,
    )

    expected_disk1 = compute_cold_path(cold_root, is_cbz=True, gid=12345, title="Full Title One")
    expected_rel1 = expected_disk1.relative_to(cold_root.resolve()).as_posix()
    assert not disk1.exists()
    assert expected_disk1.exists()
    assert g1.storage_path == f"cold:{expected_rel1}"
    assert g1.path_hash == path_hash(expected_disk1)

    expected_disk2 = compute_cold_path(
        cold_root, is_cbz=True, gid=None, title="Full Ungid Title", stable=stable
    )
    assert not disk2.exists()
    assert expected_disk2.exists()
    assert g2.storage_path == str(expected_disk2)
    assert g2.path_hash == path_hash(expected_disk2)

    assert disk3.exists()
    assert g3.storage_path == orig_g3_path
    assert g3.path_hash == orig_g3_hash
    assert session.commit_count == 3
    assert session.rollback_count == 1

    session2 = _RepairSession([g1, g2])
    monkeypatch.setattr(mod, "async_sessionmaker", lambda *a, **k: (lambda: session2))
    await mod.repair_cbz_filenames(
        "postgresql+asyncpg://user:pass@localhost/gv",
        execute=True,
        cold_root_override=cold_root,
    )
    assert session2.commit_count == 0
    assert g2.storage_path == str(expected_disk2)
