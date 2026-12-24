"""Evidence about one gallery's content (docs/specs/dedup-series.md §5.2).

Nothing is decompressed and nothing goes over the network: archives are read by
their directory, folders file by file.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import json
import logging
import os
import sys
import time
import zipfile
import zlib
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable, Collection, Iterable, Iterator, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import py7zr
import rarfile
from gallery_dedup import (
    ALGO_VERSION,
    AUTHOR_BLOCK_LIMIT,
    AUTHOR_KEYS_LIMIT,
    LOOK_GRID,
    band_keys,
    look_hash,
    page_key,
    page_sizes,
    sampled_pages,
    size_pair_keys,
    title_tokens,
)
from PIL import Image
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ...db.models import Gallery, GalleryFingerprint
from ...db.repositories.dedup_fingerprints import DedupFingerprintRepository
from ...logging import log_extra
from ...scanners.archive import CbzZipScanner, detect_zip_metadata_encoding
from ...scanners.ehviewer import IMAGE_EXTENSIONS, natural_key
from ..export_cbz import resolve_page_file
from ..series import UnionFind, gallery_authors
from ..thumbnails import ThumbnailService, truncated_images
from .pacing import (
    DEDUP_DISK_READERS,
    DEDUP_DISK_SLOW_READ_MS,
    DEDUP_LOOK_SLOW_READ_MS,
    DiskMeter,
    Lane,
    Limit,
    LookMeter,
    device_stat,
    disk_of,
    gather,
    spinning_disk_read_by,
)

logger = logging.getLogger(__name__)

ZIP_TYPES = frozenset({"cbz", "zip"})
RAR_TYPES = frozenset({"cbr", "rar"})
ARCHIVE_TYPES = ZIP_TYPES | RAR_TYPES | {"7z"}
FOLDER_TYPES = frozenset({"folder", "ehviewer_dir", "jhentai_dir"})
_CHUNK = 1 << 20

#: An unreadable or missing gallery is tried again after this long (§5.2).
DEDUP_ERROR_RETRY_SECONDS = 3600
#: ``error`` values that are tried again; ``no_pages`` only changes with a scan.
_RETRIED_ERRORS = ("missing", "unreadable", "unscanned")
DEDUP_LOOK_THREADS = 4

_AfterGallery = Callable[[float], Awaitable[None]]
_after_gallery: ContextVar[_AfterGallery | None] = ContextVar("dedup_after_gallery", default=None)


@contextlib.contextmanager
def paced(after_gallery: _AfterGallery) -> Iterator[None]:
    token = _after_gallery.set(after_gallery)
    try:
        yield
    finally:
        _after_gallery.reset(token)


async def gallery_done(started: float) -> None:
    """Call between galleries, outside any session; ``started`` is ``time.monotonic()``."""
    if hook := _after_gallery.get():
        await hook(time.monotonic() - started)


_LOOK_BYTES = 32
#: A page without a look is stored as zeros, so a look that hashes to zero (a
#: plain page) is stored as this; ``gallery_dedup`` finds both too blank to compare.
_PLAIN = 1
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
#: Stored fields a relation depends on: a change in any of them bumps ``revision``
#: (§5.2 step 5).  The page and look counts are among them because completeness,
#: and with it the all-pages comparison, can change while ``looks`` does not.
_RELATION_FIELDS = (
    "algo",
    "page_count",
    "page_keys",
    "keys_exact",
    "size_pairs",
    "looks",
    "looks_count",
    "band_keys",
    "title_keys",
    "author_keys",
    "author_skipped",
    "meta_sig",
)


def _listing(
    path: Path, storage_type: str, encoding: str | None = None
) -> dict[str, tuple[int, int | None]]:
    """Member name -> (size, CRC-32 or ``None``), from the archive's own directory.

    A stored CRC of 0 counts as none: AES-encrypted zip members carry 0, and
    taking it would make any two pages of one size identical.
    """
    if storage_type in ZIP_TYPES:
        with zipfile.ZipFile(path, metadata_encoding=encoding) as archive:
            members = [
                (i.filename, (i.file_size, i.CRC or None))
                for i in archive.infolist()
                if not i.is_dir()
            ]
    elif storage_type in RAR_TYPES:
        with rarfile.RarFile(path) as archive:
            # The stored checksum of an encrypted member is not the plain CRC.
            members = [
                (i.filename, (i.file_size, None if i.needs_password() else i.CRC or None))
                for i in archive.infolist()
                if not i.is_dir()
            ]
    else:
        with py7zr.SevenZipFile(path, mode="r") as archive:
            members = [
                (f.filename, (f.uncompressed, f.crc32 or None))
                for f in archive.list()
                if not f.is_directory
            ]
    listing = dict(members)
    if len(listing) != len(members):
        # Only one of them can be read by name, so the archive cannot be accounted for.
        raise ValueError("two archive members share a name")
    return listing


def _entry_key(entry: tuple[int, int | None] | None) -> int:
    if entry is None or entry[1] is None:
        return 0
    return page_key(entry[1], entry[0])


def _file_key(folder: Path, name: str) -> int:
    crc = size = 0
    with resolve_page_file(folder, name).open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            crc = zlib.crc32(chunk, crc)
            size += len(chunk)
    return page_key(crc, size)


def _bytes_read(key: int) -> int:
    return page_sizes([key])[0]


_disk_lanes: dict[str, Lane] = {}


def _disk_lane(disk: str, folder: Path, name: str) -> Lane:
    on_mergerfs = disk.startswith("/")
    lane = _disk_lanes.get(disk)
    if lane is None:
        meter = DiskMeter(
            None if on_mergerfs else device_stat(folder), slow_ms=DEDUP_DISK_SLOW_READ_MS
        )
        limit = Limit("folders", disk or "unknown", most=DEDUP_DISK_READERS, cautious=1, meter=meter)
        lane = _disk_lanes[disk] = Lane(limit)
    if on_mergerfs and lane.limit.meter.stat is None:
        with contextlib.suppress(OSError):
            stat = spinning_disk_read_by(lambda: _bytes_read(_file_key(folder, name)))
            if all(other.limit.meter.stat != stat for other in _disk_lanes.values()):
                lane.limit.meter.stat = stat
    return lane


def _file_keys(folder: Path, names: list[str]) -> list[int]:
    disks = [disk_of(resolve_page_file(folder, name)) for name in names]
    lanes: dict[str, Lane] = {}
    for disk, name in zip(disks, names, strict=True):
        if disk not in lanes:
            lanes[disk] = _disk_lane(disk, folder, name)
    return gather(
        [
            lanes[disk].submit(_file_key, folder, name, units=_bytes_read)
            for disk, name in zip(disks, names, strict=True)
        ]
    )


def _page_names(path: Path, storage_type: str, listing: dict) -> list[str]:
    """The pages a scan of this gallery would record, in reading order."""
    if storage_type in ARCHIVE_TYPES:
        return [page.name for page in CbzZipScanner()._pages(list(listing), {})]
    return sorted(
        (
            item.name
            for item in path.iterdir()
            if item.is_file()
            and not item.name.startswith(".")
            and item.suffix.casefold() in IMAGE_EXTENSIONS
        ),
        key=natural_key,
    )


def read_page_keys(path: Path, storage_type: str) -> tuple[int, ...] | None:
    """One ``page_key`` per page of the files as they are now.

    ``None`` when they cannot be read or carry no checksum at all; a single page
    without one is 0, which ``contains`` never accepts.
    """
    if storage_type not in ARCHIVE_TYPES | FOLDER_TYPES:
        return None
    try:
        if storage_type in ARCHIVE_TYPES:
            listing = _listing(path, storage_type)
            keys = [_entry_key(listing[n]) for n in _page_names(path, storage_type, listing)]
        else:
            keys = [_file_key(path, n) for n in _page_names(path, storage_type, {})]
    except MemoryError:
        raise
    except Exception as exc:  # noqa: BLE001 - any unreadable file is just no evidence
        logger.warning("Cannot read page keys", extra=log_extra(path=str(path), error=str(exc)))
        return None
    return tuple(keys) if any(keys) else None


# -- evidence of one gallery -------------------------------------------------------


@dataclass(frozen=True)
class FingerprintInput:
    source_sig: str
    page_count: int
    page_keys: Sequence[int]
    keys_exact: bool
    looks: bytes
    #: pages with a thumbnail, plain ones hashing to 0 included
    looks_count: int
    title: str
    title_jpn: str | None
    authors: Collection[str]
    chain: int | None
    favorited: bool
    error: str | None = None


@dataclass(frozen=True)
class _Page:
    index: int
    name: str
    size: int
    #: when the page's source was last written, to tell thumbnails of an older one
    mtime_ns: int


@dataclass(frozen=True)
class _Source:
    gallery_id: int
    path: Path
    storage_type: str
    signature: str
    pages: list[_Page]


@dataclass(frozen=True)
class _Previous:
    algo: int
    source_sig: str
    page_count: int
    page_keys: list[int]
    keys_exact: bool
    looks: bytes
    looks_count: int
    error: str | None
    #: when the thumbnails were last all looked at; ``None`` = not since this file
    looks_checked_ns: int | None

    def look(self, position: int) -> int:
        """The look taken of the page at ``position``; 0 when none was."""
        return int.from_bytes(
            self.looks[position * _LOOK_BYTES : (position + 1) * _LOOK_BYTES], "big"
        )

    def known_key(self, position: int) -> int:
        """The checksum key a taken look of this page is known to belong to, else 0.

        A row without exact keys carries it above the current page size, the
        only part ``gallery_dedup`` reads from such a row (``page_sizes``).
        """
        if position >= len(self.page_keys):
            return 0
        key = self.page_keys[position]
        if self.keys_exact:
            return key if self.look(position) else 0
        return key if key >> 32 else 0


@dataclass(frozen=True)
class _Content:
    page_count: int
    page_keys: list[int]
    keys_exact: bool
    looks: bytes
    looks_count: int
    error: str | None
    #: the thumbnail directory could not be listed, so this was not a full check
    unlisted: bool = False
    #: an earlier read error stands, and with it the time of the next retry
    keeps_retry_time: bool = False


class _Unscanned(Exception):
    """The files on disk are not the pages the last scan recorded."""


def _now() -> datetime:
    """The clock file times come from, so "modified since this check" is exact."""
    if sys.platform == "linux":
        # CLOCK_REALTIME_COARSE; the constant is missing from ``time`` before 3.13.
        seconds = time.clock_gettime(getattr(time, "CLOCK_REALTIME_COARSE", 5))
    else:
        seconds = time.time()
    return datetime.fromtimestamp(seconds, UTC)


def _ns(moment: datetime) -> int:
    return (moment - _EPOCH) // timedelta(microseconds=1) * 1000


def _thumbnails(service: ThumbnailService, gallery_id: int) -> dict[int, tuple[Path, int]]:
    """Page index -> (file, mtime) of the non-empty cached thumbnails."""
    found: dict[int, tuple[Path, int]] = {}
    try:
        with os.scandir(service.cache_path(gallery_id, 0).parent) as entries:
            for entry in entries:
                stem, suffix = os.path.splitext(entry.name)
                if suffix == ".jpg" and stem.isdigit() and entry.is_file():
                    stat = entry.stat()
                    if stat.st_size > 0:
                        found[int(stem)] = (Path(entry.path), stat.st_mtime_ns)
    except FileNotFoundError:
        pass
    return found


def _has_new_thumbnail(service: ThumbnailService, gallery_id: int, since_ns: int) -> bool:
    # Thumbnails are renamed into place, so an older directory holds nothing new.
    try:
        if service.cache_path(gallery_id, 0).parent.stat().st_mtime_ns < since_ns:
            return False
    except FileNotFoundError:
        return False
    return any(mtime >= since_ns for _, mtime in _thumbnails(service, gallery_id).values())


def _hash_thumbnail(path: Path) -> int | None:
    try:
        with truncated_images.strict(), Image.open(path) as image:
            grey = image.convert("L").resize(LOOK_GRID, Image.Resampling.LANCZOS)
    except MemoryError:
        raise
    except Exception:  # noqa: BLE001 - a broken thumbnail is not evidence
        return None
    return look_hash(grey.tobytes())


@functools.cache
def _look_lane(stat: Path | None) -> Lane:
    Image.init()
    meter = LookMeter(DiskMeter(stat, slow_ms=DEDUP_LOOK_SLOW_READ_MS, shared=True))
    return Lane(
        Limit(
            "fingerprints", "thumbnails", most=DEDUP_LOOK_THREADS, cautious=2, meter=meter, gain=0.0
        )
    )


def _hash_thumbnails(paths: list[Path]) -> list[int | None]:
    if not paths:
        return []
    lane = _look_lane(device_stat(paths[0]))
    return gather([lane.submit(_hash_thumbnail, path, units=lambda _: 1.0) for path in paths])


def _page_size(folder: Path, page: _Page) -> int:
    """The recorded size; cold restores record 0, so ask the file."""
    if page.size:
        return page.size
    try:
        return resolve_page_file(folder, page.name).stat().st_size
    except (OSError, ValueError):
        return 0


def _require_scanned(
    path: Path, storage_type: str, listing: dict, pages: list[_Page]
) -> None:
    """Checksums speak for a gallery only when they cover exactly its pages."""
    on_disk = _page_names(path, storage_type, listing)
    if Counter(on_disk) != Counter(page.name for page in pages):
        raise _Unscanned(f"{len(on_disk)} pages on disk, {len(pages)} recorded")


def _inexact_keys(sizes: list[int], previous: _Previous | None) -> list[int]:
    """Page sizes, each below the checksum known for that page (``_Previous.known_key``)."""
    keys = []
    for position, size in enumerate(sizes):
        known = 0 if previous is None else previous.known_key(position)
        before = page_sizes([known])[0]
        if known and (not size or not before or size == before):
            keys.append(page_key((known >> 32) & 0xFFFFFFFF, size))
        else:
            keys.append(size)
    return keys


def _current_keys(
    source: _Source, previous: _Previous | None, checksums: bool
) -> tuple[list[int], bool]:
    """Exact keys only from a complete read of this file by this algorithm version."""
    path = source.path
    if source.storage_type in ARCHIVE_TYPES:
        encoding = (
            detect_zip_metadata_encoding(path) if source.storage_type in ZIP_TYPES else None
        )
        listing = _listing(path, source.storage_type, encoding)
        _require_scanned(path, source.storage_type, listing, source.pages)
        entries = [listing[page.name] for page in source.pages]
        if any(crc is not None for _, crc in entries):
            return [_entry_key(entry) for entry in entries], True
        return _inexact_keys([size for size, _ in entries], previous), False
    if source.storage_type not in FOLDER_TYPES:
        return _inexact_keys([page.size for page in source.pages], previous), False
    # Read once for this file and algorithm: the originals need not be read again.
    read_before = (
        previous is not None
        and previous.keys_exact
        and previous.error is None
        and previous.algo == ALGO_VERSION
        and previous.source_sig == source.signature
        and len(previous.page_keys) == len(source.pages)
    )
    if read_before or checksums:
        _require_scanned(path, source.storage_type, {}, source.pages)
        if read_before:
            return previous.page_keys, True
        return _file_keys(path, [page.name for page in source.pages]), True
    return _inexact_keys([_page_size(path, page) for page in source.pages], previous), False


def _read_keys(
    source: _Source, previous: _Previous | None, checksums: bool
) -> tuple[list[int], bool, str | None]:
    """``(page_keys, keys_exact, error)``, one key per page whatever happens.

    ``gallery_dedup`` reads any other length as evidence missing.  A failed read
    proves nothing about the file as it is now, so it yields no exact key.
    """
    try:
        source.path.stat()
        keys, exact = _current_keys(source, previous, checksums)
        return keys, exact, None
    except MemoryError:
        raise
    except Exception as exc:  # noqa: BLE001 - recorded on the row and retried
        if isinstance(exc, _Unscanned):
            error = "unscanned"
        elif isinstance(exc, FileNotFoundError) and not source.path.exists():
            error = "missing"
        else:
            error = "unreadable"
        logger.warning(
            "Cannot read gallery pages",
            extra=log_extra(gallery_id=source.gallery_id, error=str(exc)),
        )
    return _inexact_keys([page.size for page in source.pages], previous), False, error


def _same_page(known: int, key: int) -> bool:
    """Is ``key`` the page ``known`` was read from?  A size of 0 is not recorded."""
    before, after = page_sizes([known, key])
    return known >> 32 == key >> 32 and before in (0, after)


def _replaced_at(source: _Source, page: _Page) -> int:
    """The earliest time a thumbnail of what this page shows now can date from.

    A folder's pages move up when others are removed, without any of their files
    being written, so the directory counts too.
    """
    try:
        if source.storage_type in ARCHIVE_TYPES:
            return source.path.stat().st_mtime_ns
        if source.storage_type in FOLDER_TYPES:
            file = resolve_page_file(source.path, page.name)
            return max(file.stat().st_mtime_ns, file.parent.stat().st_mtime_ns)
    except (OSError, ValueError):
        pass
    return page.mtime_ns


def _read_looks(
    source: _Source,
    previous: _Previous | None,
    keys: list[int],
    exact: bool,
    thumbs: ThumbnailService,
) -> tuple[bytes, int, bool]:
    """``(looks, pages with one, thumbnails could not be listed)``.

    The thumbnail cache is not redone when a file is replaced, so a look taken
    once carries over only while the file is unchanged or its checksum proves
    the page is; otherwise the thumbnail has to be newer than the file.
    """
    try:
        available, unlisted = _thumbnails(thumbs, source.gallery_id), False
    except OSError as exc:
        logger.warning(
            "Cannot list thumbnails",
            extra=log_extra(gallery_id=source.gallery_id, error=str(exc)),
        )
        available, unlisted = {}, True
    same_file = (
        previous is not None
        and previous.source_sig == source.signature
        and previous.page_count == len(source.pages)
    )
    values: dict[int, int] = {}
    cached: dict[int, Path] = {}
    for position, page in enumerate(source.pages):
        stored = 0 if previous is None else previous.look(position)
        known = 0 if previous is None else previous.known_key(position)
        same = bool(exact and known and _same_page(known, keys[position]))
        disproven = bool(exact and known) and not same
        carried = previous is not None and (same or (same_file and bool(stored) and not disproven))
        if carried and stored and previous.algo == ALGO_VERSION:
            values[position] = stored
            continue
        thumb = available.get(page.index)
        if thumb is None:
            continue
        if previous is not None and not carried:
            checked = previous.looks_checked_ns
            if disproven:
                since = max(_replaced_at(source, page), checked or 0)
            else:
                since = checked if same_file else None
                if since is None:
                    since = _replaced_at(source, page)
            if thumb[1] < since:
                continue
        cached[position] = thumb[0]
    hashed = _hash_thumbnails(list(cached.values()))
    for position, value in zip(cached, hashed, strict=True):
        if value is not None:
            values[position] = value or _PLAIN
    looks = bytearray(_LOOK_BYTES * len(source.pages))
    for position, value in values.items():
        looks[position * _LOOK_BYTES : (position + 1) * _LOOK_BYTES] = value.to_bytes(
            _LOOK_BYTES, "big"
        )
    return bytes(looks), len(values), unlisted


def _collect(
    source: _Source, previous: _Previous | None, thumbs: ThumbnailService, checksums: bool
) -> _Content:
    """Steps 1 and 2 of §5.2.  Blocking: run it in a thread."""
    if (
        previous is not None
        and not checksums
        and previous.algo == ALGO_VERSION
        and previous.source_sig == source.signature
        and previous.error is None
        and previous.looks_count >= previous.page_count
    ):
        return _Content(
            previous.page_count,
            previous.page_keys,
            previous.keys_exact,
            previous.looks,
            previous.looks_count,
            None,
        )
    if not source.pages:
        return _Content(0, [], False, b"", 0, "no_pages")
    keys, exact, error = _read_keys(source, previous, checksums)
    looks, count, unlisted = _read_looks(source, previous, keys, exact, thumbs)
    # A folder's originals are read by the checksum queue only, so only that
    # read can clear an error it recorded.
    waiting = (
        not checksums
        and source.storage_type in FOLDER_TYPES
        and previous is not None
        and previous.error in _RETRIED_ERRORS
        and previous.source_sig == source.signature
        and previous.algo == ALGO_VERSION
    )
    if waiting:
        error = error or previous.error
    return _Content(len(source.pages), keys, exact, looks, count, error, unlisted, waiting)


# -- what the database says about a gallery ----------------------------------------


def version_chains(edges: Iterable[tuple[int, int]]) -> dict[int, int]:
    """gid -> smallest gid of its ``parent_gid`` component, for gids on a chain."""
    edges = list(edges)
    union = UnionFind({gid for edge in edges for gid in edge})
    for child, parent in edges:
        union.union(child, parent)
    components: dict[int, list[int]] = defaultdict(list)
    for gid in {gid for edge in edges for gid in edge}:
        components[union.find(gid)].append(gid)
    return {gid: min(members) for members in components.values() for gid in members}


def _author_keys(names: Iterable[str]) -> list[str]:
    return sorted({name.strip().lower() for name in names if name.strip()})[:AUTHOR_KEYS_LIMIT]


def _meta_sig(
    gid: int | None,
    title: str,
    title_jpn: str | None,
    authors: list[str],
    favorited: bool,
    chain: int | None,
) -> str:
    raw = json.dumps([gid, title, title_jpn, authors, favorited, chain])
    return hashlib.blake2b(raw.encode(), digest_size=16).hexdigest()


@dataclass(frozen=True)
class _Meta:
    row: Any
    authors: list[str]
    favorited: bool
    chain: int | None

    @property
    def sig(self) -> str:
        return _meta_sig(
            self.row.gid,
            self.row.title,
            self.row.title_jpn,
            self.authors,
            self.favorited,
            self.chain,
        )


async def _load_meta(
    repo: DedupFingerprintRepository,
    chains: dict[int, int],
    ids: Collection[int] | None = None,
) -> dict[int, _Meta]:
    rows = await repo.galleries(ids)
    tags = await repo.artist_tags(ids)
    favorited = await repo.favorited_gids(None if ids is None else [row.gid for row in rows])
    return {
        row.id: _Meta(
            row,
            _author_keys(gallery_authors(row.title, row.title_jpn, tags.get(row.id))),
            row.gid in favorited,
            chains.get(row.gid),
        )
        for row in rows
    }


# -- storing -----------------------------------------------------------------------


async def _store(
    session: AsyncSession,
    gallery_id: int,
    evidence: FingerprintInput,
    checked_at: datetime,
    looks_checked_at: datetime | None,
) -> bool:
    gallery = await session.get(Gallery, gallery_id)
    if gallery is None:
        return False
    row = await session.get(GalleryFingerprint, gallery_id)
    keys = list(evidence.page_keys)
    authors = _author_keys(evidence.authors)
    hashes = (
        int.from_bytes(evidence.looks[page * _LOOK_BYTES : (page + 1) * _LOOK_BYTES], "big")
        for page in sampled_pages(evidence.page_count)
    )
    values = {
        "algo": ALGO_VERSION,
        "source_sig": evidence.source_sig,
        "meta_sig": _meta_sig(
            gallery.gid,
            evidence.title,
            evidence.title_jpn,
            authors,
            evidence.favorited,
            evidence.chain,
        ),
        "page_count": evidence.page_count,
        "page_keys": keys,
        "keys_exact": evidence.keys_exact,
        "size_pairs": size_pair_keys(page_sizes(keys)),
        "looks": evidence.looks,
        "looks_count": evidence.looks_count,
        "band_keys": band_keys(bits for bits in hashes if bits),
        "title_keys": list(title_tokens(evidence.title, evidence.title_jpn, gallery.gid).stored),
        "author_keys": authors,
        # Who is over the block limit is a count over all rows (_sync_skipped_authors).
        "author_skipped": [a for a in authors if row is not None and a in row.author_skipped],
        "error": evidence.error,
    }
    changed = row is None or any(getattr(row, name) != values[name] for name in _RELATION_FIELDS)
    if row is None:
        row = GalleryFingerprint(gallery_id=gallery_id, **values)
        session.add(row)
    else:
        for name, value in values.items():
            setattr(row, name, value)
        if changed:
            row.revision += 1
    row.updated_at = checked_at
    row.looks_checked_at = looks_checked_at
    await session.flush()
    return changed


async def store_fingerprint(
    session: AsyncSession, gallery_id: int, evidence: FingerprintInput
) -> bool:
    """Write one gallery's fingerprint; ``True`` when its relations became stale."""
    now = _now()
    return await _store(session, gallery_id, evidence, now, now)


def item_evidence(row: Any) -> dict[str, Any]:
    """``make_item``'s arguments for what a fingerprint row holds.

    The one way from a stored row to an ``Item``.  A row without exact keys may
    keep an older checksum above a page's size (``_Previous.known_key``), and the
    package reads any non-zero key as a known page, so only the sizes go on.
    """
    return {
        "authors": row.author_keys,
        "page_count": row.page_count,
        "page_keys": row.page_keys if row.keys_exact else page_sizes(row.page_keys),
        "exact_keys": row.keys_exact,
        "looks": row.looks,
        "looks_count": row.looks_count,
    }


# -- bringing the table up to date ---------------------------------------------------


async def _refresh_one(
    session_factory: async_sessionmaker[AsyncSession],
    gallery_id: int,
    *,
    thumbs: ThumbnailService,
    chains: dict[int, int],
    checksums: bool,
) -> bool:
    checked_at = _now()
    async with session_factory() as session:
        repo = DedupFingerprintRepository(session)
        meta = (await _load_meta(repo, chains, [gallery_id])).get(gallery_id)
        if meta is None:
            return False
        gallery = meta.row
        source = _Source(
            gallery_id,
            Path(gallery.storage_path or ""),
            gallery.storage_type,
            gallery.storage_signature,
            [
                _Page(
                    page.page_index,
                    page.member_name,
                    int((page.manifest or {}).get("size") or 0),
                    int((page.manifest or {}).get("mtime_ns") or gallery.storage_mtime_ns or 0),
                )
                for page in await repo.pages(gallery_id)
            ],
        )
        row = await session.get(GalleryFingerprint, gallery_id)
        previous = None if row is None else _Previous(
            row.algo,
            row.source_sig,
            row.page_count,
            list(row.page_keys),
            row.keys_exact,
            row.looks,
            row.looks_count,
            row.error,
            None if row.looks_checked_at is None else _ns(row.looks_checked_at),
        )
        updated_at = None if row is None else row.updated_at
        looks_checked_at = None if row is None else row.looks_checked_at
    content = await asyncio.to_thread(_collect, source, previous, thumbs, checksums)
    if not content.unlisted:
        looks_checked_at = checked_at
    elif previous is not None and previous.source_sig != source.signature:
        looks_checked_at = None  # nothing has been seen of this file's thumbnails
    async with session_factory() as session, session.begin():
        await _store(
            session,
            gallery_id,
            FingerprintInput(
                source_sig=source.signature,
                page_count=content.page_count,
                page_keys=content.page_keys,
                keys_exact=content.keys_exact,
                looks=content.looks,
                looks_count=content.looks_count,
                title=gallery.title,
                title_jpn=gallery.title_jpn,
                authors=meta.authors,
                chain=meta.chain,
                favorited=meta.favorited,
                error=content.error,
            ),
            updated_at if content.keeps_retry_time else checked_at,
            looks_checked_at,
        )
    return True


async def raise_if_database_lost(
    session_factory: async_sessionmaker[AsyncSession], exc: Exception
) -> None:
    if isinstance(exc, DBAPIError) and exc.connection_invalidated:
        raise exc
    async with session_factory() as session:
        await session.execute(select(1))


async def _refresh_each(
    session_factory: async_sessionmaker[AsyncSession],
    gallery_ids: list[int],
    *,
    thumbs: ThumbnailService,
    chains: dict[int, int],
    checksums: bool,
    limit: int | None,
) -> int:
    """One gallery at a time, each committed on its own; a failing one is left for later."""
    done = 0
    for gallery_id in gallery_ids:
        if limit is not None and done >= limit:
            break
        started = time.monotonic()
        try:
            done += await _refresh_one(
                session_factory, gallery_id, thumbs=thumbs, chains=chains, checksums=checksums
            )
        except Exception as exc:
            # One gallery must not stop the rest (§5.5).
            await raise_if_database_lost(session_factory, exc)
            logger.exception("Fingerprint failed", extra=log_extra(gallery_id=gallery_id))
        await gallery_done(started)
    return done


async def _drop_inactive(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        gone = await DedupFingerprintRepository(session).invalid_rows()
    for gallery_id, gid in gone:
        async with session_factory() as session, session.begin():
            await DedupFingerprintRepository(session).delete_row(gallery_id, gid)


def _stale_ids(
    metas: dict[int, _Meta], states: dict[int, Any], thumbs: ThumbnailService
) -> list[int]:
    retry_before = _now() - timedelta(seconds=DEDUP_ERROR_RETRY_SECONDS)
    stale = []
    for gallery_id, meta in metas.items():
        state = states.get(gallery_id)
        if (
            state is None
            or state.algo != ALGO_VERSION
            or state.source_sig != meta.row.storage_signature
            or state.meta_sig != meta.sig
            # Failed folders are retried by the checksum queue, which bounds
            # how many originals are read (§5.1 step 5).
            or (
                state.error in _RETRIED_ERRORS
                and state.updated_at < retry_before
                and meta.row.storage_type not in FOLDER_TYPES
            )
        ):
            stale.append(gallery_id)
        elif state.looks_count < state.page_count:
            seen = state.looks_checked_at
            try:
                if _has_new_thumbnail(thumbs, gallery_id, 0 if seen is None else _ns(seen)):
                    stale.append(gallery_id)
            except OSError as exc:
                logger.warning(
                    "Cannot list thumbnails",
                    extra=log_extra(gallery_id=gallery_id, error=str(exc)),
                )
    return sorted(stale)


async def _sync_skipped_authors(session_factory: async_sessionmaker[AsyncSession]) -> None:
    """Step 4 of §5.2: keys over ``AUTHOR_BLOCK_LIMIT`` are skipped by every gallery."""
    async with session_factory() as session, session.begin():
        repo = DedupFingerprintRepository(session)
        over = await repo.authors_over(AUTHOR_BLOCK_LIMIT)
        new = sorted(set(over) - await repo.skipped_authors())
        await repo.set_skipped_authors(sorted(over))
    for author in new:
        logger.warning(
            "Author over the block limit; it no longer nominates duplicates",
            extra=log_extra(author=author, galleries=over[author]),
        )


async def refresh_fingerprints(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    thumbs_root: Path,
    limit: int | None = None,
) -> int:
    """Bring the fingerprints up to date; returns how many galleries were recomputed."""
    await _drop_inactive(session_factory)
    async with session_factory() as session:
        repo = DedupFingerprintRepository(session)
        chains = version_chains(await repo.version_edges())
        metas = await _load_meta(repo, chains)
        states = await repo.states()
    thumbs = ThumbnailService(thumbs_root)
    stale = await asyncio.to_thread(_stale_ids, metas, states, thumbs)
    done = await _refresh_each(
        session_factory, stale, thumbs=thumbs, chains=chains, checksums=False, limit=limit
    )
    await _sync_skipped_authors(session_factory)
    return done


async def fill_folder_checksums(
    session_factory: async_sessionmaker[AsyncSession], *, thumbs_root: Path, limit: int
) -> int:
    """Read up to ``limit`` folder galleries to get their page checksums (§5.1 step 5)."""
    async with session_factory() as session:
        repo = DedupFingerprintRepository(session)
        queue = await repo.checksum_queue(
            storage_types=sorted(FOLDER_TYPES),
            algo=ALGO_VERSION,
            retry_before=_now() - timedelta(seconds=DEDUP_ERROR_RETRY_SECONDS),
            limit=limit,
        )
        chains = version_chains(await repo.version_edges())
    return await _refresh_each(
        session_factory,
        queue,
        thumbs=ThumbnailService(thumbs_root),
        chains=chains,
        checksums=True,
        limit=None,
    )
