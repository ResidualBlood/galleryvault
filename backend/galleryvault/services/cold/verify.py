"""Cold archive copy verification helpers."""

from __future__ import annotations

import os
import zipfile
from collections.abc import Sequence
from pathlib import Path

from gallery_dedup import contains, page_key

from ...scanners.ehviewer import IMAGE_EXTENSIONS
from ..dedup.fingerprints import _file_key
from ._util import _IGNORED_NAMES, logger
from .pack import _collect_pages_from_dir
from .paths import cold_partition


def _validate_cold_destination(dest_path: Path) -> bool:
    """Validate that an existing cold archive destination is healthy and non-empty."""
    try:
        if not dest_path.exists():
            return False
        if dest_path.is_file() and dest_path.suffix.lower() in {".cbz", ".zip"}:
            if dest_path.stat().st_size <= 0:
                return False
            if not zipfile.is_zipfile(dest_path):
                return False
            with zipfile.ZipFile(dest_path, "r") as zf:
                if zf.testzip() is not None:
                    return False
                return any(
                    not n.startswith(".")
                    and Path(n).suffix.lower() in IMAGE_EXTENSIONS
                    and Path(n).name.lower() not in _IGNORED_NAMES
                    for n in zf.namelist()
                )
        elif dest_path.is_dir():
            return any(
                p.is_file()
                and not p.name.startswith(".")
                and p.suffix.lower() in IMAGE_EXTENSIONS
                and p.name.lower() not in _IGNORED_NAMES
                for p in dest_path.rglob("*")
            )
        return False
    except Exception as exc:  # noqa: BLE001
        logger.warning("Validation failed for cold archive destination %s: %s", dest_path, exc)
        return False


def _count_zip_image_pages(path: Path) -> int | None:
    """Count image pages in a zip; ``None`` when unreadable or CRC-broken."""
    try:
        if not path.is_file() or path.stat().st_size <= 0:
            return None
        if not zipfile.is_zipfile(path):
            return None
        with zipfile.ZipFile(path, "r") as zf:
            if zf.testzip() is not None:
                return None
            return sum(
                1
                for n in zf.namelist()
                if not n.startswith(".")
                and Path(n).suffix.lower() in IMAGE_EXTENSIONS
                and Path(n).name.lower() not in _IGNORED_NAMES
            )
    except (OSError, zipfile.BadZipFile):
        return None


def _count_dir_image_pages(path: Path) -> int | None:
    """Count image pages in a directory tree; ``None`` when unreadable."""
    try:
        if not path.is_dir():
            return None
        return sum(
            1
            for p in path.rglob("*")
            if p.is_file()
            and not p.name.startswith(".")
            and p.suffix.lower() in IMAGE_EXTENSIONS
            and p.name.lower() not in _IGNORED_NAMES
        )
    except OSError:
        return None


def _count_source_image_pages(source: Path) -> int | None:
    """Count image pages in a source directory or cbz; ``None`` when unknown."""
    try:
        if source.is_dir():
            return len(_collect_pages_from_dir(source))
        if source.is_file() and source.suffix.lower() in {".cbz", ".zip"}:
            return _count_zip_image_pages(source)
    except OSError:
        return None
    return None


def _is_page(name: str) -> bool:
    return (
        not name.startswith(".")
        and Path(name).suffix.lower() in IMAGE_EXTENSIONS
        and Path(name).name.lower() not in _IGNORED_NAMES
    )


def _page_keys_on_disk(path: Path) -> list[int]:
    """One ``page_key`` per image the copy holds, from its bytes now; empty = no proof."""
    try:
        if path.is_dir():
            # Everything a removal would take, nested folders included.
            return [
                _file_key(path, item.relative_to(path).as_posix())
                for item in path.rglob("*")
                if item.is_file() and _is_page(item.name)
            ]
        if path.suffix.lower() in {".cbz", ".zip"}:
            with zipfile.ZipFile(path) as zf:
                if zf.testzip() is not None:
                    return []
                return [
                    page_key(info.CRC, info.file_size) if info.CRC else 0
                    for info in zf.infolist()
                    if _is_page(info.filename)
                ]
    except MemoryError:
        raise
    except Exception as exc:  # noqa: BLE001 - whatever cannot be read proves nothing
        logger.warning("Cannot read pages of %s: %s", path, exc)
    return []


def cold_copy_covers_source(source: Path, dest: Path) -> bool:
    """Return True only when ``dest`` provably holds every ``source`` page, byte for byte.

    Fail-closed guard shared by destination adoption and source purging.  Equal page
    counts prove nothing: a page may have been replaced since the copy was packed.
    """
    try:
        if not dest.exists() or not os.access(dest, os.R_OK):
            return False
    except OSError:
        return False
    return contains(_page_keys_on_disk(dest), _page_keys_on_disk(source))


def _is_online_cold_root(root: Path) -> bool:
    """Return True when a cold-storage root exists, is a directory and is readable."""
    try:
        return root.is_dir() and os.access(root, os.R_OK)
    except OSError:
        return False


def _check_physically_archived(
    gid: int,
    cold_roots: Sequence[Path],
    *,
    source: Path | None = None,
) -> bool:
    """Check if a gallery GID physically exists in cold storage (cbz or dir).

    When ``source`` is given, a candidate only counts when
    :func:`cold_copy_covers_source` proves it covers the source pages.
    """
    try:
        hh, ii = cold_partition(gid=gid)
    except Exception:  # noqa: BLE001
        return False

    def _is_matching_cbz(path: Path) -> bool:
        try:
            if not path.is_file() or path.stat().st_size <= 0:
                return False
        except OSError:
            return False
        name = path.name
        if not (name == f"{gid}.cbz" or (name.startswith(f"{gid}-") and name.endswith(".cbz"))):
            return False
        return zipfile.is_zipfile(path)

    def _is_matching_dir(path: Path) -> bool:
        # A directory with only metadata (e.g. ComicInfo.xml) is not a cold copy.
        pages = _count_dir_image_pages(path)
        return pages is not None and pages > 0

    def _covers(path: Path) -> bool:
        if source is None:
            return True
        return cold_copy_covers_source(source, path)

    for c_root in cold_roots:
        # 1. Standard partition path: cbz/hh/ii/{gid}-*.cbz or {gid}.cbz
        cbz_part_dir = c_root / "cbz" / hh / ii
        if cbz_part_dir.is_dir():
            try:
                for f in cbz_part_dir.iterdir():
                    if _is_matching_cbz(f) and _covers(f):
                        return True
            except OSError:
                pass

        # 2. Standard partition path: dir/hh/ii/{gid}
        dir_part_target = c_root / "dir" / hh / ii / str(gid)
        if _is_matching_dir(dir_part_target) and _covers(dir_part_target):
            return True

        # 3. Direct fallback path: cbz/{gid}-*.cbz or cbz/{gid}.cbz
        cbz_direct_dir = c_root / "cbz"
        if cbz_direct_dir.is_dir():
            try:
                for f in cbz_direct_dir.iterdir():
                    if _is_matching_cbz(f) and _covers(f):
                        return True
            except OSError:
                pass

        # 4. Direct fallback path: dir/{gid}
        dir_direct_target = c_root / "dir" / str(gid)
        if _is_matching_dir(dir_direct_target) and _covers(dir_direct_target):
            return True

    return False


def _same_path(left: Path, right: Path) -> bool:
    """Return True when both paths resolve to the same location (fail-open on errors)."""
    try:
        return left.resolve() == right.resolve()
    except (OSError, RuntimeError, ValueError):
        return False


def may_delete_copy(
    keep: Path | str | None,
    drop: Path | str | None,
    *,
    gid: int | None = None,
    cold_roots: Sequence[Path] | None = None,
) -> bool:
    """Return True only when ``drop`` is provably duplicated by a retained copy.

    Single gate for every destructive cold-storage decision: adopting an existing
    cold pack, deleting the hot source after a successful archive, purging
    leftovers of archived galleries and dropping a cold pack after a restore.
    ``keep`` is the copy that stays behind, so a deletion is allowed only when
    :func:`cold_copy_covers_source` proves that ``keep`` holds at least every page
    of ``drop`` and both point at different locations.  When the retained location
    is not known but ``gid``/``cold_roots`` are supplied, any physically archived
    copy of that gallery covering ``drop`` counts instead.  Unknown page counts,
    unreadable copies or a missing argument never authorize a deletion.
    """
    if drop is None:
        return False
    drop_path = Path(drop)

    if keep is not None:
        keep_path = Path(keep)
        if not _same_path(keep_path, drop_path) and cold_copy_covers_source(drop_path, keep_path):
            return True

    if gid is not None and cold_roots:
        return _check_physically_archived(gid, cold_roots, source=drop_path)
    return False
