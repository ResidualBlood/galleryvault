from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from galleryvault.services.series_order import (
    extract_volume_number,
    sort_series_members,
)


def test_extract_volume_number_formats() -> None:
    assert extract_volume_number("[Artist] Starlight Tale Vol.2 [EN]") == 2.0
    assert extract_volume_number("[Artist] Starlight Tale Vol 10.5") == 10.5
    assert extract_volume_number("(C102) [Circle] Harbor Story 第3巻 [DL版]") == 3.0
    assert extract_volume_number("[Artist] Harbor Story 第十二话") == 12.0
    assert extract_volume_number("[Artist] Harbor Story 4巻") == 4.0
    assert extract_volume_number("[Artist] Harbor Story Ch.7") == 7.0
    assert extract_volume_number("[Artist] Harbor Story 1") == 1.0
    assert extract_volume_number("[Artist] Harbor Story 10") == 10.0
    assert extract_volume_number("[Artist] Harbor Story 前編") == 1.0
    assert extract_volume_number("[Artist] Harbor Story 後編") == 3.0
    assert extract_volume_number("[Artist] Harbor Story 上巻") == 1.0
    assert extract_volume_number("[Artist] Harbor Story 下巻") == 3.0
    assert extract_volume_number("[Artist] Harbor Story III") == 3.0
    assert extract_volume_number("(C103) [Artist] Standalone Edition [2024]") is None
    assert extract_volume_number("[Artist] Year 2024 Special") is None
    assert extract_volume_number("Plain Title", "日本語タイトル 第5巻") == 5.0


def test_sort_series_members_by_volume_then_posted_at() -> None:
    members = [
        SimpleNamespace(
            id=1,
            is_local=True,
            title="[Author] Chronicle 10",
            title_jpn=None,
            posted_at=datetime(2025, 1, 1, tzinfo=UTC),
        ),
        SimpleNamespace(
            id=2,
            is_local=True,
            title="[Author] Chronicle 2",
            title_jpn=None,
            posted_at=datetime(2025, 3, 1, tzinfo=UTC),
        ),
        SimpleNamespace(
            id=3,
            is_local=True,
            title="[Author] Chronicle 1",
            title_jpn=None,
            posted_at=datetime(2025, 5, 1, tzinfo=UTC),
        ),
        {
            "is_local": False,
            "gid": 9002,
            "title": "[Author] Chronicle Side Story Late",
            "title_jpn": None,
            "posted_at": datetime(2025, 6, 1, tzinfo=UTC),
        },
        {
            "is_local": False,
            "gid": 9001,
            "title": "[Author] Chronicle Side Story Early",
            "title_jpn": None,
            "posted_at": datetime(2024, 6, 1, tzinfo=UTC),
        },
        SimpleNamespace(
            id=4,
            is_local=True,
            title="[Author] Chronicle Undated Extra",
            title_jpn=None,
            posted_at=None,
        ),
    ]

    ordered = sort_series_members(members)
    titles = [m["title"] if isinstance(m, dict) else m.title for m in ordered]
    assert titles == [
        "[Author] Chronicle 1",
        "[Author] Chronicle 2",
        "[Author] Chronicle 10",
        "[Author] Chronicle Side Story Early",
        "[Author] Chronicle Side Story Late",
        "[Author] Chronicle Undated Extra",
    ]
