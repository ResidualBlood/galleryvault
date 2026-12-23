"""Series author gate (docs/specs/dedup-series.md §3.6 rule 1, assertion 9)."""

import random
from itertools import combinations, permutations

from galleryvault.db.models import Gallery
from galleryvault.services.series import (
    GalleryFeatures,
    authors_conflict,
    calculate_series_score,
    cluster_series,
    gallery_authors,
)

PARODY = [("parody", "made up show")]
CIRCLE = [("group", "harbor club")]


def feat(
    local_id: int, title: str, tags: list[tuple[str, str]] | None = None
) -> GalleryFeatures:
    return GalleryFeatures(
        Gallery(id=local_id, gid=1000 + local_id, title=title), tags or []
    )


def ids(clusters: list[list[GalleryFeatures]]) -> list[list[int]]:
    return [[f.local_id for f in members] for members in clusters]


def test_gallery_authors_is_artist_tags_plus_parsed_title() -> None:
    tags = [("artist", "Tag Name"), ("group", "Some Circle")]
    assert gallery_authors("[Circle (Writer)] Quiet Harbor 1", None, tags) == {
        "writer",
        "tag name",
    }
    assert gallery_authors(None, "[Writer] Quiet Harbor", []) == {"writer"}
    assert gallery_authors("Quiet Harbor", None, []) == set()


def test_different_authors_are_not_joined_by_same_title_and_parody() -> None:
    a = feat(1, "[Alpha] Quiet Harbor 1", PARODY)
    b = feat(2, "[Beta] Quiet Harbor 2", PARODY)
    # The score alone connects them (exact core + parody); only the gate stops it.
    assert calculate_series_score(a, b)[1] is True

    clusters, blocked = cluster_series([a, b])

    assert clusters == []
    assert blocked == 1


def test_gate_applies_when_one_side_only_has_a_parsed_title_author() -> None:
    parsed_only = feat(1, "[Alpha] Quiet Harbor 1", PARODY)
    tag_only = feat(2, "Quiet Harbor 2", [("artist", "beta"), *PARODY])
    assert calculate_series_score(parsed_only, tag_only)[1] is True

    assert cluster_series([parsed_only, tag_only]) == ([], 1)


def test_tag_author_matching_the_parsed_author_is_not_a_conflict() -> None:
    parsed_only = feat(1, "[Alpha] Quiet Harbor 1")
    tag_only = feat(2, "Quiet Harbor 2", [("artist", "alpha")])

    clusters, blocked = cluster_series([parsed_only, tag_only])

    assert ids(clusters) == [[1, 2]]
    assert blocked == 0


def test_shared_circle_overrides_different_authors() -> None:
    circle = [("group", "harbor club"), *PARODY]
    a = feat(1, "[Alpha] Quiet Harbor 1", circle)
    b = feat(2, "[Beta] Quiet Harbor 2", circle)

    clusters, blocked = cluster_series([a, b])

    assert ids(clusters) == [[1, 2]]
    assert blocked == 0


def test_a_gallery_without_authors_is_not_blocked() -> None:
    clusters, blocked = cluster_series(
        [feat(1, "[Alpha] Quiet Harbor 1"), feat(2, "Quiet Harbor 2", PARODY)]
    )

    assert blocked == 0
    assert ids(clusters) == [[1, 2]]


def test_cloud_items_go_through_the_same_gate() -> None:
    local = feat(1, "[Alpha] Quiet Harbor 1", PARODY)
    cloud = GalleryFeatures(
        None, PARODY, gid=55, title="[Beta] Quiet Harbor 2", is_local=False
    )

    assert cluster_series([local, cloud]) == ([], 1)


def test_clusters_do_not_depend_on_input_order() -> None:
    feats = [
        feat(1, "[Alpha] Quiet Harbor 1", PARODY),
        feat(2, "[Beta] Quiet Harbor 2", PARODY),
        feat(10, "[Alpha] Quiet Harbor 3", PARODY),
        feat(11, "[Beta] Quiet Harbor 4", PARODY),
    ]

    forward = cluster_series(feats)
    backward = cluster_series(feats[::-1])

    assert ids(forward[0]) == ids(backward[0]) == [[1, 10], [2, 11]]
    assert forward[1] == backward[1] == 4


def test_a_japanese_and_a_romanised_name_count_as_different_authors() -> None:
    """Kept deliberately: nothing tells whether the two are one person, and
    letting such pairs join only added different authors to series."""
    a = feat(1, "[Alpha] Quiet Harbor 1", PARODY)
    b = feat(2, "[アルファ] Quiet Harbor 2", PARODY)
    assert calculate_series_score(a, b)[1] is True
    clusters, blocked = cluster_series([a, b])
    assert (ids(clusters), blocked) == ([], 1)


def test_a_gallery_without_authors_does_not_bridge_two_authors() -> None:
    feats = [
        feat(1, "[Alpha] Quiet Harbor 1", PARODY),
        feat(2, "Quiet Harbor 2", PARODY),
        feat(3, "[Beta] Quiet Harbor 3", PARODY),
    ]

    clusters, blocked = cluster_series(feats)

    # Equal evidence on both sides: the first gallery by id wins.
    assert ids(clusters) == [[1, 2]]
    assert blocked == 2


def test_a_gallery_without_authors_joins_the_side_with_more_evidence() -> None:
    feats = [
        feat(1, "[Alpha] Quiet Harbor 1", PARODY),
        feat(2, "Quiet Harbor 2", [*CIRCLE, *PARODY]),
        feat(3, "[Beta] Quiet Harbor 3", [*CIRCLE, *PARODY]),
    ]

    assert ids(cluster_series(feats)[0]) == [[2, 3]]


def test_a_collaboration_does_not_join_its_two_authors() -> None:
    feats = [
        feat(1, "[Alpha] Quiet Harbor 1"),
        feat(2, "Quiet Harbor 2", [("artist", "alpha"), ("artist", "beta")]),
        feat(3, "[Beta] Quiet Harbor 3"),
    ]

    assert ids(cluster_series(feats)[0]) == [[1, 2]]


def test_each_gallery_without_authors_follows_its_own_best_evidence() -> None:
    """The two without authors match each other best, but each has a stronger
    case for one author than the other has."""
    series_tag = ("other", "multi-work series")
    feats = [
        feat(1, "[Alpha] Quiet Harbor 1", CIRCLE),
        feat(2, "Quiet Harbor 2", [series_tag, *CIRCLE]),
        feat(3, "Quiet Harbor 3", [series_tag, *PARODY]),
        feat(4, "[Beta] Quiet Harbor 4", PARODY),
    ]

    for order in permutations(feats):
        assert ids(cluster_series(order)[0]) == [[1, 2], [3, 4]]


def _random_library(rng: random.Random) -> list[GalleryFeatures]:
    bylines = ["[Alpha] ", "[Beta] ", "[Gamma] ", "", ""]
    tag_sets = [
        [],
        PARODY,
        [*CIRCLE, *PARODY],
        [("artist", "alpha"), ("artist", "beta"), *PARODY],
        [("other", "multi-work series"), *CIRCLE],
    ]
    return [
        feat(
            i,
            rng.choice(bylines)
            + rng.choice(["Quiet Harbor", "Silver Orchard"])
            + f" {i}",
            rng.choice(tag_sets),
        )
        for i in range(1, rng.randint(3, 14))
    ]


def test_no_series_mixes_different_authors_whatever_the_input_order() -> None:
    rng = random.Random(36)
    for _ in range(300):
        books = _random_library(rng)
        clusters, blocked = cluster_series(books)
        for members in clusters:
            assert not any(authors_conflict(a, b) for a, b in combinations(members, 2))

        shuffled = rng.sample(books, len(books))
        again = cluster_series(shuffled)
        assert (ids(again[0]), again[1]) == (ids(clusters), blocked)
        # Still so with a book fewer.
        fewer = shuffled[1:]
        assert ids(cluster_series(fewer)[0]) == ids(cluster_series(fewer[::-1])[0])


def test_a_gallery_without_authors_ends_up_with_its_best_authored_match() -> None:
    rng = random.Random(63)
    for _ in range(300):
        books = _random_library(rng)
        home = {
            f.local_id: n
            for n, members in enumerate(cluster_series(books)[0])
            for f in members
        }
        for book in (b for b in books if not b.artists):
            matches = [
                (-score, other.local_id)
                for other in books
                if other.artists
                for score, can_edge in [calculate_series_score(book, other)]
                if can_edge
            ]
            if matches:
                assert home[book.local_id] == home[min(matches)[1]]
