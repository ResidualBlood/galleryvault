from __future__ import annotations

import re
from dataclasses import dataclass

from .gallery import _text

__all__ = [
    'FavoriteData',
    'FavoriteItems',
    '_favorites_next_url',
    '_parse_favorite_categories',
    '_parse_favorite_counts',
    'parse_favorite_note',
]


@dataclass(frozen=True)
class FavoriteData:
    gid: int
    token: str
    title: str
    url: str
    thumb: str | None = None
    note: str | None = None


class FavoriteItems(list[FavoriteData]):
    def __init__(self, items: list[FavoriteData] | None = None) -> None:
        super().__init__(items or [])
        self.confirmed_empty = False
        self.truncated = False
        self.cloud_count: int | None = None


def _favorites_next_url(body: str) -> str:
    match = re.search(r"var\s+nexturl\s*=\s*[\"']([^\"']*)[\"']", body)
    if not match:
        return ""
    value = match.group(1).strip()
    if not value or "next=" not in value:
        return ""
    return value


def parse_favorite_note(snippet: str, gid: int) -> str | None:
    patterns = (
        rf'id=["\']favnote{int(gid)}["\'][^>]*>(.*?)</(?:div|p|td)>',
        r'<div[^>]*class=["\'][^"\']*glnote[^"\']*["\'][^>]*>(.*?)</div>',
        r'<p[^>]*class=["\'][^"\']*(?:glnote|note)[^"\']*["\'][^>]*>(.*?)</p>',
    )
    for pattern in patterns:
        match = re.search(pattern, snippet, re.IGNORECASE | re.DOTALL)
        if match:
            text = _text(match.group(1)).strip()
            if text:
                return text
    return None


def _parse_favorite_counts(body: str) -> dict[int, int] | None:
    result: dict[int, int] = {}
    for block in re.finditer(
        r'<div[^>]+class=["\']fp["\'][\s\S]*?</div>\s*</div>', body, re.IGNORECASE
    ):
        category = re.search(r"favcat=(\d+)", block.group(0), re.IGNORECASE)
        parts = _text(block.group(0)).split(maxsplit=2)
        if category and len(parts) >= 2 and parts[0].isdigit():
            result[int(category.group(1))] = int(parts[0])
    return result or None


def _parse_favorite_categories(body: str) -> dict[int, str]:
    result: dict[int, str] = {}
    patterns = (
        r'<option[^>]+value=["\'](?P<id>[0-9])["\'][^>]*>(?P<name>.*?)</option>',
        r'<a[^>]+(?:href|data-favcat)=["\'][^"\']*(?:favcat=|favcat/)(?P<id>[0-9])[^"\']*["\'][^>]*>(?P<name>.*?)</a>',
    )
    for pattern in patterns:
        for match in re.finditer(pattern, body, re.IGNORECASE | re.DOTALL):
            name = _text(match.group("name"))
            if name:
                result[int(match.group("id"))] = name
    for block in re.finditer(
        r'<div[^>]+class=["\']fp["\'][\s\S]*?</div>\s*</div>', body, re.IGNORECASE
    ):
        category = re.search(r"favcat=(\d+)", block.group(0), re.IGNORECASE)
        parts = _text(block.group(0)).split(maxsplit=2)
        if category and len(parts) >= 2:
            name = parts[2] if len(parts) == 3 and parts[1].isdigit() else " ".join(parts[1:])
            if name:
                result[int(category.group(1))] = name
    return {index: result[index] for index in sorted(result)}