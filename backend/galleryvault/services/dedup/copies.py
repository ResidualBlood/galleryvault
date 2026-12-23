"""What deleting one copy would destroy, and whether another copy holds all of it.

docs/specs/dedup-series.md §3.4 (the scan's suggestion) and §13 (the check before a
deletion).  Judgements about pages are made by ``gallery_dedup``; this module reads
the files and adds refusals: a deletion takes the whole file or directory, not only
the pages, so everything in it has to be accounted for.  Nothing here deletes.
"""

from __future__ import annotations

import logging
import os
import stat
import zipfile
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

import py7zr
import rarfile
from gallery_dedup import contains, page_key, resolve_copies

from ...logging import log_extra
from .fingerprints import (
    ARCHIVE_TYPES,
    FOLDER_TYPES,
    RAR_TYPES,
    ZIP_TYPES,
    _entry_key,
    _file_key,
    _listing,
    read_page_keys,
)

__all__ = [
    "CopiesReview",
    "CopyReading",
    "missing_from",
    "read_copy",
    "read_page_keys",
    "review_copies",
    "shares_files",
    "suggest_deletion",
]

logger = logging.getLogger(__name__)

# Written by GalleryVault, other downloaders or the operating system; losing them loses
# no content.
_BOOKKEEPING_NAMES = frozenset(
    {
        ".download-manifest.json",
        ".ds_store",
        ".ehviewer",
        ".galleryvault.json",
        ".nomedia",
        ".thumb",
        "comicinfo.xml",
        "desktop.ini",
        "galleryinfo.txt",
        "metadata",
        "thumbs.db",
    }
)


def _is_bookkeeping(name: str) -> bool:
    parts = name.replace("\\", "/").split("/")
    base = parts[-1].casefold()
    return (
        "__MACOSX" in parts
        or base.startswith("._")
        or base.endswith(".log")
        or base in _BOOKKEEPING_NAMES
    )


def _walk(path: Path) -> Iterator[tuple[Path, os.stat_result]]:
    """``path`` and everything under it, without following symlinks."""
    info = path.lstat()
    yield path, info
    if stat.S_ISDIR(info.st_mode):
        for child in path.iterdir():
            yield from _walk(child)


def _stamp(path: Path) -> tuple[tuple[str, int, int, int, int], ...]:
    return tuple(
        sorted(
            (str(item), info.st_ino, info.st_size, info.st_mtime_ns, info.st_mode)
            for item, info in _walk(path)
        )
    )


def _content_keys(path: Path, storage_type: str, *, every_entry: bool) -> tuple[int, ...]:
    """A ``page_key`` for every file the copy holds that is worth keeping; 0 = unprovable.

    ``every_entry`` is for the copy about to be deleted: a zip can hold two members of
    one name, of which only the last is readable and therefore only that one is kept.
    """
    if storage_type in FOLDER_TYPES:
        keys = []
        for item, info in _walk(path):
            name = item.relative_to(path).as_posix()
            # A symlink is a pointer, not data.
            if stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
                continue
            if not info.st_size or _is_bookkeeping(name):
                continue
            # Folder galleries are flat; anything deeper is not this gallery's page.
            keys.append(_file_key(path, name) if item.parent == path else 0)
        return tuple(keys)
    if storage_type in ZIP_TYPES:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
        if not every_entry:
            infos = list({info.filename: info for info in infos}.values())
        return tuple(
            page_key(info.CRC, info.file_size) if info.CRC else 0
            for info in infos
            if info.file_size and not _is_bookkeeping(info.filename)
        )
    return tuple(
        _entry_key(entry)
        for name, entry in _listing(path, storage_type).items()
        if entry[0] and not _is_bookkeeping(name)
    )


def _verify(path: Path, storage_type: str) -> None:
    """Read an archive in full against its own checksums; raises if anything is wrong.

    Folders need nothing extra: their keys are computed from every byte.
    """
    if storage_type in ZIP_TYPES:
        with zipfile.ZipFile(path) as archive:
            bad = archive.testzip()
    elif storage_type in RAR_TYPES:
        with rarfile.RarFile(path) as archive:
            bad = archive.testrar()
    elif storage_type in ARCHIVE_TYPES:
        with py7zr.SevenZipFile(path, mode="r") as archive:
            bad = archive.testzip()
    else:
        return
    if bad is not None:
        raise ValueError(f"checksum mismatch in {bad}")


@dataclass(frozen=True)
class CopyReading:
    """One copy as it was on disk when read."""

    path: Path
    pages: tuple[int, ...]
    content: tuple[int, ...]
    stamp: tuple[tuple[str, int, int, int, int], ...]

    def unchanged(self) -> bool:
        try:
            return _stamp(self.path) == self.stamp
        except OSError:
            return False


def read_copy(path: Path, storage_type: str, *, keeper: bool) -> CopyReading | None:
    """Read a copy now; ``None`` when it cannot be read.

    A keeper is also read in full against its checksums, because it is about to be the
    only copy.
    """
    try:
        # Taken first, so a change made while reading is noticed afterwards.
        stamp = _stamp(path)
        if keeper:
            _verify(path, storage_type)
        pages = read_page_keys(path, storage_type)
        if pages is None:
            return None
        content = _content_keys(path, storage_type, every_entry=not keeper)
    except MemoryError:
        raise
    except Exception as exc:  # noqa: BLE001 - whatever cannot be read proves nothing
        logger.warning("Cannot read copy", extra=log_extra(path=str(path), error=str(exc)))
        return None
    return CopyReading(path, pages, content, stamp)


def _unproven(have: Sequence[int], need: Sequence[int]) -> int:
    return need.count(0) + sum((Counter(key for key in need if key) - Counter(have)).values())


def missing_from(keeper: CopyReading, doomed: CopyReading) -> int:
    """How many pages, or else other files, of ``doomed`` are not shown to be in ``keeper``.

    0 is the only answer that allows deleting ``doomed``.
    """
    if not contains(keeper.pages, doomed.pages):
        return max(1, _unproven(keeper.pages, doomed.pages))
    return _unproven(keeper.content, doomed.content)


def shares_files(keeper: Path, doomed: Path) -> bool:
    """Would deleting ``doomed`` take anything of ``keeper`` with it?

    True when in doubt: symlinks, nesting, one file under two names, unreadable paths.
    """
    try:
        if keeper.is_symlink() or doomed.is_symlink():
            return True
        kept, gone = keeper.resolve(strict=True), doomed.resolve(strict=True)
        if kept.is_relative_to(gone) or gone.is_relative_to(kept):
            return True
        files = [info for _, info in _walk(kept)]
        if any(stat.S_ISLNK(info.st_mode) for info in files):
            return True
        doomed_files = {
            (info.st_dev, info.st_ino) for _, info in _walk(gone) if stat.S_ISREG(info.st_mode)
        }
        return any((info.st_dev, info.st_ino) in doomed_files for info in files)
    except OSError:
        return True


@dataclass(frozen=True)
class CopiesReview:
    """Same-gid copies measured against the one the user wants to keep (§13.4)."""

    keeper_readable: bool
    #: (path, pages or files the keeper lacks; ``None`` when the copy cannot be read)
    not_contained: tuple[tuple[Path, int | None], ...] = ()
    #: Copies that are not separate from the keeper: never delete these, confirmed or not.
    shares_keeper: tuple[Path, ...] = ()


def review_copies(
    keep: tuple[Path, str], others: Sequence[tuple[Path, str]]
) -> CopiesReview:
    """Read the chosen copy and every other one as ``(path, storage_type)`` pairs."""
    keeper = read_copy(*keep, keeper=True)
    if keeper is None:
        return CopiesReview(keeper_readable=False)
    not_contained: list[tuple[Path, int | None]] = []
    shared: list[Path] = []
    for path, storage_type in others:
        if not os.path.lexists(path):
            continue
        if shares_files(keeper.path, path):
            shared.append(path)
            continue
        reading = read_copy(path, storage_type, keeper=False)
        if reading is None:
            not_contained.append((path, None))
        elif missing := missing_from(keeper, reading):
            not_contained.append((path, missing))
    return CopiesReview(True, tuple(not_contained), tuple(shared))


def suggest_deletion(copies: Sequence[tuple[Path, str]]) -> dict[str, object]:
    """Which same-gid copies are redundant (§3.4); ``copies`` in order of preference.

    Only archive directories are read.  The deletion itself is checked again later.
    """

    def none(reason: str) -> dict[str, object]:
        return {"keep_path": None, "redundant_paths": [], "reason": reason}

    keys: list[tuple[int, ...]] = []
    for path, storage_type in copies:
        pages = read_page_keys(path, storage_type) if storage_type in ARCHIVE_TYPES else None
        if pages is None or 0 in pages:
            return none("no_checksums")
        keys.append(pages)
    keep, redundant = resolve_copies(keys)
    if keep is None:
        return none("differs")
    if any(shares_files(copies[keep][0], copies[index][0]) for index in redundant):
        return none("no_checksums")
    identical = all(Counter(keys[index]) == Counter(keys[keep]) for index in redundant)
    return {
        "keep_path": str(copies[keep][0]),
        "redundant_paths": [str(copies[index][0]) for index in redundant],
        "reason": "identical" if identical else "contained",
    }
