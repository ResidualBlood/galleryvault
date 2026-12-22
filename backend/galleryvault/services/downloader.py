"""Concurrent, atomic Ehviewer directory downloader."""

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
# ``.archive_fallback`` content when only the unusable archive pages are fetched.
_PARTIAL_ARCHIVE = "partial"

# Number of in-page attempts for a single image. NOTE: AGENTS.md documents
# "页内重试 3 次" (3 in-page retries) but the shipped behaviour has always been
# 5 rounds; the count is intentionally kept as-is and the documentation should
# be updated to match (see P2-7 in the download-worker review).
_PAGE_ATTEMPTS = 5

# Errors every remaining page would hit too: stop asking the site.
_STOP_ERRORS = (EhBannedError, EhGpRequiredError, EhQuotaExceededError)

# Live speed/ETA stats are module-level (keyed by gid) instead of per-instance:
# ``create_services``/settings reload builds a new ``Downloader`` while old
# in-flight downloads keep using the previous instance, and the downloads API
# reads stats from ``app_state.downloader``. A per-instance counter made the
# speed/ETA of those transfers disappear (report 01 P3-5).
_SPEED_STATS: dict[int, dict[str, object]] = {}
_SPEED_STATS_LOCK: asyncio.Lock | None = None
_SPEED_STATS_LOOP: asyncio.AbstractEventLoop | None = None


def _get_speed_stats_lock() -> asyncio.Lock:
    """Return a lock bound to the current loop (never created at import time)."""
    global _SPEED_STATS_LOCK, _SPEED_STATS_LOOP
    loop = asyncio.get_running_loop()
    if _SPEED_STATS_LOCK is None or _SPEED_STATS_LOOP is not loop:
        _SPEED_STATS_LOCK = asyncio.Lock()
        _SPEED_STATS_LOOP = loop
    return _SPEED_STATS_LOCK


def _accepts_skip_hath(client: object) -> bool:
    """Return whether ``client.resolve_page`` supports the ``skip_hath`` keyword.

    The previous code probed support by calling with the keyword and catching
    ``TypeError`` (report 02 P3-5): a genuine TypeError inside ``resolve_page``
    silently triggered a second, redundant resolve request. Inspecting the
    signature once per download avoids both problems.
    """
    try:
        params = inspect.signature(client.resolve_page).parameters  # type: ignore[attr-defined]
    except (AttributeError, TypeError, ValueError):
        return False
    if "skip_hath" in params:
        return True
    return any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


class _ConcurrencyLimiter:
    """In-flight limit for ``Downloader.execute`` that can follow runtime changes.

    ``asyncio.Semaphore`` fixes its counter at construction, so raising
    ``download_concurrency`` spawned extra workers that claimed a row and then
    blocked on the old limit (report 01 P3-5). This limiter is also free of any
    asyncio primitive at instantiation time, avoiding loop-binding surprises in
    multi-loop tests (report 01 P3-10).
    """

    def __init__(self, limit: int) -> None:
        self._limit = max(1, int(limit))
        self._in_use = 0

    @property
    def limit(self) -> int:
        return self._limit

    def set_limit(self, limit: int) -> None:
        self._limit = max(1, int(limit))

    async def __aenter__(self) -> None:
        # No await between the check and the increment, so this is atomic on
        # the single-threaded event loop. Waiting is cooperative (50 ms) and
        # only affects callers above the current limit.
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


def follow_download_updates(mode: str | None) -> bool:
    """Page-by-page / archive / favorites follow replacement chains; not 'this copy'."""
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
    """Truncate ``value`` to at most ``limit`` UTF-8 bytes (filename limit).

    Drops a trailing partial multibyte character so the result is always a
    valid, decodable string (CJK titles can otherwise exceed the filesystem
    filename limit).
    """
    data = value.encode("utf-8")
    if len(data) <= limit:
        return value
    return data[:limit].decode("utf-8", "ignore")


def gallery_dirname(
    gid: int, title_jpn: str | None, title: str | None, mode: str = "japanese"
) -> str:
    """Ehviewer-style download folder: ``<gid>-<title>``.

    ``mode`` follows the download-title setting: ``japanese`` picks the
    Japanese title first (the default, matching Ehviewer's ``getSuitableTitle``
    default), ``english`` the romaji/English title first. The whole name is
    byte-truncated to 255 UTF-8 bytes so long CJK titles cannot overflow the
    filesystem filename limit.
    """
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
    """Return the existing download dir for ``gid`` (longest ``<gid>-`` name), or None.

    Mirrors Ehviewer_CN_SXJ's ``findDownloadDirname``: reusing the on-disk
    folder keeps one directory per gid even when the title setting changes,
    instead of orphaning or deleting the previous one.
    """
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
    """Validate 20-byte window for image magic (RIFF / JPEG / PNG / GIF) without zero padding."""
    if not data or len(data) < 20:
        return False
    window = data[:20]
    if window == b"\x00" * 20:
        return False
    return window.startswith(IMAGE_MAGIC_PREFIXES)


def _has_jpeg_end(data: bytes) -> bool:
    """Whether the end-of-image marker closes the file, ignoring zero padding."""
    return b"\xff\xd9" in data[-1024:] or b"\xff\xd9" in data.rstrip(b"\x00")[-1024:]


def partial_archive_pages(temp: Path) -> int:
    """Gallery size if only unusable archive pages remain to be fetched, else 0."""
    try:
        kind, count = (temp / ".archive_fallback").read_text(encoding="utf-8").split()
    except (OSError, ValueError):
        return 0
    return int(count) if kind == _PARTIAL_ARCHIVE and count.isdigit() else 0


def _set_aside_damaged(target: Path, fresh: tuple[str, ...]) -> None:
    """Rename damaged old files that would shadow a freshly downloaded page.

    Ingest keeps one file per page number and prefers the original formats, so
    a damaged ``.jpg`` would otherwise win over the new ``.webp``.
    """
    stems = {Path(name).stem for name in fresh}
    for old in target.iterdir():
        if (
            old.suffix.casefold() in _ARCHIVE_IMAGE_SUFFIXES
            and old.stem in stems
            and old.name not in fresh
            and old.is_file()
            and _image_problem(old.read_bytes(), decode_small=True)
        ):
            aside = old.with_name(f"{old.name}.damaged")
            number = 1
            while os.path.lexists(aside):
                number += 1
                aside = old.with_name(f"{old.name}.damaged{number}")
            old.replace(aside)


def _is_avif(data: bytes) -> bool:
    """Whether the ``ftyp`` box names AVIF as its major or a compatible brand."""
    if data[4:8] != b"ftyp":
        return False
    end = min(int.from_bytes(data[:4], "big"), len(data))
    brands = {data[8:12], *(data[i : i + 4] for i in range(16, end, 4))}
    return not brands.isdisjoint((b"avif", b"avis"))


def _png_rows_complete(data: bytes) -> bool:
    """Whether the ``IDAT`` stream holds every row the header promises.

    Pillow accepts a stream that ends early, and refuses to open very large
    images at all.
    """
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
        while position + 8 <= len(data):
            length, kind = struct.unpack(">I4s", data[position : position + 8])
            if kind == b"IDAT":
                chunk = data[position + 8 : position + 8 + length]
                # Bounded output: a huge image must not be held in memory.
                while output := inflater.decompress(chunk, 1 << 20):
                    missing -= len(output)
                    if missing < -(1 << 20):
                        return False  # far more data than the image holds
                    chunk = inflater.unconsumed_tail
            position += 12 + length
    except (struct.error, KeyError, zlib.error):
        return False
    return missing <= 0 and inflater.eof  # eof: the checksum arrived and matched


def _image_problem(data: bytes, *, decode_small: bool = False) -> str | None:
    """Why ``data`` cannot be stored as a page image, or ``None`` if it can.

    Payloads of 512 bytes or less only get the magic check unless
    ``decode_small`` is set.
    """
    if not data:
        return "image response is invalid: 0 bytes received"
    avif = _is_avif(data)
    if data[:20].lstrip().lower().startswith((b"<html", b"<!doctype")):
        return "image response is invalid: html response detected"
    if not avif and not _is_valid_image_magic(data):
        return f"image response is invalid: unrecognized magic prefix {data[:16].hex()}"
    large = len(data) > 512
    if large:
        if data[:2] == b"\xff\xd8" and not _has_jpeg_end(data):
            return "image integrity check failed: JPEG file is truncated (missing EOI)"
        if data.startswith(b"GIF"):
            if not data.rstrip(b"\x00").endswith(b";"):
                return "image integrity check failed: GIF file is truncated (missing trailer)"
        elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
            expected_len = struct.unpack("<I", data[4:8])[0] + 8
            if len(data) < expected_len:
                return "image integrity check failed: WebP file is truncated (payload size mismatch)"
    # A small PNG with a real header is checked too; magic-only stubs are not.
    if large or decode_small or avif or data[12:16] == b"IHDR":
        if data.startswith(b"\x89PNG") and not _png_rows_complete(data):
            return "image integrity check failed: PNG pixel data is truncated"
        try:
            with truncated_images.strict():
                with PILImage.open(io.BytesIO(data)) as image:
                    image.verify()
                # verify() does not read the bitstream of JPEG or WebP.
                with PILImage.open(io.BytesIO(data)) as image:
                    image.load()
        except PILImage.DecompressionBombError as exc:
            # Too large to decode. Only a PNG has had its pixels counted above.
            if not data.startswith(b"\x89PNG"):
                return f"image integrity check failed: {exc}"
        except Exception as exc:  # noqa: BLE001 - any decode error means unusable
            return f"image integrity check failed: {exc}"
    return None


def _unusable_members(images: list[Path]) -> dict[int, str]:
    """Extracted archive members that must not be ingested, by page index."""
    bad: dict[int, str] = {}
    for index, image in enumerate(images):
        problem = _image_problem(image.read_bytes(), decode_small=True)
        if problem:
            bad[index] = problem
    return bad


def _verify_image_file(path: Path) -> bool:
    """Return ``True`` when ``path`` looks like a complete, usable image.

    Resume used to accept any file with a valid magic prefix, so a truncated
    download (e.g. a 603-byte JPEG) was counted as done forever.  Large files
    are checked structurally (JPEG EOI / GIF trailer / WebP payload length) and
    then decoded with Pillow's ``verify()``.  Tiny legacy placeholders and
    formats Pillow cannot identify fall back to the magic + size > 0 check.
    """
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
            try:
                if b"\xff\xd9" not in tail and not _has_jpeg_end(path.read_bytes()):
                    return False
            except OSError:
                return False
        elif head.startswith(b"GIF"):
            try:
                if not tail.rstrip(b"\x00").endswith(b";") and not (
                    path.read_bytes().rstrip(b"\x00").endswith(b";")
                ):
                    return False
            except OSError:
                return False
        elif head.startswith(b"RIFF") and head[8:12] == b"WEBP":
            expected_len = struct.unpack("<I", head[4:8])[0] + 8
            if size < expected_len:
                return False

    try:
        with truncated_images.strict(), PILImage.open(path) as image:
            width, height = image.size
            if width <= 0 or height <= 0:
                return False
            image.verify()
        return True
    except PILImage.DecompressionBombError:
        return head.startswith(b"\x89PNG") and _png_rows_complete(path.read_bytes())
    except PILImage.UnidentifiedImageError:
        pass
    except OSError:
        # Tiny fixtures/placeholders may not decode; the download path only
        # performs deep integrity checks for payloads larger than 512 bytes.
        if size > 512:
            return False
    except Exception:  # noqa: BLE001 - any decode error means unusable
        return False
    return _is_valid_image_magic(head)


def _order_pages(pages: list[GalleryPageData]) -> None:
    """Put the listing in page-number order, because pages are saved by position."""
    links = [re.search(r"/s/[^/]+/\d+-(\d+)", page.url) for page in pages]
    if not all(links):
        return
    numbered = sorted(
        ((int(link[1]), page) for link, page in zip(links, pages, strict=True)),
        key=lambda pair: pair[0],
    )
    if [number for number, _ in numbered] != list(range(1, len(pages) + 1)):
        raise ValueError("gallery listing is inconsistent: page links do not number 1 to N")
    pages[:] = [page for _, page in numbered]


def _write_page_atomic(dest: Path, data: bytes) -> None:
    """Write ``data`` to ``dest`` through a unique ``.partial`` file.

    The payload is written and fsynced to a sibling temp file, then moved into
    place with :func:`os.replace`, so a crash or write error never leaves a
    truncated page under the final name.
    """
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
    """Return the already-downloaded page file for ``index`` (0-based) if present."""
    try:
        # Sorted so a page present as both ``.jpg`` and ``.webp`` always resumes
        # with the same file instead of depending on directory order.
        matches = sorted(directory.glob(f"{index + 1:08d}.*"))
    except OSError:
        return None
    is_original = (quality or "").lower() == "original"
    stem = f"{index + 1:08d}"
    for candidate in matches:
        # Only final page names (``00000001.jpg``); temp files from
        # ``_write_page_atomic`` (``00000001.jpg.<rand>.partial``) are never pages.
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
        """Compute download speed (bytes/s) and ETA (seconds) for ``gid``."""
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
        """Follow a runtime ``download_concurrency`` change without a rebuild."""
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
        # Every request of a download spends quota, also one queued before it ran out.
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
        """Wait until no download for ``gid`` is writing to its temp dir.

        Returns True when idle, False on timeout. Callers that want to remove
        ``.gv-<gid>`` must use this so cleanup never races an in-flight page
        writer (cancellation is cooperative and only observed at await points).
        """
        deadline = asyncio.get_running_loop().time() + max(0.0, timeout)
        while int(gid) in self._gids:
            if asyncio.get_running_loop().time() >= deadline:
                return False
            await asyncio.sleep(0.1)
        return True

    async def _execute_with_retries(
        self, task: DownloadTask, progress: ProgressCallback | None = None
    ) -> DownloadResult:
        # Retry ownership belongs to the persistent DownloadManager. A call to
        # execute is exactly one attempt, otherwise attempt rows lie after a restart.
        if task.id is not None:
            return await self._download_once(task, progress)
        # Direct, non-persistent callers retain the small convenience API. The
        # application worker always supplies a persistent task id above.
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
            settings = getattr(self.client, "settings", None)
            page_fallback = getattr(settings, "archive_fallback_pages", True)
            unfinished = partial_archive_pages(temp)
            if unfinished and not page_fallback:
                numbers = ", ".join(
                    str(number)
                    for number in range(1, unfinished + 1)
                    if not any(temp.glob(f"{number:08d}.*"))
                )
                raise ArchiveNotRetryableError(
                    f"archive has unusable pages: {numbers}; page fallback is disabled "
                    "and the archive is not requested again"
                )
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
                # The archive channel cannot serve this gallery (no such tier,
                # insufficient GP, corrupt zip). When enabled, fall back to the
                # page-by-page channel, which costs no GP and lets H@H carry the
                # traffic, instead of failing the whole download.
                if not page_fallback:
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
        # Pass max_pages through to fetch_gallery so a sample download only
        # resolves the pages it actually needs (otherwise every page's URL is
        # fetched from ExHentai via showpage before the list is truncated).
        temp = self.root / f".gv-{task.gid}"
        archive_pages = partial_archive_pages(temp)
        partial_archive = archive_pages > 0
        # An archive always holds the whole gallery, so completing one does too.
        max_pages = None if partial_archive else task.max_pages
        gallery = await self.client.fetch_gallery(
            task.gid,
            task.token,
            max_pages=max_pages,
            resolve_urls=False,
        )
        raise_if_replaced(task, gallery)
        _order_pages(gallery.pages)
        pages = list(gallery.pages)
        if max_pages is not None and max_pages > 0:
            pages = pages[:max_pages]
        if partial_archive and len(pages) != archive_pages:
            raise ValueError(f"gallery listing is incomplete: {len(pages)} of {archive_pages} pages")
        if progress is not None:
            await progress(0, len(pages))
        settings = getattr(self.client, "settings", None)
        quality = (
            task.quality
            or getattr(settings, "download_quality", None)
            or "resample"
        ).lower()
        self.root.mkdir(parents=True, exist_ok=True)
        # Reuse an existing `<gid>-` directory so re-downloads and download-title
        # changes never orphan (or worse, delete) the previous folder — keeping
        # one on-disk directory per gid like Ehviewer does.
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
        temp.mkdir(parents=True, exist_ok=True)
        if partial_archive:
            # A restart may have left these; they must not enter the gallery.
            (temp / "archive.zip").unlink(missing_ok=True)
            (temp / ".archive.json").unlink(missing_ok=True)
            await asyncio.to_thread(shutil.rmtree, temp / "_unzip", True)
        # A shared showkey holder: resolve_page seeds/refreshes it from the
        # first viewer HTML and the lightweight showpage API reuses it, so a
        # gallery does not re-fetch its gallery metadata between pages.
        showkey = ShowkeyState()
        # Download pages concurrently (like Ehviewer / SXJ) so long galleries
        # finish faster, bounded so ExHentai is not hammered.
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

        # One shared pause gate: while a global pause is active the page tasks
        # block on the event instead of each waking up every second to poll the
        # setting (report 01 P3-11). A single watcher keeps it in sync.
        pause_gate = asyncio.Event()
        pause_gate.set()

        async def _pause_watch() -> None:
            while True:
                try:
                    paused = _paused()
                except Exception:  # noqa: BLE001 - never strand waiting page tasks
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

        # Page tasks inherit this, including the fallbacks inside resolve_page.
        eh_cooldown.guard.set(_refuse)

        async def _download_page(index: int, page: GalleryPageData) -> None:
            nonlocal first_error

            # Resume support (Ehviewer / SXJ style): pages already on disk in the
            # temp dir OR the final target dir are skipped, so a retry only
            # fetches the pages that failed or were never written.
            # After a partly bad archive, temp holds only checked pages (original
            # members may be webp), and the old folder may hold the bad ones.
            existing = _existing_page_file(temp, index, None if partial_archive else quality)
            if existing is None and not partial_archive:
                existing = _existing_page_file(target, index, quality)
                if existing is not None:
                    # Keep the page for the final atomic merge: copy the
                    # already-downloaded file into the temp dir.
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
                    # Lazy URL resolution + self-healing retries (mirrors
                    # Ehviewer_CN_SXJ's 5-round downloadImage loop): every round
                    # resolves a FRESH keystamp URL right before downloading, so a
                    # 403 from an expired keystamp is healed by re-resolving the
                    # page instead of sinking the whole task into exponential
                    # backoff.  A persistent failure still escalates to the
                    # task-level retry so the gallery stays complete.
                    for attempt in range(_PAGE_ATTEMPTS):
                        # Another page may have hit a ban or limit during the backoff.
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
                            # The task may have stopped while this one resolved.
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
                            # A replacement for a bad archive page meets the same bar.
                            problem = await asyncio.to_thread(
                                _image_problem, data, decode_small=partial_archive
                            )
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
                                # A 509 placeholder means account or IP quota is exhausted.
                                # Re-hitting immediately burns slots; surface it so DownloadManager
                                # applies task-level backoff.
                                raise
                            last_error = exc
                            if attempt < _PAGE_ATTEMPTS - 1:
                                await asyncio.sleep(1.5 * (attempt + 1))
                        except Exception as exc:  # noqa: BLE001 - per-page retry
                            # Includes EhClientError from a 403/expired keystamp or
                            # a failed re-resolution: the next round fetches a fresh
                            # URL and tries again.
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
            except Exception as exc:  # noqa: BLE001 - record and keep going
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
            # Cancellation/error must propagate only after every page writer has
            # stopped, otherwise orphan tasks keep writing `.gv-<gid>` while the
            # caller (cancel/delete) removes the directory.
            for page_task in page_tasks:
                page_task.cancel()
            await asyncio.gather(*page_tasks, return_exceptions=True)
            raise
        finally:
            pause_watch_task.cancel()
            await asyncio.gather(pause_watch_task, return_exceptions=True)
        if first_error is not None:
            raise first_error
        # Diagnostic resume manifest: only the pages that are still missing are
        # recorded (the previous code wrote an identical payload in both
        # branches and then always unlinked the file, i.e. dead code — report
        # 01 P3-4).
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
        """Write the Ehviewer ``.ehviewer`` resume manifest and ``.galleryvault.json``.

        Shared by the page-by-page and archive downloaders so both end up with
        identical metadata layouts.
        """
        # Ehviewer VERSION2 reserves line 2 for the eight-digit start page.
        page_count = len(pages)
        # Preview metadata must match how ExHentai lays out the gallery page
        # (20 thumbnails per page) so Ehviewer's pToken lookup computes the
        # right preview page — with a complete pToken map it is never needed,
        # but partial downloads still work.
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
        """Merge the staged temp dir into the final ``<gid>-`` folder and return the result."""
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
            await asyncio.to_thread(_set_aside_damaged, target, new_files)
            # Merge into the existing directory (already-downloaded pages were
            # copied into temp during resume) instead of deleting it, so files
            # a previous run or the user left behind are preserved.
            await asyncio.to_thread(shutil.copytree, temp, target, dirs_exist_ok=True)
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
        """Download a gallery through the ExHentai archive (zip) channel.

        Uses GP instead of H@H traffic for large galleries.  The flow mirrors
        Ehviewer_CN_SXJ's ArchiverDownloader / ArchiverDownloadCompleter:
        read the archive info page, request the zip (charged once), stream the
        zip with Range resume, unzip, rename by page order, then reuse the
        standard metadata + merge pipeline.  ``.gv-{gid}/.archive.json`` keeps
        the requested quality + zip URL so a retry resumes without re-charging.
        """
        gallery = await self.client.fetch_gallery(
            task.gid, task.token, resolve_urls=False
        )
        raise_if_replaced(task, gallery)
        _order_pages(gallery.pages)  # before any GP is spent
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
        # A persisted zip URL means the archive was already requested (GP
        # already spent): a retry resumes the zip without re-checking funds or
        # re-charging.  Only a fresh request needs the info page + funds gate.
        tier = "original" if quality == "original" else "resample"
        # Off, a failed archive keeps its paid link so a retry does not buy again.
        page_fallback = getattr(settings, "archive_fallback_pages", True)
        zip_url = state.get("zip_url")
        if zip_url and state.get("quality") != tier:
            # The user changed download_quality between attempts. Reusing the
            # old URL would write resample pages into a task recorded as
            # ``original`` (and then prune real originals during ingest), so the
            # stale state and partial zip are discarded and the archive is
            # requested again for the requested tier (report 01 P2-8).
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
            # archiver.php no longer exposes the GP balance; fall back to the
            # GP exchange page when the info page did not include it.
            funds = getattr(info, "funds", None)
            if funds is None and hasattr(self.client, "fetch_gp_balance"):
                funds = await self.client.fetch_gp_balance()
            # The balance query swallows errors; a limit it hit must stop here,
            # before the spend and before falling back to page-by-page.
            eh_cooldown.raise_if_blocked(eh_cooldown.BANNED, eh_cooldown.QUOTA)
            if cost and funds is not None and funds < cost:
                raise ArchiveNotRetryableError(
                    f"insufficient GP for archive download ({cost} GP needed, {funds} GP available)"
                )
            url = getattr(info, "original_url", None) if tier == "original" else getattr(
                info, "resample_url", None
            )
            if not url:
                raise ArchiveNotRetryableError("ExHentai archive is unavailable for this gallery")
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
            # Feed the live speed/ETA stats the same way the page-by-page path
            # does (bytes moved + progress done), or the downloads API would
            # have no stats and the UI would show no speed for archive tasks.
            # ``cb`` reports cumulative values; _record_bytes accumulates
            # increments, so only pass the delta since the last callback.
            byte_delta = max(0, downloaded - _last_bytes)
            done_delta = max(0, current - _last_done)
            _last_bytes, _last_done = downloaded, current
            await self._record_bytes(task.gid, byte_delta, done_delta)
            if progress is not None:
                await progress(min(current, page_count), len(pages))

        # A transient network error leaves the partial zip and the persisted zip
        # URL intact, so the next attempt resumes with a Range request instead
        # of re-charging GP.  A corrupt/expired archive is caught later at
        # extraction time, which clears both and re-requests.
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
            if page_fallback:
                state_file.unlink(missing_ok=True)
            if unzip_dir.exists():
                await asyncio.to_thread(shutil.rmtree, unzip_dir, True)
            raise
        images = sorted(
            (
                item
                for item in unzip_dir.rglob("*")
                if item.is_file() and item.suffix.casefold() in _ARCHIVE_IMAGE_SUFFIXES
            ),
            # Natural sort on the relative path so ``2.jpg`` sorts before ``10.jpg``
            # and subdirectories do not collapse duplicate basenames. The previous
            # ``item.name`` order matched only zero-padded names; non-padded
            # archives (e.g. ``2.jpg`` / ``10.jpg``) would be silently reordered.
            key=lambda item: natural_key(str(item.relative_to(unzip_dir))),
        )
        if not images:
            zip_path.unlink(missing_ok=True)
            if page_fallback:
                state_file.unlink(missing_ok=True)
            await asyncio.to_thread(shutil.rmtree, unzip_dir, True)
            raise ArchiveNotRetryableError("archive contained no images")
        if len(images) != len(pages):
            zip_path.unlink(missing_ok=True)
            if page_fallback:
                state_file.unlink(missing_ok=True)
            await asyncio.to_thread(shutil.rmtree, unzip_dir, True)
            raise ArchiveNotRetryableError(
                f"archive image count {len(images)} != gallery page count {len(pages)}"
            )
        bad = await asyncio.to_thread(_unusable_members, images)
        fresh: set[str] = set()
        for index, image in enumerate(images):
            if index in bad:
                continue
            name = f"{index + 1:08d}{image.suffix.casefold() or '.jpg'}"
            image.rename(temp / name)
            fresh.add(name)
        # Leftovers of earlier page attempts were never checked: they must be
        # gone before the marker lets a restart trust what temp holds.
        for stale in temp.glob("[0-9]" * 8 + ".*"):
            if stale.name not in fresh:
                stale.unlink(missing_ok=True)
        # Marked before the zip goes: a restart then fetches pages, not the
        # archive. Also with fallback off, so a retry does not buy it again.
        if bad:
            _write_page_atomic(
                temp / ".archive_fallback", f"{_PARTIAL_ARCHIVE} {len(pages)}".encode()
            )
        zip_path.unlink(missing_ok=True)
        await asyncio.to_thread(shutil.rmtree, unzip_dir, True)
        if bad:
            numbers = ", ".join(str(index + 1) for index in list(bad)[:20])
            logger.warning(
                "archive has unusable pages",
                extra=log_extra(
                    gid=task.gid, count=len(bad), pages=numbers, reason=next(iter(bad.values()))
                ),
            )
            state_file.unlink(missing_ok=True)
            raise ArchiveNotRetryableError(f"archive has {len(bad)} unusable pages: {numbers}")
        # The archive state was consumed; drop it so it does not leak into the
        # final gallery folder (dotfiles are hidden but unnecessary).
        state_file.unlink(missing_ok=True)
        self._write_metadata(temp, gallery, pages, quality)
        return await self._finalize_target(task, temp, gallery, pages, quality)

    @staticmethod
    def _extract_zip(zip_path: Path, dest: Path) -> None:
        """Extract an archive zip into ``dest`` safely without Zip Slip or Symlink escape."""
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
                        # One broken member is one bad page, not a reason to buy the
                        # archive again; the page check rejects the empty file.
                        target.write_bytes(b"")

    @staticmethod
    def _resolve_image_url(page, quality: str) -> str:
        """Pick the final image URL for a page given the configured quality.

        Original quality downloads the full image directly from ExHentai by
        appending the ``nl`` (skip-H@H) key to the ``fullimg`` link, mirroring
        Ehviewer's behaviour. Resample uses the viewer ``<img>`` source.
        """
        if (
            quality == "original"
            and page.origin_url
            and page.skip_hath_key
        ):
            sep = "&" if "?" in page.origin_url else "?"
            return f"{page.origin_url}{sep}nl={page.skip_hath_key}"
        return page.image_url or page.url
