"""Reading copies before one is deleted (docs/specs/dedup-series.md §3.4, §13).

Every file read or compared here is created by the test under ``tmp_path``.
"""

from __future__ import annotations

import os
import uuid
import warnings
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from galleryvault.config import get_settings
from galleryvault.db.repository import GalleryRepository
from galleryvault.metadata.sidecar import build_galleryvault_json
from galleryvault.services.cold.paths import build_comic_info_xml
from galleryvault.services.dedup import copies
from galleryvault.services.dedup.copies import (
    files_intact,
    missing_from,
    read_copy,
    review_copies,
    shares_files,
    stamp_or_none,
    suggest_deletion,
    unaccounted_files,
    unsupported,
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


OWN = {
    ".galleryvault.json": build_galleryvault_json(
        gid=100001,
        token="abc",
        title="made-up",
        tags=["artist:nobody"],
        p_tokens=["0123456789"],
    ),
    ".ehviewer": b"VERSION2\n00000000\n100001\n0123456789\n1\n1\n20\n3\n0 abcdef0123\n",
    "ComicInfo.xml": build_comic_info_xml("made-up & <\u6587>", 3, ["artist:nobody"], web="x"),
}


def comic(old: str, new: str) -> bytes:
    """The project's ComicInfo.xml with one edit a person or another tool might make."""
    text = OWN["ComicInfo.xml"].decode()
    assert old in text
    return text.replace(old, new, 1).encode()


def sidecar(old: str, new: str) -> bytes:
    text = OWN[".galleryvault.json"].decode()
    assert old in text
    return text.replace(old, new, 1).encode()


@pytest.mark.parametrize("build", [cbz, folder])
@pytest.mark.parametrize("name", OWN)
def test_the_projects_own_files_do_not_block(tmp_path: Path, build, name) -> None:
    keeper = cbz(tmp_path / "k.cbz", PAGES)
    doomed = build(tmp_path / ("v.cbz" if build is cbz else "v"), PAGES, {name: OWN[name]})
    assert unproven(keeper, doomed) == 0


BLOCKING = {
    "comic-element": ("ComicInfo.xml", comic("<Title>", "<Notes>mine</Notes><Title>")),
    "comic-bookmark": (
        "ComicInfo.xml",
        comic("<Title>", '<Pages><Page Image="1" Bookmark="here" /></Pages><Title>'),
    ),
    "comic-root-attribute": ("ComicInfo.xml", comic("<ComicInfo>", '<ComicInfo mine="1">')),
    "comic-field-attribute": ("ComicInfo.xml", comic("<Title>", '<Title mine="1">')),
    "comic-nested": ("ComicInfo.xml", comic("<Web>x", "<Web><mine>y</mine>x")),
    "comic-comment": ("ComicInfo.xml", comic("<Title>", "<!-- mine --><Title>")),
    "comic-twice": ("ComicInfo.xml", comic("<Title>", "<Title>mine</Title><Title>")),
    "comic-broken": ("ComicInfo.xml", b"my own words"),
    "comic-other-case": ("comicinfo.xml", OWN["ComicInfo.xml"]),
    "comic-nested-folder": ("sub/ComicInfo.xml", OWN["ComicInfo.xml"]),
    "sidecar-key": (".galleryvault.json", sidecar('"version"', '"my_note": "x", "version"')),
    "sidecar-tag-key": (".galleryvault.json", sidecar('"name"', '"note": "x", "name"')),
    "sidecar-tag-value": (".galleryvault.json", sidecar('"nobody"', '{"note": "x"}')),
    "sidecar-tag-text": (".galleryvault.json", b'{"tags": ["mine"]}'),
    "sidecar-tags-text": (".galleryvault.json", b'{"tags": "mine"}'),
    "sidecar-token-object": (".galleryvault.json", b'{"p_tokens": [{"note": "x"}]}'),
    "sidecar-tokens-text": (".galleryvault.json", b'{"p_tokens": "mine"}'),
    "sidecar-nested": (".galleryvault.json", b'{"title": {"note": "x"}}'),
    "sidecar-list": (".galleryvault.json", b"[]"),
    "sidecar-broken": (".galleryvault.json", b"my own words"),
    "ehviewer-reading-position": (
        ".ehviewer",
        OWN[".ehviewer"].replace(b"00000000", b"00000002"),
    ),
    "ehviewer-added-line": (".ehviewer", OWN[".ehviewer"] + b"my own words\n"),
    "ehviewer-broken": (".ehviewer", b"my own words"),
    "client-metadata": ("metadata", b'{"gallery": {"gid": 100001, "pageCount": 3}}'),
    "client-metadata-json": ("metadata.json", b'{"title": "made-up"}'),
    "client-info": ("galleryinfo.txt", b"Title:       made-up\n"),
    "download-manifest": (".download-manifest.json", b'{"gid": 100001, "missing": [1]}'),
    "finder": (".DS_Store", b"\x00\x00\x00\x01Bud1"),
    "resource-fork": ("._001.jpg", b"\x00\x05\x16\x07"),
    "thumbnail": (".thumb", b"\xff\xd8\xff\xe0thumb"),
    "extra-cover": ("cover.jpg", b"thumbnail"),
}


@pytest.mark.parametrize(("name", "content"), BLOCKING.values(), ids=BLOCKING)
@pytest.mark.parametrize("build", [cbz, folder])
def test_every_other_file_must_be_in_the_keeper(tmp_path: Path, build, name, content) -> None:
    keeper = cbz(tmp_path / "k.cbz", PAGES)
    doomed = build(tmp_path / ("v.cbz" if build is cbz else "v"), PAGES, {name: content})
    assert unproven(keeper, doomed) == 1
    if build is cbz or "/" not in name:  # below a folder copy nothing is ever proven
        assert unproven(cbz(tmp_path / "k2.cbz", PAGES, {name: content}), doomed) == 0


def test_an_own_file_too_large_to_look_at_is_not_exempt(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(copies, "MAX_READ", 10)
    keeper = cbz(tmp_path / "k.cbz", PAGES)
    for name, build in (("v.cbz", cbz), ("v", folder)):
        doomed = build(tmp_path / name, PAGES, {"ComicInfo.xml": OWN["ComicInfo.xml"]})
        assert unproven(keeper, doomed) == 1


def zipped(path: Path, members: list[tuple[str, bytes]]) -> Path:
    with warnings.catch_warnings(), zipfile.ZipFile(path, "w") as archive:
        warnings.simplefilter("ignore")
        for name, data in members:
            archive.writestr(name, data)
    return path


def test_members_sharing_a_name_make_a_copy_unreadable(tmp_path: Path) -> None:
    fine = zipped(tmp_path / "a.cbz", [("001.jpg", b"one"), ("002.jpg", b"two")])
    assert read_copy(fine, "cbz", keeper=True) is not None
    twice = zipped(tmp_path / "b.cbz", [("001.jpg", b"one"), ("001.jpg", b"two")])
    assert read_copy(twice, "cbz", keeper=False) is None
    assert read_copy(twice, "cbz", keeper=True) is None


@pytest.mark.parametrize("storage_type", ["rar", "cbr", "7z", "pdf"])
def test_other_formats_are_never_read(tmp_path: Path, storage_type) -> None:
    # Even with something readable behind the name.
    pages = folder(tmp_path / "v", PAGES)
    assert read_copy(pages, storage_type, keeper=False) is None
    assert read_copy(pages, storage_type, keeper=True) is None


def add_comment(path: Path, where: str, comment: bytes = b"made-up words") -> Path:
    """Rewrite ``path`` with a comment on the archive (``""``) or on the member ``where``."""
    with zipfile.ZipFile(path) as old:
        entries = [(info, old.read(info)) for info in old.infolist()]
    with zipfile.ZipFile(path, "w") as new:
        for info, data in entries:
            if info.filename == where:
                info.comment = comment
            new.writestr(info, data)
        if not where:
            new.comment = comment
    return path


@pytest.mark.parametrize("where", ["", "001.jpg"])
def test_zip_comments_must_be_in_the_keeper_at_the_same_place(tmp_path: Path, where) -> None:
    doomed = add_comment(cbz(tmp_path / "v.cbz", PAGES, {"a.txt": b"mine"}), where)
    keeper = cbz(tmp_path / "k.cbz", PAGES, {"a.txt": b"mine"})
    gone = read_copy(doomed, "cbz", keeper=False)
    # Named ahead of the files, so a long list cannot push it out of sight.
    assert unaccounted_files(read_copy(folder(tmp_path / "f", PAGES), "folder", keeper=True), gone) == (
        "压缩包注释",
        "a.txt",
    )
    assert unproven(keeper, doomed) == 1
    assert unproven(add_comment(keeper, "002.jpg" if where else "001.jpg"), doomed) == 1
    assert unproven(add_comment(keeper, where, b"other words"), doomed) == 1
    assert unproven(add_comment(keeper, where), doomed) == 0


def zip64(path: Path) -> Path:
    """A small archive with the ZIP64 end records that only a very large one needs."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(zipfile, "ZIP_FILECOUNT_LIMIT", 1)
        return cbz(path, PAGES)


def test_zip64_is_refused_as_too_large(tmp_path: Path) -> None:
    path = zip64(tmp_path / "v.cbz")
    with zipfile.ZipFile(path) as archive:
        assert archive.testzip() is None and len(archive.namelist()) == 3
    assert unsupported(path, "cbz") == "压缩包过大，暂不支持"
    assert unsupported(cbz(tmp_path / "k.cbz", PAGES), "cbz") is None
    # Whatever cannot be opened is left for the read to report.
    assert unsupported(tmp_path, "cbz") is None
    assert read_copy(path, "cbz", keeper=False) is None
    assert read_copy(path, "cbz", keeper=True) is None


def appended(raw: bytes) -> bytes:
    return raw + b"one more page, its directory never written"


def miscounted(raw: bytes) -> bytes:
    at = raw.rindex(b"PK\x05\x06") + 10  # total number of entries
    return raw[:at] + bytes([raw[at] + 1]) + raw[at + 1 :]


def cut_after_an_inner_zip(raw: bytes) -> bytes:
    """A truncated download that happens to end with the end record of a stored zip."""
    return raw[: raw.index(b"PK\x05\x06") + 22]


@pytest.mark.parametrize("spoil", [appended, miscounted, cut_after_an_inner_zip])
def test_a_zip_not_accounted_for_by_its_directory_is_unreadable(tmp_path: Path, spoil) -> None:
    inner = cbz(tmp_path / "inner.zip", PAGES[:1]).read_bytes()
    path = cbz(tmp_path / "v.cbz", PAGES, {"inner.zip": inner})
    assert read_copy(path, "cbz", keeper=False) is not None
    path.write_bytes(spoil(path.read_bytes()))
    with zipfile.ZipFile(path) as archive:  # zipfile itself takes it
        assert archive.namelist()
    assert read_copy(path, "cbz", keeper=False) is None


def test_a_keeper_that_fails_verification_is_unreadable(tmp_path: Path) -> None:
    path = cbz(tmp_path / "k.cbz", PAGES)
    assert read_copy(path, "cbz", keeper=True) is not None
    damage(path, PAGES[1])
    # The directory still reads fine: only reading the data finds the damage.
    assert read_copy(path, "cbz", keeper=False) is not None
    assert read_copy(path, "cbz", keeper=True) is None


def test_a_keeper_that_was_never_there_is_not_intact(tmp_path: Path) -> None:
    path = tmp_path / "k.cbz"
    before = stamp_or_none(path)
    cbz(path, PAGES)
    assert not files_intact(path, before)
    assert files_intact(path, stamp_or_none(path))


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
