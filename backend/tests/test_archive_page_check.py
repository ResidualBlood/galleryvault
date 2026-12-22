"""Archive downloads must not ingest unusable pages.

An archive holding a zero-byte or undecodable member used to be renamed into the
gallery and reported as a success.
"""

from __future__ import annotations

import asyncio
import io
import random
import shutil
import struct
import zipfile
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image, ImageFile

# The running app imports this, which makes Pillow tolerate truncated images.
import galleryvault.services.thumbnails  # noqa: F401
from galleryvault.app.lifespan import cleanup_partial_downloads
from galleryvault.services.deletion import collapse_same_stem_pages
from galleryvault.services.downloader import (
    ArchiveNotRetryableError,
    Downloader,
    DownloadTask,
    _image_problem,
    _verify_image_file,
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
            GalleryPageData(i, f"https://exhentai.org/s/tok{i}/{gid}-{i + 1}", f"tok{i}")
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
        self.fetched.append(int(url.rsplit("-", 1)[1]))
        return self.page_data


def _skip_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    real_sleep = asyncio.sleep

    async def _no_wait(_seconds: float) -> None:
        await real_sleep(0)  # still yield: the pause watcher loops on sleep

    monkeypatch.setattr("galleryvault.services.downloader.asyncio.sleep", _no_wait)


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
    _skip_backoff(monkeypatch)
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


def _avif_header_only() -> bytes:
    return b"\x00\x00\x00\x20ftypavif" + b"\x00" * 24


@pytest.mark.asyncio
async def test_avif_header_without_image_is_rejected(tmp_path: Path) -> None:
    client = _Client([("1.jpg", GOOD), ("2.avif", _avif_header_only())])

    await Downloader(client, tmp_path).execute(_task())

    assert client.fetched == [2]
    assert sorted(_pages(tmp_path)) == ["00000001.jpg", "00000002.jpg"]


@pytest.mark.asyncio
async def test_small_fake_replacement_is_not_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _skip_backoff(monkeypatch)
    client = _Client([("1.jpg", GOOD), ("2.jpg", b"")], page_data=b"\xff\xd8\xff" + b"\x00" * 64)

    with pytest.raises(ValueError, match="integrity check failed"):
        await Downloader(client, tmp_path).execute(_task())
    assert _pages(tmp_path) == {}


@pytest.mark.asyncio
async def test_damaged_old_original_does_not_shadow_the_new_page(tmp_path: Path) -> None:
    old = tmp_path / "1-Arc"
    old.mkdir()
    damaged = b"\xff\xd8\xff" + b"\x01" * 600 + b"\xff\xd9"
    (old / "00000002.jpg").write_bytes(damaged)
    webp = _image("WEBP", 3)
    client = _Client([("1.jpg", GOOD), ("2.webp", webp)])

    await Downloader(client, tmp_path).execute(_task())
    collapse_same_stem_pages(old)

    assert (old / "00000002.webp").read_bytes() == webp
    assert not (old / "00000002.jpg").exists()
    assert (old / "00000002.jpg.damaged").read_bytes() == damaged


@pytest.mark.asyncio
async def test_incomplete_listing_does_not_publish_a_short_gallery(tmp_path: Path) -> None:
    class _Truncating(_Client):
        calls = 0

        async def fetch_gallery(self, gid, token, max_pages=None, *, resolve_urls=True):
            gallery = await super().fetch_gallery(gid, token, resolve_urls=resolve_urls)
            self.calls += 1
            if self.calls > 1:
                del gallery.pages[2:]
            return gallery

    client = _Truncating([("1.jpg", GOOD), ("2.jpg", GOOD), ("3.jpg", b"")])

    with pytest.raises(ValueError, match="listing is incomplete"):
        await Downloader(client, tmp_path).execute(_task())
    assert _pages(tmp_path) == {}


@pytest.mark.asyncio
async def test_member_with_bad_crc_is_one_bad_page(tmp_path: Path) -> None:
    class _BadCrc(_Client):
        async def download_archive(self, url: str, dest: Path, cb=None) -> int:
            await super().download_archive(url, dest, cb)
            dest.write_bytes(dest.read_bytes().replace(b"A" * 64, b"B" * 64))
            return dest.stat().st_size

    client = _BadCrc([("1.jpg", GOOD), ("2.jpg", b"A" * 64)])

    await Downloader(client, tmp_path).execute(_task())

    assert client.archive_requests == 1
    assert client.fetched == [2]


@pytest.mark.asyncio
async def test_restart_while_cleaning_up_does_not_download_the_archive_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _Client([("1.jpg", GOOD), ("2.jpg", b"")])
    real_rmtree = shutil.rmtree

    def _die(path, *args, **kwargs):
        if Path(path).name == "_unzip":
            raise KeyboardInterrupt
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr("shutil.rmtree", _die)
    downloads: list[str] = []
    original = client.download_archive

    async def _counted(url: str, dest: Path, cb=None) -> int:
        downloads.append(url)
        return await original(url, dest, cb)

    client.download_archive = _counted
    with pytest.raises(BaseException):  # noqa: B017 - the simulated restart
        await Downloader(client, tmp_path)._download_archive_once(_task())
    monkeypatch.setattr("shutil.rmtree", real_rmtree)

    result = await Downloader(client, tmp_path).execute(_task())

    assert len(downloads) == 1
    assert client.fetched == [2]
    assert not (result.path / "_unzip").exists()


@pytest.mark.asyncio
async def test_turning_fallback_off_stops_page_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _skip_backoff(monkeypatch)
    client = _Client([("1.jpg", GOOD), ("2.jpg", b"")], page_data=b"")
    with pytest.raises(ValueError, match="0 bytes"):
        await Downloader(client, tmp_path).execute(_task())

    client.settings.archive_fallback_pages = False
    client.fetched.clear()
    with pytest.raises(ArchiveNotRetryableError, match="unusable pages: 2"):
        await Downloader(client, tmp_path).execute(_task())
    assert client.fetched == []


@pytest.mark.asyncio
async def test_zero_padded_jpeg_is_not_bad(tmp_path: Path) -> None:
    padded = GOOD + b"\x00" * 2048
    client = _Client([("1.jpg", padded), ("2.jpg", b"")])

    await Downloader(client, tmp_path).execute(_task())

    assert client.fetched == [2]
    assert _pages(tmp_path)["00000001.jpg"] == padded


def _png(width: int, height: int, idat: bytes | None) -> bytes:
    def chunk(kind: bytes, body: bytes) -> bytes:
        crc = struct.pack(">I", zlib.crc32(kind + body))
        return struct.pack(">I", len(body)) + kind + body + crc

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    data = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
    if idat is not None:
        data += chunk(b"IDAT", idat)
    return data + chunk(b"tEXt", b"pad\x00" + b"x" * 600) + chunk(b"IEND", b"")


_ROWS = b"".join(b"\x00" + random.Random(y).randbytes(64 * 3) for y in range(64))
_TRUNCATED_PNGS = {
    "stream-cut": _png(64, 64, zlib.compress(_ROWS)[:30]),
    "rows-missing": _png(64, 64, zlib.compress(_ROWS[: len(_ROWS) // 2])),
    "oversized-empty": _png(20000, 10000, None),
    "oversized-short": _png(20000, 10000, zlib.compress(_ROWS)),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", _TRUNCATED_PNGS.values(), ids=_TRUNCATED_PNGS)
async def test_truncated_png_member_is_rejected(tmp_path: Path, bad: bytes) -> None:
    client = _Client([("1.jpg", GOOD), ("2.png", bad)])

    await Downloader(client, tmp_path).execute(_task())

    assert client.fetched == [2]
    assert _pages(tmp_path)["00000002.jpg"] == REFETCHED
    assert ImageFile.LOAD_TRUNCATED_IMAGES  # thumbnails stay tolerant


@pytest.mark.asyncio
async def test_truncated_png_is_rejected_page_by_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _skip_backoff(monkeypatch)
    client = _Client([("1.jpg", GOOD)], page_data=_TRUNCATED_PNGS["stream-cut"])

    with pytest.raises(ValueError, match="integrity check failed"):
        await Downloader(client, tmp_path).execute(DownloadTask(1, "t", "title", id=1))
    assert _pages(tmp_path) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("interlace", [0, 1])
@pytest.mark.parametrize("mode", ["1", "L", "P", "RGB", "RGBA", "I;16"])
async def test_complete_png_variants_are_kept(tmp_path: Path, mode: str, interlace: int) -> None:
    buffer = io.BytesIO()
    Image.new(mode, (13, 11)).save(buffer, "PNG", interlace=interlace)
    client = _Client([("1.png", buffer.getvalue())])

    await Downloader(client, tmp_path).execute(_task())

    assert client.fetched == []


@pytest.mark.asyncio
async def test_earlier_damaged_copy_is_not_overwritten(tmp_path: Path) -> None:
    old = tmp_path / "1-Arc"
    old.mkdir()
    damaged = b"\xff\xd8\xff" + b"\x01" * 600 + b"\xff\xd9"
    (old / "00000002.jpg").write_bytes(damaged)
    (old / "00000002.jpg.damaged").write_bytes(b"first")
    client = _Client([("1.jpg", GOOD), ("2.webp", _image("WEBP", 3))])

    await Downloader(client, tmp_path).execute(_task())

    kept = {p.read_bytes() for p in old.glob("*.damaged*")}
    assert kept == {b"first", damaged}


@pytest.mark.asyncio
async def test_listing_with_a_repeated_page_does_not_fill_the_wrong_slot(tmp_path: Path) -> None:
    class _Repeating(_Client):
        calls = 0

        async def fetch_gallery(self, gid, token, max_pages=None, *, resolve_urls=True):
            gallery = await super().fetch_gallery(gid, token, resolve_urls=resolve_urls)
            self.calls += 1
            if self.calls > 1:
                gallery.pages[2] = GalleryPageData(2, "https://exhentai.org/s/other/1-2", "other")
            return gallery

    client = _Repeating([("1.jpg", GOOD), ("2.jpg", GOOD), ("3.jpg", b"")])

    with pytest.raises(ValueError, match="listing is inconsistent"):
        await Downloader(client, tmp_path).execute(_task())
    assert client.fetched == []
    assert _pages(tmp_path) == {}


@pytest.mark.asyncio
async def test_restart_does_not_trust_a_leftover_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    temp = tmp_path / ".gv-1"
    temp.mkdir()
    (temp / "00000002.jpg").write_bytes(b"\xff\xd8\xff" + b"\x01" * 600 + b"\xff\xd9")
    client = _Client([("1.jpg", GOOD), ("2.jpg", b"")])
    real_rmtree = shutil.rmtree

    def _die(path, *args, **kwargs):
        if Path(path).name == "_unzip":
            raise KeyboardInterrupt
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr("shutil.rmtree", _die)
    with pytest.raises(BaseException):  # noqa: B017 - the simulated restart
        await Downloader(client, tmp_path)._download_archive_once(_task())
    monkeypatch.setattr("shutil.rmtree", real_rmtree)

    await Downloader(client, tmp_path).execute(_task())

    assert client.fetched == [2]
    assert _pages(tmp_path)["00000002.jpg"] == REFETCHED


@pytest.mark.asyncio
async def test_retry_with_fallback_disabled_does_not_buy_the_archive_again(
    tmp_path: Path,
) -> None:
    client = _Client([("1.jpg", GOOD), ("2.jpg", b"")], fallback=False)

    for _ in range(2):
        with pytest.raises(ArchiveNotRetryableError, match="unusable pages: 2"):
            await Downloader(client, tmp_path).execute(_task())

    assert client.archive_requests == 1
    assert client.fetched == []


class _FailedTaskOnly:
    """The startup sweep sees no pending or downloading task."""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None

    async def execute(self, stmt):
        return []


@pytest.mark.asyncio
async def test_startup_sweep_keeps_an_unfinished_archive(tmp_path: Path) -> None:
    client = _Client([("1.jpg", GOOD), ("2.jpg", b"")], fallback=False)
    with pytest.raises(ArchiveNotRetryableError):
        await Downloader(client, tmp_path).execute(_task())

    await cleanup_partial_downloads(tmp_path, _FailedTaskOnly)

    client.settings.archive_fallback_pages = True
    await Downloader(client, tmp_path).execute(_task())
    assert client.archive_requests == 1
    assert client.fetched == [2]


@pytest.mark.asyncio
async def test_avif_with_mif1_major_brand_is_a_good_page(tmp_path: Path) -> None:
    avif = bytearray(_image("AVIF"))
    assert b"avif" in avif[16:32]
    avif[8:12] = b"mif1"
    client = _Client([("1.avif", bytes(avif))])

    await Downloader(client, tmp_path).execute(_task())

    assert client.fetched == []
    assert _pages(tmp_path) == {"00000001.avif": bytes(avif)}


def _tiny_png(width: int, height: int, idat: bytes | None) -> bytes:
    data = _png(width, height, idat)
    pad = data.index(b"tEXt") - 4
    return data[:pad] + data[-12:]


_TINY_PNGS = {
    "stream-cut": _tiny_png(1, 1, zlib.compress(b"\0" * 4)[:5]),
    "oversized-empty": _tiny_png(20000, 10000, None),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", _TINY_PNGS.values(), ids=_TINY_PNGS)
async def test_tiny_broken_png_is_rejected_page_by_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad: bytes
) -> None:
    _skip_backoff(monkeypatch)
    assert len(bad) <= 512
    client = _Client([("1.jpg", GOOD)], page_data=bad)

    with pytest.raises(ValueError, match="integrity check failed"):
        await Downloader(client, tmp_path).execute(DownloadTask(1, "t", "title", id=1))


def test_png_without_its_stream_checksum_is_rejected() -> None:
    assert _image_problem(_tiny_png(1, 1, zlib.compress(b"\0" * 4)[:-4]), decode_small=True)
    assert _image_problem(_tiny_png(1, 1, zlib.compress(b"\0" * 4)), decode_small=True) is None


def test_strict_check_survives_the_flag_being_set_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ImageFile, "LOAD_TRUNCATED_IMAGES", True)
    gif = _image("GIF")

    assert _image_problem(gif[: len(gif) // 2] + b";")


def test_oversized_image_that_cannot_be_verified_is_rejected() -> None:
    start = GOOD.index(b"\xff\xc0") + 5
    huge = GOOD[:start] + struct.pack(">HH", 20000, 20000) + GOOD[start + 4 :]

    assert _image_problem(huge)


def test_oversized_complete_png_is_accepted_and_resumed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)
    page = tmp_path / "00000001.png"
    page.write_bytes(_image("PNG"))

    assert _image_problem(page.read_bytes()) is None
    assert _verify_image_file(page)


def test_zero_padded_gif_is_resumed(tmp_path: Path) -> None:
    page = tmp_path / "00000001.gif"
    page.write_bytes(_image("GIF") + b"\x00" * 2048)

    assert _verify_image_file(page)


def test_avif_brand_far_into_the_box_is_recognised() -> None:
    brands = b"mif1" + b"\x00" * 4 + b"mif1" * 80 + b"avif"
    data = struct.pack(">I", len(brands) + 8) + b"ftyp" + brands + b"\x00" * 64

    assert "magic" not in _image_problem(data)


@pytest.mark.asyncio
async def test_dangling_damaged_link_is_not_overwritten(tmp_path: Path) -> None:
    old = tmp_path / "1-Arc"
    old.mkdir()
    (old / "00000002.jpg").write_bytes(b"\xff\xd8\xff" + b"\x01" * 600 + b"\xff\xd9")
    (old / "00000002.jpg.damaged").symlink_to(tmp_path / "gone")
    client = _Client([("1.jpg", GOOD), ("2.webp", _image("WEBP", 3))])

    await Downloader(client, tmp_path).execute(_task())

    assert (old / "00000002.jpg.damaged").is_symlink()


class _Listing(_Client):
    """Serves the gallery listing in the given page-number order."""

    def __init__(self, numbers: list[int], *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.numbers = numbers

    async def fetch_gallery(self, gid, token, max_pages=None, *, resolve_urls=True):
        gallery = await super().fetch_gallery(gid, token, resolve_urls=resolve_urls)
        gallery.pages[:] = [
            GalleryPageData(i, f"https://exhentai.org/s/tok{n}/{gid}-{n}", f"tok{n}")
            for i, n in enumerate(self.numbers)
        ]
        return gallery


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["archive", "gallery"])
async def test_listing_missing_a_page_spends_nothing_and_saves_nothing(
    tmp_path: Path, mode: str
) -> None:
    client = _Listing([1, 3], [("1.jpg", GOOD), ("2.jpg", GOOD), ("3.jpg", GOOD)])
    task = DownloadTask(1, "t", "title", id=1, mode=mode, quality="resample")

    with pytest.raises(ValueError, match="listing is inconsistent"):
        await Downloader(client, tmp_path).execute(task)

    assert client.archive_requests == 0
    assert client.fetched == []


@pytest.mark.asyncio
async def test_listing_out_of_order_is_saved_by_page_number(tmp_path: Path) -> None:
    client = _Listing([1, 3, 2], [("1.jpg", GOOD), ("2.jpg", GOOD), ("3.jpg", GOOD)])

    await Downloader(client, tmp_path).execute(DownloadTask(1, "t", "title", id=1))

    assert sorted(client.fetched) == [1, 2, 3]
    saved = next(tmp_path.glob("1-*/.ehviewer")).read_text().split()
    assert [line for line in saved if line.startswith("tok")] == ["tok1", "tok2", "tok3"]


@pytest.mark.asyncio
async def test_disabled_fallback_retry_after_a_page_count_mismatch(tmp_path: Path) -> None:
    client = _Listing([1, 2, 3], [("1.jpg", GOOD), ("2.jpg", GOOD)], fallback=False)

    for _ in range(2):
        with pytest.raises(ArchiveNotRetryableError, match="page count"):
            await Downloader(client, tmp_path).execute(_task())
        await cleanup_partial_downloads(tmp_path, _FailedTaskOnly)

    assert client.archive_requests == 1
