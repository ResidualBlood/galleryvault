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

from gallery_dedup import contains, resolve_copies

from ...logging import log_extra
from ...metadata.sidecar import SIDECAR_FILENAME
from .fingerprints import (
    FOLDER_TYPES,
    ZIP_TYPES,
    _entry_key,
    _file_key,
    _listing,
    _page_names,
    read_page_keys,
)
from .regenerable import MAX_READ, is_regenerable

__all__ = [
    "CopiesReview",
    "CopyReading",
    "Stamp",
    "files_intact",
    "missing_from",
    "missing_pages",
    "read_copy",
    "read_page_keys",
    "review_copies",
    "shares_files",
    "stamp_or_none",
    "suggest_deletion",
    "unaccounted_files",
    "unsupported",
]

logger = logging.getLogger(__name__)

COMMENT_LABEL = "压缩包注释"


def unsupported(path: Path, storage_type: str) -> str | None:
    """Why such a copy is never reviewed (§13.1), in words for the user; else ``None``."""
    if storage_type not in ZIP_TYPES | FOLDER_TYPES:
        return "格式不支持"
    if storage_type in ZIP_TYPES:
        try:
            with path.open("rb") as handle:
                end = zipfile._EndRecData(handle)  # type: ignore[attr-defined]
        except (OSError, zipfile.BadZipFile):
            return None  # not a matter of format: reading it will fail and say so
        signature = zipfile._ECD_SIGNATURE  # type: ignore[attr-defined]
        if end and end[signature] == zipfile.stringEndArchive64:  # type: ignore[attr-defined]
            return "压缩包过大，暂不支持"  # ZIP64
    return None


def _walk(path: Path) -> Iterator[tuple[Path, os.stat_result]]:
    """``path`` and everything under it, without following symlinks."""
    info = path.lstat()
    yield path, info
    if stat.S_ISDIR(info.st_mode):
        for child in path.iterdir():
            yield from _walk(child)


Stamp = tuple[tuple[str, int, int, int, int], ...]


def _stamp(path: Path) -> Stamp:
    return tuple(
        sorted(
            (str(item), info.st_ino, info.st_size, info.st_mtime_ns, info.st_mode)
            for item, info in _walk(path)
        )
    )


def stamp_or_none(path: Path) -> Stamp | None:
    try:
        os.lstat(path)
    except FileNotFoundError:
        return ()
    except OSError:
        return None
    try:
        return _stamp(path)
    except OSError:
        return None


def files_intact(path: Path, before: Stamp | None) -> bool:
    now = stamp_or_none(path)
    if not before or now is None:
        return False
    present = set(now)
    sidecar = str(path / SIDECAR_FILENAME)
    return all(
        entry in present
        for entry in before
        if not stat.S_ISDIR(entry[4]) and entry[0] != sidecar
    )


def _check_zip(path: Path, *, keeper: bool) -> frozenset[tuple[str, bytes]]:
    """Return the comments, as (member name or "" for the archive, comment).

    The directory read must be the one ending the file and must account for all of it.

    ``zipfile`` also lists a truncated file that happens to end in a stored inner zip,
    or one with bytes appended after its directory.  A keeper is read in full as well.
    """
    with zipfile.ZipFile(path) as archive:
        members = archive.infolist()
        end = zipfile._EndRecData(archive.fp)  # type: ignore[attr-defined]
        size = archive.fp.seek(0, os.SEEK_END)
        stop = (
            end[zipfile._ECD_LOCATION]  # type: ignore[attr-defined]
            + zipfile.sizeEndCentDir  # type: ignore[attr-defined]
            + end[zipfile._ECD_COMMENT_SIZE]  # type: ignore[attr-defined]
        )
        if (
            stop != size
            or len(members) != end[zipfile._ECD_ENTRIES_TOTAL]  # type: ignore[attr-defined]
            or min((member.header_offset for member in members), default=0) != 0
        ):
            raise ValueError("the zip directory does not account for the whole file")
        if keeper and (bad := archive.testzip()) is not None:
            raise ValueError(f"checksum mismatch in {bad}")
        comments = [("", archive.comment), *((m.filename, m.comment) for m in members)]
    return frozenset((name, comment) for name, comment in comments if comment)


@dataclass(frozen=True)
class CopyReading:
    """One copy as it was on disk when read."""

    path: Path
    #: Page keys in reading order, as a scan records them.
    pages: tuple[int, ...]
    #: (name, key) of every other file that must survive somewhere; key 0 = unprovable.
    files: tuple[tuple[str, int], ...]
    #: Every provable key the copy holds, for when it is the keeper.
    held: frozenset[int]
    #: The ZIP comments (ComicBookInfo tags live in one); no file holds them.
    comments: frozenset[tuple[str, bytes]]
    stamp: tuple[tuple[str, int, int, int, int], ...]

    def unchanged(self) -> bool:
        try:
            return _stamp(self.path) == self.stamp
        except OSError:
            return False


def _keys(path: Path, storage_type: str, listing: dict) -> dict[str, int]:
    """``page_key`` of every non-empty file the copy holds, by name."""
    if storage_type in ZIP_TYPES:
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
            with zipfile.ZipFile(path) as archive:
                return archive.read(name)
        except Exception:  # noqa: BLE001 - what cannot be read is not recognised
            return None

    return read


def read_copy(path: Path, storage_type: str, *, keeper: bool) -> CopyReading | None:
    """Read a copy now; ``None`` when it cannot be read or its format is not supported.

    A keeper is also read in full against its checksums, because it is about to be the
    only copy; folders need nothing extra, their keys come from every byte.
    """
    if unsupported(path, storage_type):
        return None
    try:
        # Taken first, so a change made while reading is noticed afterwards.
        stamp = _stamp(path)
        comments = _check_zip(path, keeper=keeper) if storage_type in ZIP_TYPES else frozenset()
        listing = _listing(path, storage_type) if storage_type in ZIP_TYPES else {}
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
        files = tuple(
            (name, key)
            for name, key in keys.items()
            if name not in names and not is_regenerable(name, read)
        )
    except MemoryError:
        raise
    except Exception as exc:  # noqa: BLE001 - whatever cannot be read proves nothing
        logger.warning("Cannot read copy", extra=log_extra(path=str(path), error=str(exc)))
        return None
    held = frozenset(keys.values()) - {0}
    return CopyReading(path, pages, files, held, comments, stamp)


def unaccounted_files(keeper: CopyReading, doomed: CopyReading) -> tuple[str, ...]:
    """Files of ``doomed``, other than pages, holding something ``keeper`` does not.

    Lost comments are named first, under :data:`COMMENT_LABEL`.
    """
    lost = [COMMENT_LABEL] if doomed.comments - keeper.comments else []
    return (*lost, *sorted(name for name, key in doomed.files if key not in keeper.held))


def missing_pages(keeper: CopyReading, doomed: CopyReading) -> int:
    """How many pages of ``doomed`` are not shown to be in ``keeper``."""
    need = doomed.pages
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

    Only ZIP directories are read.  The deletion itself is checked again later.
    """

    def none(reason: str) -> dict[str, object]:
        return {"keep_path": None, "redundant_paths": [], "reason": reason}

    keys: list[tuple[int, ...]] = []
    for path, storage_type in copies:
        pages = read_page_keys(path, storage_type) if storage_type in ZIP_TYPES else None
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
