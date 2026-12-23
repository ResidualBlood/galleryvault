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
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

import py7zr
import rarfile
from gallery_dedup import contains, resolve_copies

from ...logging import log_extra
from .fingerprints import (
    ARCHIVE_TYPES,
    FOLDER_TYPES,
    RAR_TYPES,
    ZIP_TYPES,
    _entry_key,
    _file_key,
    _listing,
    _page_names,
    read_page_keys,
)
from .regenerable import MAX_READ, comic_notes, extra_cover, is_regenerable

__all__ = [
    "CopiesReview",
    "CopyReading",
    "missing_from",
    "missing_pages",
    "read_copy",
    "read_page_keys",
    "review_copies",
    "shares_files",
    "suggest_deletion",
    "unaccounted_files",
]

logger = logging.getLogger(__name__)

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
    #: Page keys in reading order, as a scan records them.
    pages: tuple[int, ...]
    #: The pages whose loss would matter: ``pages`` without an extra cover.
    required: tuple[int, ...]
    #: (name, key) of every other file that must survive somewhere; key 0 = unprovable.
    files: tuple[tuple[str, int], ...]
    #: Every provable key the copy holds, for when it is the keeper.
    held: frozenset[int]
    #: What people added to its ComicInfo.xml files, and the names of those files.
    notes: frozenset[tuple[str, str]]
    noted_in: tuple[str, ...]
    stamp: tuple[tuple[str, int, int, int, int], ...]

    def unchanged(self) -> bool:
        try:
            return _stamp(self.path) == self.stamp
        except OSError:
            return False


def _keys(path: Path, storage_type: str, listing: dict) -> dict[str, int]:
    """``page_key`` of every non-empty file the copy holds, by name."""
    if storage_type in ARCHIVE_TYPES:
        return {name: _entry_key(entry) for name, entry in listing.items() if entry[0]}
    keys = {}
    for item, info in _walk(path):
        name = item.relative_to(path).as_posix()
        # A symlink is a pointer, not data.
        if stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode) or not info.st_size:
            continue
        # Folder galleries are flat; anything deeper is not this gallery's page.
        keys[name] = _file_key(path, name) if item.parent == path else 0
    return keys


def _reader(path: Path, storage_type: str, listing: dict) -> Callable[[str], bytes | None]:
    """Bytes of a small file in the copy, to see what it really is."""

    def read(name: str) -> bytes | None:
        try:
            if storage_type in FOLDER_TYPES:
                item = path / name
                return item.read_bytes() if item.stat().st_size <= MAX_READ else None
            if listing[name][0] > MAX_READ:
                return None
            if storage_type in ZIP_TYPES:
                with zipfile.ZipFile(path) as archive:
                    return archive.read(name)
            if storage_type in RAR_TYPES:
                with rarfile.RarFile(path, errors="strict") as archive:
                    return archive.read(name)
        except Exception:  # noqa: BLE001 - what cannot be read is not recognised
            return None
        return None  # 7z members are not extracted, so they must be in the keeper

    return read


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
        listing = _listing(path, storage_type) if storage_type in ARCHIVE_TYPES else {}
        keys = _keys(path, storage_type, listing)
        names = _page_names(path, storage_type, listing)
        # A folder page can be a symlink, which ``keys`` leaves out.
        pages = tuple(
            keys[name] if name in keys else _file_key(path, name) if not listing else 0
            for name in names
        )
        if not any(pages):
            return None
        read = _reader(path, storage_type, listing)
        cover = None if keeper else extra_cover(names, keys, read)
        files: list[tuple[str, int]] = []
        notes: set[tuple[str, str]] = set()
        noted_in: list[str] = []
        for name, key in keys.items():
            if name in names:
                continue
            if name.split("/")[-1].casefold() == "comicinfo.xml":
                added = comic_notes(read(name))
                if added is not None:
                    notes |= added
                    noted_in += [name] if added else []
                    continue
            if keeper or not is_regenerable(name, keys, read):
                files.append((name, key))
    except MemoryError:
        raise
    except Exception as exc:  # noqa: BLE001 - whatever cannot be read proves nothing
        logger.warning("Cannot read copy", extra=log_extra(path=str(path), error=str(exc)))
        return None
    required = tuple(key for name, key in zip(names, pages, strict=True) if name != cover)
    return CopyReading(
        path,
        pages,
        required,
        tuple(files),
        frozenset(keys.values()) - {0},
        frozenset(notes),
        tuple(noted_in),
        stamp,
    )


def unaccounted_files(keeper: CopyReading, doomed: CopyReading) -> tuple[str, ...]:
    """Files of ``doomed``, other than pages, holding something ``keeper`` does not."""
    lost = [name for name, key in doomed.files if key not in keeper.held]
    if doomed.notes - keeper.notes:
        lost += doomed.noted_in
    return tuple(sorted(lost))


def missing_pages(keeper: CopyReading, doomed: CopyReading) -> int:
    """How many pages of ``doomed`` are not shown to be in ``keeper``."""
    need = doomed.required
    if contains(keeper.pages, need):
        return 0
    lacking = Counter(key for key in need if key) - Counter(keeper.pages)
    return max(1, need.count(0) + sum(lacking.values()))


def missing_from(keeper: CopyReading, doomed: CopyReading) -> int:
    """How many pages, or else other files, of ``doomed`` are not shown to be in ``keeper``.

    0 is the only answer that allows deleting ``doomed``.
    """
    return missing_pages(keeper, doomed) or len(unaccounted_files(keeper, doomed))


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
