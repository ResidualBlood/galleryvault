"""Gallery fingerprints (docs/specs/dedup-series.md §5.2) against real files and PostgreSQL."""

import zipfile
import zlib
from pathlib import Path

import py7zr
import pytest
from gallery_dedup import page_key

from galleryvault.services.dedup import fingerprints as fp


def page_bytes(label: str) -> bytes:
    return (label * 8).encode()


def keys_of(*labels: str) -> list[int]:
    return [page_key(zlib.crc32(page_bytes(x)), len(page_bytes(x))) for x in labels]


# -- reading a gallery as it is now ---------------------------------------------

MEMBERS = {
    "10.jpg": "ten",
    "2.jpg": "two",
    "1.jpg": "one",
    "notes.txt": "notes",
    ".hidden.jpg": "hidden",
    "__MACOSX/._1.jpg": "resource-fork",
}
IN_ORDER = ("one", "two", "ten")


def write_zip(path: Path, members: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name, label in members.items():
            archive.writestr(name, page_bytes(label))
    return path


def write_folder(path: Path, members: dict[str, str]) -> Path:
    path.mkdir()
    for name, label in members.items():
        if "/" not in name:
            (path / name).write_bytes(page_bytes(label))
    return path


def write_7z(path: Path, members: dict[str, str]) -> Path:
    with py7zr.SevenZipFile(path, "w") as archive:
        for name, label in members.items():
            archive.writestr(page_bytes(label), name)
    return path


@pytest.mark.parametrize(
    ("storage_type", "write"),
    [
        ("cbz", write_zip),
        ("folder", write_folder),
        ("ehviewer_dir", write_folder),
        ("jhentai_dir", write_folder),
        ("7z", write_7z),
    ],
)
def test_page_keys_are_read_from_the_files(tmp_path, storage_type, write) -> None:
    path = write(tmp_path / "gallery", MEMBERS)

    assert fp.read_page_keys(path, storage_type) == tuple(keys_of(*IN_ORDER))


def test_nothing_readable_means_no_page_keys(tmp_path) -> None:
    damaged = tmp_path / "damaged.cbz"
    damaged.write_bytes(b"not a zip")
    empty = write_zip(tmp_path / "empty.cbz", {"notes.txt": "notes"})

    assert fp.read_page_keys(tmp_path / "gone.cbz", "cbz") is None
    assert fp.read_page_keys(tmp_path / "gone", "folder") is None
    assert fp.read_page_keys(damaged, "cbz") is None
    assert fp.read_page_keys(empty, "cbz") is None
    assert fp.read_page_keys(damaged, "pdf") is None


def test_a_directory_without_checksums_proves_nothing(tmp_path) -> None:
    # AES-encrypted members carry CRC 0: pages of equal size must not look equal.
    path = write_zip(tmp_path / "sealed.cbz", {"1.jpg": "one", "2.jpg": "two"})
    data = bytearray(path.read_bytes())
    start = data.find(b"PK\x01\x02")
    while start != -1:
        data[start + 16 : start + 20] = bytes(4)
        start = data.find(b"PK\x01\x02", start + 4)
    path.write_bytes(bytes(data))

    assert fp.read_page_keys(path, "cbz") is None


def test_a_page_linking_outside_the_gallery_is_not_read(tmp_path) -> None:
    (tmp_path / "elsewhere.jpg").write_bytes(page_bytes("one"))
    folder = tmp_path / "gallery"
    folder.mkdir()
    (folder / "1.jpg").symlink_to(tmp_path / "elsewhere.jpg")

    assert fp.read_page_keys(folder, "folder") is None
