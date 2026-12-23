"""Files a deletion may lose without the keeper holding them (dedup-series.md §13.1).

Only the three files this project writes, and only in the shape it writes them.
Anything else, whatever its name, stays the user's.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from xml.etree import ElementTree

MAX_READ = 8 * 1024 * 1024

# The keys build_galleryvault_json writes.
_SIDECAR_KEYS = frozenset(
    ["version", "gid", "token", "title", "title_jpn", "category", "quality", "tags", "p_tokens", "uploader", "posted", "rating", "file_count", "file_size", "site"]
)
# The elements build_comic_info_xml writes, none with attributes.
_COMIC_FIELDS = frozenset({"Title", "PageCount", "Writer", "Genre", "Web"})
# Downloader._write_metadata; line 2 is where Ehviewer keeps the reading position.
_EHVIEWER = re.compile(
    rb"VERSION2\n00000000\n\d+\n[0-9a-f]+\n1\n\d+\n20\n\d+\n(?:\d+ [0-9a-f]+\n)*"
)


def _is_sidecar(data: bytes) -> bool:
    try:
        value = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return False
    if not isinstance(value, dict) or not value.keys() <= _SIDECAR_KEYS:
        return False
    tags, tokens = value.pop("tags", []), value.pop("p_tokens", [])
    return (
        all(isinstance(t, dict) and t.keys() <= {"namespace", "name"} for t in tags)
        and all(isinstance(v, str) for t in tags for v in t.values())
        and isinstance(tokens, list)
        and all(isinstance(t, str) for t in tokens)
        and not any(isinstance(v, dict | list) for v in value.values())
    )


def _is_comic_info(data: bytes) -> bool:
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError:
        return False
    fields = [child.tag for child in root]
    if len(set(fields)) != len(fields) or not set(fields) <= _COMIC_FIELDS:
        return False
    # Writing the fields again must give the same bytes: attributes, nested elements,
    # comments and hand formatting are all things this project could not put back.
    own = ElementTree.Element("ComicInfo")
    for child in root:
        ElementTree.SubElement(own, child.tag).text = child.text
    return ElementTree.tostring(own, encoding="utf-8", xml_declaration=True) == data


_OWN_FILES: dict[str, Callable[[bytes], object]] = {
    ".galleryvault.json": _is_sidecar,
    ".ehviewer": _EHVIEWER.fullmatch,
    "ComicInfo.xml": _is_comic_info,
}


def is_regenerable(name: str, read: Callable[[str], bytes | None]) -> bool:
    """``name`` is this project's own file at the top of a copy; ``read`` may give ``None``."""
    check = _OWN_FILES.get(name)
    if check is None:
        return False
    data = read(name)
    return data is not None and bool(check(data))
