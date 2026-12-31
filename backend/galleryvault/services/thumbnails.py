from __future__ import annotations

import logging
import os
import shutil
import stat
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
    def __init__(self) -> None:
        self._local = threading.local()

    def __bool__(self) -> bool:
        return not getattr(self._local, "strict", False)

    @contextmanager
    def strict(self) -> Iterator[None]:
        ImageFile.LOAD_TRUNCATED_IMAGES = self
        self._local.strict = True
        try:
            yield
        finally:
            self._local.strict = False


truncated_images = _TruncationSwitch()
ImageFile.LOAD_TRUNCATED_IMAGES = truncated_images

logger = logging.getLogger(__name__)

THUMB_MAX_WIDTH = 240
THUMB_MAX_HEIGHT = 480
THUMB_QUALITY = 70
JPEG_MIME = "image/jpeg"

Image.MAX_IMAGE_PIXELS = 64_000_000


class ThumbnailError(Exception):
    pass


def _atomic_write_bytes(path: Path, data: bytes) -> None:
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
        return [i for i in range(page_count) if self.cached(gallery_id, i) is None]

    def has_missing_pages(self, gallery_id: int, page_count: int) -> bool:
        prefix = f"{self.root / str(gallery_id)}/"
        for page_index in range(page_count):
            try:
                info = os.stat(f"{prefix}{page_index}.jpg")
            except OSError:
                return True
            if not stat.S_ISREG(info.st_mode) or info.st_size <= 0:
                return True
        return False

    def prune_dup_cache(self, valid_keys: set[str]) -> int:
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