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
    if storage_type not in ZIP_TYPES | FOLDER_TYPES:
        return "格式不支持"
    if storage_type in ZIP_TYPES:
        try:
            with path.open("rb") as handle:
                end = zipfile._EndRecData(handle)  # type: ignore[attr-defined]
        except (OSError, zipfile.BadZipFile):
            return None
        signature = zipfile._ECD_SIGNATURE  # type: ignore[attr-defined]
        if end and end[signature] == zipfile.stringEndArchive64:  # type: ignore[attr-defined]
            return "压缩包过大，暂不支持"
    return None


def _walk(path: Path) -> Iterator[tuple[Path, os.stat_result]]:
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
    path: Path
    pages: tuple[int, ...]
    files: tuple[tuple[str, int], ...]
    held: frozenset[int]
    comments: frozenset[tuple[str, bytes]]
    stamp: tuple[tuple[str, int, int, int, int], ...]

    def unchanged(self) -> bool:
        try:
            return _stamp(self.path) == self.stamp
        except OSError:
            return False


def _keys(path: Path, storage_type: str, listing: dict) -> dict[str, int]:
    if storage_type in ZIP_TYPES:
        return {name: _entry_key(entry) for name, entry in listing.items() if entry[0]}
    keys = {}
    for item, info in _walk(path):
        name = item.relative_to(path).as_posix()
        if stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode) or not info.st_size:
            continue
        keys[name] = _file_key(path, name) if item.parent == path else 0
    return keys


def _reader(path: Path, storage_type: str, listing: dict) -> Callable[[str], bytes | None]:
    def read(name: str) -> bytes | None:
        try:
            if storage_type in FOLDER_TYPES:
                item = path / name
                return item.read_bytes() if item.stat().st_size <= MAX_READ else None
            if listing[name][0] > MAX_READ:
                return None
            with zipfile.ZipFile(path) as archive:
                return archive.read(name)
        except Exception:  # noqa: BLE001
            return None

    return read


def read_copy(path: Path, storage_type: str, *, keeper: bool) -> CopyReading | None:
    if unsupported(path, storage_type):
        return None
    try:
        stamp = _stamp(path)
        comments = _check_zip(path, keeper=keeper) if storage_type in ZIP_TYPES else frozenset()
        listing = _listing(path, storage_type) if storage_type in ZIP_TYPES else {}
        keys = _keys(path, storage_type, listing)
        names = _page_names(path, storage_type, listing)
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
    except Exception as exc:  # noqa: BLE001
        logger.warning("Cannot read copy", extra=log_extra(path=str(path), error=str(exc)))
        return None
    held = frozenset(keys.values()) - {0}
    return CopyReading(path, pages, files, held, comments, stamp)


def unaccounted_files(keeper: CopyReading, doomed: CopyReading) -> tuple[str, ...]:
    lost = [COMMENT_LABEL] if doomed.comments - keeper.comments else []
    return (*lost, *sorted(name for name, key in doomed.files if key not in keeper.held))


def missing_pages(keeper: CopyReading, doomed: CopyReading) -> int:
    need = doomed.pages
    if contains(keeper.pages, need):
        return 0
    lacking = Counter(key for key in need if key) - Counter(keeper.pages)
    return max(1, need.count(0) + sum(lacking.values()))


def missing_from(keeper: CopyReading, doomed: CopyReading) -> int:
    return missing_pages(keeper, doomed) or len(unaccounted_files(keeper, doomed))


def shares_files(keeper: Path, doomed: Path) -> bool:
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
    keeper_readable: bool
    not_contained: tuple[tuple[Path, int | None], ...] = ()
    shares_keeper: tuple[Path, ...] = ()


def review_copies(
    keep: tuple[Path, str], others: Sequence[tuple[Path, str]]
) -> CopiesReview:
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
