import time
from collections.abc import Callable
from types import SimpleNamespace

import pytest

from galleryvault.logging import _parse_log_lines
from galleryvault.services.eh.parsers.gallery import parse_gallery_url
from galleryvault.services.maintain.updates_normalize import normalize_update_title
from galleryvault.services.series import (
    blocked_by_tombstone,
    determine_group_name,
    extract_artist_and_stripped_title,
)
from galleryvault.services.series_order import extract_volume_number
from galleryvault.services.series_titles import parse_title

LIMIT_SECONDS = 0.5


def group_name(title: str) -> str:
    return determine_group_name([SimpleNamespace(title=title, title_jpn=None)])


def parsed_title(value: str) -> None:
    parse_title(value, None, "doujinshi")
    parse_title(value, None, "misc")


def gallery_reference(value: str) -> None:
    with pytest.raises(ValueError, match="expected an ExHentai gallery URL"):
        parse_gallery_url(value, "https://exhentai.org")


def log_line(value: str) -> None:
    _parse_log_lines([value])


def tombstone_key(value: str) -> None:
    blocked_by_tombstone(value, {1}, [("s::a::b", frozenset({1}))])


CASES: dict[str, tuple[Callable[[str], object], str]] = {
    "update-chapter-backtracking": (normalize_update_title, "1-" * 23),
    "update-digit-run": (normalize_update_title, "1" * 8000),
    "update-space-run": (normalize_update_title, "a" + " " * 8000 + "x"),
    "update-bonus": (normalize_update_title, "リーフレット" + " ++" * 2500),
    "update-date-range": (normalize_update_title, "(" + "-" * 12000),
    "update-number-range": (normalize_update_title, "(" + "0" * 4000),
    "series-noise-bracket": (extract_artist_and_stripped_title, "【无修" * 600),
    "series-unclosed-bracket": (extract_artist_and_stripped_title, "【" * 6000),
    "series-volume-suffix": (extract_artist_and_stripped_title, "a" + " \n" * 1500 + "x"),
    "series-artist-parenthesis": (extract_artist_and_stripped_title, "[" + "(" * 15000 + "] a"),
    "series-group-number": (group_name, "a" + "1" * 8000 + "x"),
    "series-tombstone-key": (tombstone_key, "s::" + "::" * 6000 + "x"),
    "series-number-run": (parsed_title, "y " + "1 " * 500),
    "series-volume-words": (parsed_title, "y " + "vol.1 " * 500),
    "series-subtitle-run": (parsed_title, "y " + " ~a~" * 800),
    "series-subtitle-then-number": (parsed_title, "y " + " ~" * 2000 + " 1"),
    "series-date-run": (parsed_title, "y " + "2024.1 " * 400),
    "series-order-number-run": (extract_volume_number, "y " + "1 " * 500),
    "series-order-date-run": (extract_volume_number, "y " + "01-02 " * 400),
    "series-order-filler-run": (extract_volume_number, "y" + " final" * 1000),
    "series-order-bracket-run": (extract_volume_number, "y " + "[1]" * 1000),
    "series-order-roman-run": (extract_volume_number, "y " + "I" * 8000),
    "series-order-kanji-run": (extract_volume_number, "y " + "一" * 8000),
    "series-order-separator-run": (extract_volume_number, "y " + " -" * 3000 + " 1"),
    "log-line": (log_line, "2026-01-01T00:00:00 A" + " " * 20000),
    "gallery-reference": (gallery_reference, " " * 10000 + "x"),
}


@pytest.mark.parametrize(("function", "text"), list(CASES.values()), ids=list(CASES))
def test_hostile_text_is_processed_quickly(function: Callable[[str], object], text: str) -> None:
    started = time.perf_counter()
    function(text)
    assert time.perf_counter() - started < LIMIT_SECONDS
