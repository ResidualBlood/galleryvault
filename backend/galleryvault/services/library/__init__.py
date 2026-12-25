import hashlib
import logging
from collections import OrderedDict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ...logging import log_extra
from ...scanners import registry
from ...scanners.base import ExistingGallery, GalleryMeta
from ...scanners.ehviewer import _DIR_NAME as _BARE_DIR_NAME
from ...scanners.ehviewer import IMAGE_EXTENSIONS
from ..duplicate_resolver import (
    DEFAULT_DUPLICATE_POLICY,
    Copy,
    ResolvedGroup,
    resolve_group,
)
from .deletion import FilteredDeleteRefused as FilteredDeleteRefused
from .deletion import run_filtered_delete as run_filtered_delete
from .deps import LibraryDeps as LibraryDeps
from .listing import list_galleries_page as list_galleries_page

logger = logging.getLogger(__name__)

_KNOWN_BAD_FILES: OrderedDict[tuple[str, str], None] = OrderedDict()
_KNOWN_BAD_LIMIT = 1024


def _is_known_bad(path_hash: str, signature: str) -> bool:
    return (path_hash, signature) in _KNOWN_BAD_FILES


def _remember_bad_file(path_hash: str, signature: str) -> None:
    key = (path_hash, signature)
    _KNOWN_BAD_FILES[key] = None
    _KNOWN_BAD_FILES.move_to_end(key)
    while len(_KNOWN_BAD_FILES) > _KNOWN_BAD_LIMIT:
        _KNOWN_BAD_FILES.popitem(last=False)


def _forget_bad_file(path_hash: str) -> None:
    for stale in [key for key in _KNOWN_BAD_FILES if key[0] == path_hash]:
        del _KNOWN_BAD_FILES[stale]


def reset_known_bad_files() -> None:
    _KNOWN_BAD_FILES.clear()


@dataclass
class ScanCounters:
    scanned: int = 0
    skipped: int = 0
    success: int = 0
    errors: int = 0


@dataclass
class InMemoryLibrary:
    galleries: dict[str, GalleryMeta] = field(default_factory=dict)

    def ingest(self, gallery: GalleryMeta) -> bool:
        key = (
            f"gid:{gallery.gid}"
            if gallery.gid is not None
            else f"path:{hashlib.sha256(str(gallery.path.resolve()).encode()).hexdigest()}"
        )
        existing = self.galleries.get(key)
        if existing and existing.storage_signature == gallery.storage_signature:
            return False
        self.galleries[key] = gallery
        return True


def _path_key(path: Path) -> str:
    return hashlib.sha256(str(path.resolve()).encode()).hexdigest()


def _root_priority(roots: list[Path], path: Path) -> int:
    resolved = path.resolve()
    for index, root in enumerate(roots):
        try:
            resolved_root = root.resolve()
        except OSError:
            resolved_root = root
        if resolved.is_relative_to(resolved_root):
            return index
    return len(roots)


def _page_stat_digest(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        entries = sorted(
            (
                entry
                for entry in path.iterdir()
                if entry.is_file() and entry.suffix.casefold() in IMAGE_EXTENSIONS
            ),
            key=lambda entry: entry.name,
        )
    except OSError:
        return ""
    for entry in entries:
        try:
            st = entry.stat()
        except OSError:
            continue
        digest.update(f"{entry.name}\0{st.st_size}\0{st.st_mtime_ns}\0".encode())
    return digest.hexdigest()


def _scan_signature(scanner: Any, path: Path) -> tuple[str, str]:
    base = scanner.fingerprint(path)
    if not path.is_dir():
        return base, base
    pages = _page_stat_digest(path)
    if not pages:
        return base, base
    return base, hashlib.sha256(f"{base}\0{pages}".encode()).hexdigest()


class LibraryService:
    def __init__(
        self,
        roots: Iterable[str | Path],
        store: InMemoryLibrary | None = None,
        batch_size: int = 500,
        existing: dict[str, ExistingGallery] | None = None,
        duplicate_policy: str = DEFAULT_DUPLICATE_POLICY,
    ) -> None:
        self.roots = [Path(root) for root in roots]
        self.store = store or InMemoryLibrary()
        self.batch_size = batch_size
        self.existing = existing or {}
        self.duplicate_policy = duplicate_policy
        self.last_counters = ScanCounters()
        self.last_duplicates: list[ResolvedGroup] = []
        self.seen_path_hashes: set[str] = set()
        self._seen_signatures: set[tuple[str, str]] = set()
        self.incomplete_roots: set[str] = set()

    @property
    def scan_incomplete(self) -> bool:
        return bool(self.incomplete_roots)

    def _root_has_known_rows(self, root: Path) -> bool:
        try:
            resolved_root = root.resolve()
        except OSError:
            resolved_root = root
        for known in self.existing.values():
            path = getattr(known, "path", None)
            if not path:
                continue
            try:
                if Path(path).resolve().is_relative_to(resolved_root):
                    return True
            except (OSError, ValueError):
                continue
        return False

    def candidates(self) -> Iterable[tuple[Path, int]]:
        import os

        archive_exts = {".cbz", ".zip", ".cbr", ".rar", ".7z", ".pdf"}
        self.incomplete_roots = set()
        for priority, root in enumerate(self.roots):
            if not root.exists():
                logger.warning("library root missing", extra=log_extra(root=str(root)))
                self.incomplete_roots.add(str(root))
                continue
            try:
                resolved_root = root.resolve()
            except OSError:
                resolved_root = root
            if registry.for_path(root) is not None:
                yield root, priority
                continue
            found = 0

            def _on_walk_error(exc: OSError, _root: Path = root) -> None:
                self.incomplete_roots.add(str(_root))
                logger.warning(
                    "library scan error on root",
                    extra=log_extra(root=str(_root), error=str(exc)),
                )

            try:
                for dirpath, dirnames, filenames in os.walk(root, onerror=_on_walk_error):
                    dirnames[:] = [d for d in dirnames if not d.startswith(".")]
                    current_path = Path(dirpath)
                    if current_path != root and (
                        (current_path / ".ehviewer").is_file()
                        or (current_path / ".galleryvault.json").is_file()
                        or _BARE_DIR_NAME.match(current_path.name)
                    ):
                        if registry.for_path(current_path) is None:
                            continue
                        found += 1
                        yield current_path, priority
                        dirnames.clear()
                        continue
                    for fname in filenames:
                        if fname.startswith("."):
                            continue
                        fpath = current_path / fname
                        if fpath.suffix.casefold() in archive_exts:
                            if fpath.is_symlink():
                                try:
                                    target = fpath.resolve()
                                except OSError:
                                    continue
                                if not target.is_relative_to(resolved_root):
                                    logger.debug(
                                        "skipping out-of-root symlink",
                                        extra=log_extra(path=str(fpath), target=str(target)),
                                    )
                                    continue
                            found += 1
                            yield fpath, priority
            except OSError as exc:
                logger.warning(
                    "library scan error on root",
                    extra=log_extra(root=str(root), error=str(exc)),
                )
                self.incomplete_roots.add(str(root))
            if found == 0 and self._root_has_known_rows(root):
                logger.warning("library root yielded no candidates", extra=log_extra(root=str(root)))
                self.incomplete_roots.add(str(root))

    def scan_batches(self, should_stop=None) -> Iterator[list[GalleryMeta]]:
        counters = ScanCounters()
        copies_by_gid: dict[int, list[Copy]] = {}
        non_gid: list[GalleryMeta] = []
        self.last_duplicates = []
        logger.info("library scan start", extra=log_extra(roots=[str(r) for r in self.roots]))
        for path, priority in self.candidates():
            if should_stop is not None and should_stop():
                logger.info("library scan cancelled", extra=log_extra(processed=counters.scanned))
                break
            path = Path(path).resolve()
            counters.scanned += 1
            key = _path_key(path)
            self.seen_path_hashes.add(key)
            scanner = registry.for_path(path)
            if scanner is None:
                continue
            known = self.existing.get(key)
            base_signature, signature = _scan_signature(scanner, path)
            if known is not None and known.signature in {base_signature, signature}:
                counters.skipped += 1
                if known.gid is not None:
                    copies_by_gid.setdefault(known.gid, []).append(
                        Copy.from_existing(known, _root_priority(self.roots, Path(known.path)))
                    )
                continue
            if path.is_file() and _is_known_bad(key, signature):
                counters.skipped += 1
                logger.debug(
                    "library scan skip known bad file",
                    extra=log_extra(path=str(path)),
                )
                continue
            try:
                gallery = scanner.scan(path)
            except Exception as exc:  # noqa: BLE001
                counters.errors += 1
                if path.is_file():
                    _remember_bad_file(key, signature)
                logger.error("library scan error", extra=log_extra(path=str(path), error=str(exc)))
                continue
            _forget_bad_file(key)
            gallery.storage_signature = signature
            seen_key = (key, gallery.storage_signature)
            if seen_key in self._seen_signatures:
                counters.skipped += 1
                continue
            self._seen_signatures.add(seen_key)
            if gallery.gid is not None:
                copies_by_gid.setdefault(gallery.gid, []).append(
                    Copy.from_meta(gallery, priority)
                )
            else:
                non_gid.append(gallery)
        winners: list[GalleryMeta] = []
        for gid, copies in copies_by_gid.items():
            if len(copies) == 1:
                if copies[0].meta is not None:
                    winners.append(copies[0].meta)
                    counters.success += 1
                continue
            resolved = resolve_group(gid, copies, self.duplicate_policy)
            self.last_duplicates.append(resolved)
            if resolved.winner is not None and resolved.winner.meta is not None:
                winners.append(resolved.winner.meta)
                counters.success += 1
            counters.skipped += sum(1 for copy in resolved.losers if copy.meta is not None)
        batch: list[GalleryMeta] = []
        for gallery in winners:
            batch.append(gallery)
            logger.info(
                "library scan success",
                extra=log_extra(path=str(gallery.path), gid=gallery.gid, pages=len(gallery.pages)),
            )
            if len(batch) >= self.batch_size:
                yield batch
                batch = []
        for gallery in non_gid:
            batch.append(gallery)
            if len(batch) >= self.batch_size:
                yield batch
                batch = []
        if batch:
            yield batch
        self.last_counters = counters
        logger.info("library scan complete", extra=log_extra(**counters.__dict__))

    def scan(self) -> tuple[list[GalleryMeta], ScanCounters]:
        result: list[GalleryMeta] = []
        for batch in self.scan_batches():
            result.extend(batch)
        return result, self.last_counters
