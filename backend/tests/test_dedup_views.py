"""Groups read from relations and decisions (docs/specs/dedup-series.md §6.1, §8.3).

Every gallery here is made up; each test runs in a throwaway database and skips
when none is reachable.
"""

import pytest
from sqlalchemy import delete, update
from test_dedup_links import Book, Cloud, Library, pages
from test_series_plan import throwaway_database

from galleryvault.db.models import FavoriteItem, Gallery
from galleryvault.db.repositories.dedup_decisions import write_decisions
from galleryvault.services.dedup import views


@pytest.fixture
async def library():
    async with throwaway_database() as (engine, factory):
        yield Library(engine, factory)


async def decide(library, pair, verdict) -> None:
    async with library.factory() as session, session.begin():
        await write_decisions(session, [pair], verdict)


async def groups(library, scope="library", status="open") -> list[list[int]]:
    async with library.factory() as session:
        found = await views.load_groups(session, scope=scope, status=status)
    return [group.members for group in found]


async def links(library, scope) -> list[tuple[int, int]]:
    async with library.factory() as session:
        return [(x.a, x.b) for x in await views.load_links(session, scope=scope)]


async def set_flag(library, gid, **flags) -> None:
    """Trash or expunge without a worker round: the rows are still there."""
    async with library.factory() as session, session.begin():
        await session.execute(update(Gallery).where(Gallery.gid == gid).values(**flags))


async def test_library_takes_local_pairs_and_favorites_takes_favourites(library) -> None:
    await library.fill(
        books=[
            Book(10, pages("a", 9), favorited=True),
            Book(11, pages("a", 9), favorited=True),
            Book(20, pages("b", 9)),
            Book(21, pages("b", 9)),
            Book(30, title="The Paper Moon Anthology", favorited=True),
        ],
        clouds=[Cloud(900, "The Paper Moon Anthology [Digital]")],
    )
    await library.settle()

    assert await links(library, "library") == [(10, 11), (20, 21)]
    assert await links(library, "favorites") == [(10, 11), (30, 900)]
    assert await groups(library, "favorites") == [[10, 11], [30, 900]]


@pytest.mark.parametrize("flag", ["trashed", "expunged"])
async def test_a_gallery_gone_since_the_last_round_is_not_shown(library, flag) -> None:
    await library.fill(
        books=[
            Book(10, pages("a", 9), favorited=True),
            Book(11, pages("a", 9), favorited=True),
            Book(20, title="The Paper Moon Anthology", favorited=True),
            Book(21, title="The Paper Moon Anthology [Digital]", favorited=True),
        ],
        clouds=(),
    )
    await library.settle()
    await set_flag(library, 11, **{flag: True})
    await set_flag(library, 21, **{flag: True})

    assert await links(library, "library") == []
    # 11 is still a favourite, but what was read from its file no longer holds;
    # a title match says nothing about a file and stays.
    assert await links(library, "favorites") == [(20, 21)]


async def test_a_same_decision_only_counts_inside_the_scope(library) -> None:
    await library.fill(
        books=[
            Book(10, pages("a", 9)),
            Book(11, pages("b", 9)),
            Book(20, pages("c", 9), favorited=True),
            Book(21, pages("d", 9), favorited=True),
        ],
        clouds=(),
    )
    await library.settle()
    await decide(library, (10, 11), "same")
    await decide(library, (20, 21), "same")

    assert await groups(library) == [[10, 11], [20, 21]]
    assert await groups(library, "favorites") == [[20, 21]]

    await set_flag(library, 11, trashed=True)
    assert await groups(library) == [[20, 21]]
    assert await groups(library, "favorites") == [[20, 21]]

    async with library.factory() as session, session.begin():
        await session.execute(delete(Gallery).where(Gallery.gid == 10))
        await session.execute(delete(Gallery).where(Gallery.gid == 20))
        await session.execute(delete(FavoriteItem).where(FavoriteItem.gid == 20))
    assert await groups(library) == []
    assert await groups(library, "favorites") == []


async def test_distinct_pairs_leave_open_and_appear_in_dismissed(library) -> None:
    # three versions of one work: each differs from the others in one page
    await library.fill(
        books=[Book(gid, (*pages("a", 19), f"own-{gid}")) for gid in (10, 11, 12)],
        clouds=(),
    )
    await library.settle()
    await decide(library, (10, 11), "distinct")
    await decide(library, (10, 12), "distinct")
    # a decision about a pair without any relation shows nothing
    await decide(library, (10, 999), "distinct")

    assert await groups(library) == [[11, 12]]
    assert await groups(library, status="dismissed") == [[10, 11, 12]]


async def test_same_raises_a_review_pair_and_keeps_its_evidence(library) -> None:
    await library.fill(
        books=[
            Book(10, title="The Paper Moon Anthology"),
            Book(11, title="The Paper Moon Anthology [Digital]"),
        ],
        clouds=(),
    )
    await library.settle()
    async with library.factory() as session:
        (before,) = await views.load_links(session, scope="library")
    await decide(library, (11, 10), "same")

    async with library.factory() as session:
        (group,) = await views.load_groups(session, scope="library", status="open")
        (stored,) = await views.load_links(session, scope="library")
        assert await views.load_decisions(session) == {(10, 11): "same"}
    assert (before.tier, group.tier, group.kind) == ("review", "version", "manual")
    assert stored == before  # the stored relation is what was computed


async def test_ratios_come_back_as_the_package_wrote_them(library) -> None:
    # 1/3, 1/7 and the like do not survive a REAL column unrounded.
    await library.fill(
        books=[Book(10, pages("a", 30)), Book(11, (*pages("a", 27), *pages("b", 43)))],
        clouds=(),
    )
    await library.settle()

    async with library.factory() as session:
        (link,) = await views.load_links(session, scope="library")
    assert (link.a_in_b, link.b_in_a) == (0.9, round(27 / 70, 4))


async def test_a_gallery_is_valid_the_way_fingerprinting_sees_it(library) -> None:
    # expunged is nullable; a row the fingerprint round accepts must not be read
    # as a cloud-only favourite or hidden from the library page.
    await library.fill(
        books=[
            Book(10, pages("a", 9), favorited=True),
            Book(11, pages("a", 9), favorited=True),
        ],
        clouds=(),
    )
    await set_flag(library, 11, expunged=None)
    await library.settle()

    assert await links(library, "library") == [(10, 11)]
    assert await links(library, "favorites") == [(10, 11)]
