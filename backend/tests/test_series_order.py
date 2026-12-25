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


def _titles(members: list) -> list[str]:
    return [member.title for member in sort_series_members(members)]


def _assert_order(
    expected: list[str], japanese: dict[str, str] | None = None
) -> None:
    members = [
        _local(index, title, title_jpn=(japanese or {}).get(title))
        for index, title in enumerate(reversed(expected), start=1)
    ]
    assert _titles(members) == expected


def test_month_day_without_year_sorts_by_day_then_bracketed_number() -> None:
    _assert_order(
        [
            "PaperMoth 9月11号 [AI Generated]",
            "PaperMoth 9月18号 (2) [AI Generated]",
            "PaperMoth 9月21号 [AI Generated]",
            "PaperMoth 9月21号 (2) [AI Generated]",
            "PaperMoth 9月23号 [AI Generated]",
            "PaperMoth 9月23号 （2）[AI Generated]",
        ]
    )


@pytest.mark.parametrize("marker", [("Sono 2", "Sono 3"), ("その2", "その3")])
def test_sono_marker_puts_the_unnumbered_work_first(marker: tuple[str, str]) -> None:
    second, third = marker
    _assert_order(
        [
            "[Studio] Lantern-san no Koneko-chan. (Parody)",
            f"(Fest46) [Studio] Lantern-san no Koneko-chan. {second} (Parody)",
            f"(Fest48) [Studio] Lantern-san no Koneko-chan. {third} (Parody)",
            "(C82) [Studio] Lantern-san no Koneko-chan. Soushuuhen (Parody)",
        ]
    )


def test_formal_kanji_numerals_order_japanese_titles() -> None:
    japanese = {
        "[Studio] Shiroi Tegami…": "[工房] 白い手紙… (原作)",
        "[Studio] Shiroi Tegami…Ni": "[工房] 白い手紙…弐 (原作)",
        "[Studio] Shiroi Tegami…San": "[工房] 白い手紙…参 (原作)",
    }
    _assert_order(list(japanese), japanese)


def test_lettered_parts_of_a_month_precede_its_extra() -> None:
    _assert_order(
        [
            "PaperMoth 2031.9 Part A [AI Generated]",
            "PaperMoth 2031.9 Part B [AI Generated]",
            "PaperMoth 2031.9 Gif (to .webp) [AI Generated]",
        ]
    )


def test_first_volume_with_another_catalogue_number_leads() -> None:
    _assert_order(
        [
            "(Fest51) [Studio] KM 28 Paper Cranes (Parody)",
            "(Fest52) [Studio] KM 29 Paper Cranes 2 (Parody)",
            "(C81) [Studio] KM 31 Paper Cranes 4 (Parody)",
            "(C82) [Studio] KM 32 Paper Cranes 5 (Parody)",
        ]
    )


def test_first_volume_with_a_long_subtitle_leads() -> None:
    _assert_order(
        [
            "[Studio] Mountain Diary ~ The first climb of the whole spring ~",
            "[Studio] Mountain Diary 2 ~ Visiting the ridge ~",
            "[Studio] Mountain Diary 3 ~ King of the hills ~",
        ]
    )


def test_side_story_with_a_subtitle_does_not_displace_volume_one() -> None:
    _assert_order(
        [
            "[Studio] Quiet Harbor 1",
            "[Studio] Quiet Harbor 2",
            "[Studio] Quiet Harbor ~ Night Extra ~",
        ]
    )


def test_later_numbers_break_ties_between_parts_of_one_chapter() -> None:
    _assert_order(
        [
            "[Studio] Kite and Lamb Ch.1 Part 1",
            "[Studio] Kite and Lamb Ch.1 Part 2",
            "[Studio] Kite and Lamb Ch.1 Part 3",
            "[Studio] Kite and Lamb Ch. 2",
        ]
    )


def test_ordinals_middle_dot_kanji_and_suffix_marks_follow_their_number() -> None:
    _assert_order(
        [
            "[Studio] Paper Life",
            "[Studio] Paper Life 2nd Lesson",
            "[Studio] Paper Life 3rd Vacation",
            "[Studio] Paper Life 5th Relation",
        ]
    )
    _assert_order(["[Studio] 蓮の庭", "[Studio] 蓮の庭・五", "[Studio] 蓮の庭・六"])
    _assert_order(
        [
            "[Studio] Tide Note 4a",
            "[Studio] Tide Note 4b",
            "[Studio] Tide Note 5 Summer Room",
            "[Studio] Tide Note 5+",
        ]
    )


def test_unnumbered_copies_sit_between_an_explicit_first_volume_and_the_second() -> None:
    members = [
        _local(1, "[Studio] Tidal Song"),
        _local(2, "[Studio] Tidal Song [Colored]"),
        _local(3, "[Studio] Tidal Song II"),
        _local(4, "[Studio] Tidal Song I"),
    ]
    assert [member.id for member in sort_series_members(members)] == [4, 1, 2, 3]


def test_a_half_volume_does_not_count_as_the_first() -> None:
    _assert_order(["[Studio] Cloud Path", "[Studio] Cloud Path 1.5", "[Studio] Cloud Path 3"])


@pytest.mark.parametrize("first", ["[Studio] Sunday Walks", "[Studio] Sunday Walks Part 0"])
def test_side_story_does_not_join_volume_one_when_a_first_exists(first: str) -> None:
    _assert_order(
        [first, "[Studio] Sunday Walks 2", "[Studio] Sunday Walks ~ A neighbour's case ~"]
    )


def test_long_digit_suffix_is_not_the_unnumbered_first_volume() -> None:
    _assert_order(["[Studio] 灯台守", "[Studio] 灯台守2", "[Studio] 灯台守_2512"])


def test_extra_of_the_same_volume_or_month_follows_the_plain_one() -> None:
    _assert_order(["[Studio] Harbor Muse - 1", "[Studio] Harbor Muse - 1 - Animations"])
    _assert_order(["[Studio] 2031.11 [1]", "[Studio] 2031.11 Animated (WEBP)"])


def test_daiji_compounds_and_parenthesised_source_are_read_correctly() -> None:
    _assert_order(["[Studio] 庭の話 弐", "[Studio] 庭の話 十壱", "[Studio] 庭の話 十弐"])
    _assert_order(
        [
            "[Studio] Lake Story (Lake Soushuuhen) 1",
            "[Studio] Lake Story 2",
            "[Studio] Lake Story Soushuuhen 1",
        ]
    )


def test_unnumbered_first_volume_with_wrapped_subtitle_leads() -> None:
    _assert_order(
        [
            "[Studio] Night Ferry -The first crossing-",
            "[Studio] Night Ferry 2 -Second crossing-",
            "[Studio] Night Ferry 3 -Third crossing-",
        ]
    )


def test_bare_range_compilation_does_not_displace_the_first_volume() -> None:
    _assert_order(["[Studio] Snow Cabin", "[Studio] Snow Cabin 1-2", "[Studio] Snow Cabin 2"])


def test_month_and_day_after_a_shared_prefix_is_a_date_not_a_volume() -> None:
    _assert_order(
        [
            "Maker_Box 07-03 lantern",
            "Maker_Box 07-08 river",
            "Maker_Box 07-19 meadow",
            "Maker_Box 07-23 harbor",
        ]
    )


def test_single_trailing_number_in_a_date_named_series_stays_on_its_date() -> None:
    _assert_order(
        [
            "Daily 2032.01",
            "Daily 2032.01 lake walk 2",
            "Daily 2032.1.2",
            "Daily 2032.1.3",
        ]
    )


def test_title_reduced_to_an_id_still_leads_its_numbered_followups() -> None:
    _assert_order(["(1000001) [Studio]", "(1000001) [Studio] 2", "(1000001) [Studio] 3"])


def test_separately_titled_extra_of_a_month_follows_its_parts() -> None:
    _assert_order(
        [
            "Willow (20000001) 2032.5 [Part 1]",
            "Willow (20000001) 2032.5 [Part 2]",
            "2032.05 Animated WEBP",
        ]
    )


def test_fraction_and_numbered_collection_parts_read_the_leading_number() -> None:
    _assert_order(["[Studio] Bay Log 1/3", "[Studio] Bay Log 2/3", "[Studio] Bay Log 3/3"])
    _assert_order(
        [
            "[Studio] Bay Box 1",
            "[Studio] Bay Box 2 Part 1",
            "[Studio] Bay Box 2 Part 2",
            "[Studio] Bay Box 3",
        ]
    )


def test_release_date_in_brackets_does_not_hide_the_unnumbered_first_volume() -> None:
    _assert_order(
        ["[Studio] Reed Field [2022-10-31]", "[Studio] Reed Field 2", "[Studio] Reed Field 3"]
    )


def test_plain_date_title_precedes_longer_titles_of_the_same_month() -> None:
    _assert_order(["2031.12", "2031.12 Animated"])


def test_complete_book_is_not_placed_between_its_two_halves() -> None:
    _assert_order(
        [
            "[Studio] Fern Gate",
            "[Studio] Fern Gate [1/2]",
            "[Studio] Fern Gate [2/2]",
        ]
    )


@pytest.mark.parametrize("finale", ["~END~", "Final", "完", "Complete"])
def test_finale_follows_the_numbered_volumes_of_its_work(finale: str) -> None:
    _assert_order(
        [
            "[Studio] Moss Lamp",
            "[Studio] Moss Lamp II",
            "[Studio] Moss Lamp III",
            f"[Studio] Moss Lamp {finale}",
        ]
    )


@pytest.mark.parametrize(
    "titles",
    [
        ["[Studio] Tin Kite 1", "[Studio] Tin Kite 2", "[Studio] Tin Kite 完"],
        ["[Studio] Tin Kite", "[Studio] Tin Kite ~END~"],
        ["[Studio] Tin Kite", "[Studio] Tin Kite II", "[Studio] Tin Kite III END"],
        ["[Studio] Tin Kite 100", "[Studio] Tin Kite 101", "[Studio] Tin Kite END"],
        [
            "[Studio] Tin Kite 1",
            "[Studio] Tin Kite 2",
            "[Studio] Tin Kite END",
            "[Studio] Tin Kite Soushuuhen",
        ],
        ["[Studio] Tin Kite", "[Studio] Tin Kite 2", "[Studio] Tin Kite ~Last Dusk~ END"],
    ],
)
def test_finale_is_placed_by_its_number_or_after_the_numbered_volumes(titles: list[str]) -> None:
    _assert_order(titles)


def test_title_that_naturally_ends_in_end_still_leads_its_series() -> None:
    _assert_order(["[Studio] Quiet End", "[Studio] Quiet End 2", "[Studio] Quiet End 3"])


def test_prefixed_duplicate_first_volume_stays_beside_its_namesake() -> None:
    first = "[灯台工房] 海辺の灯り。-静かな港で暮らすまで- [中国翻訳]"
    english = "[Lantern Works] Umibe no Akari -Until the Quiet Harbor- [EN]"
    second = "[Lantern Works] Umibe no Akari 2 -Until the Quiet Harbor- [EN]"
    members = [
        _local(1, f"1234567-{first}"),
        _local(2, second, title_jpn="[灯台工房] 海辺の灯り。2 -静かな港で暮らしてから- [中国翻訳]"),
        _local(3, english, title_jpn=first),
    ]
    assert _titles(members) == [f"1234567-{first}", english, second]


@pytest.mark.parametrize(
    "titles",
    [
        ["[Studio] Harbor: Quiet Tide", "[Studio] Harbor 2", "[Studio] Harbor 3 Quiet Tide"],
        ["[Studio] Harbor: Quiet Tide", "[Studio] Harbor 2 Quiet Tide", "[Studio] Harbor 3"],
    ],
)
def test_loosely_numbered_volume_sharing_the_subtitle_keeps_its_number(titles: list[str]) -> None:
    _assert_order(titles)


def test_members_without_a_readable_stem_are_not_the_same_first_volume() -> None:
    _assert_order(
        ["[Studio] Harbor - Quiet Tide", "[Studio] Harbor 2", "[Studio] [DL版]"],
        japanese={"[Studio] Harbor - Quiet Tide": "[Studio] [DL版]"},
    )
