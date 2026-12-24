from __future__ import annotations

import asyncio
import inspect
import io
import json
import logging
import os
import re
import shutil
import struct
import tempfile
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Protocol

from PIL import Image as PILImage

from ..logging import log_extra
from ..metadata.sidecar import write_galleryvault_json
from ..scanners.ehviewer import natural_key, strip_gid_prefix
from .eh_client import (
    ArchiveExpiredError,
    EhBannedError,
    EhGpRequiredError,
    EhImageSlowError,
    EhQuotaExceededError,
    GalleryData,
    GalleryGoneError,
    GalleryPageData,
    GalleryReplacedError,
    ShowkeyState,
    eh_cooldown,
)
from .storage_usage import storage_tracker
from .thumbnails import truncated_images

logger = logging.getLogger(__name__)

ProgressCallback = "callable[[int, int], object]"

_ARCHIVE_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif"}
_TOO_LARGE = "image is too large to verify"

_PAGE_ATTEMPTS = 5

_STOP_ERRORS = (EhBannedError, EhGpRequiredError, EhQuotaExceededError)

_SPEED_STATS: dict[int, dict[str, object]] = {}
_SPEED_STATS_LOCK: asyncio.Lock | None = None
_SPEED_STATS_LOOP: asyncio.AbstractEventLoop | None = None


def _get_speed_stats_lock() -> asyncio.Lock:
    global _SPEED_STATS_LOCK, _SPEED_STATS_LOOP
    loop = asyncio.get_running_loop()
    if _SPEED_STATS_LOCK is None or _SPEED_STATS_LOOP is not loop:
        _SPEED_STATS_LOCK = asyncio.Lock()
        _SPEED_STATS_LOOP = loop
    return _SPEED_STATS_LOCK


def _accepts_skip_hath(client: object) -> bool:
    try:
        params = inspect.signature(client.resolve_page).parameters  # type: ignore[attr-defined]
    except (AttributeError, TypeError, ValueError):
        return False
    if "skip_hath" in params:
        return True
    return any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


class _ConcurrencyLimiter:
    def __init__(self, limit: int) -> None:
        self._limit = max(1, int(limit))
        self._in_use = 0

    @property
    def limit(self) -> int:
        return self._limit

    def set_limit(self, limit: int) -> None:
        self._limit = max(1, int(limit))

    async def __aenter__(self) -> None:
        while self._in_use >= self._limit:
            await asyncio.sleep(0.05)
        self._in_use += 1

    async def __aexit__(self, *exc_info: object) -> None:
        self._in_use = max(0, self._in_use - 1)


class DownloadCancelledError(Exception):
    """Raised when a pending/active download is cancelled mid-flight."""


class ArchiveNotRetryableError(Exception):
    """An archive download cannot succeed without user action (no funds, etc.).

    Raised instead of letting the persistent worker burn its automatic retry
    budget on a condition that will not heal on its own.
    """


@dataclass(frozen=True)
class DownloadTask:
    gid: int
    token: str
    title: str
    id: int | None = None
    max_retries: int = 3
    mode: str | None = None
    category: str = "other"
    max_pages: int | None = None
    quality: str | None = None
    archive_fallback: bool = False


@dataclass(frozen=True)
class DownloadResult:
    gid: int
    path: Path
    pages: int
    category: str = "other"
    title: str | None = None
    title_jpn: str | None = None
    token: str | None = None
    tags: tuple[tuple[str, str], ...] = ()
    quality: str | None = None
    new_files: tuple[str, ...] = ()


class DownloadClient(Protocol):
    async def fetch_gallery(
        self,
        gid: int,
        token: str,
        max_pages: int | None = None,
        *,
        resolve_urls: bool = True,
    ) -> GalleryData: ...
    async def resolve_page(
        self,
        gid: int,
        page: GalleryPageData,
        showkey: ShowkeyState | None = None,
        *,
        skip_hath: bool = False,
    ) -> GalleryPageData: ...
    async def download_image(self, url: str) -> bytes: ...
    async def fetch_archive_info(self, gid: int, token: str) -> object: ...
    async def request_archive(self, url: str, dltype: str) -> str: ...
    async def download_archive(
        self, url: str, dest: Path, cb: ProgressCallback | None = None
    ) -> int: ...


class ArchiveBadPagesError(Exception):
    """The archive holds pages that cannot be stored.

    The task fails for the user to decide; there is no page-by-page fallback.
    """


def holds_paid_archive(temp: Path) -> bool:
    try:
        state = json.loads((temp / ".archive.json").read_text(encoding="utf-8"))
        return bool(state["zip_url"])
    except (OSError, ValueError, LookupError, TypeError):
        return False


def _page_ranges(numbers: list[int]) -> str:
    spans: list[list[int]] = []
    for number in numbers:
        if spans and number == spans[-1][1] + 1:
            spans[-1][1] = number
        else:
            spans.append([number, number])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in spans)


def follow_download_updates(mode: str | None) -> bool:
    return not str(mode or "").startswith("gallery")


def raise_if_replaced(task: DownloadTask, gallery: GalleryData) -> None:
    replaced = getattr(gallery, "replaced_by", None)
    if not replaced:
        return
    new_gid, new_token = replaced
    if int(new_gid) == int(task.gid):
        return
    if follow_download_updates(task.mode):
        raise GalleryReplacedError(
            task.gid, int(new_gid), str(new_token), gallery.title, gallery.title_jpn
        )
    raise GalleryGoneError(
        f"gallery {task.gid} was replaced by {new_gid}; this-copy download will not follow"
    )


def safe_title(title: str) -> str:
    value = re.sub(r"[\\/:*?\"<>|\x00-\x1f]", "_", title).strip(" .")
    return value or "gallery"


def _truncate_utf8(value: str, limit: int = 255) -> str:
    data = value.encode("utf-8")
    if len(data) <= limit:
        return value
    return data[:limit].decode("utf-8", "ignore")


def gallery_dirname(
    gid: int, title_jpn: str | None, title: str | None, mode: str = "japanese"
) -> str:
    mode = (mode or "japanese").lower()
    if mode == "english":
        suitable = (title or title_jpn or "").strip()
    else:
        suitable = (title_jpn or title or "").strip()
    if suitable:
        clean_suitable = strip_gid_prefix(suitable, gid)
        if clean_suitable:
            return _truncate_utf8(f"{gid}-{safe_title(clean_suitable)}")
    return str(gid)


def _find_existing_dirname(root: Path, gid: int) -> str | None:
    prefix = f"{gid}-"
    best: str | None = None
    try:
        for child in root.iterdir():
            if (
                child.is_dir()
                and child.name.startswith(prefix)
                and (best is None or len(child.name) > len(best))
            ):
                best = child.name
    except OSError:
        return None
    return best


IMAGE_MAGIC_PREFIXES = (b"RIFF", b"\xff\xd8\xff", b"\x89PNG", b"GIF8")


def _is_valid_image_magic(data: bytes) -> bool:
    if not data or len(data) < 20:
        return False
    window = data[:20]
    if window == b"\x00" * 20:
        return False
    return window.startswith(IMAGE_MAGIC_PREFIXES)


def _has_jpeg_end(data: bytes) -> bool:
    return b"\xff\xd9" in data[-1024:] or b"\xff\xd9" in data.rstrip(b"\x00")[-1024:]


def _set_aside_damaged(target: Path, fresh: tuple[str, ...]) -> None:
    stems = {Path(name).stem for name in fresh}
    for old in target.iterdir():
        if (
            old.suffix.casefold() in _ARCHIVE_IMAGE_SUFFIXES
            and old.stem in stems
            and old.name not in fresh
            and old.is_file()
            and (problem := _image_problem(old.read_bytes(), decode_small=True))
            and not problem.startswith(_TOO_LARGE)
        ):
            aside = old.with_name(f"{old.name}.damaged")
            number = 1
            while os.path.lexists(aside):
                number += 1
                aside = old.with_name(f"{old.name}.damaged{number}")
            old.replace(aside)


def _is_avif(data: bytes) -> bool:
    if data[4:8] != b"ftyp":
        return False
    end = min(int.from_bytes(data[:4], "big"), len(data))
    brands = {data[8:12], *(data[i : i + 4] for i in range(16, end, 4))}
    return not brands.isdisjoint((b"avif", b"avis"))


def _png_complete(data: bytes) -> bool:
    try:
        width, height, depth, color, _, _, interlace = struct.unpack(">IIBBBBB", data[16:29])
        bits = depth * {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color]
        passes = (
            ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4),
             (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2))
            if interlace
            else ((0, 0, 1, 1),)
        )
        missing = 0
        for x, y, dx, dy in passes:
            columns, rows = (width - x + dx - 1) // dx, (height - y + dy - 1) // dy
            if columns and rows:
                missing += rows * (1 + (columns * bits + 7) // 8)
        inflater = zlib.decompressobj()
        position = 8
        while position + 12 <= len(data):
            length, kind = struct.unpack(">I4s", data[position : position + 8])
            end = position + 8 + length
            if data[end : end + 4] != zlib.crc32(data[position + 4 : end]).to_bytes(4, "big"):
                return False
            if kind == b"IEND":
                return missing <= 0 and inflater.eof
            if kind == b"IDAT":
                chunk = data[position + 8 : end]
                while output := inflater.decompress(chunk, 1 << 20):
                    missing -= len(output)
                    if missing < -(1 << 20):
                        return False
                    chunk = inflater.unconsumed_tail
            position = end + 4
    except (struct.error, KeyError, zlib.error):
        return False
    return False


def _image_problem(data: bytes, *, decode_small: bool = False) -> str | None:
    if not data:
        return "image response is invalid: 0 bytes received"
    avif = _is_avif(data)
    if data[:20].lstrip().lower().startswith((b"<html", b"<!doctype")):
        return "image response is invalid: html response detected"
    if not avif and not _is_valid_image_magic(data):
        return f"image response is invalid: unrecognized magic prefix {data[:16].hex()}"
    large = len(data) > 512
    if large or decode_small:
        if data[:2] == b"\xff\xd8" and not _has_jpeg_end(data):
            return "image integrity check failed: JPEG file is truncated (missing EOI)"
        if data.startswith(b"GIF"):
            if not data.rstrip(b"\x00").endswith(b";"):
                return "image integrity check failed: GIF file is truncated (missing trailer)"
        elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
            expected_len = struct.unpack("<I", data[4:8])[0] + 8
            if len(data) < expected_len:
                return "image integrity check failed: WebP file is truncated (payload size mismatch)"
    if large or decode_small or avif or data[12:16] == b"IHDR":
        if data.startswith(b"\x89PNG") and not _png_complete(data):
            return "image integrity check failed: PNG file is truncated or corrupt"
        try:
            with truncated_images.strict():
                with PILImage.open(io.BytesIO(data)) as image:
                    image.verify()
                with PILImage.open(io.BytesIO(data)) as image:
                    image.load()
        except PILImage.DecompressionBombError as exc:
            if not data.startswith(b"\x89PNG"):
                return f"{_TOO_LARGE}: {exc}"
        except Exception as exc:  # noqa: BLE001
            return f"image integrity check failed: {exc}"
    return None


def _unusable_members(images: list[Path]) -> dict[int, str]:
    bad: dict[int, str] = {}
    for index, image in enumerate(images):
        problem = _image_problem(image.read_bytes(), decode_small=True)
        if problem:
            bad[index] = problem
    return bad


def _verify_image_file(path: Path) -> bool:
    try:
        if not path.is_file():
            return False
        size = path.stat().st_size
        if size <= 0:
            return False
        with path.open("rb") as fh:
            head = fh.read(20)
            tail = b""
            if size > 512:
                fh.seek(max(0, size - 1024))
                tail = fh.read()
    except OSError:
        return False

    if size > 512:
        if head.startswith(b"\xff\xd8"):
            if b"\xff\xd9" not in tail:
                return False
        elif head.startswith(b"GIF"):
            if not tail.rstrip(b"\x00").endswith(b";"):
                return False
        elif head.startswith(b"RIFF") and head[8:12] == b"WEBP":
            expected_len = struct.unpack("<I", head[4:8])[0] + 8
            if size < expected_len:
                return False

    try:
        with PILImage.open(path) as image:
            width, height = image.size
            if width <= 0 or height <= 0:
                return False
            image.verify()
        return True
    except PILImage.UnidentifiedImageError:
        pass
    except OSError:
        if size > 512:
            return False
    except Exception:  # noqa: BLE001
        return False
    return _is_valid_image_magic(head)


def _write_page_atomic(dest: Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=dest.parent, prefix=f"{dest.name}.", suffix=".partial"
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, dest)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _existing_page_file(
    directory: Path, index: int, quality: str | None = None
) -> Path | None:
    try:
        matches = sorted(directory.glob(f"{index + 1:08d}.*"))
    except OSError:
        return None
    is_original = (quality or "").lower() == "original"
    stem = f"{index + 1:08d}"
    for candidate in matches:
        if candidate.stem != stem or candidate.suffix.casefold() == ".partial":
            continue
        if is_original and candidate.suffix.casefold() == ".webp":
            continue
        if _verify_image_file(candidate):
            return candidate
    return None


class Downloader:
    def __init__(
        self,
        client: DownloadClient | Callable[[], DownloadClient],
        root: str | Path,
        *,
        concurrency: int = 2,
        page_concurrency: int = 4,
    ) -> None:
        self._client_ref = client
        self.root = Path(root)
        self.semaphore = _ConcurrencyLimiter(concurrency)
        self.page_concurrency = max(1, min(page_concurrency, 16))
        self._gids: set[int] = set()
        self._tasks: dict[int, DownloadTask] = {}
        self._lock = asyncio.Lock()

    @property
    def client(self) -> DownloadClient:
        if callable(self._client_ref):
            return self._client_ref()
        return self._client_ref

    @client.setter
    def client(self, value: DownloadClient | Callable[[], DownloadClient]) -> None:
        self._client_ref = value

    async def speed_stats(
        self, gid: int, *, current_page: int = 0, total_pages: int | None = None
    ) -> dict[str, object] | None:
        import time as _time

        stat = _SPEED_STATS.get(int(gid))
        if stat is None:
            return None
        elapsed = max(1.0, _time.time() - float(stat["started_at"]))
        speed = float(stat["bytes"]) / elapsed
        done = max(1, int(stat.get("done") or 1))
        remaining = max(0, (int(total_pages or 0) - int(current_page)))
        eta = remaining * (elapsed / done)
        return {"speed": round(speed, 1), "eta_seconds": round(eta, 1)}

    async def _record_bytes(self, gid: int, count: int, done: int) -> None:
        import time as _time

        async with _get_speed_stats_lock():
            stat = _SPEED_STATS.setdefault(
                int(gid), {"bytes": 0, "started_at": _time.time(), "done": 0}
            )
            stat["bytes"] = int(stat["bytes"]) + count
            stat["done"] = int(stat.get("done") or 0) + done

    def _clear_stats(self, gid: int) -> None:
        _SPEED_STATS.pop(int(gid), None)

    def set_concurrency(self, concurrency: int) -> None:
        self.semaphore.set_limit(max(1, int(concurrency)))

    @classmethod
    def check_archive_fallback(cls, root: Path, gid: int) -> bool:
        marker = root / f".gv-{gid}" / ".archive_fallback"
        if marker.exists():
            return True
        existing = _find_existing_dirname(root, gid)
        return bool(existing and (root / existing / ".archive_fallback").exists())

    def is_archive_fallback(self, gid: int) -> bool:
        task = self._tasks.get(int(gid))
        if task is not None and getattr(task, "archive_fallback", False):
            return True
        return self.check_archive_fallback(self.root, gid)

    async def enqueue(self, task: DownloadTask) -> bool:
        async with self._lock:
            if task.gid in self._gids:
                return False
            self._gids.add(task.gid)
            self._tasks[task.gid] = task
        return True

    async def execute(
        self, task: DownloadTask, progress: ProgressCallback | None = None
    ) -> DownloadResult:
        if not await self.enqueue(task):
            raise RuntimeError("an active download already exists for this gid")
        guard = eh_cooldown.guard.set(partial(eh_cooldown.raise_if_blocked, eh_cooldown.QUOTA))
        try:
            async with self.semaphore:
                return await self._execute_with_retries(task, progress)
        finally:
            eh_cooldown.guard.reset(guard)
            async with self._lock:
                self._gids.discard(task.gid)
                self._tasks.pop(task.gid, None)
            self._clear_stats(task.gid)

    async def wait_idle(self, gid: int, timeout: float = 30.0) -> bool:
        deadline = asyncio.get_running_loop().time() + max(0.0, timeout)
        while int(gid) in self._gids:
            if asyncio.get_running_loop().time() >= deadline:
                return False
            await asyncio.sleep(0.1)
        return True

    async def _execute_with_retries(
        self, task: DownloadTask, progress: ProgressCallback | None = None
    ) -> DownloadResult:
        if task.id is not None:
            return await self._download_once(task, progress)
        last: Exception | None = None
        for _ in range(min(max(1, task.max_retries), 3)):
            try:
                return await self._download_once(task, progress)
            except Exception as exc:  # noqa: BLE001
                last = exc
        raise RuntimeError("download failed after three attempts") from last

    async def _download_once(
        self, task: DownloadTask, progress: ProgressCallback | None = None
    ) -> DownloadResult:
        if task.mode and "archive" in task.mode:
            temp = self.root / f".gv-{task.gid}"
            if (temp / ".archive_fallback").exists():
                object.__setattr__(task, "archive_fallback", True)
                logger.info(
                    "archive fallback marker found; continuing page-by-page",
                    extra=log_extra(gid=task.gid),
                )
                return await self._download_pages(task, progress)
            try:
                return await self._download_archive_once(task, progress)
            except ArchiveNotRetryableError:
                settings = getattr(self.client, "settings", None)
                if not getattr(settings, "archive_fallback_pages", True):
                    raise
                logger.info(
                    "archive download unavailable; falling back to page-by-page",
                    extra=log_extra(gid=task.gid),
                )
                temp = self.root / f".gv-{task.gid}"
                temp.mkdir(parents=True, exist_ok=True)
                (temp / ".archive_fallback").touch()
                object.__setattr__(task, "archive_fallback", True)
                return await self._download_pages(task, progress)
        return await self._download_pages(task, progress)

    async def _download_pages(
        self, task: DownloadTask, progress: ProgressCallback | None = None
    ) -> DownloadResult:
        gallery = await self.client.fetch_gallery(
            task.gid,
            task.token,
            max_pages=task.max_pages,
            resolve_urls=False,
        )
        raise_if_replaced(task, gallery)
        pages = list(gallery.pages)
        if task.max_pages is not None and task.max_pages > 0:
            pages = pages[: task.max_pages]
        if progress is not None:
            await progress(0, len(pages))
        settings = getattr(self.client, "settings", None)
        quality = (
            task.quality
            or getattr(settings, "download_quality", None)
            or "resample"
        ).lower()
        self.root.mkdir(parents=True, exist_ok=True)
        existing = _find_existing_dirname(self.root, gallery.gid)
        if existing is not None:
            target = self.root / existing
        else:
            target = self.root / gallery_dirname(
                gallery.gid,
                gallery.title_jpn,
                gallery.title,
                mode=getattr(settings, "download_title", None) or "japanese",
            )
        temp = self.root / f".gv-{task.gid}"
        temp.mkdir(parents=True, exist_ok=True)
        showkey = ShowkeyState()
        worker_semaphore = asyncio.Semaphore(self.page_concurrency)
        downloaded: set[int] = set()
        first_error: Exception | None = None
        stop_error: Exception | None = None
        first_error_lock = asyncio.Lock()
        done_count = 0
        done_lock = asyncio.Lock()

        async def _report_progress() -> None:
            nonlocal done_count
            async with done_lock:
                done_count += 1
            if progress is not None:
                await progress(done_count, len(pages))

        from ..app.state import app_state as _app_state
        from ..config import get_settings as _get_settings

        def _paused() -> bool:
            _s = _app_state.settings or _get_settings()
            return bool(getattr(_s, "global_paused", False))

        def _cancelled() -> bool:
            tm = _app_state.task_manager
            return bool(task.id is not None and tm and tm.is_cancelled(task.id))

        pause_gate = asyncio.Event()
        pause_gate.set()

        async def _pause_watch() -> None:
            while True:
                try:
                    paused = _paused()
                except Exception:  # noqa: BLE001
                    paused = False
                if paused:
                    pause_gate.clear()
                else:
                    pause_gate.set()
                await asyncio.sleep(1)

        if _paused():
            pause_gate.clear()

        supports_skip_hath = _accepts_skip_hath(self.client)

        def _refuse() -> None:
            eh_cooldown.raise_if_blocked(eh_cooldown.QUOTA)
            if stop_error is not None:
                raise stop_error

        eh_cooldown.guard.set(_refuse)

        async def _download_page(index: int, page: GalleryPageData) -> None:
            nonlocal first_error

            existing = _existing_page_file(temp, index, quality)
            if existing is None:
                existing = _existing_page_file(target, index, quality)
                if existing is not None:
                    shutil.copy2(existing, temp / existing.name)
            if existing is not None:
                downloaded.add(index)
                await self._record_bytes(gallery.gid, 0, 1)
                await _report_progress()
                return
            for bad in temp.glob(f"{index + 1:08d}.*"):
                try:
                    bad.unlink(missing_ok=True)
                except OSError:
                    pass
            while True:
                if _cancelled():
                    raise DownloadCancelledError("download was cancelled")
                if _paused():
                    await pause_gate.wait()
                    continue
                await worker_semaphore.acquire()
                try:
                    if _cancelled():
                        raise DownloadCancelledError("download was cancelled")
                    if _paused():
                        continue
                    if stop_error is not None:
                        return
                    last_error: Exception | None = None
                    current: GalleryPageData = page
                    for attempt in range(_PAGE_ATTEMPTS):
                        if stop_error is not None:
                            return
                        try:
                            if supports_skip_hath:
                                current = await self.client.resolve_page(
                                    gallery.gid,
                                    current,
                                    showkey,
                                    skip_hath=(attempt > 0),
                                )
                            else:
                                current = await self.client.resolve_page(
                                    gallery.gid, current, showkey
                                )
                            if stop_error is not None:
                                return
                            url = self._resolve_image_url(current, quality)
                            content_type = ""
                            fetch_with_type = getattr(
                                self.client, "download_image_with_metadata", None
                            )
                            if fetch_with_type is not None:
                                data, content_type = await fetch_with_type(url)
                            else:
                                data = await self.client.download_image(url)
                            problem = await asyncio.to_thread(_image_problem, data)
                            if problem:
                                raise ValueError(f"{problem} (url={url})")
                            extension = {
                                "image/jpeg": ".jpg",
                                "image/png": ".png",
                                "image/gif": ".gif",
                                "image/webp": ".webp",
                                "image/avif": ".avif",
                            }.get(
                                content_type.split(";", 1)[0].lower(),
                                Path(url).suffix.lower(),
                            )
                            if extension not in {
                                ".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif",
                            }:
                                extension = ".jpg"
                            _write_page_atomic(
                                temp / f"{index + 1:08d}{extension}", data
                            )
                            downloaded.add(index)
                            pages[index] = current
                            gallery.pages[index] = current
                            storage_tracker.record_download_delta(len(data))
                            await self._record_bytes(gallery.gid, len(data), 1)
                            last_error = None
                            break
                        except (DownloadCancelledError, *_STOP_ERRORS):
                            raise
                        except EhImageSlowError as exc:
                            err_msg = str(exc).lower()
                            if "509" in err_msg or "rate limited" in err_msg:
                                raise
                            last_error = exc
                            if attempt < _PAGE_ATTEMPTS - 1:
                                await asyncio.sleep(1.5 * (attempt + 1))
                        except Exception as exc:  # noqa: BLE001
                            last_error = exc
                            if attempt < _PAGE_ATTEMPTS - 1:
                                await asyncio.sleep(1.5 * (attempt + 1))
                    if last_error is not None:
                        raise last_error
                    break
                finally:
                    worker_semaphore.release()
            await _report_progress()

        async def _worker(pair: tuple[int, object]) -> None:
            nonlocal first_error, stop_error
            index, page = pair
            try:
                await _download_page(index, page)
            except DownloadCancelledError:
                raise
            except _STOP_ERRORS as exc:
                stop_error = first_error = exc
            except Exception as exc:  # noqa: BLE001
                async with first_error_lock:
                    if first_error is None:
                        first_error = exc
                logger.warning(
                    "page download failed",
                    extra=log_extra(gid=gallery.gid, page=index, error=type(exc).__name__),
                )

        pause_watch_task = asyncio.create_task(_pause_watch())
        page_tasks = [
            asyncio.create_task(_worker((index, page)))
            for index, page in enumerate(pages)
        ]
        try:
            await asyncio.gather(*page_tasks)
        except BaseException:
            for page_task in page_tasks:
                page_task.cancel()
            await asyncio.gather(*page_tasks, return_exceptions=True)
            raise
        finally:
            pause_watch_task.cancel()
            await asyncio.gather(pause_watch_task, return_exceptions=True)
        if first_error is not None:
            raise first_error
        missing = [index for index in range(len(pages)) if index not in downloaded]
        if missing:
            (temp / ".download-manifest.json").write_text(
                json.dumps({"gid": gallery.gid, "missing": missing}), encoding="utf-8"
            )
        self._write_metadata(temp, gallery, pages, quality)
        manifest = temp / ".download-manifest.json"
        if manifest.exists():
            manifest.unlink()
        return await self._finalize_target(task, temp, gallery, pages, quality)

    def _write_metadata(
        self,
        temp: Path,
        gallery: GalleryData,
        pages: list[GalleryPageData],
        quality: str | None = None,
    ) -> None:
        page_count = len(pages)
        preview_per_page = 20
        preview_pages = max(1, (page_count + preview_per_page - 1) // preview_per_page)
        lines = [
            "VERSION2",
            "00000000",
            str(gallery.gid),
            gallery.token,
            "1",
            str(preview_pages),
            str(preview_per_page),
            str(page_count),
        ]
        lines.extend(f"{i} {page.token}" for i, page in enumerate(pages) if page.token)
        (temp / ".ehviewer").write_text("\n".join(lines) + "\n", encoding="utf-8")
        p_tokens = [page.token or "" for page in pages]
        write_galleryvault_json(
            temp,
            gid=gallery.gid,
            token=gallery.token,
            title=gallery.title,
            title_jpn=gallery.title_jpn,
            category=gallery.category,
            quality=quality,
            tags=gallery.tags,
            p_tokens=p_tokens,
            file_count=page_count,
            file_size=getattr(gallery, "file_size", None),
        )

    async def _finalize_target(
        self,
        task: DownloadTask,
        temp: Path,
        gallery: GalleryData,
        pages: list[GalleryPageData],
        quality: str | None = None,
    ) -> DownloadResult:
        settings = getattr(self.client, "settings", None)
        existing = _find_existing_dirname(self.root, gallery.gid)
        if existing is not None:
            target = self.root / existing
        else:
            target = self.root / gallery_dirname(
                gallery.gid,
                gallery.title_jpn,
                gallery.title,
                mode=getattr(settings, "download_title", None) or "japanese",
            )
        new_files = tuple(
            item.name
            for item in temp.iterdir()
            if item.is_file()
            and not item.name.startswith(".")
            and item.suffix.casefold() in _ARCHIVE_IMAGE_SUFFIXES
        ) if temp.is_dir() else ()
        if target.exists():
            await asyncio.to_thread(shutil.copytree, temp, target, dirs_exist_ok=True)
            await asyncio.to_thread(_set_aside_damaged, target, new_files)
            await asyncio.to_thread(shutil.rmtree, temp)
        else:
            await asyncio.to_thread(shutil.move, str(temp), str(target))
        return DownloadResult(
            gallery.gid,
            target,
            len(pages),
            gallery.category,
            gallery.title,
            gallery.title_jpn,
            gallery.token,
            tuple(
                (tag.get("namespace", "misc"), tag.get("name", ""))
                for tag in gallery.tags
                if tag.get("name")
            ),
            quality,
            new_files,
        )

    async def _download_archive_once(
        self, task: DownloadTask, progress: ProgressCallback | None = None
    ) -> DownloadResult:
        gallery = await self.client.fetch_gallery(
            task.gid, task.token, resolve_urls=False
        )
        raise_if_replaced(task, gallery)
        pages = list(gallery.pages)
        if progress is not None:
            await progress(0, len(pages))
        settings = getattr(self.client, "settings", None)
        quality = (
            task.quality
            or getattr(settings, "download_quality", None)
            or "resample"
        ).lower()
        if quality not in {"original", "resample"}:
            quality = "resample"
        temp = self.root / f".gv-{task.gid}"
        temp.mkdir(parents=True, exist_ok=True)
        state_file = temp / ".archive.json"
        state: dict[str, object] = {}
        if state_file.exists():
            try:
                loaded = json.loads(state_file.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    state = loaded
            except (OSError, json.JSONDecodeError):
                state = {}
        tier = "original" if quality == "original" else "resample"

        def _discard_link() -> None:
            if getattr(settings, "archive_fallback_pages", True):
                state_file.unlink(missing_ok=True)

        zip_url = state.get("zip_url")
        if zip_url and state.get("quality") != tier:
            logger.warning(
                "archive quality changed; discarding cached zip url",
                extra=log_extra(
                    gid=task.gid,
                    cached_quality=state.get("quality"),
                    quality=tier,
                ),
            )
            state = {}
            zip_url = None
            state_file.unlink(missing_ok=True)
            (temp / "archive.zip").unlink(missing_ok=True)
        if not zip_url:
            info = await self.client.fetch_archive_info(task.gid, task.token)
            cost = getattr(info, "original_cost", None) if tier == "original" else getattr(
                info, "resample_cost", None
            )
            funds = getattr(info, "funds", None)
            if funds is None and hasattr(self.client, "fetch_gp_balance"):
                funds = await self.client.fetch_gp_balance()
            eh_cooldown.raise_if_blocked(eh_cooldown.BANNED, eh_cooldown.QUOTA)
            if cost is not None and cost > 0 and funds is not None and funds < cost:
                raise ArchiveNotRetryableError(
                    f"insufficient GP for archive download ({cost} GP needed, {funds} GP available)"
                )
            url = getattr(info, "original_url", None) if tier == "original" else getattr(
                info, "resample_url", None
            )
            if not url:
                raise ArchiveNotRetryableError("ExHentai archive is unavailable for this gallery")
            if cost is None:
                raise ArchiveNotRetryableError("ExHentai archive download cost could not be determined")
            dltype = "org" if tier == "original" else "res"
            zip_url = await self.client.request_archive(url, dltype)
            state = {"quality": tier, "zip_url": zip_url}
            state_file.write_text(json.dumps(state), encoding="utf-8")
        zip_path = temp / "archive.zip"
        page_count = max(1, len(pages))
        _last_bytes = 0
        _last_done = 0

        async def _zip_progress(downloaded: int, total: int | None) -> None:
            nonlocal _last_bytes, _last_done
            current = int(downloaded / total * page_count) if total else 0
            byte_delta = max(0, downloaded - _last_bytes)
            done_delta = max(0, current - _last_done)
            _last_bytes, _last_done = downloaded, current
            await self._record_bytes(task.gid, byte_delta, done_delta)
            if progress is not None:
                await progress(min(current, page_count), len(pages))

        try:
            await self.client.download_archive(str(zip_url), zip_path, cb=_zip_progress)
        except ArchiveExpiredError as exc:
            zip_path.unlink(missing_ok=True)
            state_file.unlink(missing_ok=True)
            raise ArchiveNotRetryableError(str(exc)) from exc
        if progress is not None:
            await progress(len(pages), len(pages))
        unzip_dir = temp / "_unzip"
        if unzip_dir.exists():
            await asyncio.to_thread(shutil.rmtree, unzip_dir, True)
        try:
            await asyncio.to_thread(self._extract_zip, zip_path, unzip_dir)
        except Exception:
            zip_path.unlink(missing_ok=True)
            _discard_link()
            if unzip_dir.exists():
                await asyncio.to_thread(shutil.rmtree, unzip_dir, True)
            raise
        images = sorted(
            (
                item
                for item in unzip_dir.rglob("*")
                if item.is_file() and item.suffix.casefold() in _ARCHIVE_IMAGE_SUFFIXES
            ),
            key=lambda item: natural_key(str(item.relative_to(unzip_dir))),
        )
        if not images:
            zip_path.unlink(missing_ok=True)
            _discard_link()
            await asyncio.to_thread(shutil.rmtree, unzip_dir, True)
            raise ArchiveNotRetryableError("archive contained no images")
        bad = await asyncio.to_thread(_unusable_members, images)
        if bad:
            zip_path.unlink(missing_ok=True)
            await asyncio.to_thread(shutil.rmtree, unzip_dir, True)
            numbers = _page_ranges([index + 1 for index in bad])
            logger.warning(
                "archive has unusable pages",
                extra=log_extra(
                    gid=task.gid, count=len(bad), pages=numbers, reason=next(iter(bad.values()))
                ),
            )
            message = f"归档有 {len(bad)} 个坏页，未入库：第 {numbers} 页"
            if len(images) != len(pages):
                message += f"（归档 {len(images)} 页，画廊 {len(pages)} 页）"
            raise ArchiveBadPagesError(message)
        if len(images) != len(pages):
            zip_path.unlink(missing_ok=True)
            _discard_link()
            await asyncio.to_thread(shutil.rmtree, unzip_dir, True)
            raise ArchiveNotRetryableError(
                f"archive image count {len(images)} != gallery page count {len(pages)}"
            )
        logger.info("archive pages checked", extra=log_extra(gid=task.gid, count=len(images)))
        for index, image in enumerate(images):
            extension = image.suffix.casefold() or ".jpg"
            image.rename(temp / f"{index + 1:08d}{extension}")
        zip_path.unlink(missing_ok=True)
        await asyncio.to_thread(shutil.rmtree, unzip_dir, True)
        state_file.unlink(missing_ok=True)
        self._write_metadata(temp, gallery, pages, quality)
        return await self._finalize_target(task, temp, gallery, pages, quality)

    @staticmethod
    def _extract_zip(zip_path: Path, dest: Path) -> None:
        import shutil
        import zipfile
        import zlib

        from ..scanners.archive import _is_symlink, _is_unsafe_path

        dest.mkdir(parents=True, exist_ok=True)
        dest_resolved = dest.resolve()
        with zipfile.ZipFile(zip_path) as archive:
            for member in archive.infolist():
                if _is_unsafe_path(member.filename):
                    raise ArchiveNotRetryableError(
                        f"archive member escapes extraction dir: {member.filename}"
                    )
                if _is_symlink(member):
                    raise ArchiveNotRetryableError(
                        f"archive member is a symlink: {member.filename}"
                    )
                normalized = member.filename.replace("\\", "/")
                target = (dest / normalized).resolve()
                if not target.is_relative_to(dest_resolved):
                    raise ArchiveNotRetryableError(
                        f"archive member escapes extraction dir: {member.filename}"
                    )
                if member.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        with archive.open(member, "r") as src, open(target, "wb") as dst:
                            shutil.copyfileobj(src, dst)
                    except (zipfile.BadZipFile, zlib.error, EOFError):
                        target.write_bytes(b"")

    @staticmethod
    def _resolve_image_url(page, quality: str) -> str:
        if (
            quality == "original"
            and page.origin_url
            and page.skip_hath_key
        ):
            sep = "&" if "?" in page.origin_url else "?"
            return f"{page.origin_url}{sep}nl={page.skip_hath_key}"
        return page.image_url or page.url
