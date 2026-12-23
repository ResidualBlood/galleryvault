"""Evidence about one gallery's content (docs/specs/dedup-series.md §5.2).

Nothing is decompressed and nothing goes over the network: archives are read by
their directory, folders file by file.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import sys
import time
import zipfile
import zlib
from collections import defaultdict
from collections.abc import Collection, Iterable, Sequence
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

logger = logging.getLogger(__name__)

ZIP_TYPES = frozenset({"cbz", "zip"})
RAR_TYPES = frozenset({"cbr", "rar"})
ARCHIVE_TYPES = ZIP_TYPES | RAR_TYPES | {"7z"}
FOLDER_TYPES = frozenset({"folder", "ehviewer_dir", "jhentai_dir"})
_CHUNK = 1 << 20

#: An unreadable or missing gallery is tried again after this long (§5.2).
DEDUP_ERROR_RETRY_SECONDS = 3600

_LOOK_BYTES = 32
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
            return {
                i.filename: (i.file_size, i.CRC or None)
                for i in archive.infolist()
                if not i.is_dir()
            }
    if storage_type in RAR_TYPES:
        with rarfile.RarFile(path) as archive:
            # The stored checksum of an encrypted member is not the plain CRC.
            return {
                i.filename: (i.file_size, None if i.needs_password() else i.CRC or None)
                for i in archive.infolist()
                if not i.is_dir()
            }
    with py7zr.SevenZipFile(path, mode="r") as archive:
        return {
            f.filename: (f.uncompressed, f.crc32 or None)
            for f in archive.list()
            if not f.is_directory
        }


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
    checked_ns: int

    def look(self, position: int) -> int:
        return int.from_bytes(
            self.looks[position * _LOOK_BYTES : (position + 1) * _LOOK_BYTES], "big"
        )


@dataclass(frozen=True)
class _Content:
    page_count: int
    page_keys: list[int]
    keys_exact: bool
    looks: bytes
    looks_count: int
    error: str | None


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


def _page_size(folder: Path, page: _Page) -> int:
    """The recorded size; cold restores record 0, so ask the file."""
    if page.size:
        return page.size
    try:
        return resolve_page_file(folder, page.name).stat().st_size
    except (OSError, ValueError):
        return 0


def _current_keys(
    source: _Source, previous: _Previous | None, checksums: bool
) -> tuple[list[int], bool]:
    path = source.path
    if source.storage_type in ARCHIVE_TYPES:
        encoding = (
            detect_zip_metadata_encoding(path) if source.storage_type in ZIP_TYPES else None
        )
        listing = _listing(path, source.storage_type, encoding)
        entries = [listing.get(page.name) for page in source.pages]
        if not any(entries):
            raise ValueError("none of the recorded pages is in the archive")
        if any(entry and entry[1] is not None for entry in entries):
            return [_entry_key(entry) for entry in entries], True
        return [entry[0] if entry else 0 for entry in entries], False
    if source.storage_type not in FOLDER_TYPES:
        return [page.size for page in source.pages], False
    if (
        previous is not None
        and previous.keys_exact
        and previous.source_sig == source.signature
        and len(previous.page_keys) == len(source.pages)
    ):
        return previous.page_keys, True
    # A folder whose checksums failed is retried by reading it again.
    if checksums or (previous is not None and previous.error == "unreadable"):
        return [_file_key(path, page.name) for page in source.pages], True
    return [_page_size(path, page) for page in source.pages], False


def _read_keys(
    source: _Source, previous: _Previous | None, checksums: bool
) -> tuple[list[int], bool, str | None]:
    """``(page_keys, keys_exact, error)``.

    A gallery that cannot be read keeps the last keys, so that what comes back
    later is still compared page by page with what was there.  There is always
    one key per page: ``gallery_dedup`` reads any other length as evidence
    missing, and keys of a different page list cannot be lined up with this one.
    """
    try:
        source.path.stat()
        keys, exact = _current_keys(source, previous, checksums)
        return keys, exact, None
    except MemoryError:
        raise
    except Exception as exc:  # noqa: BLE001 - recorded on the row and retried
        missing = isinstance(exc, FileNotFoundError) and not source.path.exists()
        error = "missing" if missing else "unreadable"
        logger.warning(
            "Cannot read gallery pages",
            extra=log_extra(gallery_id=source.gallery_id, error=str(exc)),
        )
    if (
        previous is not None
        and previous.algo == ALGO_VERSION
        and len(previous.page_keys) == len(source.pages)
    ):
        return previous.page_keys, previous.keys_exact, error
    return [0] * len(source.pages), False, error


def _page_changed(previous: _Previous, position: int, keys: list[int], exact: bool) -> bool:
    """Is the page at ``position`` a different one?  An unknown size proves nothing."""
    if not previous.page_keys:
        return False
    if position >= len(previous.page_keys):
        return True
    old, new = previous.page_keys[position], keys[position] if position < len(keys) else 0
    if previous.keys_exact and exact:
        return old != new
    old_size, new_size = page_sizes([old, new])
    return bool(old_size and new_size) and old_size != new_size


def _read_looks(
    source: _Source,
    previous: _Previous | None,
    keys: list[int],
    exact: bool,
    thumbs: ThumbnailService,
) -> tuple[bytes, int]:
    """Hashes in reading order and how many pages have one.

    The thumbnail cache is not redone when a file is replaced, so after the first
    look a thumbnail counts only if it is new enough: written after the gallery
    file for a page that changed, after the last check for a page still missing.
    """
    available = _thumbnails(thumbs, source.gallery_id)
    looks = bytearray(_LOOK_BYTES * len(source.pages))
    count = 0
    for position, page in enumerate(source.pages):
        changed = previous is not None and _page_changed(previous, position, keys, exact)
        old = 0 if previous is None or changed else previous.look(position)
        if old and previous.algo == ALGO_VERSION:
            value = old
        else:
            thumb = available.get(page.index)
            value = None if thumb is None else _hash_thumbnail(thumb[0])
            if value is None:
                continue
            if previous is not None and not old:
                newer_than = page.mtime_ns if changed else previous.checked_ns
                # A plain page stores as 0 like a missing one; it stays seen.
                if thumb[1] < newer_than and (changed or value):
                    continue
        looks[position * _LOOK_BYTES : (position + 1) * _LOOK_BYTES] = value.to_bytes(
            _LOOK_BYTES, "big"
        )
        count += 1
    return bytes(looks), count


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
    looks, count = _read_looks(source, previous, keys, exact, thumbs)
    return _Content(len(source.pages), keys, exact, looks, count, error)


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
    session: AsyncSession, gallery_id: int, evidence: FingerprintInput, checked_at: datetime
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
        session.add(GalleryFingerprint(gallery_id=gallery_id, updated_at=checked_at, **values))
    else:
        for name, value in values.items():
            setattr(row, name, value)
        row.updated_at = checked_at
        if changed:
            row.revision += 1
    await session.flush()
    return changed


async def store_fingerprint(
    session: AsyncSession, gallery_id: int, evidence: FingerprintInput
) -> bool:
    """Write one gallery's fingerprint; ``True`` when its relations became stale."""
    return await _store(session, gallery_id, evidence, _now())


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
            _ns(row.updated_at),
        )
    content = await asyncio.to_thread(_collect, source, previous, thumbs, checksums)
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
            checked_at,
        )
    return True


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
        try:
            done += await _refresh_one(
                session_factory, gallery_id, thumbs=thumbs, chains=chains, checksums=checksums
            )
        except Exception as exc:
            # One gallery must not stop the rest (§5.5).
            if isinstance(exc, DBAPIError) and exc.connection_invalidated:
                raise
            logger.exception("Fingerprint failed", extra=log_extra(gallery_id=gallery_id))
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
            or (state.error in ("missing", "unreadable") and state.updated_at < retry_before)
            or (
                state.looks_count < state.page_count
                and _has_new_thumbnail(thumbs, gallery_id, _ns(state.updated_at))
            )
        ):
            stale.append(gallery_id)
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
