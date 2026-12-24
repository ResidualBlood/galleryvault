from __future__ import annotations

import pytest

from galleryvault.services.series import (
    _core_effective_length,
    compute_match_key,
    compute_series_key,
    extract_artist_and_stripped_title,
)


@pytest.mark.parametrize(
    "title",
    [
        "[DL版] Long Series Title 01",
        "[English] Long Series Title 01",
        "[中国翻訳] Long Series Title 01",
        "【无修】Long Series Title 01",
        "［DL版］Long Series Title 01",
    ],
)
def test_leading_noise_bracket_is_not_artist(title: str) -> None:
    artist, _ = extract_artist_and_stripped_title(title)
    assert artist == ""
    assert compute_series_key(title, None) == compute_series_key(
        "[Artist] Long Series Title 01", None
    )
    assert compute_match_key(title, None) == "s::::longseriestitle"


def test_noise_bracket_after_artist_keeps_artist() -> None:
    artist, stripped = extract_artist_and_stripped_title(
        "[Circle (Artist)] [DL版] Long Series Title 01"
    )
    assert artist == "artist"
    assert stripped == "Long Series Title"


def test_dash_split_guard_matches_dedup() -> None:
    long_left = "Artist Name Is Very Long Here - Long Series Title 01"
    artist, stripped = extract_artist_and_stripped_title(long_left)
    assert artist == ""
    assert stripped == "Artist Name Is Very Long Here - Long Series Title"
    assert compute_match_key(long_left, None) == (
        "s::::artistnameisverylongherelongseriestitle"
    )

    assert extract_artist_and_stripped_title("A - Bc")[0] == ""

    assert extract_artist_and_stripped_title("exodus626 - 落难山村的少女") == (
        "exodus626",
        "落难山村的少女",
    )


def test_hangul_core_counts_as_wide_and_gets_match_key() -> None:
    assert _core_effective_length("가나다라마") == 10
    assert compute_match_key("가나다라마", None) == "s::::가나다라마"
    assert compute_match_key("가나다라마", None) is not None
    assert compute_match_key("abcde", None) is None
