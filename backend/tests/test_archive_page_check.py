"""Archive downloads must not ingest unusable pages.

An archive holding a zero-byte or undecodable member used to be renamed into the
gallery and reported as a success.
"""

from __future__ import annotations

import asyncio
import io
import random
import struct
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from galleryvault.services.downloader import (
    ArchiveNotRetryableError,
    Downloader,
    DownloadTask,
)
from galleryvault.services.eh_client import ArchiveInfo, GalleryData, GalleryPageData


def _image(kind: str, seed: int = 0) -> bytes:
    noise = random.Random(seed).randbytes(64 * 64 * 3)
    buffer = io.BytesIO()
    Image.frombytes("RGB", (64, 64), noise).save(buffer, kind)
    return buffer.getvalue()


def _damaged_webp() -> bytes:
    """Consistent lengths, half a bitstream: only a full decode notices."""
    whole = _image("WEBP")
    data = bytearray(whole[: len(whole) // 2])
    data[4:8] = struct.pack("<I", len(data) - 8)  # RIFF size
    data[16:20] = struct.pack("<I", len(data) - 20)  # VP8 chunk size
    return bytes(data)


GOOD = _image("JPEG", 1)
REFETCHED = _image("JPEG", 2)


class _Client:
    def __init__(
        self,
        members: list[tuple[str, bytes]],
        *,
        fallback: bool = True,
        page_data: bytes = REFETCHED,
    ) -> None:
        self.settings = SimpleNamespace(
            download_quality="resample",
            download_title="japanese",
            archive_fallback_pages=fallback,
        )
        self.members = members
        self.page_data = page_data
        self.fetched: list[int] = []
        self.archive_requests = 0

    async def fetch_gallery(self, gid, token, max_pages=None, *, resolve_urls=True):
        pages = [
            GalleryPageData(i, f"https://exhentai.org/s/{i + 1}", f"tok{i}")
            for i in range(len(self.members))
        ]
        return GalleryData(int(gid), token, "Arc", pages)

    async def fetch_archive_info(self, gid: int, token: str) -> ArchiveInfo:
        url = "https://exhentai.org/archiver.php?or=key"
        return ArchiveInfo(
            funds=1000,
            original_cost=10,
            original_size=1024,
            original_url=url,
            resample_cost=1,
            resample_size=512,
            resample_url=url,
        )

    async def request_archive(self, url: str, dltype: str) -> str:
        self.archive_requests += 1
        return "https://exhentai.org/dl/archive.zip"

    async def download_archive(self, url: str, dest: Path, cb=None) -> int:
        with zipfile.ZipFile(dest, "w") as archive:
            for name, data in self.members:
                archive.writestr(name, data)
        return dest.stat().st_size

    async def resolve_page(self, gid, page, showkey=None):
        return page

    async def download_image(self, url: str) -> bytes:
        self.fetched.append(int(url.rsplit("/", 1)[1]))
        return self.page_data


def _task(quality: str = "resample") -> DownloadTask:
    return DownloadTask(1, "t", "title", id=1, mode="archive", quality=quality)


def _pages(root: Path) -> dict[str, bytes]:
    return {
        p.name: p.read_bytes()
        for p in root.rglob("0000*")
        if p.is_file() and not p.parent.name.startswith(".gv-")
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad",
    [b"", b"\x00" * 4096, b"not an image" * 100, b"\xff\xd8\xff\xd9", _damaged_webp()],
    ids=["empty", "zeros", "garbage", "header-only", "damaged-webp"],
)
async def test_unusable_member_is_fetched_as_a_single_page(tmp_path: Path, bad: bytes) -> None:
    client = _Client([("1.jpg", GOOD), ("2.webp", bad), ("3.jpg", GOOD)])
    task = _task()

    result = await Downloader(client, tmp_path).execute(task)

    assert client.fetched == [2]
    assert _pages(tmp_path) == {
        "00000001.jpg": GOOD,
        "00000002.jpg": REFETCHED,
        "00000003.jpg": GOOD,
    }
    assert result.pages == 3
    assert task.archive_fallback is True


@pytest.mark.asyncio
async def test_clean_archive_fetches_no_pages(tmp_path: Path) -> None:
    client = _Client([("1.jpg", GOOD), ("2.png", _image("PNG")), ("3.gif", _image("GIF"))])
    task = _task()

    await Downloader(client, tmp_path).execute(task)

    assert client.fetched == []
    assert sorted(_pages(tmp_path)) == ["00000001.jpg", "00000002.png", "00000003.gif"]
    assert task.archive_fallback is False


@pytest.mark.asyncio
async def test_page_that_cannot_be_refetched_fails_the_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_sleep = asyncio.sleep

    async def _no_wait(_seconds: float) -> None:
        await real_sleep(0)  # still yield: the pause watcher loops on sleep

    monkeypatch.setattr("galleryvault.services.downloader.asyncio.sleep", _no_wait)
    client = _Client([("1.jpg", GOOD), ("2.webp", b"")], page_data=_damaged_webp())

    with pytest.raises(ValueError, match="integrity check failed"):
        await Downloader(client, tmp_path).execute(_task())
    assert _pages(tmp_path) == {}

    # The retry keeps the good page and asks only for the missing one, without
    # buying the archive again.
    client.page_data = REFETCHED
    client.fetched.clear()
    await Downloader(client, tmp_path).execute(_task())

    assert client.archive_requests == 1
    assert client.fetched == [2]
    assert _pages(tmp_path) == {"00000001.jpg": GOOD, "00000002.jpg": REFETCHED}


@pytest.mark.asyncio
async def test_page_fallback_disabled_fails_and_names_the_pages(tmp_path: Path) -> None:
    client = _Client([("1.jpg", GOOD), ("2.jpg", b""), ("3.jpg", b"")], fallback=False)

    with pytest.raises(ArchiveNotRetryableError, match="2, 3"):
        await Downloader(client, tmp_path).execute(_task())

    assert client.fetched == []
    assert _pages(tmp_path) == {}


@pytest.mark.asyncio
async def test_original_webp_members_are_not_fetched_again(tmp_path: Path) -> None:
    webp = _image("WEBP")
    client = _Client([("1.webp", webp), ("2.webp", b""), ("3.webp", webp)])

    await Downloader(client, tmp_path).execute(_task("original"))

    assert client.fetched == [2]
    assert _pages(tmp_path)["00000001.webp"] == webp


@pytest.mark.asyncio
async def test_bad_page_is_not_restored_from_an_earlier_download(tmp_path: Path) -> None:
    """The old folder may hold the same damaged page from a silent success."""
    old = tmp_path / "1-Arc"
    old.mkdir()
    (old / "00000002.webp").write_bytes(_damaged_webp())
    client = _Client([("1.jpg", GOOD), ("2.webp", b"")])

    await Downloader(client, tmp_path).execute(_task())

    assert client.fetched == [2]
    assert _pages(tmp_path)["00000002.jpg"] == REFETCHED



@pytest.mark.asyncio
async def test_page_limit_does_not_drop_a_bad_archive_page(tmp_path: Path) -> None:
    client = _Client([("1.jpg", GOOD), ("2.jpg", GOOD), ("3.jpg", b"")])
    task = DownloadTask(1, "t", "title", id=1, mode="archive", quality="resample", max_pages=1)

    result = await Downloader(client, tmp_path).execute(task)

    assert client.fetched == [3]
    assert result.pages == 3
    assert sorted(_pages(tmp_path)) == ["00000001.jpg", "00000002.jpg", "00000003.jpg"]
