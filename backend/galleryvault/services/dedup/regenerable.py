"""Files a deletion may lose without the keeper holding them (dedup-series.md §13.1).

Only what this project or a known client writes by itself and can write again.  A name
is never enough: the content has to look like that file, and whatever a person typed
into one stays theirs.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from xml.etree import ElementTree

from ehviewer_parser import parse_spider_info

from ...scanners.ehviewer import IMAGE_EXTENSIONS

MAX_READ = 8 * 1024 * 1024

# What build_galleryvault_json and the downloader write.
_SIDECAR_KEYS = frozenset(
    ["version", "gid", "token", "title", "title_jpn", "category", "quality", "tags", "p_tokens", "uploader", "posted", "rating", "file_count", "file_size", "site"]
)
_MANIFEST_KEYS = frozenset({"gid", "missing"})
_USER_KEYS = frozenset({"note", "notes", "comment", "comments", "review", "bookmark", "bookmarks"})
# ComicInfo elements this project writes; page lists count only for their bookmarks.
_OWN_COMIC_FIELDS = frozenset({"Title", "PageCount", "Writer", "Genre", "Web", "Pages"})

_APPLEDOUBLE = b"\x00\x05\x16\x07"
_MAGIC = {".ds_store": b"\x00\x00\x00\x01Bud1", "thumbs.db": b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"}
_IMAGE_MAGIC = (b"\xff\xd8\xff", b"\x89PNG", b"GIF8", b"RIFF")


def _json(data: bytes) -> dict | None:
    try:
        value = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _is_client_metadata(data: bytes) -> bool:
    value = _json(data)
    return (
        value is not None
        and bool(value.keys() & {"gallery", "gid", "title"})
        and not value.keys() & _USER_KEYS
    )


def _is_ehviewer(data: bytes) -> bool:
    try:
        parse_spider_info(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return False
    return True


def _is_desktop_ini(data: bytes) -> bool:
    text = data.decode("utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "latin-1")
    return "[.ShellClassInfo]" in text or "[ViewState]" in text


_CHECKS: dict[str, Callable[[bytes], bool]] = {
    ".galleryvault.json": lambda d: (v := _json(d)) is not None and v.keys() <= _SIDECAR_KEYS,
    ".download-manifest.json": lambda d: (v := _json(d)) is not None and v.keys() <= _MANIFEST_KEYS,
    ".ehviewer": _is_ehviewer,
    "metadata": _is_client_metadata,
    ".metadata": _is_client_metadata,
    "metadata.json": _is_client_metadata,
    "galleryinfo.txt": lambda d: d.lstrip(b"\xef\xbb\xbf").startswith(b"Title:"),
    "desktop.ini": _is_desktop_ini,
    ".thumb": lambda d: d.startswith(_IMAGE_MAGIC),
}


def is_regenerable(name: str, names: Iterable[str], read: Callable[[str], bytes | None]) -> bool:
    """``name`` is one of ``names`` in a copy; ``read`` gives ``None`` when it cannot."""
    *folders, base = name.split("/")
    folded = base.casefold()
    check = _CHECKS.get(folded)
    if folded in _MAGIC:
        check = lambda d: d.startswith(_MAGIC[folded])
    elif base.startswith("._"):
        # A macOS resource fork, and only beside the file it belongs to.
        sibling = "/".join([*(f for f in folders if f != "__MACOSX"), base[2:]])
        if sibling not in names:
            return False
        check = lambda d: d.startswith(_APPLEDOUBLE)
    if check is None:
        return False
    data = read(name)
    return data is not None and check(data)


def comic_notes(data: bytes | None) -> frozenset[tuple[str, str]] | None:
    """What a person added to a ``ComicInfo.xml``; ``None`` when it cannot be told."""
    if data is None:
        return None
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError:
        return None
    notes = set()
    for child in root:
        tag = child.tag.split("}")[-1]
        text = "".join(child.itertext()).strip()
        if tag not in _OWN_COMIC_FIELDS and text:
            notes.add((tag, text))
        for page in child.iter() if tag == "Pages" else ():
            if mark := page.get("Bookmark"):
                notes.add(("Bookmark", f"{page.get('Image')}:{mark}"))
    return frozenset(notes)


def _declared_pages(base: str, data: bytes) -> object:
    if base == ".ehviewer":
        return parse_spider_info(data.decode("utf-8")).pages
    if base == "comicinfo.xml":
        node = ElementTree.fromstring(data).find("PageCount")
        return int(node.text) if node is not None and node.text else None
    value = _json(data) or {}
    if base == ".galleryvault.json":
        return value.get("file_count")
    gallery = value.get("gallery")
    return gallery.get("pageCount") if isinstance(gallery, dict) else None


def extra_cover(
    pages: list[str], names: Iterable[str], read: Callable[[str], bytes | None]
) -> str | None:
    """A ``cover.*`` that is a thumbnail on top of the pages, not one of them.

    It can be page 1, so only the client's own page count settles it: every page it
    declares is there without the cover.
    """
    covers = [
        page
        for page in pages
        if (parts := page.split("/")[-1].casefold().rpartition("."))[0] == "cover"
        and f".{parts[2]}" in IMAGE_EXTENSIONS
    ]
    if len(covers) != 1:
        return None
    declared = set()
    for name in names:
        base = name.split("/")[-1].casefold()
        if base not in {".ehviewer", "comicinfo.xml", ".galleryvault.json", "metadata"}:
            continue
        try:
            if data := read(name):
                declared.add(_declared_pages(base, data))
        except (ValueError, ElementTree.ParseError):
            continue
    declared.discard(None)
    return covers[0] if declared == {len(pages) - 1} else None
