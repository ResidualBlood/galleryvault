"""Series author gate (docs/specs/dedup-series.md §3.6 rule 1, assertion 9)."""

from galleryvault.db.models import Gallery
from galleryvault.services.series import (
    GalleryFeatures,
    calculate_series_score,
    cluster_series,
    gallery_authors,
)

PARODY = [("parody", "made up show")]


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
