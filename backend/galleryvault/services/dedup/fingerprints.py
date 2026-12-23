"""Evidence about one gallery's content (docs/specs/dedup-series.md §5.2).

Nothing is decompressed and nothing goes over the network: archives are read by
their directory, folders file by file.
"""

from __future__ import annotations

import logging
import zipfile
import zlib
from pathlib import Path

import py7zr
import rarfile
from gallery_dedup import page_key

from ...logging import log_extra
from ...scanners.archive import CbzZipScanner
from ...scanners.ehviewer import IMAGE_EXTENSIONS, natural_key
from ..export_cbz import resolve_page_file

logger = logging.getLogger(__name__)

ZIP_TYPES = frozenset({"cbz", "zip"})
RAR_TYPES = frozenset({"cbr", "rar"})
ARCHIVE_TYPES = ZIP_TYPES | RAR_TYPES | {"7z"}
FOLDER_TYPES = frozenset({"folder", "ehviewer_dir", "jhentai_dir"})
_CHUNK = 1 << 20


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
        # By default rarfile stops quietly at a damaged header and lists what came before.
        with rarfile.RarFile(path, errors="strict") as archive:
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
