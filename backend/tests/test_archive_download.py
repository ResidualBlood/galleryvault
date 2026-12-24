"""Tests for the ExHentai archive (zip) download channel.

Covers the archiver.php parser, the executor's full unzip->rename->metadata
flow, the GP funds gate, and the idempotent resume (persisted zip URL).
"""

from __future__ import annotations

import io
import json
import zipfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image

from galleryvault.services.downloader import (
    ArchiveNotRetryableError,
    Downloader,
    DownloadTask,
)
from galleryvault.services.eh_client import (
    ArchiveInfo,
    EhClientError,
    GalleryData,
    GalleryPageData,
    _parse_archive_cost,
    _parse_archive_info,
    _parse_archive_size,
)

ARCHIVER_PAGE = """<html><body>
<div id="db">
    <h1 style="font-size:10pt; font-weight:bold">COSPLAYTALE</h1>
    <div style="font-weight:bold">You have <b style="color:#1a1a1a">1,250</b> GP</div>
    <div style="width:180px; float:left">
        <div style="text-align:center; margin-top:4px">Download Cost: &nbsp;
            <strong>Free!</strong></div>
        <form action="https://exhentai.org/archiver.php?gid=2881867&amp;token=b57&amp;or=key"
              method="post">
            <input type="hidden" name="dltype" value="org"/>
            <div style="margin:3px auto"><input type="submit" name="dlcheck"
                                                value="Download Original Archive"
                                                style="width:180px"/></div>
        </form>
        <p>Estimated Size: &nbsp; <strong>18.46 MiB</strong></p>
    </div>
    <div style="width:180px; float:right">
        <div style="text-align:center; margin-top:4px">Download Cost: &nbsp;
            <strong>Free!</strong></div>
        <form action="https://exhentai.org/archiver.php?gid=2881867&amp;token=b57&amp;or=key"
              method="post">
            <input type="hidden" name="dltype" value="res"/>
            <div style="margin:3px auto"><input type="submit" name="dlcheck"
                                                value="Download Resample Archive"
                                                style="width:180px"/></div>
        </form>
        <p>Estimated Size: &nbsp; <strong>2.17 MiB</strong></p>
    </div>
</div>
</body></html>"""


def test_parse_archive_cost_and_size() -> None:
    assert _parse_archive_cost("Free!") == 0
    assert _parse_archive_cost("1,250") == 1250
    assert _parse_archive_cost("N/A") == 0
    assert _parse_archive_size("18.46 MiB") == int(18.46 * 1024**2)
    assert _parse_archive_size("2.17 MiB") == int(2.17 * 1024**2)
    assert _parse_archive_size("N/A") == 0


def test_parse_archive_info_page() -> None:
    info = _parse_archive_info(ARCHIVER_PAGE)
    assert info.funds == 1250
    assert info.original_cost == 0 and info.resample_cost == 0
    assert info.original_size == int(18.46 * 1024**2)
    assert info.resample_size == int(2.17 * 1024**2)
    assert "or=key" in (info.original_url or "")
    assert info.original_url == info.resample_url


def test_parse_archive_info_without_balance_does_not_misread_cost() -> None:
    """A page with no ``You have X GP`` row (current ExHentai layout) must not
    treat the ``Download Cost`` labels as the balance."""
    info = _parse_archive_info(ARCHIVER_PAGE.replace("You have <b style=\"color:#1a1a1a\">1,250</b> GP", ""))
    assert info.funds is None
    assert info.original_cost == 0 and info.original_size == int(18.46 * 1024**2)


def test_parse_gp_balance_kpg() -> None:
    from galleryvault.services.eh_client import ARCHIVE_GP_BALANCE_RE

    page = """<div style="margin-top:5px; font-weight:bold">Available: 288,429 kGP</div>"""
    match = ARCHIVE_GP_BALANCE_RE.search(page)
    assert match is not None
    assert int(float(match.group(1).replace(",", "")) * 1000) == 288_429_000


def test_parse_archive_info_unavailable_tier() -> None:
    """A tier with ``N/A`` cost/size must parse without crashing and mark its
    URL as unavailable so it is never charged or downloaded."""
    page = """<html><body>
    <div style="font-weight:bold">You have <b style="color:#1a1a1a">1,250</b> GP</div>
    <div style="width:180px; float:left">
        <div style="text-align:center; margin-top:4px">Download Cost: &nbsp;
            <strong>59,782 GP</strong></div>
        <form action="https://exhentai.org/archiver.php?gid=3188703&amp;token=t&amp;or=key"
              method="post">
            <input type="hidden" name="dltype" value="org"/>
            <div style="margin:3px auto"><input type="submit" name="dlcheck"
                                                value="Download Original Archive"
                                                style="width:180px"/></div>
        </form>
        <p>Estimated Size: &nbsp; <strong>2.78 GiB</strong></p>
    </div>
    <div style="width:180px; float:right">
        <div style="text-align:center; margin-top:4px">Download Cost: &nbsp;
            <strong>N/A</strong></div>
        <form action="https://exhentai.org/archiver.php?gid=3188703&amp;token=t&amp;or=key"
              method="post">
            <input type="hidden" name="dltype" value="res"/>
            <div style="margin:3px auto"><input type="submit" name="dlcheck"
                                                value="Download Resample Archive"
                                                disabled="disabled"/></div>
        </form>
        <p>Estimated Size: &nbsp; <strong>N/A</strong></p>
    </div>
</body></html>"""
    info = _parse_archive_info(page)
    assert info.funds == 1250
    assert info.original_url is not None
    assert info.resample_url is None
    assert info.resample_size == 0
    assert info.resample_cost == 0
    assert "or=key" in (info.original_url or "")


def _real_image(kind: str) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), "red").save(buffer, kind)
    return buffer.getvalue()


def _make_zip(images: list[tuple[str, bytes]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in images:
            archive.writestr(name, data)
    return buffer.getvalue()


class FakeArchiveClient:
    settings = SimpleNamespace(
        download_quality="resample", download_title="japanese"
    )

    def __init__(self) -> None:
        self.requests: list[tuple[str, str]] = []
        self.download_calls = 0

    async def fetch_gallery(
        self, gid, token, max_pages=None, *, resolve_urls=True,
        follow_newer: bool = True,
    ) -> GalleryData:
        pages = [
            GalleryPageData(i, f"https://exhentai.org/s/x/{gid}-{i}", f"tok{i}")
            for i in range(3)
        ]
        return GalleryData(
            int(gid), token, "Arc Title", pages, [{"namespace": "artist", "name": "a"}],
            "manga", "アーカイブ",
        )

    async def fetch_archive_info(self, gid: int, token: str) -> ArchiveInfo:
        return ArchiveInfo(
            funds=1000,
            original_cost=100,
            original_size=1024 * 1024,
            original_url="https://exhentai.org/archiver.php?gid=1&token=t&or=key",
            resample_cost=10,
            resample_size=512 * 1024,
            resample_url="https://exhentai.org/archiver.php?gid=1&token=t&or=key",
        )

    async def request_archive(self, url: str, dltype: str) -> str:
        self.requests.append((url, dltype))
        return "https://exhentai.org/dl/archive.zip"

    async def download_archive(self, url: str, dest: Path, cb=None) -> int:
        data = _make_zip(
            [
                ("b.jpg", _real_image("JPEG")),
                ("a.png", _real_image("PNG")),
                ("c.gif", _real_image("GIF")),
            ]
        )
        dest.write_bytes(data)
        if cb is not None:
            await cb(len(data), len(data))
        return len(data)

    async def resolve_page(self, gid, page, showkey=None) -> GalleryPageData:
        return page

    async def download_image_with_metadata(self, url: str) -> tuple[bytes, str]:
        return b"\xff\xd8\xff" + b"\x00" * 64, "image/jpeg"


@pytest.mark.asyncio
async def test_archive_downloader_writes_renamed_gallery(tmp_path: Path) -> None:
    client = FakeArchiveClient()
    result = await Downloader(client, tmp_path).execute(
        DownloadTask(1, "t", "title", mode="archive", quality="resample")
    )
    assert client.requests == [
        ("https://exhentai.org/archiver.php?gid=1&token=t&or=key", "res")
    ]
    # Renaming follows the archive's sorted filename order: a.png -> 1, b.jpg -> 2,
    # c.gif -> 3.
    assert sorted(p.name for p in result.path.glob("*.jpg")) == ["00000002.jpg"]
    assert sorted(p.name for p in result.path.glob("*.png")) == ["00000001.png"]
    assert sorted(p.name for p in result.path.glob("*.gif")) == ["00000003.gif"]
    metadata = (result.path / ".ehviewer").read_text().splitlines()
    assert metadata[:8] == ["VERSION2", "00000000", "1", "t", "1", "1", "20", "3"]
    assert metadata[-3:] == ["0 tok0", "1 tok1", "2 tok2"]
    assert not (result.path / ".archive.json").exists()
    assert not (result.path / "archive.zip").exists()

    # Unified .galleryvault.json sidecar written with all offline SSOT fields
    assert (result.path / ".galleryvault.json").exists()
    gv_data = json.loads((result.path / ".galleryvault.json").read_text(encoding="utf-8"))
    assert gv_data["version"] == 1
    assert gv_data["gid"] == 1
    assert gv_data["token"] == "t"
    assert gv_data["quality"] == "resample"
    assert gv_data["category"] == "manga"
    assert gv_data["title"] == "Arc Title"
    assert gv_data["title_jpn"] == "アーカイブ"
    assert gv_data["p_tokens"] == ["tok0", "tok1", "tok2"]
    assert gv_data["file_count"] == 3


@pytest.mark.asyncio
async def test_archive_downloader_records_speed_stats(tmp_path: Path) -> None:
    """Archive downloads must feed the live speed/ETA stats so the tasks UI
    shows a speed (the page-by-page path does via _record_bytes; the archive
    zip path used to skip it entirely)."""
    client = FakeArchiveClient()
    downloader = Downloader(client, tmp_path)
    recorded: list[tuple[int, int]] = []

    async def spy(gid: int, count: int, done: int) -> None:
        recorded.append((count, done))

    downloader._record_bytes = spy  # type: ignore[method-assign]
    await downloader.execute(
        DownloadTask(1, "t", "title", mode="archive", quality="resample")
    )
    assert recorded, "_record_bytes was never called for the archive download"
    assert all(bytes_count > 0 for bytes_count, _ in recorded)


@pytest.mark.asyncio
async def test_archive_original_tier_passes_org_dltype(tmp_path: Path) -> None:
    client = FakeArchiveClient()
    result = await Downloader(client, tmp_path).execute(
        DownloadTask(1, "t", "title", mode="archive", quality="original")
    )
    assert client.requests[0][1] == "org"
    gv_data = json.loads((result.path / ".galleryvault.json").read_text(encoding="utf-8"))
    assert gv_data["quality"] == "original"


@pytest.mark.asyncio
async def test_archive_insufficient_funds_is_not_retryable(tmp_path: Path) -> None:
    """With fallback disabled, insufficient GP still fails the task with
    ArchiveNotRetryableError (never burns the retry budget on a non-healing
    condition)."""

    class PoorClient(FakeArchiveClient):
        settings = SimpleNamespace(
            download_quality="resample",
            download_title="japanese",
            archive_fallback_pages=False,
        )

        async def fetch_archive_info(self, gid: int, token: str) -> ArchiveInfo:
            return ArchiveInfo(
                funds=5,
                original_cost=100,
                original_size=0,
                original_url=None,
                resample_cost=10,
                resample_size=0,
                resample_url=None,
            )

    client = PoorClient()
    with pytest.raises(ArchiveNotRetryableError):
        await Downloader(client, tmp_path).execute(
            DownloadTask(1, "t", "title", id=1, mode="archive", quality="resample")
        )
    assert client.requests == []


@pytest.mark.asyncio
async def test_archive_resume_keeps_zip_url(tmp_path: Path) -> None:
    """A failed transfer must not re-request the archive on the next attempt."""

    class FlakyClient(FakeArchiveClient):
        def __init__(self) -> None:
            super().__init__()
            self._failed = False

        async def download_archive(self, url: str, dest: Path, cb=None) -> int:
            self.download_calls += 1
            if not self._failed:
                self._failed = True
                dest.write_bytes(b"\x50\x4b" + b"\x00" * 32)  # partial zip
                raise EhClientError("ExHentai archive download failed")
            return await super().download_archive(url, dest, cb)

    client = FlakyClient()
    downloader = Downloader(client, tmp_path)
    with pytest.raises(EhClientError):
        await downloader.execute(
            DownloadTask(1, "t", "title", id=1, mode="archive", quality="resample")
        )
    # The persisted zip URL survives the failed attempt…
    state_file = tmp_path / ".gv-1" / ".archive.json"
    assert state_file.exists()
    assert client.requests == [("https://exhentai.org/archiver.php?gid=1&token=t&or=key", "res")]
    # …so a retry resumes the zip instead of charging GP a second time.
    result = await downloader.execute(
        DownloadTask(1, "t", "title", id=1, mode="archive", quality="resample")
    )
    assert client.download_calls == 2
    assert len(client.requests) == 1
    assert (result.path / "00000001.png").exists()


@pytest.mark.asyncio
async def test_archive_unavailable_tier_falls_back_to_pages(tmp_path: Path) -> None:
    """A gallery whose requested archive tier is unavailable (resample N/A)
    falls back to the page-by-page channel when archive_fallback_pages is on,
    instead of failing the whole download."""

    class NoResampleClient(FakeArchiveClient):
        async def fetch_archive_info(self, gid: int, token: str) -> ArchiveInfo:
            return ArchiveInfo(
                funds=1000,
                original_cost=100,
                original_size=1024 * 1024,
                original_url="https://exhentai.org/archiver.php?gid=1&token=t&or=key",
                resample_cost=0,
                resample_size=0,
                resample_url=None,
            )

    client = NoResampleClient()
    downloader = Downloader(client, tmp_path)
    task = DownloadTask(1, "t", "title", mode="archive", quality="resample")
    assert task.archive_fallback is False
    result = await downloader.execute(task)
    # No archive was ever requested; the gallery came down page-by-page.
    assert client.requests == []
    assert result.pages == 3
    assert task.archive_fallback is True
    assert sorted(p.name for p in result.path.glob("*.jpg")) == [
        "00000001.jpg",
        "00000002.jpg",
        "00000003.jpg",
    ]
    assert not (tmp_path / ".gv-1").exists()


@pytest.mark.asyncio
async def test_archive_fallback_disabled_keeps_failure(tmp_path: Path) -> None:
    """With archive_fallback_pages off, an unavailable archive tier still
    fails the task with ArchiveNotRetryableError."""

    class NoResampleClient(FakeArchiveClient):
        settings = SimpleNamespace(
            download_quality="resample",
            download_title="japanese",
            archive_fallback_pages=False,
        )

        async def fetch_archive_info(self, gid: int, token: str) -> ArchiveInfo:
            return ArchiveInfo(
                funds=1000,
                original_cost=100,
                original_size=1024 * 1024,
                original_url=None,
                resample_cost=0,
                resample_size=0,
                resample_url=None,
            )

    client = NoResampleClient()
    with pytest.raises(ArchiveNotRetryableError):
        await Downloader(client, tmp_path).execute(
            DownloadTask(1, "t", "title", id=1, mode="archive", quality="resample")
        )
    assert client.requests == []


def test_safe_extract_zip_blocks_zip_slip_and_symlink(tmp_path: Path) -> None:
    """_extract_zip must reject path traversal and symlinks in archive."""
    dest = tmp_path / "extract_dest"
    zip_slip = tmp_path / "slip.zip"
    with zipfile.ZipFile(zip_slip, "w") as zf:
        zf.writestr("../../escape.txt", b"malicious content")

    with pytest.raises(ArchiveNotRetryableError, match="escapes extraction dir"):
        Downloader._extract_zip(zip_slip, dest)
    assert not (tmp_path / "escape.txt").exists()


@pytest.mark.asyncio
async def test_download_archive_416_resets_corrupt_file(tmp_path: Path) -> None:
    """When server returns 416 and local file is corrupt/oversized, file is removed."""
    from galleryvault.config import Settings
    from galleryvault.services.eh_client import EhClient

    dest = tmp_path / "corrupt.zip"
    dest.write_bytes(b"corrupt partial bytes longer than total")

    class MockTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                status_code=416,
                headers={"Content-Range": "bytes */10"},
                request=request,
            )

    client = EhClient(
        Settings(exhentai_base_url="https://exhentai.org"),
        transport=MockTransport(),
    )
    try:
        with pytest.raises(EhClientError, match="not satisfiable"):
            await client.download_archive("https://exhentai.org/archive.zip", dest)
        assert not dest.exists()
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_archive_fallback_restart_and_marker_retention(tmp_path: Path) -> None:
    """When marker file exists, task and Downloader maintain archive_fallback=True, mode stays unchanged."""
    marker_dir = tmp_path / ".gv-201"
    marker_dir.mkdir(parents=True, exist_ok=True)
    marker_file = marker_dir / ".archive_fallback"
    marker_file.touch()

    class DummyClient:
        pass

    # Initial downloader instance detects marker
    downloader = Downloader(DummyClient(), tmp_path)  # type: ignore[arg-type]
    assert downloader.is_archive_fallback(201) is True
    assert Downloader.check_archive_fallback(tmp_path, 201) is True

    # "Restart": new Downloader instance pointing to same root with marker file present
    restarted_downloader = Downloader(DummyClient(), tmp_path)  # type: ignore[arg-type]
    assert restarted_downloader.is_archive_fallback(201) is True
    assert Downloader.check_archive_fallback(tmp_path, 201) is True

    # Task execution under restarted downloader sets task.archive_fallback=True and keeps mode="archive"
    class FakePagesClient(FakeArchiveClient):
        pass

    client = FakePagesClient()
    downloader_with_client = Downloader(client, tmp_path)
    task = DownloadTask(201, "t", "title", mode="archive", quality="resample")
    assert task.archive_fallback is False
    assert task.mode == "archive"

    result = await downloader_with_client.execute(task)
    assert task.archive_fallback is True
    assert task.mode == "archive"
    assert result.pages == 3


@pytest.mark.asyncio
async def test_downloads_api_archive_fallback_serialization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GET /api/downloads serializes archive_fallback correctly."""
    from galleryvault.app.routers import downloads as downloads_router
    from galleryvault.app.state import app_state

    class FakeTaskRow:
        def __init__(
            self,
            id: int,
            gid: int,
            mode: str | None,
            status: str = "downloading",
            archive_fallback: bool = False,
        ) -> None:
            self.id = id
            self.gid = gid
            self.mode = mode
            self.status = status
            self.title = f"Task {gid}"
            self.title_jpn = None
            self.retry_count = 0
            self.max_retries = 3
            self.current_page = 1
            self.total_pages = 10
            self.error_message = None
            self.quality = "resample"
            self.archive_fallback = archive_fallback

    class FakeRepo:
        def __init__(self, session) -> None:
            pass

        async def list_page(self, page: int, page_size: int, status: str | None = None):
            rows = [
                FakeTaskRow(1, 101, "archive", archive_fallback=True),
                FakeTaskRow(2, 102, "archive", "failed", archive_fallback=True),
                FakeTaskRow(3, 103, "archive"),
                FakeTaskRow(4, 104, "pages"),
            ]
            return len(rows), rows

    monkeypatch.setattr(downloads_router, "DownloadRepository", FakeRepo)

    class DummyClient:
        pass

    downloader = Downloader(DummyClient(), tmp_path)  # type: ignore[arg-type]
    task101 = DownloadTask(101, "t", "t", mode="archive", archive_fallback=True)
    await downloader.enqueue(task101)

    marker_dir = tmp_path / ".gv-102"
    marker_dir.mkdir(parents=True, exist_ok=True)
    (marker_dir / ".archive_fallback").touch()

    monkeypatch.setattr(app_state, "downloader", downloader)

    class DummySession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

    async def _dummy_get_session():
        yield DummySession()

    monkeypatch.setattr(downloads_router, "get_session", _dummy_get_session)

    res = await downloads_router.list_downloads()
    items = {item["gid"]: item for item in res["items"]}

    assert items[101]["archive_fallback"] is True
    assert items[102]["archive_fallback"] is True
    assert items[103]["archive_fallback"] is False
    assert items[104]["archive_fallback"] is False


@pytest.mark.asyncio
async def test_this_copy_archive_download_ignores_a_newer_version(tmp_path: Path) -> None:
    class ReplacedArchiveClient(FakeArchiveClient):
        async def fetch_gallery(
            self, gid, token, max_pages=None, *, resolve_urls=True, follow_newer=True
        ) -> GalleryData:
            assert follow_newer is False
            gallery = await super().fetch_gallery(gid, token)
            return replace(gallery, replaced_by=(99, "newer"))

    result = await Downloader(ReplacedArchiveClient(), tmp_path).execute(
        DownloadTask(1, "t", "title", mode="gallery_archive", quality="resample")
    )

    assert (result.gid, result.pages) == (1, 3)
