"""Static thumbnail generation and on-disk caching.

Thumbnails live in a dedicated cache directory (``thumbnail_cache_dir``,
default ``/gv-cache/thumbs``) keyed by gallery id and page index — never in
the gallery archive itself, so downloaded galleries are never modified.
Animated formats (WebP) are rendered as their first, static frame.
"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageFile, ImageOps
from PIL.Image import DecompressionBombError

from .storage_usage import safe_stat_size, storage_tracker


class _TruncationSwitch:
    """Stands in for Pillow's ``LOAD_TRUNCATED_IMAGES``, which it reads as a bool.

    Thumbnails stay tolerant; a thread inside :meth:`strict` does not.
    """

    def __init__(self) -> None:
        self._local = threading.local()

    def __bool__(self) -> bool:
        return not getattr(self._local, "strict", False)

    @contextmanager
    def strict(self) -> Iterator[None]:
        ImageFile.LOAD_TRUNCATED_IMAGES = self  # whatever was assigned since
        self._local.strict = True
        try:
            yield
        finally:
            self._local.strict = False


truncated_images = _TruncationSwitch()
ImageFile.LOAD_TRUNCATED_IMAGES = truncated_images

logger = logging.getLogger(__name__)

# Display boxes are roughly 240px wide; cap width and let the height follow
# the aspect ratio (bounded so very tall pages don't produce huge files).
THUMB_MAX_WIDTH = 240
THUMB_MAX_HEIGHT = 480
THUMB_QUALITY = 70
JPEG_MIME = "image/jpeg"

# Limit maximum allowed image pixels (64 million pixels) to prevent
# decompression bomb Denial of Service (DoS) memory exhaustion.
Image.MAX_IMAGE_PIXELS = 64_000_000


class ThumbnailError(Exception):
    """Raised when a thumbnail cannot be produced for a page."""


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write ``data`` to ``path`` atomically (tmp file + os.replace)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


class ThumbnailService:
    def __init__(self, cache_root: str | Path) -> None:
        self.root = Path(cache_root)

    def cache_path(self, gallery_id: int, page_index: int) -> Path:
        return self.root / str(gallery_id) / f"{page_index}.jpg"

    def failure_path(self, gallery_id: int, page_index: int) -> Path:
        """Marker recording which source version of a page failed to decode."""
        return self.cache_path(gallery_id, page_index).with_suffix(".failed")

    def clear_failures(self, gallery_id: int) -> None:
        for marker in (self.root / str(gallery_id)).glob("*.failed"):
            try:
                marker.unlink(missing_ok=True)
            except OSError:
                continue

    def cached(self, gallery_id: int, page_index: int) -> Path | None:
        path = self.cache_path(gallery_id, page_index)
        try:
            if path.is_file() and path.stat().st_size > 0:
                return path
        except OSError:
            return None
        return None

    def remote_cover_dir(self) -> Path:
        d = self.root.parent / "remote-covers"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def cached_remote_cover(self, gid: int) -> Path | None:
        cache_dir = self.remote_cover_dir()
        for suffix in (".img", ".jpg"):
            path = cache_dir / f"{int(gid)}{suffix}"
            if path.is_file():
                return path
        return None

    async def get_remote_cover(self, gid: int, token: str | None = None) -> Path | None:
        cached = self.cached_remote_cover(gid)
        if cached is not None:
            return cached
        from .favorites_worker import ensure_remote_cover

        return await ensure_remote_cover(gid, token, cache_dir=self.remote_cover_dir())

    def get_or_create(
        self,
        gallery_id: int,
        page_index: int,
        page_bytes: bytes,
    ) -> Path:
        """Return a cached thumbnail path, generating it from raw page bytes."""
        path = self.cache_path(gallery_id, page_index)
        try:
            if path.is_file() and path.stat().st_size > 0:
                return path
        except OSError:
            pass
        data = self._render(page_bytes)
        _atomic_write_bytes(path, data)
        storage_tracker.record_cache_delta(len(data))
        return path

    def missing_pages(self, gallery_id: int, page_count: int) -> list[int]:
        """Page indexes that have no cached thumbnail yet."""
        return [i for i in range(page_count) if self.cached(gallery_id, i) is None]

    def has_missing_pages(self, gallery_id: int, page_count: int) -> bool:
        """Whether any page still lacks a real thumbnail.

        Zero-byte files left by earlier versions after a failed page do not
        count as cached.
        """
        return bool(self.missing_pages(gallery_id, page_count))

    def prune_dup_cache(self, valid_keys: set[str]) -> int:
        """Delete ``dup/<hash>`` thumbnail dirs whose copy key is no longer valid.

        Duplicate-copy thumbnails are keyed by path hash and are not covered by
        the numeric-orphan cleanup in ``thumbnail_worker``; without this they
        leak forever once a duplicate copy is removed or merged away.
        """
        dup_root = self.root / "dup"
        if not dup_root.is_dir():
            return 0
        removed = 0
        try:
            entries = list(dup_root.iterdir())
        except OSError:
            return 0
        for entry in entries:
            if not entry.is_dir() or entry.name in valid_keys:
                continue
            size = safe_stat_size(entry)
            try:
                shutil.rmtree(entry)
            except OSError:
                continue
            if size > 0:
                storage_tracker.record_cache_delta(-size)
            removed += 1
        return removed

    def get_or_create_dup(self, key: str, page_bytes: bytes) -> Path:
        """Cached thumbnail for a duplicate copy, keyed by its path hash.

        Duplicate copies are not (yet) gallery rows, so they cannot use the
        id-based cache; the key keeps them under ``<root>/dup/<key>/0.jpg``.
        """
        path = self.root / "dup" / key / "0.jpg"
        if path.is_file():
            return path
        data = self._render(page_bytes)
        _atomic_write_bytes(path, data)
        storage_tracker.record_cache_delta(len(data))
        return path

    @staticmethod
    def _render(page_bytes: bytes) -> bytes:
        from PIL import UnidentifiedImageError

        try:
            with Image.open(BytesIO(page_bytes)) as source:
                if hasattr(source, "draft"):
                    try:
                        source.draft("RGB", (THUMB_MAX_WIDTH * 2, THUMB_MAX_HEIGHT * 2))
                    except Exception:  # noqa: BLE001, S110
                        pass
                source.load()
                image = ImageOps.exif_transpose(source).convert("RGB")
                image.thumbnail((THUMB_MAX_WIDTH, THUMB_MAX_HEIGHT))
        except DecompressionBombError as exc:
            raise ThumbnailError(f"image exceeds maximum safe dimensions: {exc}") from exc
        except UnidentifiedImageError as exc:
            raise ThumbnailError(f"unsupported image format: {exc}") from exc
        except OSError as exc:
            raise ThumbnailError(f"could not decode image: {exc}") from exc

        buf = BytesIO()
        image.save(buf, format="JPEG", quality=THUMB_QUALITY)
        return buf.getvalue()