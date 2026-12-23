"""A source is only deleted when nothing in it would be lost."""

from __future__ import annotations

import zipfile
from functools import partial
from pathlib import Path

import pytest
from test_cold_delete_gate import (
    _ArchiveSession,
    _FakeGallery,
    _PurgeSession,
    _use_settings,
)

from galleryvault.app.state import app_state
from galleryvault.services.cold import orchestrate as cold_orchestrate
from galleryvault.services.cold.pack import ColdStorageError, cold_pack_gallery
from galleryvault.services.cold.paths import build_comic_info_xml, compute_cold_path
from galleryvault.services.cold.verify import may_delete_copy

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


async def test_redownload_is_not_replaced_by_an_older_pack(tmp_path: Path, monkeypatch) -> None:
    cold, source, gallery = _setup(tmp_path, monkeypatch)
    old = compute_cold_path(cold, is_cbz=True, gid=GID, title="gallery")
    _zip(old, [("0001.jpg", b"old-1"), ("0002.jpg", b"old-2")])
    before = old.read_bytes()

    assert await _archive(cold, gallery) is None

    assert gallery.storage_path == str(source)
    assert (source / "00000001.jpg").read_bytes() == PAGES["00000001.jpg"]
    assert old.read_bytes() == before


async def test_purge_keeps_logs_in_library_roots(tmp_path: Path, monkeypatch) -> None:
    downloads, library = tmp_path / "downloads", tmp_path / "library"
    (tmp_path / "cold").mkdir()
    _use_settings(monkeypatch, downloads, tmp_path / "cold")
    app_state.settings.library_roots = [str(library)]
    mine = _write(library, {"notes/diary.log": b"mine"}) / "notes" / "diary.log"
    waste = _write(downloads, {"run/app.log": b"waste"}) / "run" / "app.log"

    await cold_orchestrate.purge_archived_sources_internal(
        session_factory=lambda: _PurgeSession([])
    )

    assert mine.exists() and not waste.exists()


async def test_cold_root_inside_the_source_is_refused(tmp_path: Path, monkeypatch) -> None:
    _, source, gallery = _setup(tmp_path, monkeypatch)

    with pytest.raises(ColdStorageError, match="inside the source"):
        await _archive(source / "cold", gallery)

    assert sorted(p.name for p in source.iterdir()) == sorted(PAGES)
    assert gallery.storage_path == str(source)
