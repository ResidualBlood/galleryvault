"""Shared helpers and constants for the cold archive package.

The split keeps the historical logger name so existing log filters and tests
that watch ``galleryvault.services.cold_archive`` keep working.
"""

from __future__ import annotations

import logging
import os
import shutil
import zipfile
import zlib
from pathlib import Path

from ...app.state import app_state
from ...config import get_settings
from ...scanners.ehviewer import IMAGE_EXTENSIONS
from ..downloader import _truncate_utf8 as truncate_utf8
from ..export_cbz import ZIP_STORED, page_archive_name

__all__ = [
    "ZIP_STORED",
    "logger",
    "page_archive_name",
    "truncate_utf8",
]

logger = logging.getLogger("galleryvault.services.cold_archive")


_IGNORED_NAMES = {
    "cover.jpg",
    "cover.jpeg",
    "cover.png",
    "cover.webp",
    ".ehviewer",
    "metadata",
    "metadata.json",
    "comicinfo.xml",
    ".galleryvault.json",
    "thumbs.db",
    ".ds_store",
}


def _is_page_name(name: str) -> bool:
    """Return True when a file or zip member name is a gallery page."""
    path = Path(name)
    return (
        not path.name.startswith(".")
        and path.name.lower() not in _IGNORED_NAMES
        and path.suffix.lower() in IMAGE_EXTENSIONS
    )


def _file_sig(path: Path) -> tuple[int, int]:
    """(size, CRC32) of a file, comparable with a zip central directory entry."""
    size = crc = 0
    with open(path, "rb") as fh:
        while chunk := fh.read(1 << 20):
            size += len(chunk)
            crc = zlib.crc32(chunk, crc)
    return size, crc


def _read_copy(path: Path) -> dict[str, tuple[int, int]] | None:
    """File name -> (size, CRC32); ``None`` if unreadable, broken or ambiguous."""

    def _raise(exc: OSError) -> None:
        raise exc

    try:
        if path.is_dir():
            files = (
                Path(top) / name
                for top, _dirs, names in os.walk(path, onerror=_raise)
                for name in names
            )
            return {f.relative_to(path).as_posix(): _file_sig(f) for f in files if f.is_file()}
        with zipfile.ZipFile(path, "r") as zf:
            members = [info for info in zf.infolist() if not info.is_dir()]
            sigs = {info.filename: (info.file_size, info.CRC) for info in members}
            if len(sigs) != len(members) or zf.testzip() is not None:
                return None
            return sigs
    except Exception as exc:  # noqa: BLE001 - any read failure means "not proven"
        logger.warning("Cannot read gallery copy %s: %s", path, exc)
        return None


def _clear_gallery_thumbs(gallery_id: int) -> None:
    """Clear thumbnail cache directory for a gallery if pages changed."""
    if app_state.thumbnail_service is not None:
        thumb_dir = app_state.thumbnail_service.root / str(gallery_id)
    else:
        settings = app_state.settings or get_settings()
        root = Path(getattr(settings, "thumbnail_cache_dir", "/gv-cache/thumbs"))
        thumb_dir = root / str(gallery_id)

    if thumb_dir.exists():
        try:
            if thumb_dir.is_dir():
                shutil.rmtree(thumb_dir, ignore_errors=True)
            else:
                thumb_dir.unlink(missing_ok=True)
            logger.info("Cleared thumbnail cache for gallery %s at %s", gallery_id, thumb_dir)
        except OSError as exc:
            logger.warning("Failed to clear thumbnail cache for gallery %s: %s", gallery_id, exc)
