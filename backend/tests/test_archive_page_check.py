"""Archive downloads must not ingest unusable pages.

An archive holding a zero-byte or undecodable member used to be renamed into the
gallery and reported as a success. Now the task fails, names the pages and keeps
the paid download link.
"""

from __future__ import annotations

import asyncio
import io
import json
import random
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
from galleryvault.services import downloader
from galleryvault.services.deletion import collapse_same_stem_pages
from galleryvault.services.download import attempt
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

    async def fetch_gallery(self, gid, token, max_pages=None, *, resolve_urls=True, follow_newer=True):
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


def _png(width: int, height: int, idat: bytes | None, *, depth: int = 8, color: int = 2) -> bytes:
    def chunk(kind: bytes, body: bytes) -> bytes:
        crc = struct.pack(">I", zlib.crc32(kind + body))
        return struct.pack(">I", len(body)) + kind + body + crc

    header = struct.pack(">IIBBBBB", width, height, depth, color, 0, 0, 0)
    data = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
    if idat is not None:
        data += chunk(b"IDAT", idat)
    return data + chunk(b"tEXt", b"pad\x00" + b"x" * 600) + chunk(b"IEND", b"")


_ROWS = b"".join(b"\x00" + random.Random(y).randbytes(64 * 3) for y in range(64))
_WHOLE_PNG = _png(64, 64, zlib.compress(_ROWS))
_HUGE_ROWS = zlib.compress(b"\x00" * ((1 + 2500) * 10000))  # 20000x10000, 1 bit
_TRUNCATED_PNGS = {
    "stream-cut": _png(64, 64, zlib.compress(_ROWS)[:30]),
    "rows-missing": _png(64, 64, zlib.compress(_ROWS[: len(_ROWS) // 2])),
    "no-stream-checksum": _png(64, 64, zlib.compress(_ROWS)[:-4]),
    "no-iend-crc": _WHOLE_PNG[:-4],
    "no-iend": _WHOLE_PNG[:-12],
    "bad-chunk-crc": _WHOLE_PNG[:-16] + b"\0\0\0\0" + _WHOLE_PNG[-12:],
    "oversized-empty": _png(20000, 10000, None),
    "oversized-no-iend": _png(20000, 10000, _HUGE_ROWS, depth=1, color=0)[:-12],
}


def _fake_jpeg() -> bytes:
    """Passes the magic and end-marker checks, but cannot be decoded."""
    return b"\xff\xd8\xff" + b"\x01" * 600 + b"\xff\xd9"


def _state(root: Path) -> dict[str, object]:
    return json.loads((root / ".gv-1" / ".archive.json").read_text(encoding="utf-8"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad",
    [b"", b"not an image" * 100, b"\xff\xd8\xff\xd9", _damaged_webp(), *_TRUNCATED_PNGS.values()],
    ids=["empty", "garbage", "header-only", "damaged-webp", *_TRUNCATED_PNGS],
)
async def test_bad_member_fails_the_task_and_publishes_nothing(
    tmp_path: Path, bad: bytes
) -> None:
    client = _Client([("1.jpg", GOOD), ("2.png", bad), ("3.jpg", GOOD)])

    with pytest.raises(Exception, match="第 2 页") as caught:
        await Downloader(client, tmp_path).execute(_task())

    assert type(caught.value).__name__ == "ArchiveBadPagesError"
    assert client.fetched == []  # no page is fetched on its own
    assert _pages(tmp_path) == {}
    assert not list(tmp_path.glob("1-*"))
    assert _state(tmp_path)["zip_url"]
    assert ImageFile.LOAD_TRUNCATED_IMAGES  # thumbnails stay tolerant


@pytest.mark.asyncio
async def test_bad_pages_are_listed_as_ranges(tmp_path: Path) -> None:
    members = [(f"{n}.jpg", GOOD if n in (1, 5) else b"") for n in range(1, 8)]

    with pytest.raises(Exception, match="5 个坏页，未入库：第 2-4, 6-7 页"):
        await Downloader(_Client(members), tmp_path).execute(_task())


@pytest.mark.asyncio
async def test_existing_originals_are_left_alone(tmp_path: Path) -> None:
    old = tmp_path / "1-Arc"
    old.mkdir()
    originals = {"00000001.jpg": _image("JPEG", 7), "00000002.jpg": _image("JPEG", 8)}
    for name, data in originals.items():
        (old / name).write_bytes(data)
    client = _Client([("1.webp", _image("WEBP")), ("2.webp", b"")])

    with pytest.raises(Exception, match="坏页"):
        await Downloader(client, tmp_path).execute(_task())

    assert {p.name: p.read_bytes() for p in old.iterdir()} == originals


@pytest.mark.asyncio
@pytest.mark.parametrize("fallback", [True, False])
async def test_retry_after_a_restart_reuses_the_paid_link(
    tmp_path: Path, fallback: bool
) -> None:
    client = _Client([("1.jpg", GOOD), ("2.jpg", b"")], fallback=fallback)
    for _ in range(2):
        with pytest.raises(Exception, match="第 2 页"):
            await Downloader(client, tmp_path).execute(_task())
        await cleanup_partial_downloads(tmp_path, _FailedTaskOnly)

    client.members = [("1.jpg", GOOD), ("2.jpg", REFETCHED)]
    result = await Downloader(client, tmp_path).execute(_task())

    assert client.archive_requests == 1
    assert client.fetched == []
    assert _pages(tmp_path) == {"00000001.jpg": GOOD, "00000002.jpg": REFETCHED}
    assert not (result.path / ".archive.json").exists()


@pytest.mark.asyncio
async def test_clean_archive_is_published(tmp_path: Path) -> None:
    client = _Client([("1.jpg", GOOD), ("2.png", _image("PNG")), ("3.gif", _image("GIF"))])

    await Downloader(client, tmp_path).execute(_task())

    assert sorted(_pages(tmp_path)) == ["00000001.jpg", "00000002.png", "00000003.gif"]


class _FailedTaskOnly:
    """The startup sweep sees no pending or downloading task."""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None

    async def execute(self, stmt):
        return []


@pytest.mark.asyncio
async def test_disabled_fallback_retry_after_a_page_count_mismatch(tmp_path: Path) -> None:
    client = _Client([("1.jpg", GOOD), ("2.jpg", GOOD)], fallback=False)
    short = client.fetch_gallery

    async def _three_pages(gid, token, max_pages=None, *, resolve_urls=True, follow_newer=True):
        gallery = await short(gid, token, resolve_urls=resolve_urls)
        gallery.pages.append(GalleryPageData(2, f"https://exhentai.org/s/t/{gid}-3", "t"))
        return gallery

    client.fetch_gallery = _three_pages
    for _ in range(2):
        with pytest.raises(ArchiveNotRetryableError, match="page count"):
            await Downloader(client, tmp_path).execute(_task())
        await cleanup_partial_downloads(tmp_path, _FailedTaskOnly)

    assert client.archive_requests == 1


@pytest.mark.asyncio
async def test_task_row_and_notification_name_the_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _Client([("1.jpg", GOOD), ("2.jpg", b"")])
    with pytest.raises(Exception) as caught:
        await Downloader(client, tmp_path).execute(_task())
    row = SimpleNamespace(
        status="downloading", retry_count=0, max_retries=10, retry_at=None,
        finished_at=None, error_message=None, updated_at=None,
    )
    sent: list[tuple[str, ...]] = []

    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        def begin(self):
            return self

        async def get(self, *_):
            return row

    async def _nothing(*_args: object) -> None:
        return None

    async def _notify(*args: str) -> None:
        sent.append(args)

    monkeypatch.setattr(
        attempt, "DownloadRepository", lambda _s: SimpleNamespace(record_attempt=_nothing)
    )
    monkeypatch.setattr(attempt, "record_download_notification", _notify)

    await attempt._apply_retry_policy(_Session, _task(), caught.value)

    assert row.status == "failed"  # no automatic retry
    assert "第 2 页" in row.error_message
    assert sent[0][0] == "fail"
    assert "第 2 页" in sent[0][2]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad",
    [
        _TRUNCATED_PNGS["stream-cut"],
        _TRUNCATED_PNGS["no-iend-crc"],
        b"\x89PNG\r\n\x1a\n" + _png(1, 1, zlib.compress(b"\0" * 4))[8:45],
    ],
    ids=["stream-cut", "no-iend-crc", "tiny"],
)
async def test_truncated_png_is_rejected_page_by_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad: bytes
) -> None:
    _skip_backoff(monkeypatch)
    client = _Client([("1.jpg", GOOD)], page_data=bad)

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


def test_strict_check_survives_the_flag_being_set_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ImageFile, "LOAD_TRUNCATED_IMAGES", True)
    gif = _image("GIF")

    assert downloader._image_problem(gif[: len(gif) // 2] + b";")


def test_oversized_image_that_cannot_be_verified_is_rejected() -> None:
    start = GOOD.index(b"\xff\xc0") + 5
    huge = GOOD[:start] + struct.pack(">HH", 20000, 20000) + GOOD[start + 4 :]

    assert downloader._image_problem(huge)


def test_oversized_complete_png_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)

    assert downloader._image_problem(_image("PNG")) is None


@pytest.mark.asyncio
async def test_damaged_old_original_does_not_shadow_the_new_page(tmp_path: Path) -> None:
    old = tmp_path / "1-Arc"
    old.mkdir()
    (old / "00000002.jpg").write_bytes(_fake_jpeg())
    (old / "00000002.jpg.damaged").write_bytes(b"first")
    (old / "00000002.jpg.damaged2").symlink_to(tmp_path / "gone")
    webp = _image("WEBP", 3)
    client = _Client([("1.jpg", GOOD), ("2.webp", webp)])

    await Downloader(client, tmp_path).execute(_task())
    collapse_same_stem_pages(old)

    assert (old / "00000002.webp").read_bytes() == webp
    assert (old / "00000002.jpg.damaged").read_bytes() == b"first"
    assert (old / "00000002.jpg.damaged2").is_symlink()
    assert (old / "00000002.jpg.damaged3").read_bytes() == _fake_jpeg()


@pytest.mark.asyncio
async def test_original_too_large_to_verify_is_not_set_aside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = tmp_path / "1-Arc"
    old.mkdir()
    buffer = io.BytesIO()
    Image.new("RGB", (100, 100), "red").save(buffer, "JPEG")
    (old / "00000001.jpg").write_bytes(buffer.getvalue())
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 3000)  # the new page fits, the old not
    buffer = io.BytesIO()
    Image.new("RGB", (64, 64), "blue").save(buffer, "WEBP")
    client = _Client([("1.webp", buffer.getvalue())])

    await Downloader(client, tmp_path).execute(_task())

    assert (old / "00000001.jpg").exists()
    assert not list(old.glob("*.damaged*"))


@pytest.mark.asyncio
async def test_member_with_bad_crc_is_one_bad_page(tmp_path: Path) -> None:
    class _BadCrc(_Client):
        async def download_archive(self, url: str, dest: Path, cb=None) -> int:
            await super().download_archive(url, dest, cb)
            dest.write_bytes(dest.read_bytes().replace(b"A" * 64, b"B" * 64))
            return dest.stat().st_size

    client = _BadCrc([("1.jpg", GOOD), ("2.jpg", b"A" * 64)])

    with pytest.raises(Exception, match="第 2 页"):
        await Downloader(client, tmp_path).execute(_task())


@pytest.mark.asyncio
async def test_zero_padded_jpeg_is_not_bad(tmp_path: Path) -> None:
    padded = GOOD + b"\x00" * 2048
    client = _Client([("1.jpg", padded)])

    await Downloader(client, tmp_path).execute(_task())

    assert _pages(tmp_path) == {"00000001.jpg": padded}


def test_avif_brand_far_into_the_box_is_recognised() -> None:
    brands = b"mif1" + b"\x00" * 4 + b"mif1" * 80 + b"avif"
    data = struct.pack(">I", len(brands) + 8) + b"ftyp" + brands + b"\x00" * 64

    assert "magic" not in downloader._image_problem(data)


@pytest.mark.asyncio
async def test_avif_with_mif1_major_brand_is_a_good_page(tmp_path: Path) -> None:
    avif = bytearray(_image("AVIF"))
    assert b"avif" in avif[16:32]
    avif[8:12] = b"mif1"
    client = _Client([("1.avif", bytes(avif))])

    await Downloader(client, tmp_path).execute(_task())

    assert client.fetched == []
    assert _pages(tmp_path) == {"00000001.avif": bytes(avif)}


@pytest.mark.asyncio
async def test_small_gif_without_its_trailer_is_a_bad_page(tmp_path: Path) -> None:
    buffer = io.BytesIO()
    Image.new("P", (4, 4)).save(buffer, "GIF")
    gif = buffer.getvalue()
    assert len(gif) <= 512 and gif.endswith(b";")
    client = _Client([("1.jpg", GOOD), ("2.gif", gif[:-1])])

    with pytest.raises(Exception, match="第 2 页"):
        await Downloader(client, tmp_path).execute(_task())


@pytest.mark.asyncio
async def test_short_archive_with_a_bad_page_does_not_fall_back(tmp_path: Path) -> None:
    client = _Client([("1.jpg", GOOD), ("2.jpg", b"")])
    listing = client.fetch_gallery

    async def _three_pages(gid, token, max_pages=None, *, resolve_urls=True, follow_newer=True):
        gallery = await listing(gid, token, resolve_urls=resolve_urls)
        gallery.pages.append(GalleryPageData(2, f"https://exhentai.org/s/t/{gid}-3", "t"))
        return gallery

    client.fetch_gallery = _three_pages

    with pytest.raises(Exception, match="第 2 页.*归档 2 页，画廊 3 页"):
        await Downloader(client, tmp_path).execute(_task())
    assert client.fetched == []


@pytest.mark.asyncio
@pytest.mark.parametrize("fallback", [True, False])
async def test_failed_transfer_keeps_the_paid_link_through_a_restart(
    tmp_path: Path, fallback: bool
) -> None:
    client = _Client([("1.jpg", GOOD)], fallback=fallback)
    transfer = client.download_archive

    async def _refused(url: str, dest: Path, cb=None) -> int:
        raise RuntimeError("authentication required")

    client.download_archive = _refused
    with pytest.raises(RuntimeError):
        await Downloader(client, tmp_path)._download_archive_once(_task())
    await cleanup_partial_downloads(tmp_path, _FailedTaskOnly)
    client.download_archive = transfer
    await Downloader(client, tmp_path).execute(_task())

    assert client.archive_requests == 1


@pytest.mark.asyncio
async def test_failed_publish_leaves_the_old_file_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = tmp_path / "1-Arc"
    old.mkdir()
    (old / "00000001.jpg").write_bytes(_fake_jpeg())
    client = _Client([("1.webp", _image("WEBP"))])

    def _disk_full(*_args: object, **_kwargs: object) -> None:
        raise OSError("No space left on device")

    monkeypatch.setattr("galleryvault.services.downloader.shutil.copytree", _disk_full)

    with pytest.raises(OSError):
        await Downloader(client, tmp_path)._download_archive_once(_task())

    assert [p.name for p in old.iterdir()] == ["00000001.jpg"]
