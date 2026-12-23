"""What the user ignored stays ignored, in any order of events (spec §7).

Every gallery here is made up; the title scan and the relations are the real
ones.  Each test runs in a throwaway database and skips when none is reachable.
"""

from datetime import datetime
from itertools import combinations

import pytest
from sqlalchemy import select, update
from test_dedup_decisions import (
    CROSS,
    DECISIONS,
    FAVORITES,
    REVOKE,
    api,
    versions,
)

from galleryvault.app.dependencies import get_task_manager
from galleryvault.db.models import DuplicateGroup, Gallery
from galleryvault.db.repositories import dedup_decisions
from galleryvault.db.repositories.galleries_transfer import transfer_user_data
from galleryvault.services import duplicates as title_engine
from galleryvault.services.maintain import favorite_duplicates

__all__ = ["api"]


def pairs(*gids: int) -> dict[tuple[int, int], str]:
    return {pair: "distinct" for pair in combinations(sorted(gids), 2)}


async def library(api, *gids: int, favorited: bool = False) -> None:
    await api.fill(books=versions(*gids, favorited=favorited), clouds=())
    await api.settle()


async def scan(api) -> None:
    await title_engine.scan_library_cross_gid_groups(api.factory)


async def verdicts(api) -> dict[tuple[int, int], str]:
    return {pair: verdict for pair, (verdict, _) in (await api.decisions()).items()}


async def dismiss_in_title(api, action: str = "dismiss") -> None:
    api.use("title")
    (group,) = (await api.get(CROSS, status="open" if action == "dismiss" else "dismissed"))[
        "groups"
    ]
    await api.post(f"{CROSS}/{group['id']}/{action}")


def group_body(api_gids, *, key="version:10") -> dict:
    return {"group_key": key, "scope": "library", "member_count": len(api_gids)}


# -- round trips (§10 assertion 11) ---------------------------------------------


async def test_ignored_under_title_stays_ignored_under_content(api) -> None:
    await library(api, 10, 11, 12)
    await scan(api)
    await dismiss_in_title(api)

    api.use("content")

    assert await api.decisions() == {pair: ("distinct", "user") for pair in pairs(10, 11, 12)}
    assert await api.cross() == []
    assert await api.cross("dismissed") == [[10, 11, 12]]


async def test_ignored_under_content_is_ignored_after_switching_back(api) -> None:
    await library(api, 10, 11, 12)
    await scan(api)
    api.use("content")

    await api.post(DECISIONS, {"verdict": "distinct", **group_body([10, 11, 12])})

    # the old row follows at once, without a scan
    assert await api.old_rows() == [([10, 11, 12], "dismissed")]
    api.use("title")
    assert await api.cross() == []
    assert await api.cross("dismissed") == [[10, 11, 12]]
    await scan(api)
    assert await api.cross() == []
    assert await api.old_rows() == [([10, 11, 12], "dismissed")]


async def test_a_group_first_seen_by_the_title_scan_after_a_content_ignore(api) -> None:
    await library(api, 10, 11)
    api.use("content")
    await api.post(DECISIONS, {"verdict": "distinct", "gids": [10, 11]})

    api.use("title")
    await scan(api)

    assert await api.old_rows() == [([10, 11], "dismissed")]
    assert await api.cross() == []


async def test_restoring_under_either_engine_restores_under_the_other(api) -> None:
    await library(api, 10, 11)
    await scan(api)
    await dismiss_in_title(api)

    api.use("content")
    await api.post(REVOKE, group_body([10, 11]))
    api.use("title")
    assert await api.cross() == [[10, 11]]
    await scan(api)
    assert await api.cross() == [[10, 11]]

    api.use("content")
    await api.post(DECISIONS, {"verdict": "distinct", **group_body([10, 11])})
    await dismiss_in_title(api, "restore")
    await scan(api)
    assert await api.cross() == [[10, 11]]
    api.use("content")
    assert await api.cross() == [[10, 11]]
    assert await api.decisions() == {}


async def test_the_title_scan_does_not_rewrite_rows_under_the_content_engine(api) -> None:
    await library(api, 10, 11)
    await scan(api)
    api.use("content")
    await api.put(versions(12)[0])

    await scan(api)

    assert await api.old_rows() == [([10, 11], "open")]


# -- old dismissals that have no decision yet (§10 assertion 20) -------------


@pytest.mark.parametrize("new_member", [False, True])
async def test_a_scan_that_runs_before_the_import_keeps_the_dismissal(api, new_member) -> None:
    await library(api, *((10, 11, 12) if new_member else (10, 11)))
    await api.old_group([10, 11])

    await scan(api)

    assert await verdicts(api) == pairs(10, 11)
    # The made-up key matches no scanned group, so the old row stays as it was.
    rows = [([10, 11], "dismissed")] + ([([10, 11, 12], "open")] if new_member else [])
    assert await api.old_rows() == rows
    api.use("content")
    (shown,) = (await api.get(CROSS))["groups"] if new_member else ({"links": []},)
    assert [(link["gid_a"], link["gid_b"]) for link in shown["links"]] == (
        [(10, 12), (11, 12)] if new_member else []
    )
    api.use("title")
    before = await api.decisions()
    await scan(api)
    assert await api.decisions() == before


async def test_a_favourite_dismissal_counts_for_the_library_group(api) -> None:
    await library(api, 10, 11)
    await api.old_group([10, 11], kind="favorites")

    await scan(api)

    assert await api.old_rows() == [([10, 11], "dismissed")]


async def dismissed_by_old_code_then_grown(api) -> None:
    """The scanned row itself, dismissed with no decisions, about to be rewritten."""
    await library(api, 10, 11)
    await scan(api)
    async with api.factory() as session, session.begin():
        await session.execute(update(DuplicateGroup).values(status="dismissed"))
    await api.put(versions(10, 11, 12)[2])
    await api.settle()


async def test_rewriting_a_dismissed_row_imports_its_pairs_first(api) -> None:
    await dismissed_by_old_code_then_grown(api)

    await scan(api)

    assert await api.old_rows() == [([10, 11, 12], "open")]
    assert await verdicts(api) == pairs(10, 11)


async def test_a_failed_import_rolls_the_whole_scan_back(api, monkeypatch) -> None:
    await dismissed_by_old_code_then_grown(api)
    real = dedup_decisions.import_dismissed_groups

    async def broken(session) -> int:
        await real(session)
        raise RuntimeError("import failed")

    monkeypatch.setattr(dedup_decisions, "import_dismissed_groups", broken)
    await scan(api)
    assert await api.old_rows() == [([10, 11], "dismissed")]
    assert await api.decisions() == {}

    monkeypatch.setattr(dedup_decisions, "import_dismissed_groups", real)
    await scan(api)
    assert await api.old_rows() == [([10, 11, 12], "open")]
    assert await verdicts(api) == pairs(10, 11)


async def test_the_favourites_scan_keeps_dismissals_the_same_way(api, monkeypatch) -> None:
    await library(api, 10, 11, favorited=True)
    await api.old_group([10, 11])
    await favorite_duplicates.run_duplicates_scan()

    assert await api.old_rows("favorites") == [([10, 11], "dismissed")]
    assert await verdicts(api) == pairs(10, 11)


async def test_the_favourites_scan_writes_its_groups_into_the_jsonb_column(api) -> None:
    """The package hands ``first_seen_at`` over as a ``datetime``, which is not JSON."""
    await library(api, 10, 11, favorited=True)

    await favorite_duplicates.run_duplicates_scan()

    state = get_task_manager().duplicates_state
    assert (state["stage"], state["last_error"]) == ("done", None)
    async with api.factory() as session:
        row = await session.scalar(
            select(DuplicateGroup).where(DuplicateGroup.kind == "favorites")
        )
    seen = [datetime.fromisoformat(item["first_seen_at"]) for item in row.payload["items"]]
    assert len(seen) == 2


# -- partial restore, new galleries, new versions --------------------------------


async def test_restoring_part_of_a_group_leaves_the_rest_ignored(api) -> None:
    await library(api, 10, 11, 12)
    await scan(api)
    await dismiss_in_title(api)
    await api.old_group([11, 12], key="other|pair")
    api.use("content")

    await api.post(REVOKE, {"gids": [10, 11]})

    assert await api.cross() == [[10, 11]]
    assert await api.cross("dismissed") == [[10, 11, 12]]
    assert await api.old_rows() == [([10, 11, 12], "open"), ([11, 12], "dismissed")]
    api.use("title")
    await scan(api)
    assert await api.old_rows() == [([10, 11, 12], "open"), ([11, 12], "dismissed")]
    assert await verdicts(api) == {(10, 12): "distinct", (11, 12): "distinct"}
    api.use("content")
    assert await api.cross() == [[10, 11]]


async def test_a_new_gallery_brings_only_new_pairs(api) -> None:
    await library(api, 10, 11)
    await scan(api)
    await dismiss_in_title(api)

    await api.put(versions(12)[0])
    await api.settle()
    await scan(api)

    assert await api.old_rows() == [([10, 11, 12], "open")]
    api.use("content")
    (group,) = (await api.get(CROSS))["groups"]
    assert [(x["gid_a"], x["gid_b"]) for x in group["links"]] == [(10, 12), (11, 12)]


async def replace_gallery(api, old: int, new: int) -> None:
    """What a version update does: a new row and gid, the user's data moved over."""
    await api.put(versions(new)[0])
    async with api.factory() as session, session.begin():
        await transfer_user_data(session, api.ids[old], api.ids[new], old, new)
        await session.execute(update(Gallery).where(Gallery.id == api.ids[old]).values(trashed=True))


async def test_a_new_version_of_a_gallery_stays_ignored(api) -> None:
    await library(api, 10, 11)
    await scan(api)
    await dismiss_in_title(api)

    await replace_gallery(api, 11, 13)
    await api.settle()
    await scan(api)

    assert await api.cross() == []
    api.use("content")
    assert await api.cross() == []
    assert (await verdicts(api))[(10, 13)] == "distinct"


async def test_ignoring_on_one_page_hides_the_same_pair_on_the_other(api) -> None:
    await library(api, 10, 11, favorited=True)
    await scan(api)
    await favorite_duplicates.run_duplicates_scan()

    await dismiss_in_title(api)

    assert await api.old_rows("favorites") == [([10, 11], "dismissed")]
    assert (await api.get(f"{FAVORITES}/status"))["groups"] == []
    assert [entry["gids"] for entry in await api.get(f"{FAVORITES}/ignored")] == [[10, 11]]
