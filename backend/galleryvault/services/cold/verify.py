"""Cold archive copy verification helpers."""

from __future__ import annotations

import os
import re
import zipfile
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from xml.etree import ElementTree

from ...metadata.sidecar import read_galleryvault_json
from ...scanners.ehviewer import IMAGE_EXTENSIONS
from ._util import _IGNORED_NAMES, _is_page_name, _read_copy, logger
from .pack import _collect_pages_from_dir, _resolve_base_url
from .paths import build_comic_info_xml, cold_partition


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
            return sum(1 for n in zf.namelist() if _is_page_name(n))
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


# Files this project writes into gallery folders and can produce again, plus OS
# leftovers. Anything else that did not make it into the cold copy is user content.
_REGENERABLE_NAMES = {
    ".ehviewer", ".galleryvault.json", ".archive.json", ".archive_fallback",
    ".download-manifest.json", ".nomedia", ".thumb", "thumbs.db", ".ds_store",
}
# Leftover of an interrupted atomic page write (downloader._write_page_atomic).
_PAGE_PARTIAL = re.compile(r"^\d{8}\.\w+\..+\.partial$")


def _is_regenerable(name: str) -> bool:
    path = Path(name)
    return (
        path.name.lower() in _REGENERABLE_NAMES
        or path.name.startswith("._")
        or "__MACOSX" in path.parts
        or _PAGE_PARTIAL.match(path.name) is not None
    )


# Leftover of a repaired page (downloader._set_aside_damaged).
_DAMAGED_PAGE = re.compile(r"^(\d{8})\.\w+\.damaged\d*$")
# ComicInfo fields this project joins from tags: their order carries no meaning.
_LISTS = {"Genre", "Writer"}


def _comic_fields(data: bytes) -> set[tuple[str, str, str]] | None:
    """What a ComicInfo.xml says, PageCount aside; ``None`` when unparsable."""
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError:
        return None
    texts = ((el, (el.text or "").strip()) for el in root.iter() if el.tag != "PageCount")
    return {
        (el.tag, value, str(sorted(el.attrib.items())))
        for el, text in texts
        if text or el.attrib
        for value in (text.split(", ") if el.tag in _LISTS else [text])
    }


def _comic_of(copy: Path, name: str) -> bytes | None:
    if copy.is_dir():
        return (copy / name).read_bytes() if (copy / name).is_file() else None
    with zipfile.ZipFile(copy, "r") as zf:
        return zf.read(name) if name in zf.namelist() else None


def _comic_preserved(source: Path, name: str, dest: Path) -> bool:
    """True when the cold copy, or the source's own sidecar, can give it back.

    A restored gallery carries the ComicInfo.xml this project wrote next to its
    .galleryvault.json. Tags may have changed in the database since, so bytes
    identical to what that sidecar regenerates also count. Nothing looser: a scan
    copies a user's own title and genre into the sidecar.
    """
    data = _comic_of(source, name) or b""
    ours = _comic_fields(data)
    if ours is None:
        return False
    cold = _comic_of(dest, "ComicInfo.xml")
    if ours <= (_comic_fields(cold or b"") or set()):
        return True
    meta = read_galleryvault_json(source)
    if not meta:
        return False
    gid, token = meta.get("gid"), meta.get("token")
    web = f"{_resolve_base_url(meta.get('site'))}/g/{gid}/{token}/" if gid and token else None
    pages = ElementTree.fromstring(data).findtext("PageCount") or ""
    count = int(pages) if pages.isdecimal() else 0
    return data == build_comic_info_xml(meta.get("title"), count, meta.get("tags"), web=web)


def _unpreserved(source: Path, dest: Path) -> str | None:
    """Why deleting ``source`` would lose something ``dest`` does not hold.

    ``None`` means every page of ``source`` is in ``dest`` with the same size and
    CRC, and every other file is either in there too or can be produced again.
    """
    try:
        if dest.resolve().is_relative_to(source.resolve()):
            return f"cold copy {dest} is inside it"
    except (OSError, RuntimeError, ValueError):
        return f"cannot resolve cold copy {dest}"
    files, kept = _read_copy(source), _read_copy(dest)
    if files is None or kept is None:
        return f"it or cold copy {dest} is unreadable or has repeated member names"
    if source.is_dir():
        pages = {p.relative_to(source).as_posix() for p in _collect_pages_from_dir(source)}
    else:
        pages = {name for name in files if _is_page_name(name)}
    held = Counter(sig for name, sig in kept.items() if _is_page_name(name))
    if not pages or not held:
        return f"no pages to compare with cold copy {dest}"
    missing = sum((Counter(files[name] for name in pages) - held).values())
    if missing:
        return f"{missing} page(s) differ from or are absent in cold copy {dest}"
    numbers = {(Path(name).parent, Path(name).stem) for name in pages}
    extras = []
    for name, sig in files.items():
        if name in pages or kept.get(name) == sig or sig in held or _is_regenerable(name):
            continue
        damaged = _DAMAGED_PAGE.match(Path(name).name)
        if damaged and (Path(name).parent, damaged[1]) in numbers:
            continue
        if Path(name).name.lower() == "comicinfo.xml" and _comic_preserved(source, name, dest):
            continue
        extras.append(name)
    if extras:
        kinds = sorted({Path(n).suffix.lower() or Path(n).name for n in extras})
        return f"{len(extras)} file(s) are not in cold copy {dest} ({', '.join(kinds[:5])})"
    return None


def cold_copy_covers_source(source: Path, dest: Path) -> bool:
    """Return True only when nothing is lost by keeping ``dest`` instead of ``source``."""
    return _unpreserved(source, dest) is None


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
    :func:`cold_copy_covers_source` proves that nothing in ``drop`` would be lost
    and both point at different locations.  When the retained location
    is not known but ``gid``/``cold_roots`` are supplied, any physically archived
    copy of that gallery covering ``drop`` counts instead.
    Unreadable copies or a missing argument never authorize a deletion.
    """
    if drop is None:
        return False
    drop_path = Path(drop)

    reason = None
    if keep is not None:
        keep_path = Path(keep)
        if not _same_path(keep_path, drop_path):
            reason = _unpreserved(drop_path, keep_path)
            if reason is None:
                return True

    if gid is not None and cold_roots and _check_physically_archived(
        gid, cold_roots, source=drop_path
    ):
        return True
    if reason:
        logger.warning("Keeping %s: %s", drop_path, reason)
    return False
