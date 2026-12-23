"""Reading copies before one is deleted (docs/specs/dedup-series.md §3.4, §13).

Every file read or compared here is created by the test under ``tmp_path``.
"""

from __future__ import annotations

import os
import struct
import uuid
import warnings
import zipfile
import zlib
from pathlib import Path

import py7zr
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from galleryvault.config import get_settings
from galleryvault.db.repository import GalleryRepository
from galleryvault.metadata.sidecar import build_galleryvault_json
from galleryvault.services.cold.paths import build_comic_info_xml
from galleryvault.services.dedup.copies import (
    missing_from,
    read_copy,
    review_copies,
    shares_files,
    suggest_deletion,
)
from galleryvault.services.duplicate_resolver import Copy, resolve_group

PAGES = [b"first page", b"second page", b"third page"]


def cbz(path: Path, pages: list[bytes], extra: dict[str, bytes] | None = None) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as archive:
        for index, data in enumerate(pages, 1):
            archive.writestr(f"{index:03}.jpg", data)
        for name, data in (extra or {}).items():
            archive.writestr(name, data)
    return path


def folder(path: Path, pages: list[bytes], extra: dict[str, bytes] | None = None) -> Path:
    path.mkdir()
    for index, data in enumerate(pages, 1):
        (path / f"{index:03}.jpg").write_bytes(data)
    for name, data in (extra or {}).items():
        target = path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return path


def damage(path: Path, content: bytes) -> None:
    """Flip one stored byte so the data no longer matches the central directory."""
    raw = bytearray(path.read_bytes())
    at = raw.index(content)
    raw[at] ^= 0xFF
    path.write_bytes(bytes(raw))


def _type(path: Path) -> str:
    return "folder" if path.is_dir() else path.suffix.lstrip(".")


def suggestion(*paths: Path) -> dict:
    return suggest_deletion([(path, _type(path)) for path in paths])


def unproven(keeper: Path, doomed: Path) -> int:
    kept = read_copy(keeper, _type(keeper), keeper=True)
    gone = read_copy(doomed, _type(doomed), keeper=False)
    assert kept is not None and gone is not None
    return missing_from(kept, gone)


# --- the scan's suggestion (assertion 7) ---------------------------------


def test_identical_copies_keep_the_first_one_passed(tmp_path: Path) -> None:
    a, b = cbz(tmp_path / "a.cbz", PAGES), cbz(tmp_path / "b.cbz", PAGES)
    assert suggestion(b, a) == {
        "keep_path": str(b),
        "redundant_paths": [str(a)],
        "reason": "identical",
    }


@pytest.mark.parametrize("short", [PAGES[:2], [PAGES[0], PAGES[2]]])
def test_complete_copy_is_kept_over_a_damaged_one_in_any_order(tmp_path: Path, short) -> None:
    full, part = cbz(tmp_path / "full.cbz", PAGES), cbz(tmp_path / "part.cbz", short)
    for order in ((full, part), (part, full)):
        assert suggestion(*order) == {
            "keep_path": str(full),
            "redundant_paths": [str(part)],
            "reason": "contained",
        }


@pytest.mark.parametrize(
    "other",
    [[b"first PAGE", b"second PAGE", b"third PAGE"], [*PAGES[:2], b"a page of its own"]],
)
def test_no_suggestion_when_each_copy_has_something_of_its_own(tmp_path: Path, other) -> None:
    a, b = cbz(tmp_path / "a.cbz", PAGES), cbz(tmp_path / "b.cbz", other)
    assert suggestion(a, b) == {"keep_path": None, "redundant_paths": [], "reason": "differs"}


def test_no_suggestion_without_checksums(tmp_path: Path) -> None:
    whole = cbz(tmp_path / "a.cbz", PAGES)
    none = {"keep_path": None, "redundant_paths": [], "reason": "no_checksums"}
    # Folder copies are not read by the scan.
    assert suggestion(whole, folder(tmp_path / "dir", PAGES)) == none
    # An empty page has no checksum, so nothing can be said about it.
    assert suggestion(whole, cbz(tmp_path / "b.cbz", [*PAGES[:2], b""])) == none
    broken = tmp_path / "c.cbz"
    broken.write_bytes(b"not a zip")
    assert suggestion(whole, broken) == none
    pdf = tmp_path / "d.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    assert suggestion(whole, pdf) == none


def test_no_suggestion_for_two_names_of_one_file(tmp_path: Path) -> None:
    real = cbz(tmp_path / "real.cbz", PAGES)
    linked = tmp_path / "linked.cbz"
    linked.symlink_to(real)
    assert suggestion(real, linked)["keep_path"] is None


# --- what deleting a copy would destroy ----------------------------------


def test_contained_copy_is_proven(tmp_path: Path) -> None:
    keeper = cbz(tmp_path / "k.cbz", PAGES)
    assert unproven(keeper, cbz(tmp_path / "v.cbz", PAGES[:2])) == 0
    assert unproven(keeper, folder(tmp_path / "v", PAGES)) == 0
    assert unproven(folder(tmp_path / "k", PAGES), keeper) == 0


def test_missing_and_unknown_pages_are_counted(tmp_path: Path) -> None:
    keeper = cbz(tmp_path / "k.cbz", PAGES[:2])
    assert unproven(keeper, cbz(tmp_path / "v.cbz", [*PAGES, b"fourth"])) == 2
    # A page without a checksum is 0 and ``contains`` never accepts it.
    assert unproven(keeper, cbz(tmp_path / "w.cbz", [PAGES[0], b""])) >= 1
    assert unproven(cbz(tmp_path / "x.cbz", [*PAGES, b""]), keeper) >= 1


@pytest.mark.parametrize(
    "extra",
    [{"notes.txt": b"mine"}, {"clip.mp4": b"video"}],
)
@pytest.mark.parametrize("build", [cbz, folder])
def test_anything_else_the_deletion_would_take_must_be_in_the_keeper(
    tmp_path: Path, build, extra
) -> None:
    keeper = cbz(tmp_path / "k.cbz", PAGES)
    doomed = build(tmp_path / ("v.cbz" if build is cbz else "v"), PAGES, extra)
    assert unproven(keeper, doomed) == 1
    with_it = cbz(tmp_path / "k2.cbz", PAGES, extra)
    assert unproven(with_it, doomed) == 0


def test_files_below_a_folder_copy_are_never_proven(tmp_path: Path) -> None:
    # Folder galleries are flat: a subdirectory is something else, maybe another gallery.
    keeper = folder(tmp_path / "k", PAGES, {"sub/001.jpg": PAGES[0]})
    doomed = folder(tmp_path / "v", PAGES, {"sub/001.jpg": PAGES[0]})
    assert unproven(keeper, doomed) == 1


APPLEDOUBLE = b"\x00\x05\x16\x07" + bytes(8)
REGENERABLE = {
    ".galleryvault.json": build_galleryvault_json(gid=100001, token="abc", title="made-up"),
    ".ehviewer": b"VERSION2\n00000000\n100001\nabc\n1\n1\n20\n3\n",
    "metadata": b'{"gallery": {"gid": 100001, "pageCount": 3}}',
    ".metadata": b'{"gallery": {"gid": 100001}}',
    "metadata.json": b'{"title": "made-up"}',
    "ComicInfo.xml": build_comic_info_xml("made-up", 3, ["artist:nobody"], web="x"),
    "galleryinfo.txt": b"Title:       made-up\nUpload Time: 2000-01-01 00:00\n",
    ".DS_Store": b"\x00\x00\x00\x01Bud1" + bytes(8),
    "Thumbs.db": b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(8),
    "desktop.ini": b"[.ShellClassInfo]\r\nIconResource=x\r\n",
    ".thumb": b"\xff\xd8\xff\xe0thumb",
    "._001.jpg": APPLEDOUBLE,
    "__MACOSX/._002.jpg": APPLEDOUBLE,
    ".download-manifest.json": b'{"gid": 100001, "missing": [1]}',
}


def comic(body: str) -> bytes:
    return f"<ComicInfo><Title>t</Title>{body}</ComicInfo>".encode()


@pytest.mark.parametrize("build", [cbz, folder])
@pytest.mark.parametrize("name", REGENERABLE)
def test_regenerable_files_do_not_block(tmp_path: Path, build, name) -> None:
    keeper = cbz(tmp_path / "k.cbz", PAGES)
    doomed = build(tmp_path / ("v.cbz" if build is cbz else "v"), PAGES, {name: REGENERABLE[name]})
    assert unproven(keeper, doomed) == 0


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("ComicInfo.xml", comic("<Review>loved it</Review>")),
        ("ComicInfo.xml", comic("<Notes>lent to a friend</Notes>")),
        ("ComicInfo.xml", comic('<Pages><Page Image="1" Bookmark="here"/></Pages>')),
        ("review.log", b"my own words"),
        ("._001.jpg", b"not an AppleDouble header"),
        ("._elsewhere", APPLEDOUBLE),
        ("__MACOSX/diary.txt", b"my own words"),
        ("metadata", b"my own words"),
        ("metadata.json", b'{"title": "t", "note": "mine"}'),
        (".galleryvault.json", b'{"gid": 1, "my_note": "mine"}'),
        (".ehviewer", b"my own words"),
        (".thumb", b"not an image"),
        (".download-manifest.json", b'{"gid": 1, "my_note": "mine"}'),
        ("metadata", b'{"my": "own words"}'),
        (".DS_Store", b"my own words"),
        ("Thumbs.db", b"my own words"),
    ],
)
@pytest.mark.parametrize("build", [cbz, folder])
def test_what_only_looks_like_bookkeeping_blocks(tmp_path: Path, build, name, content) -> None:
    keeper = cbz(tmp_path / "k.cbz", PAGES)
    doomed = build(tmp_path / ("v.cbz" if build is cbz else "v"), PAGES, {name: content})
    assert unproven(keeper, doomed) == 1
    if build is cbz or "/" not in name:  # below a folder copy nothing is ever proven
        assert unproven(cbz(tmp_path / "k2.cbz", PAGES, {name: content}), doomed) == 0


def test_user_comicinfo_fields_count_only_when_the_keeper_lacks_them(tmp_path: Path) -> None:
    keeper = cbz(tmp_path / "k.cbz", PAGES, {"ComicInfo.xml": comic("<Notes>n</Notes>")})
    other_title = b"<ComicInfo><Title>renamed</Title><Notes>n</Notes></ComicInfo>"
    assert unproven(keeper, cbz(tmp_path / "v.cbz", PAGES, {"ComicInfo.xml": other_title})) == 0


def client_folder(path: Path, pages: dict[str, bytes], declared: int | None) -> Path:
    path.mkdir()
    for name, data in pages.items():
        (path / name).write_bytes(data)
    if declared is not None:
        meta = f'{{"gallery": {{"gid": 100001, "pageCount": {declared}}}}}'
        (path / "metadata").write_text(meta)
    return path


@pytest.mark.parametrize(
    ("pages", "declared", "allowed"),
    [
        # An extra thumbnail: the client says 3 pages and all 3 are there besides it.
        ({"001.jpg": PAGES[0], "002.jpg": PAGES[1], "003.jpg": PAGES[2]}, 3, True),
        # The cover is page 1 of 3: without it only two are left.
        ({"002.jpg": PAGES[1], "003.jpg": PAGES[2]}, 3, False),
        ({"001.jpg": PAGES[0], "002.jpg": PAGES[1], "003.jpg": PAGES[2]}, None, False),
    ],
)
def test_a_cover_is_ignored_only_when_it_is_provably_extra(
    tmp_path: Path, pages, declared, allowed
) -> None:
    keeper = cbz(tmp_path / "k.cbz", PAGES)
    doomed = client_folder(tmp_path / "v", {**pages, "cover.jpg": b"thumbnail"}, declared)
    assert (unproven(keeper, doomed) == 0) is allowed


def rar4(path: Path, members: list[tuple[str, bytes]]) -> Path:
    """A minimal stored RAR 4 archive; no packer is available to the tests."""

    def block(kind: int, flags: int, body: bytes) -> bytes:
        head = struct.pack("<BHH", kind, flags, 7 + len(body)) + body
        return struct.pack("<H", zlib.crc32(head) & 0xFFFF) + head

    out = b"Rar!\x1a\x07\x00" + block(0x73, 0, bytes(6))
    for name, data in members:
        size, crc = len(data), zlib.crc32(data)
        head = struct.pack("<LLBLLBBHL", size, size, 3, crc, 0x21, 29, 0x30, len(name), 0o100644)
        out += block(0x74, 0x8000, head + name.encode()) + data
    path.write_bytes(out)
    return path


def seven_zip(path: Path, members: list[tuple[str, bytes]]) -> Path:
    with py7zr.SevenZipFile(path, "w") as archive:
        for name, data in members:
            archive.writestr(data, name)
    return path


def zipped(path: Path, members: list[tuple[str, bytes]]) -> Path:
    with warnings.catch_warnings(), zipfile.ZipFile(path, "w") as archive:
        warnings.simplefilter("ignore")
        for name, data in members:
            archive.writestr(name, data)
    return path


@pytest.mark.parametrize(("suffix", "build"), [("cbz", zipped), ("rar", rar4), ("7z", seven_zip)])
def test_members_sharing_a_name_make_a_copy_unreadable(tmp_path: Path, suffix, build) -> None:
    fine = build(tmp_path / f"a.{suffix}", [("001.jpg", b"one"), ("002.jpg", b"two")])
    assert read_copy(fine, suffix, keeper=True) is not None
    twice = build(tmp_path / f"b.{suffix}", [("001.jpg", b"one"), ("001.jpg", b"two")])
    assert read_copy(twice, suffix, keeper=False) is None
    assert read_copy(twice, suffix, keeper=True) is None


def test_a_rar_that_cannot_be_parsed_to_the_end_is_unreadable(tmp_path: Path) -> None:
    path = rar4(tmp_path / "v.rar", [("001.jpg", b"one"), ("002.jpg", b"two")])
    raw = bytearray(path.read_bytes())
    raw[raw.index(b"002.jpg")] ^= 1
    path.write_bytes(bytes(raw))
    # rarfile's default would list the first page only and call that the whole archive.
    assert read_copy(path, "rar", keeper=False) is None


@pytest.mark.parametrize("suffix", ["cbz", "7z"])
def test_a_keeper_that_fails_verification_is_unreadable(tmp_path: Path, suffix) -> None:
    path = tmp_path / f"k.{suffix}"
    if suffix == "cbz":
        cbz(path, PAGES)
    else:
        with py7zr.SevenZipFile(path, "w", filters=[{"id": py7zr.FILTER_COPY}]) as archive:
            for index, data in enumerate(PAGES, 1):
                archive.writestr(data, f"{index:03}.jpg")
    assert read_copy(path, suffix, keeper=True) is not None
    damage(path, PAGES[1])
    # The directory still reads fine: only reading the data finds the damage.
    assert read_copy(path, suffix, keeper=False) is not None
    assert read_copy(path, suffix, keeper=True) is None


def test_a_reading_notices_later_changes(tmp_path: Path) -> None:
    archive = cbz(tmp_path / "a.cbz", PAGES)
    directory = folder(tmp_path / "d", PAGES)
    first = read_copy(archive, "cbz", keeper=True)
    second = read_copy(directory, "folder", keeper=True)
    assert first.unchanged() and second.unchanged()
    (directory / "002.jpg").unlink()
    archive.write_bytes(archive.read_bytes()[:-10])
    assert not first.unchanged() and not second.unchanged()


def test_copies_that_lean_on_each_other_are_recognised(tmp_path: Path) -> None:
    a = folder(tmp_path / "a", PAGES)
    b = folder(tmp_path / "b", PAGES)
    assert not shares_files(a, b)
    assert shares_files(a, a)
    assert shares_files(a, folder(a / "inner", PAGES[:1]))
    assert shares_files(a / "inner", a)

    alias = tmp_path / "alias"
    alias.symlink_to(a, target_is_directory=True)
    assert shares_files(a, alias) and shares_files(alias, a)

    hard = tmp_path / "hard"
    hard.mkdir()
    os.link(a / "001.jpg", hard / "001.jpg")
    assert shares_files(a, hard)

    linked_page = folder(tmp_path / "linked", PAGES[1:])
    (linked_page / "000.jpg").symlink_to(b / "001.jpg")
    assert shares_files(linked_page, b)


def test_review_of_same_gid_copies(tmp_path: Path) -> None:
    keep = cbz(tmp_path / "keep.cbz", PAGES)
    inside = cbz(tmp_path / "inside.cbz", PAGES[:1])
    other = cbz(tmp_path / "other.cbz", [b"x", b"y", PAGES[0]])
    broken = tmp_path / "broken.cbz"
    broken.write_bytes(b"not a zip")
    alias = tmp_path / "alias.cbz"
    alias.symlink_to(keep)
    gone = tmp_path / "gone.cbz"

    review = review_copies(
        (keep, "cbz"), [(p, "cbz") for p in (inside, other, broken, alias, gone)]
    )
    assert review.keeper_readable
    assert review.not_contained == ((other, 2), (broken, None))
    assert review.shares_keeper == (alias,)

    damage(keep, PAGES[1])
    assert not review_copies((keep, "cbz"), [(inside, "cbz")]).keeper_readable


# --- through the scan and the stored group -------------------------------


def _copy(path: Path, gid: int, size: int = 0, current: bool = False) -> Copy:
    return Copy(path=path, gid=gid, storage_type=_type(path), file_size=size, is_current=current)


def test_scan_winner_follows_the_policy_and_the_suggestion_follows_the_bytes(
    tmp_path: Path,
) -> None:
    full, part = cbz(tmp_path / "full.cbz", PAGES), cbz(tmp_path / "part.cbz", PAGES[:2])
    group = resolve_group(7, [_copy(full, 7, size=9), _copy(part, 7, size=1)], "prefer_smaller")
    assert group.winner.path == part
    assert group.record()["winner_path"] == str(part)
    assert group.record()["suggestion"] == {
        "keep_path": str(full),
        "redundant_paths": [str(part)],
        "reason": "contained",
    }


def test_identical_copies_suggest_keeping_the_policy_winner(tmp_path: Path) -> None:
    a, b = cbz(tmp_path / "a.cbz", PAGES), cbz(tmp_path / "b.cbz", PAGES)
    by_policy = resolve_group(7, [_copy(a, 7, size=1), _copy(b, 7, size=9)], "prefer_larger")
    assert by_policy.record()["suggestion"]["keep_path"] == str(b)
    # Nobody wins under "manual": the order is the path order.
    manual = resolve_group(7, [_copy(b, 7), _copy(a, 7)], "manual")
    assert manual.winner is None
    assert manual.record()["suggestion"]["keep_path"] == str(a)


async def test_suggestion_is_stored_with_the_group_and_listed(tmp_path: Path) -> None:
    engine = create_async_engine(get_settings().database_url)
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except OSError as exc:
        pytest.skip(f"Database connection unavailable: {exc}")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    gid = 1_500_000_000 + uuid.uuid4().int % 100_000_000
    a, b = cbz(tmp_path / "a.cbz", PAGES), cbz(tmp_path / "b.cbz", PAGES)
    record = resolve_group(gid, [_copy(a, gid), _copy(b, gid)], "keep_first").record()
    try:
        async with factory() as session:
            repo = GalleryRepository(session)
            await repo.sync_duplicates([record])
            (group,) = [g for g in await repo.list_duplicates() if g["gid"] == gid]
            assert group["suggestion"] == record["suggestion"]
            # Never committed: syncing reconciles every group of the kind.
            await session.rollback()
    finally:
        await engine.dispose()
