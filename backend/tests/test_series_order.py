from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from galleryvault.services.series_order import (
    extract_volume_number,
    sort_series_members,
)


@pytest.mark.parametrize(
    ("title", "title_jpn", "expected"),
    [
        ("[Studio] Starlight Tale Vol.2 [EN]", None, 2.0),
        ("[Studio] Starlight Tale Vol 10.5", None, 10.5),
        ("(Expo102) [Circle] Harbor Story 第3巻 [DL版]", None, 3.0),
        ("[Studio] Harbor Story 第十二话", None, 12.0),
        ("[Studio] Harbor Story 4巻", None, 4.0),
        ("[Studio] Harbor Story Ch.7", None, 7.0),
        ("[Studio] Harbor Story Part 3", None, 3.0),
        ("[Studio] Harbor Story No.4", None, 4.0),
        ("[Studio] Harbor Story 1", None, 1.0),
        ("[Studio] Harbor Story 10", None, 10.0),
        ("[Studio] 星光物語2 [DL版]", None, 2.0),
        ("[Studio] 星光物語10", None, 10.0),
        ("[Studio] Starlight2", None, 2.0),
        ("[Studio] Harbor Story （上）", None, 1.0),
        ("[Studio] Harbor Story （中）", None, 2.0),
        ("[Studio] Harbor Story （下）", None, 3.0),
        ("[Studio] Harbor Story (上)", None, 1.0),
        ("[Studio] Harbor Story (下)", None, 3.0),
        ("[Studio] Harbor Story (Vol.5)", None, 5.0),
        ("[Studio] Harbor Story 前編", None, 1.0),
        ("[Studio] Harbor Story 後編", None, 3.0),
        ("[Studio] Harbor Story 上巻", None, 1.0),
        ("[Studio] Harbor Story 下巻", None, 3.0),
        ("[Studio] Harbor Story Ⅱ", None, 2.0),
        ("[Studio] Harbor Story III", None, 3.0),
        ("[Studio] Harbor Story XI", None, 11.0),
        ("Plain Title", "日本語タイトル 第5巻", 5.0),
        ("(Expo103) [Studio] Standalone Edition [2024]", None, None),
        ("[Studio] Standalone [Monthly Folio 2024年5月号]", None, None),
        ("(Fest1☆23) [Studio] Original Work (Starlight Saga 2)", None, None),
        ("[Studio] Year 2024 Special", None, None),
        ("[Studio] Diary 2023-12-31", None, None),
        ("[Studio] Diary 2024.01.05", None, None),
        ("[Studio] Diary 2024年2月3日", None, None),
        ("[Studio] Haru no 3-nin", None, None),
        ("[Studio] 3-nin no Story", None, None),
        ("[Studio] Solo Piano 2024", None, None),
        ("[Studio] Echoes of Dawn (Parthenon)", None, None),
        ("[Circle (Author)] Harbor Story 2 [EN]", None, 2.0),
        ("[Circle (Author)] Sketchbook 77+1", None, 77.01),
        ("[Studio] Campus Life 2日目", None, 2.0),
        ("[Studio] Once A Day 1日1回しか会えない", None, None),
        ("[Studio] Harbor Story ②", None, 2.0),
        ("[Studio] Harbor Work 5 [2017-08]", None, 5.0),
        ("[Studio] Harbor Work Ⅱ [2017-08]", None, 2.0),
        ("[Studio] Harbor Story 前篇", None, 1.0),
        ("[Studio] Harbor Story 後篇", None, 3.0),
        ("[Studio] Harbor Story 后篇", None, 3.0),
        ("[Studio] Harbor Story （前篇）", None, 1.0),
        ("[Studio] Harbor Story （後篇）", None, 3.0),
        ("[Studio] Harbor Story Zenpen", None, 1.0),
        ("[Studio] Harbor Story Chuuhen", None, 2.0),
        ("[Studio] Harbor Story Kouhen", None, 3.0),
        ("[Studio] Harbor Story (Zenpen)", None, 1.0),
        ("[Studio] Harbor Story (Kouhen)", None, 3.0),
        ("[Studio] MyZenpen Tale", None, None),
        ("[Studio] Nonkouhen Story", None, None),
        ("[Studio] Zenpened Edition", None, None),
    ],
)
def test_extract_volume_number_table(
    title: str, title_jpn: str | None, expected: float | None
) -> None:
    assert extract_volume_number(title, title_jpn) == expected


def test_subtitled_shared_prefix_and_omnibus_ordering() -> None:
    members = [
        _local(1, "[Circle (Author)] Morning Walk 総集編 1"),
        _local(2, "[Circle (Author)] Morning Walk 3後編 Autumn Park"),
        _local(3, "[Circle (Author)] Morning Walk 2 ~Summer Path~"),
        _local(4, "[Circle (Author)] Morning Walk 3前編 Rainy Street"),
        _local(5, "[Circle (Author)] Morning Walk"),
        _local(6, "[Circle (Author)] Morning Walk 総集編 2"),
    ]
    ordered = sort_series_members(members)
    assert [m.title for m in ordered] == [
        "[Circle (Author)] Morning Walk",
        "[Circle (Author)] Morning Walk 2 ~Summer Path~",
        "[Circle (Author)] Morning Walk 3前編 Rainy Street",
        "[Circle (Author)] Morning Walk 3後編 Autumn Park",
        "[Circle (Author)] Morning Walk 総集編 1",
        "[Circle (Author)] Morning Walk 総集編 2",
    ]


def _local(
    idx: int,
    title: str,
    *,
    posted_at: datetime | None = None,
    title_jpn: str | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=idx,
        is_local=True,
        title=title,
        title_jpn=title_jpn,
        posted_at=posted_at,
    )


def test_unnumbered_base_title_orders_as_volume_one() -> None:
    members = [
        _local(1, "[Studio] Quiet Harbor 3", posted_at=datetime(2025, 3, 1, tzinfo=UTC)),
        _local(2, "[Studio] Quiet Harbor", posted_at=datetime(2025, 5, 1, tzinfo=UTC)),
        _local(3, "[Studio] Quiet Harbor 2", posted_at=datetime(2025, 2, 1, tzinfo=UTC)),
    ]
    ordered = sort_series_members(members)
    assert [m.title for m in ordered] == [
        "[Studio] Quiet Harbor",
        "[Studio] Quiet Harbor 2",
        "[Studio] Quiet Harbor 3",
    ]


def test_unnumbered_base_title_stays_next_to_explicit_volume_one() -> None:
    members = [
        _local(1, "[Studio] Quiet Harbor 2", posted_at=datetime(2025, 1, 1, tzinfo=UTC)),
        _local(2, "[Studio] Quiet Harbor", posted_at=datetime(2025, 6, 1, tzinfo=UTC)),
        _local(3, "[Studio] Quiet Harbor 1", posted_at=datetime(2025, 2, 1, tzinfo=UTC)),
        _local(4, "[Studio] Quiet Harbor Extra", posted_at=datetime(2025, 3, 1, tzinfo=UTC)),
    ]
    ordered = sort_series_members(members)
    titles = [m.title for m in ordered]
    assert titles.index("[Studio] Quiet Harbor") < titles.index("[Studio] Quiet Harbor 2")
    assert titles.index("[Studio] Quiet Harbor 1") < titles.index("[Studio] Quiet Harbor 2")
    assert titles[-1] == "[Studio] Quiet Harbor Extra"


def test_date_named_series_orders_across_years() -> None:
    members = [
        _local(1, "[Studio] Sketch Log 2024-01-03", posted_at=datetime(2024, 1, 1, tzinfo=UTC)),
        _local(2, "[Studio] Sketch Log 2023-12-28", posted_at=datetime(2024, 5, 1, tzinfo=UTC)),
        _local(3, "[Studio] Sketch Log 2024年2月1日", posted_at=datetime(2024, 2, 1, tzinfo=UTC)),
        _local(4, "[Studio] Sketch Log 2023.12.31", posted_at=datetime(2024, 3, 1, tzinfo=UTC)),
        _local(5, "[Studio] Sketch Log 20240205", posted_at=datetime(2024, 1, 2, tzinfo=UTC)),
    ]
    ordered = sort_series_members(members)
    assert [m.title for m in ordered] == [
        "[Studio] Sketch Log 2023-12-28",
        "[Studio] Sketch Log 2023.12.31",
        "[Studio] Sketch Log 2024-01-03",
        "[Studio] Sketch Log 2024年2月1日",
        "[Studio] Sketch Log 20240205",
    ]


def test_bracketed_jou_chu_ge_attached_digits_and_roman_numerals() -> None:
    jou_chu_ge = [
        _local(1, "[Studio] Autumn Tale （下）"),
        _local(2, "[Studio] Autumn Tale （上）"),
        _local(3, "[Studio] Autumn Tale （中）"),
    ]
    assert [m.title for m in sort_series_members(jou_chu_ge)] == [
        "[Studio] Autumn Tale （上）",
        "[Studio] Autumn Tale （中）",
        "[Studio] Autumn Tale （下）",
    ]

    attached = [
        _local(1, "[Studio] 星光物語10"),
        _local(2, "[Studio] 星光物語2"),
        _local(3, "[Studio] 星光物語"),
    ]
    assert [m.title for m in sort_series_members(attached)] == [
        "[Studio] 星光物語",
        "[Studio] 星光物語2",
        "[Studio] 星光物語10",
    ]

    romans = [
        _local(1, "[Studio] Crown XI"),
        _local(2, "[Studio] Crown Ⅱ"),
        _local(3, "[Studio] Crown I"),
        _local(4, "[Studio] Crown IX"),
    ]
    assert [m.title for m in sort_series_members(romans)] == [
        "[Studio] Crown I",
        "[Studio] Crown Ⅱ",
        "[Studio] Crown IX",
        "[Studio] Crown XI",
    ]


def test_sort_series_members_by_volume_then_posted_at() -> None:
    members = [
        _local(1, "[Author] Chronicle 10", posted_at=datetime(2025, 1, 1, tzinfo=UTC)),
        _local(2, "[Author] Chronicle 2", posted_at=datetime(2025, 3, 1, tzinfo=UTC)),
        _local(3, "[Author] Chronicle 1", posted_at=datetime(2025, 5, 1, tzinfo=UTC)),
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
        _local(4, "[Author] Chronicle Undated Extra", posted_at=None),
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


def test_bracket_date_does_not_shadow_trailing_volume_and_still_sorts_dateless_titles() -> None:
    numbered = [
        _local(1, "[Studio] Harbor Work 6 [2017-11]"),
        _local(2, "[Studio] Harbor Work 5 [2017-08]"),
        _local(3, "[Studio] Harbor Work 4"),
    ]
    assert [m.title for m in sort_series_members(numbered)] == [
        "[Studio] Harbor Work 4",
        "[Studio] Harbor Work 5 [2017-08]",
        "[Studio] Harbor Work 6 [2017-11]",
    ]

    dated_only = [
        _local(1, "[Studio] Sketch Pack [2024-01]"),
        _local(2, "[Studio] Sketch Pack [2023-12]"),
    ]
    assert [m.title for m in sort_series_members(dated_only)] == [
        "[Studio] Sketch Pack [2023-12]",
        "[Studio] Sketch Pack [2024-01]",
    ]


def test_arc_suffix_orders_within_numbered_volume_including_subtitles_and_romanized_arcs() -> None:
    subtitled = [
        _local(1, "[Studio] N 6"),
        _local(2, "[Studio] N 5 副标题 後編"),
        _local(3, "[Studio] N 4"),
        _local(4, "[Studio] N 5 副标题 前編"),
    ]
    assert [m.title for m in sort_series_members(subtitled)] == [
        "[Studio] N 4",
        "[Studio] N 5 副标题 前編",
        "[Studio] N 5 副标题 後編",
        "[Studio] N 6",
    ]

    direct_arc = [
        _local(1, "[Studio] Nightfall 6"),
        _local(2, "[Studio] Nightfall 5 後篇"),
        _local(3, "[Studio] Nightfall 4"),
        _local(4, "[Studio] Nightfall 5 前篇"),
    ]
    assert [m.title for m in sort_series_members(direct_arc)] == [
        "[Studio] Nightfall 4",
        "[Studio] Nightfall 5 前篇",
        "[Studio] Nightfall 5 後篇",
        "[Studio] Nightfall 6",
    ]

    romanized_subtitled = [
        _local(1, "[Studio] Nightfall 6"),
        _local(2, "[Studio] Nightfall 5 Moonrise Kouhen"),
        _local(3, "[Studio] Nightfall 4"),
        _local(4, "[Studio] Nightfall 5 Moonrise Chuuhen"),
        _local(5, "[Studio] Nightfall 5 Moonrise Zenpen"),
    ]
    assert [m.title for m in sort_series_members(romanized_subtitled)] == [
        "[Studio] Nightfall 4",
        "[Studio] Nightfall 5 Moonrise Zenpen",
        "[Studio] Nightfall 5 Moonrise Chuuhen",
        "[Studio] Nightfall 5 Moonrise Kouhen",
        "[Studio] Nightfall 6",
    ]


def test_year_month_plus_part_sorts_by_year_month_then_part() -> None:
    body_dates = [
        _local(1, "[Studio] Monthly Pack 2025.08 Part 1"),
        _local(2, "[Studio] Monthly Pack 2025.07 Part 2"),
        _local(3, "[Studio] Monthly Pack 2026.01 Part 1"),
        _local(4, "[Studio] Monthly Pack 2025.07 Part 1"),
        _local(5, "[Studio] Monthly Pack 2025.12 Part 2"),
    ]
    assert [m.title for m in sort_series_members(body_dates)] == [
        "[Studio] Monthly Pack 2025.07 Part 1",
        "[Studio] Monthly Pack 2025.07 Part 2",
        "[Studio] Monthly Pack 2025.08 Part 1",
        "[Studio] Monthly Pack 2025.12 Part 2",
        "[Studio] Monthly Pack 2026.01 Part 1",
    ]

    bracket_dates = [
        _local(1, "[Studio] Pack 【2025.08】Part 1"),
        _local(2, "[Studio] Pack 【2025.07】Part 2"),
        _local(3, "[Studio] Pack 【2025.07】Part 1"),
    ]
    assert [m.title for m in sort_series_members(bracket_dates)] == [
        "[Studio] Pack 【2025.07】Part 1",
        "[Studio] Pack 【2025.07】Part 2",
        "[Studio] Pack 【2025.08】Part 1",
    ]

    bracket_parts = [
        _local(1, "[Studio] Pack 2026.06 [Part 1]"),
        _local(2, "[Studio] Pack 2026.05 [Part 2]"),
        _local(3, "[Studio] Pack 2026.05 [Part 1]"),
    ]
    assert [m.title for m in sort_series_members(bracket_parts)] == [
        "[Studio] Pack 2026.05 [Part 1]",
        "[Studio] Pack 2026.05 [Part 2]",
        "[Studio] Pack 2026.06 [Part 1]",
    ]


def test_unnumbered_main_work_precedes_arc() -> None:
    only_main_and_kouhen = [
        _local(1, "[Studio] Moonlit Harbor 後編"),
        _local(2, "[Studio] Moonlit Harbor"),
    ]
    assert [m.title for m in sort_series_members(only_main_and_kouhen)] == [
        "[Studio] Moonlit Harbor",
        "[Studio] Moonlit Harbor 後編",
    ]


def test_three_nin_series_keeps_volume_order() -> None:
    three_nin = [
        _local(1, "[Studio] X no 3-nin 3"),
        _local(2, "[Studio] X no 3-nin"),
        _local(3, "[Studio] X no 3-nin 2"),
    ]
    assert [m.title for m in sort_series_members(three_nin)] == [
        "[Studio] X no 3-nin",
        "[Studio] X no 3-nin 2",
        "[Studio] X no 3-nin 3",
    ]
