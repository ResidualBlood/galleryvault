import pytest

from galleryvault.db.models import Gallery
from galleryvault.services.series import (
    GalleryFeatures,
    cluster_series,
    compute_cluster_match_key,
    determine_group_name,
)
from galleryvault.services.series_titles import split_title


def feat(local_id, title, title_jpn=None, tags=None, category="doujinshi"):
    gallery = Gallery(
        id=local_id,
        gid=1000 + local_id,
        title=title,
        title_jpn=title_jpn,
        category=category,
    )
    return GalleryFeatures(gallery, tags or [])


def library(*titles, category="doujinshi"):
    return [feat(n, title, category=category) for n, title in enumerate(titles, 1)]


def grouped(feats):
    return [[f.local_id for f in members] for members in cluster_series(feats)[0]]


@pytest.mark.parametrize(
    "titles",
    [
        ("[Painter] Lantern Sisters (Jou)", "[Painter] Lantern Sisters (Ge) [某某汉化组]"),
        ("[Painter] Lantern Sisters! (Joukan)", "[Painter] Lantern Sisters!- (Gekan)"),
        ("[Painter] 灯の少女_浴衣_（上半）", "[Painter] 灯の少女_浴衣_（下半）"),
        (
            "[Painter] Amber Harbor ~Sleeping Lesson~ 03",
            "[Painter] Amber Harbor ~Waking Lesson~ 04",
        ),
        (
            "[Painter] Gleam Mix EX 15 Harbor Days (Some Franchise)",
            "[Painter] GLEAMMIX EX18 Orchard Soushuuhen (Other Franchise)",
        ),
    ],
)
def test_part_markers_in_brackets_after_subtitles_and_glued_to_ex(titles):
    assert grouped(library(*titles)) == [[1, 2]]


@pytest.mark.parametrize(
    "titles",
    [
        (
            "[Kiln (Painter)] Aoi Watashi 1 [Chinese] [某某汉化组]",
            "[Kiln (Painter)] Aoi Watashi 2 [Chinese] [某某汉化组]",
        ),
        (
            "(C76) [Kiln (Painter)] Kumo (Some Franchise)",
            "(C78) [Kiln (Painter)] Kumo 2 (Some Franchise)",
        ),
        (
            "[Painter] Paper Moon 2 -Morning Side- | 纸月亮 2",
            "[Painter] Paper Moon 3 -Evening Side- | 纸月亮 3",
        ),
        (
            "[Painter] Nagisa ~Spring~ (COMIC Example 2020-01) [Chinese]",
            "[Painter] Nagisa 2 ~Summer~ (COMIC Example 2020-03) [Chinese]",
        ),
        ("[Painter] Tsukiyo Zenpen [Digital]", "[Painter] Tsukiyo Kouhen [Digital]"),
        ("[Painter] 灯り (Some Franchise)", "[Painter] 灯り その2 (Some Franchise)"),
        ("[Painter] 灯り", "[Painter] 灯り II"),
        ("[Painter] Hinata Nikki 6 [Chinese]", "[Painter] Hinata Nikki 6.5 [Chinese]"),
        ("[Painter] Hinata Nikki", "[Painter] Hinata Nikki Soushuuhen [Chinese]"),
        (
            "[Painter] Kaze Monogatari 2 Natsuyasumi Hen",
            "[Painter] Kaze Monogatari 3 Fuyuyasumi Hen",
        ),
    ],
)
def test_volumes_are_found_before_brackets_translations_and_subtitles(titles):
    assert grouped(library(*titles)) == [[1, 2]]


def test_either_title_can_carry_the_volume():
    first = feat(1, "[Painter] Hoshi no Uta [Chinese]", "[絵描き] 星の歌 [中国翻訳]")
    second = feat(2, "[Painter] The Song Goes On [Chinese]", "[絵描き] 星の歌2 [中国翻訳]")

    assert grouped([first, second]) == [[1, 2]]


def test_a_gid_prefix_is_not_an_author():
    feats = library(
        "[Painter] Night Ferry [中国翻訳]",
        "2759000-[Painter] Night Ferry 2 [中国翻訳]",
    )

    assert feats[1].parsed_artist == "painter"
    assert grouped(feats) == [[1, 2]]


def test_a_name_before_a_month_day_is_the_author():
    feats = library(
        "ZZQA 10-13 Some Heroine [AI Generated]",
        "ZZQA 10-20 Another Heroine [AI Generated]",
        "ZZQA 11-02 Third Heroine [AI Generated]",
        category="misc",
    )

    assert {f.parsed_artist for f in feats} == {"zzqa"}
    assert grouped(feats) == [[1, 2]]


def test_dated_sets_group_by_author_and_month():
    feats = library(
        "[Miru] 2026.3.2 Alpha [AI Generated]",
        "[Miru] 2026.3.20 Beta [AI Generated]",
        "[Miru] 2026/3/21 Gamma [AI Generated]",
        "[Miru] 2026.1.5 Delta [AI Generated]",
        "[Miru] 2026.1 Epsilon [AI Generated] [Part 2]",
        "[Miru] 2026.10.2 Zeta [AI Generated]",
        "[Miru] 2026.11.3 Eta [AI Generated]",
        "[Miru] 2026.11 [AI Generated] [Part 1]",
        "[Sora] 2026.3.2 Alpha [AI Generated]",
        category="misc",
    )

    assert grouped(feats) == [[1, 2, 3], [4, 5], [7, 8]]


def test_a_month_without_a_year_stays_apart_from_dated_months():
    feats = library(
        "[Miru] 04-19 Alpha",
        "[Miru] 4.21 Beta",
        "[Miru] 2026.4.19 Gamma",
        "[Miru] 2026.4.20 Delta",
        category="misc",
    )

    assert grouped(feats) == [[1, 2], [3, 4]]


@pytest.mark.parametrize(
    "titles, name",
    [
        (
            (
                "(C90) [Kiln (Painter)] Paper Moon 18 [中国翻訳] [DL版]",
                "(C91) [Kiln (Painter)] Paper Moon 19 [中国翻訳] [DL版]",
            ),
            "Paper Moon",
        ),
        (
            (
                "[Painter] Paper Moon 2 -Morning Side- | 纸月亮 2 [Chinese]",
                "[Painter] Paper Moon 3 -Evening Side- | 纸月亮 3 [Chinese]",
            ),
            "Paper Moon",
        ),
    ],
)
def test_the_name_is_the_readable_stem(titles, name):
    assert determine_group_name(library(*titles)) == name


def test_the_name_prefers_the_japanese_title():
    feats = [
        feat(1, "[Painter] Tomoshibi", "[絵描き] 灯火 [中国翻訳]"),
        feat(2, "[Painter] Tomoshibi 2", "[絵描き] 灯火2 (原作) [中国翻訳]"),
    ]

    assert determine_group_name(feats) == "灯火"


def test_a_dated_series_is_named_after_author_and_month():
    feats = library("[Miru] 2026.3.2 Alpha", "[Miru] 2026.3.20 Beta", category="misc")
    undated = library("[Miru] 3.2 Alpha", "[Miru] 3.20 Beta", category="misc")

    assert determine_group_name(feats) == "Miru 2026.03"
    assert determine_group_name(undated) == "Miru 3月"


def test_when_the_two_titles_name_different_years_the_romanised_one_decides():
    feats = [
        feat(n, f"[Miru] 2025.01 Part {n}", f"[Miru] 2024.01 合集 {n}", category="misc")
        for n in (1, 2)
    ]
    feats.append(feat(3, "[Miru] 2024.01 Alpha", category="misc"))
    feats.append(feat(4, "[Miru] 2025.01 Beta", category="misc"))

    clusters = cluster_series(feats)[0]

    assert grouped(feats) == [[1, 2, 4]]
    assert determine_group_name(clusters[0]) == "Miru 2025.01"
    assert compute_cluster_match_key(clusters[0]) == "s::miru::date-2025-01"


@pytest.mark.parametrize(
    "titles, category",
    [
        (("[Painter] Some Heroine (Swimsuit)", "[Painter] Some Heroine (Bunny)"), "misc"),
        (("COMIC Example 2022-05 [Digital]", "COMIC Example 2022-06 [Digital]"), "manga"),
        (("COMIC Example Vol. 34", "COMIC Example Vol. 35"), "manga"),
        (("[Painter] Amber Road 2", "[Sculptor] Amber Road 3"), "doujinshi"),
        (("Omake 2", "Omake 3"), "doujinshi"),
        (("[Painter] Yuri", "[Painter] Yuri 3-nen Sei"), "doujinshi"),
    ],
)
def test_unrelated_works_stay_apart(titles, category):
    feats = [
        feat(
            n,
            title,
            tags=[("artist", "painter")] if title.startswith("COMIC") else [],
            category=category,
        )
        for n, title in enumerate(titles, 1)
    ]

    assert grouped(feats) == []


def test_a_prefix_never_splits_a_number():
    feats = library(
        "[Painter] Longwinded Room 2!",
        "[Painter] Longwinded Room 20-nin Shuugou",
        category="misc",
    )

    assert grouped(feats) == []


def test_various_is_the_circle_not_a_shared_author():
    feats = library(
        "[First Circle (Various)] Summer Goudou 1",
        "[Second Circle (Various)] Summer Goudou 2",
    )

    assert grouped(feats) == []


def test_a_platform_is_not_an_author():
    feats = library("[Pixiv] Someone (123456)", "[Fanbox] Another (654321)", category="misc")

    assert [f.parsed_artist for f in feats] == ["someone", "another"]


def test_a_creators_numbered_packs_group_but_platform_dumps_do_not():
    numbered = library("[patreon] someone (1)", "[patreon] someone (10)", category="misc")
    dumps = library("Fanbox | Someone", "[Pixiv] Someone (1234567)", category="misc")

    assert grouped(numbered) == [[1, 2]]
    assert grouped(dumps) == []


@pytest.mark.parametrize(
    "titles",
    [
        ("[Pixiv Fanbox] Somo (55500001)", "[Pixiv] somo (55500001)"),
        ("[Pixiv FANBOX] KB2 (10001)", "●PIXIV● KB2 [10001]"),
        ("[Fanbox] Someone", "Someone 图集"),
    ],
)
def test_dumps_named_only_after_their_artist_stay_apart(titles):
    assert grouped(library(*titles, category="misc")) == []


def test_a_page_count_is_not_a_volume():
    feats = library(
        "zzqa - Some Heroine (swimsuit) 244", "zzqa - Some Heroine (bunny) 302", category="misc"
    )

    assert grouped(feats) == []


def test_a_magazine_named_in_parentheses_does_not_make_the_work_a_magazine():
    feats = [
        feat(n, f"[Painter] Marmot Ch. {n}", f"[絵描き] マーモット{n} (コミックX 2013年{n}月号)")
        for n in (1, 2)
    ]

    assert grouped(feats) == [[1, 2]]


def test_a_version_never_brings_a_magazine_into_a_series():
    feats = library("[Painter] Marmot 1", "[Painter] Marmot 2", "COMIC Example 2022-05")

    clusters, _ = cluster_series(feats, [(1001, 1003)])

    assert [[f.local_id for f in members] for members in clusters] == [[1, 2]]


@pytest.mark.parametrize(
    "titles",
    [
        ("[Painter] Lamp ~Rain Story~ (3)", "[Painter] Lamp ~Rain Story~ (6)"),
        ("[Painter] Toshokan ~Kaikan~", "[Painter] Toshokan 2 ~Heikan~"),
        ("[Painter] Otouto to Tsuri | 钓鱼 1", "[Painter] Otouto to Tsuri 2 Kawa Hen"),
        ("[Painter] Tin Drum! Jou", "[Painter] Tin Drum! Ge"),
        ("[Painter] Bannin ~Lorem Hen~", "[Painter] Bannin ~Ipsum Hen~"),
        ("[Painter] Lantern (Set 1)", "[Painter] Lantern (Set 2)"),
        ("[Painter] Tanabata Day01", "[Painter] Tanabata Day02"),
        ("[Painter] Shisho Phase. 03", "[Painter] Shisho Phase. 05"),
        ("[Painter] Marigoldia", "[Painter] Marigoldia2"),
        ("[Painter] Panya Girl 1 P-san no Hon", "[Painter] Panya Girl 2 K-san no Hon"),
        ("[絵描き] 猫神さまの散歩拾", "[絵描き] 猫神さまの散歩 拾壱"),
    ],
)
def test_sequel_spellings_are_volumes(titles):
    assert grouped(library(*titles)) == [[1, 2]]


def test_a_first_volume_carrying_the_parody_joins_outside_doujin_categories():
    feats = library(
        "[Painter] Kotori (Some Franchise)",
        "[Painter] Kotori 2 (Some Franchise)",
        "[Painter] Kotori (Another Costume)",
        category="misc",
    )

    assert grouped(feats) == [[1, 2]]


def test_an_account_name_ending_in_digits_is_not_a_volume():
    feats = library(
        "[Fanbox] Quokka91 (2020-2021.1)", "[Fanbox] Quokka91 [2021.02-2021.07]", category="misc"
    )

    assert grouped(feats) == []


@pytest.mark.parametrize(
    "titles",
    [
        (
            "[Kiln (Painter)] Marmot Holiday Friday ~First Present~",
            "[Kiln (Painter)] Marmot Holiday Friday ~First Toy~",
        ),
        (
            "(C90) [Kiln (Painter)] Marmot to P (Some Franchise)",
            "(C93) [Kiln (Painter)] Marmot to P ~One Fine Day~ (Some Franchise)",
        ),
        ("[PIXIV] Somo Studio [24720000] [2]", "[PIXIV] Somo Studio [24720000] [3]"),
        ("[PIXIV] Somo Studio [24720000]", "[PIXIV] Somo Studio [24720000] [2]"),
    ],
)
def test_subtitles_and_bracketed_part_numbers_are_volumes(titles):
    assert grouped(library(*titles)) == [[1, 2]]


def test_a_dump_spanning_years_is_not_the_first_part():
    feats = library(
        "[Patreon] Somo [2021.03.01 - 2022.04.02]", "[Pixiv] Somo Part 2", category="misc"
    )

    assert grouped(feats) == []


@pytest.mark.parametrize(
    "titles",
    [
        (
            '[Kiln (Painter)] Marmot no Hanashi "Zenpen"',
            '[Kiln (Painter)] Marmot no Hanashi "Kouhen"',
        ),
        ("[Painter] 桃の話(上)", "[Painter] 桃の話(下)"),
        ("[Kiln (Painter)] Bright Marmot 2nd:Leap", "[Kiln (Painter)] Bright Marmot 4th:Leap"),
        ("[Kiln (Painter)] Marmot Note 4a", "[Kiln (Painter)] Marmot Note 4b"),
        (
            "[Kiln (Painter)] Marmot Tales CG Shuu No. 301!! Red",
            "[Kiln (Painter)] Marmot Tales CG Shuu No. 312!! Blue",
        ),
        (
            "(C83) [Kiln (Painter)] MARMOT PARADE37 (Some Franchise)",
            "(C95) [Kiln (Painter)] MARMOT PARADE 60 (Other Franchise)",
        ),
    ],
)
def test_more_volume_spellings(titles):
    assert grouped(library(*titles)) == [[1, 2]]


def test_identical_dumps_from_one_platform_keep_grouping():
    feats = library("[Pixiv] Somo (55500001)", "[Pixiv] Somo (55500001)", category="misc")

    assert grouped(feats) == [[1, 2]]


@pytest.mark.parametrize("suffix", ["[2021/05/03 - ]", "( - 2021.04)"])
def test_an_open_range_is_not_a_date(suffix):
    feat_ = library(f"[Painter] Marmot pack {suffix}", category="misc")[0]

    assert feat_.info.date == ""


@pytest.mark.parametrize(
    "titles",
    [
        ("[Kiln (Painter)] Marmot Love M", "[Kiln (Painter)] Marmot Love M2"),
        ("[Kiln (Painter)] Marmot-bi!", "[Kiln (Painter)] Marmot-bi!+"),
        ("[Kiln (Painter)] QZX-ART1 (Some Franchise)", "[Kiln (Painter)] QZX-Art2"),
        ("[Kiln (Painter)] MT-abc19", "[Kiln (Painter)] MT-abc 29"),
        (
            "[Painter] Marmot (Sun × Moon) (Animations)",
            "[Painter] Marmot (Sun x Moon) - 2 - (Animations)",
        ),
    ],
)
def test_sequel_markers_glued_to_the_name(titles):
    assert grouped(library(*titles)) == [[1, 2]]


@pytest.mark.parametrize(
    "titles",
    [
        (
            "[Painter] Kumo-gi! (WEEKLY Example 2022 No.17)",
            "[Painter] Kumo-gi!+ (WEEKLY Example 2022 No.18)",
        ),
        ("[Painter] Marmot Ribbon.", "[Painter] Motto! Marmot Ribbon."),
        ("[Painter] MARMOTA (Franchise)", "[Painter] MARMOTA ~School Days~ (Franchise)"),
    ],
)
def test_plus_and_motto_sequels(titles):
    assert grouped(library(*titles, category="manga")) == [[1, 2]]


@pytest.mark.parametrize(
    "title",
    [
        "Willow Fanbox [2024年6月14日-2031年01月01日]",
        "[Fanbox] willow [-2022-06-30]",
    ],
)
def test_a_dash_inside_a_date_range_bracket_does_not_name_an_author(title):
    assert "[" not in split_title(title)[0]


def test_a_dashed_work_before_an_omnibus_word_is_not_a_chapter_subtitle():
    feats = [
        feat(1, "[Lab (Maker)] NT Vol. 2"),
        feat(2, "[Lab (Maker)] NT - Another Soushuuhen", "[工房 (作者)] NT - 別の森の総集編"),
    ]

    assert grouped(feats) == []


@pytest.mark.parametrize(
    "titles, name",
    [
        (
            (
                "[Maker] 2032.02 ~ 2032.03 part1 [Colored]",
                "[Maker] 2032.02 ~ 2032.03 part2 [Colored]",
            ),
            "2032.02 ~ 2032.03 part1",
        ),
        (
            (
                "Patreon [ artist- Nova ] < made > (1)",
                "Patreon [ artist- Nova ] < made > (2)",
            ),
            "Nova",
        ),
    ],
)
def test_the_name_carries_no_square_brackets(titles, name):
    assert determine_group_name(library(*titles, category="misc")) == name
