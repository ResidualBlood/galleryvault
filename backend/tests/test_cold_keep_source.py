"""A source is only deleted when nothing in it would be lost."""

from __future__ import annotations

import json
import os
import threading
import zipfile
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_cold_delete_gate import (
    _ArchiveSession,
    _FakeGallery,
    _PurgeSession,
    _use_settings,
)
from test_cold_unarchive import _factory
from test_cold_unarchive import _gallery as _restorable

from galleryvault.app.state import app_state
from galleryvault.services.cold import orchestrate as cold_orchestrate
from galleryvault.services.cold import restore as cold_restore
from galleryvault.services.cold.pack import ColdStorageError, cold_pack_gallery
from galleryvault.services.cold.paths import build_comic_info_xml, compute_cold_path
from galleryvault.services.cold.verify import may_delete_copy
from galleryvault.services.ingest import GalleryIngestService
from galleryvault.services.library import LibraryService

GID = 4242
PAGES = {"00000001.jpg": b"one", "00000002.jpg": b"two"}


def _write(directory: Path, files: dict[str, bytes]) -> Path:
    for name, data in files.items():
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return directory


def _zip(path: Path, members: list[tuple[str, bytes]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in members:
            zf.writestr(name, data)
    return path


def _setup(tmp_path: Path, monkeypatch, files: dict[str, bytes] = PAGES):
    cold = tmp_path / "cold"
    cold.mkdir()
    downloads = tmp_path / "downloads"
    _use_settings(monkeypatch, downloads, cold)
    source = _write(downloads / f"{GID}-gallery", files)
    return cold, source, _FakeGallery(1, GID, "gallery", source)


async def _archive(cold: Path, gallery: _FakeGallery) -> Path | None:
    return await cold_orchestrate.archive_one(
        1, cold_root=cold, delete_source=True, session_factory=lambda: _ArchiveSession(gallery)
    )


@pytest.mark.parametrize(
    "extra",
    [
        {"bonus.mp4": b"video"},
        {"ComicInfo.xml": b"<ComicInfo><Notes>mine</Notes></ComicInfo>"},
        {"cover.jpg": b"a first page named cover"},
        {"more/00000003.jpg": b"three"},
        {"metadata": b'{"gallery": {"gid": 4242}}'},
    ],
    ids=["attachment", "comicinfo-note", "cover-page", "nested-page", "jhentai-metadata"],
)
async def test_source_with_unpacked_content_is_kept(
    tmp_path: Path, monkeypatch, caplog: pytest.LogCaptureFixture, extra
) -> None:
    cold, source, gallery = _setup(tmp_path, monkeypatch, {**PAGES, **extra})

    with caplog.at_level("WARNING"):
        dest = await _archive(cold, gallery)

    assert dest is not None and gallery.storage_path == str(dest)
    assert all((source / name).read_bytes() == data for name, data in {**PAGES, **extra}.items())
    assert any("not in cold copy" in r.getMessage() for r in caplog.records)


async def test_source_with_only_regenerable_extras_is_deleted(tmp_path: Path, monkeypatch) -> None:
    extras = {
        ".ehviewer": b"VERSION2",
        ".galleryvault.json": b"{}",
        ".archive_fallback": b"",
        "Thumbs.db": b"x",
        "cover.jpg": PAGES["00000001.jpg"],
        "ComicInfo.xml": build_comic_info_xml("gallery", 2),
    }
    cold, source, gallery = _setup(tmp_path, monkeypatch, {**PAGES, **extras})

    assert await _archive(cold, gallery) is not None
    assert not source.exists()


@pytest.mark.filterwarnings("ignore:Duplicate name")
def test_cold_copy_must_hold_the_same_content(tmp_path: Path) -> None:
    source = _write(tmp_path / "src", PAGES)
    one, two = PAGES["00000001.jpg"], PAGES["00000002.jpg"]
    good = _zip(tmp_path / "good.cbz", [("0001.jpg", one), ("0002.jpg", two)])
    broken = tmp_path / "broken.cbz"
    broken.write_bytes(good.read_bytes()[:-10])

    assert may_delete_copy(good, source) is True
    for members in (
        [("0001.jpg", b"ONE"), ("0002.jpg", b"TWO")],  # same count, other bytes
        [("ComicInfo.xml", b"<ComicInfo/>")],  # no pages
        [("0001.jpg", one), ("0001.jpg", two)],  # repeated member name
    ):
        assert may_delete_copy(_zip(tmp_path / "bad.cbz", members), source) is False
    assert may_delete_copy(broken, source) is False


@pytest.mark.parametrize("max_cbz_bytes", [1 << 30, 1], ids=["cbz", "dir"])
async def test_pack_that_loses_pages_fails(tmp_path: Path, monkeypatch, max_cbz_bytes) -> None:
    """A writer that drops pages leaves no pack; the raise marks the task failed."""
    cold, source, gallery = _setup(tmp_path, monkeypatch)
    pack = partial(cold_pack_gallery, max_cbz_bytes=max_cbz_bytes)
    monkeypatch.setattr(cold_orchestrate, "cold_pack_gallery", pack)
    monkeypatch.setattr(zipfile.ZipFile, "write", lambda *a, **k: None)
    monkeypatch.setattr("shutil.copy2", lambda *a, **k: None)

    with pytest.raises(ColdStorageError, match="holds 0 of 2"):
        await _archive(cold, gallery)

    assert gallery.storage_path == str(source)
    assert not [p for p in cold.rglob("*") if p.is_file()]
    assert sorted(p.name for p in source.iterdir()) == sorted(PAGES)


async def test_purge_keeps_every_log(tmp_path: Path, monkeypatch) -> None:
    downloads, library = tmp_path / "downloads", tmp_path / "library"
    (tmp_path / "cold").mkdir()
    _use_settings(monkeypatch, downloads, tmp_path / "cold")
    app_state.settings.library_roots = [str(library)]
    logs = [
        _write(library, {"notes/diary.log": b"mine"}) / "notes" / "diary.log",
        _write(downloads, {"notes.log": b"mine"}) / "notes.log",
        _write(downloads, {f"{GID}-hot/notes.log": b"mine"}) / f"{GID}-hot" / "notes.log",
    ]

    await cold_orchestrate.purge_archived_sources_internal(
        session_factory=lambda: _PurgeSession([])
    )

    assert all(log.exists() for log in logs)


async def test_cold_root_inside_the_source_is_refused(tmp_path: Path, monkeypatch) -> None:
    _, source, gallery = _setup(tmp_path, monkeypatch)

    with pytest.raises(ColdStorageError, match="inside the source"):
        await _archive(source / "cold", gallery)

    assert sorted(p.name for p in source.iterdir()) == sorted(PAGES)
    assert gallery.storage_path == str(source)


def _sidecar(tags: list[str]) -> bytes:
    return json.dumps(
        {"gid": GID, "token": "t", "site": "e-hentai.org", "title": "Restore Me", "tags": tags}
    ).encode()


def _tagged_session(gallery, tags: list[str]):
    """A restore-test session whose gallery carries ``tags`` ("namespace:name")."""
    session = _factory(gallery)()
    rows = SimpleNamespace(all=lambda: [tuple(tag.split(":", 1)) for tag in tags])
    plain = session.execute

    async def execute(stmt):
        return rows if "tags.namespace" in str(stmt).lower() else await plain(stmt)

    session.execute = execute
    return lambda: session


async def _to_cold_and_back(tmp_path: Path, gallery, tags: list[str]) -> Path:
    cold = tmp_path / "cold"
    cold.mkdir(exist_ok=True)
    session = _tagged_session(gallery, tags)
    await cold_orchestrate.archive_one(
        gallery.id, cold_root=cold, delete_source=True, session_factory=session
    )
    assert not list((tmp_path / "downloads").iterdir())
    assert gallery.storage_tier == "cold"
    restored = await cold_restore.unarchive_one(
        gallery.id,
        download_root=tmp_path / "downloads",
        cold_root=cold,
        session_factory=session,
    )
    assert not [p for p in cold.rglob("*") if p.is_file()]
    return restored


@pytest.mark.parametrize(
    "later",
    [["artist:bob", "female:catgirl", "female:glasses"], ["female:catgirl", "artist:alice"]],
    ids=["tags-changed", "order-only"],
)
async def test_restored_gallery_can_be_archived_again(tmp_path: Path, later) -> None:
    tags = ["artist:alice", "female:catgirl"]
    source = _write(
        tmp_path / "downloads" / "337-Restore Me",
        {**PAGES, ".galleryvault.json": _sidecar(tags)},
    )
    gallery = _restorable(source)

    restored = await _to_cold_and_back(tmp_path, gallery, tags)
    await _to_cold_and_back(tmp_path, gallery, later)

    assert gallery.storage_path == str(restored)


async def test_restore_of_control_characters_off_the_loop(tmp_path: Path, monkeypatch) -> None:
    """ComicInfo.xml that no parser accepts, and the pack check in a worker thread."""
    gallery = _restorable(_write(tmp_path / "downloads" / "337-Restore Me", PAGES))
    gallery.title = "bad\x01title"
    threads, count = [], cold_restore._count_source_image_pages
    monkeypatch.setattr(
        cold_restore,
        "_count_source_image_pages",
        lambda path: threads.append(threading.current_thread()) or count(path),
    )

    await _to_cold_and_back(tmp_path, gallery, [])

    assert threads and threading.main_thread() not in threads


async def test_older_pack_is_refused_and_the_download_says_why(tmp_path: Path, monkeypatch) -> None:
    from galleryvault.services.download import ingest_pump

    cold, source, gallery = _setup(tmp_path, monkeypatch)
    old = compute_cold_path(cold, is_cbz=True, gid=GID, title="gallery")
    before = _zip(old, [("0001.jpg", b"old-1"), ("0002.jpg", b"old-2")]).read_bytes()
    session, repository = _ArchiveSession(gallery), AsyncMock()
    session.begin = lambda: session
    monkeypatch.setattr(ingest_pump, "DownloadRepository", lambda _: repository)
    monkeypatch.setattr(ingest_pump, "record_archive_notification", AsyncMock())
    monkeypatch.setattr(ingest_pump.wake, "_get_background_session_factory", lambda: lambda: session)
    monkeypatch.setattr(
        "galleryvault.services.cold_archive.archive_one",
        lambda gid, **kwargs: cold_orchestrate.archive_one(1, cold_root=cold, **kwargs),
    )

    await ingest_pump._archive_downloaded_gallery(GID)

    repository.update_archive_status.assert_awaited_with(
        GID, "fail", cold_orchestrate.ADOPT_REFUSED
    )
    assert gallery.storage_path == str(source)
    assert (source / "00000001.jpg").read_bytes() == PAGES["00000001.jpg"]
    assert old.read_bytes() == before


@pytest.mark.parametrize(
    ("leftover", "kept"),
    [
        ("00000001.jpg.damaged", False),
        ("00000002.jpg.damaged3", False),
        ("00000001.jpg.abc123.partial", False),
        ("00000009.jpg.damaged", True),  # no good page replaced it
        ("holiday.jpg.damaged", True),  # not a page the downloader set aside
    ],
)
async def test_downloader_leftovers(tmp_path: Path, monkeypatch, leftover, kept) -> None:
    cold, source, gallery = _setup(tmp_path, monkeypatch, {**PAGES, leftover: b"broken"})

    assert await _archive(cold, gallery) is not None

    assert source.exists() is kept


def test_cold_copy_with_a_corrupt_member_covers_nothing(tmp_path: Path) -> None:
    pages = [("0001.jpg", b"A" * 100_000), ("0002.jpg", b"B" * 100_000)]
    source = _write(tmp_path / "src", {"00000001.jpg": pages[0][1], "00000002.jpg": pages[1][1]})
    pack = _zip(tmp_path / "pack.cbz", pages)
    assert may_delete_copy(pack, source) is True

    data = bytearray(pack.read_bytes())
    data[data.index(b"B" * 100_000) + 50_000] ^= 1  # directory and CRC entries stay intact
    pack.write_bytes(bytes(data))

    assert may_delete_copy(pack, source) is False


async def test_repack_of_an_archive_source_is_verified(tmp_path: Path, monkeypatch) -> None:
    cold, _, gallery = _setup(tmp_path, monkeypatch)
    source = _zip(tmp_path / "library" / "source.cbz", sorted(PAGES.items()))
    gallery.storage_path = str(source)
    monkeypatch.setattr("shutil.copyfileobj", lambda *a, **k: None)

    with pytest.raises(ColdStorageError, match="of 2 source pages"):
        await _archive(cold, gallery)

    assert source.exists() and gallery.storage_path == str(source)
    assert not [p for p in cold.rglob("*") if p.is_file()]


def test_source_without_pages_is_never_covered(tmp_path: Path) -> None:
    source = _write(tmp_path / "src", {".ehviewer": b"VERSION2"})
    keep = _zip(tmp_path / "keep.cbz", [("0001.jpg", b"one")])

    assert may_delete_copy(keep, source) is False


def test_unreadable_subdirectory_keeps_the_source(tmp_path: Path, monkeypatch) -> None:
    source = _write(tmp_path / "src", {**PAGES, "locked/notes.txt": b"mine"})
    keep = _zip(tmp_path / "keep.cbz", sorted(PAGES.items()))
    scandir = os.scandir

    def deny(path="."):
        if Path(path).name == "locked":
            raise PermissionError(13, "Permission denied", str(path))
        return scandir(path)

    monkeypatch.setattr(os, "scandir", deny)

    assert may_delete_copy(keep, source) is False


def test_tag_order_in_comic_info_carries_no_meaning(tmp_path: Path) -> None:
    tags = ["female:catgirl", "female:glasses", "artist:alice", "artist:bob"]
    ours, theirs = (build_comic_info_xml("gallery", 2, t) for t in (tags, tags[::-1]))
    assert ours != theirs
    source = _write(tmp_path / "src", {**PAGES, "ComicInfo.xml": ours})
    keep = _zip(tmp_path / "keep.cbz", [*sorted(PAGES.items()), ("ComicInfo.xml", theirs)])

    assert may_delete_copy(keep, source) is True


async def test_user_comic_info_copied_into_the_sidecar_is_kept(tmp_path: Path) -> None:
    mine = b"<ComicInfo><Title>My title</Title><Genre>my shelf, reread</Genre></ComicInfo>"
    source = _write(tmp_path / "library" / "337-Foo", {**PAGES, "ComicInfo.xml": mine})
    batches = LibraryService([tmp_path / "library"]).scan_batches()
    GalleryIngestService.sync_directory_sidecars([m for batch in batches for m in batch])
    assert b"my shelf" in (source / ".galleryvault.json").read_bytes()
    session = _tagged_session(_restorable(source), ["female:from-e-site"])  # after tag sync

    await cold_orchestrate.archive_one(
        10, cold_root=tmp_path / "cold", delete_source=True, session_factory=session
    )

    assert (source / "ComicInfo.xml").read_bytes() == mine
