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
from galleryvault.services.eh import favorites as eh_favorites
from galleryvault.services.eh import gallery as eh_gallery
from galleryvault.services.eh_client import (
    ArchiveExpiredError,
    ArchiveInfo,
    EhChallengeError,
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
            return httpx.Response(400, text="bad gid")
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
            return httpx.Response(400, text="bad gid")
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
        self._by_id = {g.id: g for g in galleries}
        self._pending_snapshot: tuple[Gallery, str, str | None, str | None, Any] | None = None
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

    async def get(self, model: Any, ident: Any) -> Any:
        if model is Gallery:
            target = self._by_id.get(ident)
            if target is not None:
                self._pending_snapshot = (
                    target,
                    target.storage_path,
                    target.path_hash,
                    getattr(target, "storage_tier", None),
                    getattr(target, "cold_at", None),
                )
            return target
        return None

    async def commit(self) -> None:
        self.commit_count += 1
        if self.fail_commit_on is not None and self.commit_count == self.fail_commit_on:
            raise RuntimeError("simulated db commit failure")
        self._pending_snapshot = None

    async def rollback(self) -> None:
        self.rollback_count += 1
        if self._pending_snapshot is not None:
            target, storage_path, p_hash, storage_tier, cold_at = self._pending_snapshot
            target.storage_path = storage_path
            target.path_hash = p_hash
            target.storage_tier = storage_tier
            target.cold_at = cold_at
            self._pending_snapshot = None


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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status_code", "body"),
    [
        (200, ""),
        (503, "Service Unavailable"),
        (200, "<html><body>Not the favorites page</body></html>"),
    ],
)
async def test_mutate_favorites_stops_immediately_on_sitewide_failure(
    status_code: int, body: str
) -> None:
    calls = 0

    class _SitewideFailClient:
        def __init__(self) -> None:
            self.settings = SimpleNamespace(exhentai_base_url="https://exhentai.org")
            self.client = SimpleNamespace(base_url="https://exhentai.org")

        async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(
                status_code,
                text=body,
                request=httpx.Request(method, f"https://exhentai.org{path}"),
            )

        def _raise_for_status(self, response: httpx.Response) -> None:
            if response.status_code >= 400:
                raise EhClientError(f"ExHentai returned HTTP {response.status_code}")

    gids = list(range(1, 501))
    with pytest.raises(EhClientError):
        await eh_favorites.remove_favorites(_SitewideFailClient(), gids)
    assert calls == 1


@pytest.mark.asyncio
async def test_mutate_favorites_stops_on_challenge_and_breaks_by_error_kind() -> None:
    challenge_calls = 0

    async def _raise_challenge(batch: list[int]) -> None:
        nonlocal challenge_calls
        challenge_calls += 1
        raise EhChallengeError("ExHentai is challenging this client")

    with pytest.raises(EhChallengeError):
        await eh_favorites._mutate_favorites_batched(
            list(range(1, 501)), _raise_challenge, action="remove"
        )
    assert challenge_calls == 1

    transport_calls = 0

    async def _drop_after_first_chunk(batch: list[int]) -> None:
        nonlocal transport_calls
        transport_calls += 1
        if transport_calls == 1:
            return
        raise httpx.ConnectError("network down")

    transport_failed = await eh_favorites._mutate_favorites_batched(
        list(range(1, 501)), _drop_after_first_chunk, action="remove"
    )
    assert transport_calls == 5
    assert transport_failed == list(range(26, 501))

    business_calls = 0

    async def _reject_first_three_business(batch: list[int]) -> None:
        nonlocal business_calls
        business_calls += 1
        if any(gid in {1, 2, 3} for gid in batch):
            raise EhClientError("unconfirmed folder")

    business_failed = await eh_favorites._mutate_favorites_batched(
        [1, 2, 3, 4], _reject_first_three_business, action="move"
    )
    assert business_calls == 5
    assert business_failed == [1, 2, 3]


@pytest.mark.asyncio
async def test_favorites_500_gids_http_404_stops_after_first_chunk() -> None:
    gids = list(range(1, 501))
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(404, text="not found")

    async with httpx.AsyncClient(
        base_url="https://exhentai.org", transport=httpx.MockTransport(handler)
    ) as http_client:
        client = EhClient(Settings(exhentai_base_url="https://exhentai.org"), client=http_client)
        failed = await client.remove_favorites(gids)
    assert calls <= 26
    assert failed == gids


@pytest.mark.asyncio
async def test_favorites_500_gids_disallowed_redirect_stops_immediately() -> None:
    gids = list(range(1, 501))
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(302, headers={"Location": "https://evil.example/out"})

    async with httpx.AsyncClient(
        base_url="https://exhentai.org",
        transport=httpx.MockTransport(handler),
        follow_redirects=True,
    ) as http_client:
        client = EhClient(Settings(exhentai_base_url="https://exhentai.org"), client=http_client)
        with pytest.raises(EhClientError, match="Disallowed redirect host"):
            await client.remove_favorites(gids)
    assert calls == 1


@pytest.mark.asyncio
async def test_favorites_500_gids_unconfirmed_folder_stops_immediately() -> None:
    gids = list(range(1, 501))
    calls = 0
    partial_fav_page = (
        '<html><body><div class="fp">'
        '<a href="favorites.php?favcat=0">Fav 0</a>'
        '<a href="favorites.php?favcat=1">Fav 1</a>'
        "</div></body></html>"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, text=partial_fav_page)

    async with httpx.AsyncClient(
        base_url="https://exhentai.org", transport=httpx.MockTransport(handler)
    ) as http_client:
        client = EhClient(Settings(exhentai_base_url="https://exhentai.org"), client=http_client)
        with pytest.raises(EhClientError, match="was not confirmed"):
            await client.move_favorites(gids, target_favcat=3)
    assert calls == 1


@pytest.mark.asyncio
async def test_favorites_500_gids_first_three_business_rejected_rest_succeed() -> None:
    gids = list(range(1, 501))
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        parsed = parse_qs(request.content.decode(errors="replace"))
        batch = [int(g) for g in parsed.get("modifygids[]", [])]
        if any(g in {1, 2, 3} for g in batch):
            return httpx.Response(400, text="bad gid")
        return httpx.Response(200, text=_fav_page())

    async with httpx.AsyncClient(
        base_url="https://exhentai.org", transport=httpx.MockTransport(handler)
    ) as http_client:
        client = EhClient(Settings(exhentai_base_url="https://exhentai.org"), client=http_client)
        failed = await client.remove_favorites(gids)
    assert calls == 45
    assert failed == [1, 2, 3]


@pytest.mark.asyncio
async def test_favorites_500_gids_timeout_then_three_business_rejected_no_false_trip() -> None:
    gids = list(range(1, 501))
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ReadTimeout("batch timed out", request=request)
        parsed = parse_qs(request.content.decode(errors="replace"))
        batch = [int(g) for g in parsed.get("modifygids[]", [])]
        if any(g in {1, 2, 3} for g in batch):
            return httpx.Response(400, text="bad gid")
        return httpx.Response(200, text=_fav_page())

    async with httpx.AsyncClient(
        base_url="https://exhentai.org", transport=httpx.MockTransport(handler)
    ) as http_client:
        client = EhClient(Settings(exhentai_base_url="https://exhentai.org"), client=http_client)
        failed = await client.remove_favorites(gids)
    assert calls == 45
    assert failed == [1, 2, 3]


@pytest.mark.asyncio
async def test_fetch_gallery_retries_and_raises_when_first_preview_page_has_no_links() -> None:
    def _links(start_page: int, count: int) -> str:
        items = "".join(
            f'<a href="https://exhentai.org/s/aa{i:08x}/999-{i}">p{i}</a>'
            for i in range(start_page, start_page + count)
        )
        return f"<html><head><title>FirstPageTest - ExHentai.org</title></head><body>{items}</body></html>"

    empty_first = "<html><head><title>FirstPageTest - ExHentai.org</title></head><body></body></html>"

    class _FirstPageRecoversClient:
        def __init__(self) -> None:
            self.settings = SimpleNamespace(
                exhentai_base_url="https://exhentai.org",
                exhentai_max_concurrency=2,
            )
            self.first_hits = 0

        async def _get(self, path: str, **kwargs: Any) -> httpx.Response:
            if "?p=" not in path:
                self.first_hits += 1
                html_text = empty_first if self.first_hits == 1 else _links(1, 20)
                return httpx.Response(
                    200, text=html_text, request=httpx.Request("GET", f"https://exhentai.org{path}")
                )
            offset = int(path.split("?p=")[1])
            html_text = _links(offset * 20 + 1, 20) if offset < 10 else empty_first
            return httpx.Response(
                200, text=html_text, request=httpx.Request("GET", f"https://exhentai.org{path}")
            )

        async def fetch_gmetadata(self, pairs: list[tuple[int, str]]) -> dict[int, dict[str, Any]]:
            return {999: {"file_count": 200}}

    recovered = await eh_gallery.fetch_gallery(
        _FirstPageRecoversClient(), 999, "abcdef1234", resolve_urls=False
    )
    assert len(recovered.pages) == 200
    assert recovered.pages[0].url.endswith("/999-1")
    assert recovered.pages[199].url.endswith("/999-200")

    class _FirstPageAlwaysEmptyClient(_FirstPageRecoversClient):
        async def _get(self, path: str, **kwargs: Any) -> httpx.Response:
            if "?p=" not in path:
                self.first_hits += 1
                return httpx.Response(
                    200, text=empty_first, request=httpx.Request("GET", f"https://exhentai.org{path}")
                )
            return await super()._get(path, **kwargs)

    failing = _FirstPageAlwaysEmptyClient()
    with pytest.raises(EhClientError, match="preview page 0"):
        await eh_gallery.fetch_gallery(failing, 999, "abcdef1234", resolve_urls=False)
    assert failing.first_hits == 2


@pytest.mark.asyncio
async def test_repair_scripts_real_async_session_continue_after_first_commit_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from sqlalchemy import create_engine, event, text
    from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
    from sqlalchemy.schema import CreateTable
    from sqlalchemy.util import await_only

    class _SqliteAsyncEngine(AsyncEngine):
        def __init__(self, sync_engine: Any) -> None:
            self.sync_engine = sync_engine

        async def dispose(self, close: bool = True) -> None:
            self.sync_engine.dispose(close=close)

    def _build_sqlite_factory(db_file: Path) -> tuple[Any, Any]:
        sync_eng = create_engine(
            f"sqlite:///{db_file}", connect_args={"check_same_thread": False}
        )
        with sync_eng.begin() as conn:
            conn.execute(CreateTable(Gallery.__table__))
            conn.execute(
                text(
                    "CREATE TABLE duplicate_groups ("
                    "id INTEGER PRIMARY KEY, kind TEXT, group_key TEXT, status TEXT, "
                    "member_gids TEXT, legacy_keys TEXT, title TEXT, artist TEXT, "
                    "payload TEXT, present BOOLEAN, last_seen_at DATETIME, "
                    "dismissed_at DATETIME, created_at DATETIME, updated_at DATETIME)"
                )
            )

        @event.listens_for(sync_eng, "before_cursor_execute")
        def _require_greenlet(*_args: Any) -> None:
            await_only(asyncio.sleep(0))

        async_eng = _SqliteAsyncEngine(sync_eng)
        base_factory = async_sessionmaker(async_eng, expire_on_commit=False)
        return async_eng, base_factory

    def _fail_first_commit_factory(base_factory: Any) -> Any:
        commits = 0

        class _FailFirstSession(AsyncSession):
            async def commit(self) -> None:
                nonlocal commits
                commits += 1
                if commits == 1:
                    raise RuntimeError("simulated first commit failure")
                await super().commit()

        return async_sessionmaker(
            base_factory.kw["bind"], class_=_FailFirstSession, expire_on_commit=False
        )

    cold_root_1 = tmp_path / "cold1"
    cbz_dir_1 = cold_root_1 / "cbz" / "11" / "22"
    cbz_dir_1.mkdir(parents=True)
    files_1 = []
    for idx in (1, 2, 3):
        p = cbz_dir_1 / f"{100 + idx}-{100 + idx}-Item{idx}.cbz"
        p.write_bytes(f"data-{idx}".encode())
        files_1.append(p)

    eng1, base1 = _build_sqlite_factory(tmp_path / "repair1.db")
    try:
        async with base1() as seed:
            for idx, p in enumerate(files_1, start=1):
                seed.add(
                    Gallery(
                        id=idx,
                        gid=100 + idx,
                        title=f"Item{idx}",
                        storage_type="cbz",
                        storage_path=str(p),
                        path_hash=path_hash(p),
                        storage_signature=f"sig-{idx}",
                    )
                )
            await seed.commit()

        summary1 = await repair_cold_archives(
            _fail_first_commit_factory(base1),
            execute=True,
            cold_root_override=cold_root_1,
            fix_titles=False,
            fix_local=False,
        )
        assert summary1["repaired"] == 2
        assert summary1["skipped_error"] == 1
        assert files_1[0].exists()
        assert not files_1[1].exists()
        assert not files_1[2].exists()
        async with base1() as verify:
            g1 = await verify.get(Gallery, 1)
            g2 = await verify.get(Gallery, 2)
            g3 = await verify.get(Gallery, 3)
            assert g1 is not None and g1.storage_path == str(files_1[0])
            assert g2 is not None and Path(g2.storage_path).exists()
            assert g3 is not None and Path(g3.storage_path).exists()
    finally:
        await eng1.dispose()

    mod = _load_repair_cbz_module()
    cold_root_2 = tmp_path / "cold2"
    cbz_dir_2 = cold_root_2 / "cbz" / "33" / "44"
    cbz_dir_2.mkdir(parents=True)
    files_2 = []
    for idx in (1, 2, 3):
        p = cbz_dir_2 / f"{200 + idx}-Truncated{idx}.cbz"
        p.write_bytes(f"cbz-{idx}".encode())
        files_2.append(p)

    db_file_2 = tmp_path / "repair2.db"
    eng2, base2 = _build_sqlite_factory(db_file_2)
    try:
        async with base2() as seed:
            for idx, p in enumerate(files_2, start=1):
                seed.add(
                    Gallery(
                        id=idx,
                        gid=200 + idx,
                        title=f"FullTitle{idx}",
                        storage_type="cbz",
                        storage_path=str(p),
                        path_hash=path_hash(p),
                        storage_signature=f"sig2-{idx}",
                    )
                )
            await seed.commit()

        failing_factory_2 = _fail_first_commit_factory(base2)
        monkeypatch.setattr(mod, "create_async_engine", lambda *a, **k: eng2)
        monkeypatch.setattr(mod, "async_sessionmaker", lambda *a, **k: failing_factory_2)
        summary2 = await mod.repair_cbz_filenames(
            f"sqlite:///{db_file_2}",
            execute=True,
            cold_root_override=cold_root_2,
        )
        assert summary2["repaired"] == 2
        assert summary2["skipped_error"] == 1
        assert files_2[0].exists()
        assert not files_2[1].exists()
        assert not files_2[2].exists()
    finally:
        await eng2.dispose()

    verify_sync = create_engine(f"sqlite:///{db_file_2}")
    try:
        with verify_sync.connect() as conn:
            rows = dict(conn.execute(text("SELECT id, storage_path FROM galleries")).all())
            assert rows[1] == str(files_2[0])
            assert Path(rows[2]).exists() and rows[2] != str(files_2[1])
            assert Path(rows[3]).exists() and rows[3] != str(files_2[2])
    finally:
        verify_sync.dispose()


@pytest.mark.asyncio
async def test_repair_scripts_get_error_skips_without_rename_and_local_commit_reverts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from sqlalchemy import create_engine, event, text
    from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
    from sqlalchemy.schema import CreateTable
    from sqlalchemy.util import await_only

    class _SqliteAsyncEngine(AsyncEngine):
        def __init__(self, sync_engine: Any) -> None:
            self.sync_engine = sync_engine

        async def dispose(self, close: bool = True) -> None:
            self.sync_engine.dispose(close=close)

    def _build_sqlite_factory(db_file: Path) -> tuple[Any, Any]:
        sync_eng = create_engine(
            f"sqlite:///{db_file}", connect_args={"check_same_thread": False}
        )
        with sync_eng.begin() as conn:
            conn.execute(CreateTable(Gallery.__table__))
            conn.execute(
                text(
                    "CREATE TABLE duplicate_groups ("
                    "id INTEGER PRIMARY KEY, kind TEXT, group_key TEXT, status TEXT, "
                    "member_gids TEXT, legacy_keys TEXT, title TEXT, artist TEXT, "
                    "payload TEXT, present BOOLEAN, last_seen_at DATETIME, "
                    "dismissed_at DATETIME, created_at DATETIME, updated_at DATETIME)"
                )
            )

        @event.listens_for(sync_eng, "before_cursor_execute")
        def _require_greenlet(*_args: Any) -> None:
            await_only(asyncio.sleep(0))

        async_eng = _SqliteAsyncEngine(sync_eng)
        base_factory = async_sessionmaker(async_eng, expire_on_commit=False)
        return async_eng, base_factory

    def _fail_first_get_factory(base_factory: Any) -> Any:
        gets = 0

        class _FailFirstGetSession(AsyncSession):
            async def get(self, entity: Any, ident: Any, **kw: Any) -> Any:
                nonlocal gets
                gets += 1
                if gets == 1:
                    raise ConnectionError("simulated db get failure")
                return await super().get(entity, ident, **kw)

        return async_sessionmaker(
            base_factory.kw["bind"], class_=_FailFirstGetSession, expire_on_commit=False
        )

    def _fail_first_commit_factory(base_factory: Any) -> Any:
        commits = 0

        class _FailFirstCommitSession(AsyncSession):
            async def commit(self) -> None:
                nonlocal commits
                commits += 1
                if commits == 1:
                    raise RuntimeError("simulated local commit failure")
                await super().commit()

        return async_sessionmaker(
            base_factory.kw["bind"], class_=_FailFirstCommitSession, expire_on_commit=False
        )

    cold_root = tmp_path / "cold_get_err"
    cbz_dir = cold_root / "cbz" / "11" / "22"
    cbz_dir.mkdir(parents=True)
    cold_files = []
    for idx in (1, 2, 3):
        p = cbz_dir / f"{300 + idx}-{300 + idx}-Cold{idx}.cbz"
        p.write_bytes(f"cold-{idx}".encode())
        cold_files.append(p)

    eng_cold, base_cold = _build_sqlite_factory(tmp_path / "cold_get.db")
    try:
        async with base_cold() as seed:
            for idx, p in enumerate(cold_files, start=1):
                seed.add(
                    Gallery(
                        id=idx,
                        gid=300 + idx,
                        title=f"Cold{idx}",
                        storage_type="cbz",
                        storage_path=str(p),
                        path_hash=path_hash(p),
                        storage_signature=f"cold-sig-{idx}",
                    )
                )
            await seed.commit()

        summary_cold = await repair_cold_archives(
            _fail_first_get_factory(base_cold),
            execute=True,
            cold_root_override=cold_root,
            fix_titles=False,
            fix_local=False,
        )
        assert summary_cold["repaired"] == 2
        assert summary_cold["skipped_error"] == 1
        assert cold_files[0].exists()
        assert not cold_files[1].exists()
        assert not cold_files[2].exists()
    finally:
        await eng_cold.dispose()

    local_root_get = tmp_path / "local_get_err"
    local_root_get.mkdir()
    local_dirs_get = []
    for idx in (1, 2, 3):
        d = local_root_get / f"{400 + idx}-{400 + idx}-LocalGet{idx}"
        d.mkdir()
        (d / "001.jpg").write_bytes(b"img")
        local_dirs_get.append(d)

    eng_local_get, base_local_get = _build_sqlite_factory(tmp_path / "local_get.db")
    try:
        async with base_local_get() as seed:
            for idx, d in enumerate(local_dirs_get, start=1):
                seed.add(
                    Gallery(
                        id=idx,
                        gid=400 + idx,
                        title=f"LocalGet{idx}",
                        title_jpn=f"LocalGet{idx}",
                        storage_type="dir",
                        storage_path=str(d),
                        path_hash=path_hash(d),
                        storage_signature=f"lget-sig-{idx}",
                    )
                )
            await seed.commit()

        summary_local_get = await repair_cold_archives(
            _fail_first_get_factory(base_local_get),
            execute=True,
            fix_titles=False,
            fix_cold=False,
            fix_local=True,
        )
        assert summary_local_get["local_repaired"] == 2
        assert summary_local_get["local_skipped_error"] == 1
        assert local_dirs_get[0].exists()
        assert not local_dirs_get[1].exists()
        assert not local_dirs_get[2].exists()
    finally:
        await eng_local_get.dispose()

    local_root_commit = tmp_path / "local_commit_err"
    local_root_commit.mkdir()
    local_dirs_commit = []
    for idx in (1, 2, 3):
        d = local_root_commit / f"{500 + idx}-{500 + idx}-LocalCommit{idx}"
        d.mkdir()
        (d / "001.jpg").write_bytes(b"img")
        local_dirs_commit.append(d)

    eng_local_commit, base_local_commit = _build_sqlite_factory(tmp_path / "local_commit.db")
    try:
        async with base_local_commit() as seed:
            for idx, d in enumerate(local_dirs_commit, start=1):
                seed.add(
                    Gallery(
                        id=idx,
                        gid=500 + idx,
                        title=f"LocalCommit{idx}",
                        title_jpn=f"LocalCommit{idx}",
                        storage_type="dir",
                        storage_path=str(d),
                        path_hash=path_hash(d),
                        storage_signature=f"lcom-sig-{idx}",
                    )
                )
            await seed.commit()

        summary_local_commit = await repair_cold_archives(
            _fail_first_commit_factory(base_local_commit),
            execute=True,
            fix_titles=False,
            fix_cold=False,
            fix_local=True,
        )
        assert summary_local_commit["local_repaired"] == 2
        assert summary_local_commit["local_skipped_error"] == 1
        assert local_dirs_commit[0].exists()
        assert not local_dirs_commit[1].exists()
        assert not local_dirs_commit[2].exists()
        async with base_local_commit() as verify:
            g1 = await verify.get(Gallery, 1)
            g2 = await verify.get(Gallery, 2)
            g3 = await verify.get(Gallery, 3)
            assert g1 is not None and g1.storage_path == str(local_dirs_commit[0])
            assert g2 is not None and Path(g2.storage_path).exists()
            assert g3 is not None and Path(g3.storage_path).exists()
    finally:
        await eng_local_commit.dispose()

    mod = _load_repair_cbz_module()
    cbz_root_get = tmp_path / "cbz_get_err"
    cbz_sub = cbz_root_get / "cbz" / "55" / "66"
    cbz_sub.mkdir(parents=True)
    cbz_files = []
    for idx in (1, 2, 3):
        p = cbz_sub / f"{600 + idx}-Trunc{idx}.cbz"
        p.write_bytes(f"cbz-get-{idx}".encode())
        cbz_files.append(p)

    db_cbz_get = tmp_path / "cbz_get.db"
    eng_cbz, base_cbz = _build_sqlite_factory(db_cbz_get)
    try:
        async with base_cbz() as seed:
            for idx, p in enumerate(cbz_files, start=1):
                seed.add(
                    Gallery(
                        id=idx,
                        gid=600 + idx,
                        title=f"FullCbzGet{idx}",
                        storage_type="cbz",
                        storage_path=str(p),
                        path_hash=path_hash(p),
                        storage_signature=f"cbzget-sig-{idx}",
                    )
                )
            await seed.commit()

        failing_cbz_factory = _fail_first_get_factory(base_cbz)
        monkeypatch.setattr(mod, "create_async_engine", lambda *a, **k: eng_cbz)
        monkeypatch.setattr(mod, "async_sessionmaker", lambda *a, **k: failing_cbz_factory)
        summary_cbz_get = await mod.repair_cbz_filenames(
            f"sqlite:///{db_cbz_get}",
            execute=True,
            cold_root_override=cbz_root_get,
        )
        assert summary_cbz_get["repaired"] == 2
        assert summary_cbz_get["skipped_error"] == 1
        assert cbz_files[0].exists()
        assert not cbz_files[1].exists()
        assert not cbz_files[2].exists()
    finally:
        await eng_cbz.dispose()
