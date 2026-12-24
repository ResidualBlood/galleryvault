"""Relations computed from the fingerprint table (docs/specs/dedup-series.md §5.3).

Every gallery and page here is made up.  Each test runs in a throwaway database
and skips when none is reachable; the container acceptance requires 0 skipped.
"""

import logging
import random
import uuid
import zlib
from collections import defaultdict
from dataclasses import dataclass, replace

import gallery_dedup.content
import pytest
from gallery_dedup import (
    RELATION_RULES,
    Link,
    candidate_pairs,
    common_looks,
    find_duplicates,
    make_item,
    page_key,
    title_tokens,
)
from sqlalchemy import delete, select, update
from test_dedup_fingerprints import Library as GalleryFiles
from test_dedup_fingerprints import Severable
from test_series_plan import throwaway_database

from galleryvault.db.models import (
    AppConfig,
    DuplicateDecision,
    DuplicateLink,
    FavoriteItem,
    Gallery,
    GalleryFingerprint,
    GalleryMetadata,
)
from galleryvault.db.repositories.dedup_decisions import write_decisions
from galleryvault.db.repositories.dedup_links import (
    CLOUD_SIG_KEY,
    COMMON_LOOKS_KEY,
    DedupLinkRepository,
)
from galleryvault.services.dedup import fingerprints, links, views

# -- made-up galleries -------------------------------------------------------


def pattern(name: str) -> int:
    """A usable 256-bit page hash that differs widely between names."""
    state = zlib.crc32(name.encode()) * 2654435761 + 1
    value = 0
    for _ in range(256):
        state = (state * 6364136223846793005 + 1442695040888963407) % (1 << 64)
        value = (value << 1) | (state >> 63)
    return value


def size_of(label: str) -> int:
    """Labels that differ only after ``~`` are different pages of the same size."""
    return 1000 + zlib.crc32(f"size-{label.split('~')[0]}".encode()) % 900_000


def pages(prefix: str, count: int, start: int = 0) -> tuple[str, ...]:
    return tuple(f"{prefix}{index}" for index in range(start, start + count))


@dataclass(frozen=True)
class Book:
    gid: int
    #: byte identity of each page
    content: tuple[str, ...] = ()
    #: visual identity of each page; ``None`` = as the bytes
    look: tuple[str, ...] | None = None
    title: str = ""
    authors: tuple[str, ...] = ()
    exact: bool = True
    parent: int | None = None
    favorited: bool = False

    @property
    def name(self) -> str:
        return self.title or f"Invented Volume Number {self.gid}"

    @property
    def page_keys(self) -> list[int]:
        if not self.exact:
            return [size_of(label) for label in self.content]
        return [page_key(zlib.crc32(label.encode()), size_of(label)) for label in self.content]

    @property
    def looks(self) -> bytes:
        names = self.content if self.look is None else self.look
        return b"".join(pattern(name).to_bytes(32, "big") for name in names)


@dataclass(frozen=True)
class Cloud:
    gid: int
    title: str
    parent: int | None = None


def chains_of(books, clouds=()) -> dict[int, int]:
    return fingerprints.version_chains(
        (x.gid, x.parent) for x in (*books, *clouds) if x.parent is not None
    )


def item_of(book: Book, chains: dict[int, int]):
    return make_item(
        gid=book.gid,
        title=book.name,
        authors=book.authors,
        page_count=len(book.content),
        page_keys=book.page_keys,
        exact_keys=book.exact,
        looks=book.looks,
        looks_count=len(book.content),
        chain=chains.get(book.gid),
        favorited=book.favorited,
    )


def items_of(books, clouds=()):
    chains = chains_of(books, clouds)
    return [item_of(book, chains) for book in books] + [
        make_item(gid=c.gid, title=c.title, chain=chains.get(c.gid), favorited=True)
        for c in clouds
    ]


def expected(books, clouds=()):
    """What the package finds when it holds everything in memory."""
    return find_duplicates(items_of(books, clouds))[0]


#: One case per source of §3.7 and per tier, plus pairs that must not show up.
BOOKS = [
    # same bytes
    Book(100, pages("a", 12)),
    Book(101, pages("a", 12), favorited=True),
    # one wholly inside the other
    Book(110, pages("b", 8), authors=("kite",)),
    Book(111, pages("b", 30), authors=("kite",)),
    # most pages shared
    Book(120, pages("c", 20)),
    Book(121, (*pages("c", 19), "c-other")),
    # a side without checksums: page sizes nominate
    Book(130, pages("d", 10)),
    Book(131, pages("d", 10), look=pages("d-unseen", 10), exact=False),
    # both have checksums and the same sizes: not nominated by size
    Book(132, pages("e", 10)),
    Book(133, tuple(f"{page}~other" for page in pages("e", 10))),
    # re-encoded: nothing but the looks agree
    Book(140, pages("f", 14)),
    Book(141, pages("f-reencoded", 14), look=pages("f", 14)),
    # a chapter in the middle of a compilation: only the author block reaches it
    Book(150, pages("g-book", 60), authors=("heron",)),
    Book(151, pages("g-single", 16), look=pages("g-book", 16, start=30), authors=("heron",)),
    # a declared version chain
    Book(160, pages("h", 9)),
    Book(161, pages("h-new", 9), parent=160),
    # title only, nothing to compare
    Book(170, title="The Lantern Keeper Chronicle"),
    Book(171, title="The Lantern Keeper Chronicle [Digital]"),
    # same title, authors that conflict
    Book(180, title="Winter Orchard Sketchbook", authors=("finch",)),
    Book(181, title="Winter Orchard Sketchbook", authors=("swift",)),
    # unrelated
    Book(190, pages("i", 11)),
    Book(191, pages("j", 25), authors=("kite",)),
]
CLOUD = [
    Cloud(900, "The Lantern Keeper Chronicle [Chinese]"),
    Cloud(901, "Entirely Separate Cloud Entry"),
    Cloud(902, "A Newer Edition Somewhere Else", parent=190),
    Cloud(903, "Twice Favourited Cloud Album"),
    Cloud(904, "Twice Favourited Cloud Album [Digital]"),
]


# -- the database side -------------------------------------------------------


class Library:
    def __init__(self, engine, factory) -> None:
        self.engine = engine
        self.factory = factory
        #: gid -> galleries.id
        self.ids: dict[int, int] = {}
        self.books: dict[int, Book] = {}
        self.clouds: dict[int, Cloud] = {}

    async def put(self, book: Book) -> int:
        """Add a gallery or change it, and write its fingerprint as §5.2 would."""
        async with self.factory() as session, session.begin():
            gallery_id = self.ids.get(book.gid)
            if gallery_id is None:
                row = Gallery(
                    gid=book.gid,
                    title=book.name,
                    storage_type="cbz",
                    storage_path="",
                    path_hash=uuid.uuid4().hex,
                    storage_signature="sig",
                    expunged=False,
                    trashed=False,
                )
                session.add(row)
                await session.flush()
                self.ids[book.gid] = gallery_id = row.id
            else:
                await session.execute(
                    update(Gallery).where(Gallery.id == gallery_id).values(title=book.name)
                )
            await self._declare(session, book.gid, book.parent)
            await self._favorite(session, book.gid, book.name, book.favorited)
        self.books[book.gid] = book
        await self.store(book)
        return gallery_id

    async def store(self, book: Book) -> bool:
        chains = chains_of(self.books.values(), self.clouds.values())
        async with self.factory() as session, session.begin():
            return await fingerprints.store_fingerprint(
                session,
                self.ids[book.gid],
                fingerprints.FingerprintInput(
                    source_sig="sig",
                    page_count=len(book.content),
                    page_keys=book.page_keys,
                    keys_exact=book.exact,
                    looks=book.looks,
                    looks_count=len(book.content),
                    title=book.name,
                    title_jpn=None,
                    authors=book.authors,
                    chain=chains.get(book.gid),
                    favorited=book.favorited,
                ),
            )

    async def _declare(self, session, gid: int, parent: int | None) -> None:
        await session.execute(delete(GalleryMetadata).where(GalleryMetadata.gid == gid))
        if parent is not None:
            session.add(GalleryMetadata(gid=gid, parent_gid=parent))

    async def _favorite(self, session, gid: int, title: str, on: bool) -> None:
        await session.execute(delete(FavoriteItem).where(FavoriteItem.gid == gid))
        if on:
            session.add(FavoriteItem(favcat=0, gid=gid, token="t", title=title, url="u"))

    async def cloud(self, entry: Cloud) -> None:
        async with self.factory() as session, session.begin():
            await self._declare(session, entry.gid, entry.parent)
            await self._favorite(session, entry.gid, entry.title, True)
        self.clouds[entry.gid] = entry

    async def drop(self, gid: int) -> None:
        """What §5.2 does to a gallery that stopped being valid."""
        async with self.factory() as session, session.begin():
            await session.execute(delete(Gallery).where(Gallery.id == self.ids.pop(gid)))
            await session.execute(
                delete(DuplicateLink).where(
                    (DuplicateLink.gid_a == gid) | (DuplicateLink.gid_b == gid)
                )
            )
        del self.books[gid]

    async def fill(self, books=BOOKS, clouds=CLOUD) -> None:
        for entry in clouds:
            await self.cloud(entry)
        for book in books:
            await self.put(book)

    async def settle(self) -> int:
        """One round of §5.1 steps 2 to 4."""
        await links.refresh_common_looks(self.factory)
        done = await links.recompute_pending(self.factory)
        await links.recompute_cloud(self.factory)
        return done

    async def rows(self) -> list[tuple]:
        columns = [c for c in DuplicateLink.__table__.c if c.name != "computed_at"]
        async with self.factory() as session:
            stmt = select(*columns).order_by(DuplicateLink.gid_a, DuplicateLink.gid_b)
            return [tuple(row) for row in await session.execute(stmt)]

    async def relations(self) -> list[Link]:
        """Every stored relation, whichever page would show it."""

        def ratio(value: float | None) -> float | None:
            return None if value is None else round(value, 4)

        return [
            Link(a, b, tier, kind, redundant, inside, shared, ratio(x), ratio(y), looks, ratio(cov))
            for a, b, tier, kind, redundant, inside, shared, x, y, looks, cov in await self.rows()
        ]

    async def pending(self) -> list[int]:
        async with self.factory() as session:
            return await DedupLinkRepository(session).pending()

    async def signature(self) -> str | None:
        async with self.factory() as session:
            return await DedupLinkRepository(session).cloud_signature()

    async def common(self) -> frozenset[int]:
        async with self.factory() as session:
            return await DedupLinkRepository(session).common_looks()

    async def pending_gids(self) -> set[int]:
        gid_of = {gallery_id: gid for gid, gallery_id in self.ids.items()}
        return {gid_of[gallery_id] for gallery_id in await self.pending()}


@pytest.fixture
async def library():
    async with throwaway_database() as (engine, factory):
        yield Library(engine, factory)


def by_pair(found) -> dict[tuple[int, int], str]:
    return {(x.a, x.b): x.kind for x in found}


# -- candidates and the whole set --------------------------------------------


#: Both directions of the asymmetric sources: a parenthesised title is found by a
#: main title but not by another parenthesised one, and the side without
#: checksums may have either gid.
NOMINATION_CASES = [
    Book(200, title="Moon Garden Stories"),
    Book(201, title="Copper Kettle Diaries (Moon Garden Stories)"),
    Book(202, title="Paper Lantern Atlas (Moon Garden Stories)"),
    Book(134, pages("k", 10), look=pages("k-unseen", 10), exact=False),
    Book(135, pages("k", 10)),
]


async def test_the_database_nominates_what_the_package_nominates(library) -> None:
    books = [*BOOKS, *NOMINATION_CASES]
    await library.fill(books=books, clouds=())
    chains = chains_of(books)
    wanted = candidate_pairs(items_of(books))
    async with library.factory() as session:
        repo = DedupLinkRepository(session)
        for gid, gallery_id in library.ids.items():
            own = await repo.evidence(gallery_id)
            rows = await repo.candidates(
                own,
                title_lookup=title_tokens(own.title, own.title_jpn, gid).lookup,
                chain_gids={g for g, root in chains.items() if root == chains.get(gid)} - {gid},
            )
            # Each gallery on its own: recomputing one side must find the pair.
            neighbours = {a + b - gid for a, b in wanted if gid in (a, b)}
            assert {row.gid for row in rows} == neighbours, gid

    assert (130, 131) in wanted and (134, 135) in wanted  # by size: a side has no checksums
    assert (132, 133) not in wanted  # by size: both have them
    assert (150, 151) in wanted and (180, 181) not in wanted
    assert {(200, 201), (200, 202)} <= wanted and (201, 202) not in wanted


async def test_a_full_computation_matches_the_package_in_memory(library) -> None:
    await library.fill()

    assert await library.settle() == len(BOOKS)

    assert await library.relations() == expected(BOOKS, CLOUD)
    kinds = by_pair(await library.relations())
    assert kinds[100, 101] == "identical"
    assert kinds[110, 111] == "contained"
    assert kinds[120, 121] == "near"
    assert kinds[130, 131] == "size_match"
    assert kinds[140, 141] == "visual_dense"
    assert kinds[150, 151] == "part_look"
    assert kinds[160, 161] == "chain"
    assert kinds[170, 171] == kinds[170, 900] == "title"
    assert kinds[190, 902] == "chain"
    assert kinds[903, 904] == "title"
    assert await library.pending() == []


async def test_checksums_left_in_an_inexact_row_are_not_read(library) -> None:
    # Without exact keys only the size half of a page key is evidence (§4.1);
    # the other half is what §5.2 keeps to compare against later.
    books = [Book(gid, pages(f"k{gid}-", 10), title="Paper Boat Almanac") for gid in (200, 201)]
    await library.fill(books=books, clouds=())
    async with library.factory() as session, session.begin():
        for book in books:
            await session.execute(
                update(GalleryFingerprint)
                .where(GalleryFingerprint.gallery_id == library.ids[book.gid])
                .values(
                    page_keys=[page_key(zlib.crc32(label.encode()), 0) for label in book.content],
                    keys_exact=False,
                    size_pairs=[],
                    # One page without a look, so the sampled pages decide.
                    looks=book.looks[:-32] + bytes(32),
                    looks_count=9,
                )
            )

    await library.settle()

    assert [(x.a, x.b, x.tier, x.kind) for x in await library.relations()] == [
        (200, 201, "review", "title")
    ]


async def test_a_second_full_rebuild_and_any_order_of_arrival_give_the_same_rows(library) -> None:
    await library.fill()
    await library.settle()
    full = await library.rows()
    async with library.factory() as session, session.begin():
        assert await links.mark_all_stale(session) == len(BOOKS)
    assert await library.settle() == len(BOOKS)
    assert await library.rows() == full

    async with throwaway_database() as (engine, factory):
        other = Library(engine, factory)
        for entry in CLOUD:
            await other.cloud(entry)
        for book in random.Random(20261224).sample(BOOKS, len(BOOKS)):
            await other.put(book)
            await other.settle()
        assert await other.rows() == full


async def test_changes_taken_back_leave_the_rows_of_a_full_computation(library) -> None:
    await library.fill()
    await library.settle()
    full = await library.rows()
    originals = dict(library.books)

    # updated in place
    for gid in (101, 111, 141, 151, 170):
        book = originals[gid]
        await library.put(replace(book, content=book.content[:-3], title="Renamed For A While"))
    await library.settle()
    assert await library.rows() != full
    # deleted (or trashed, or expunged: §5.2 drops the row for each) and back
    for gid in (100, 110, 161):
        await library.drop(gid)
    await library.settle()
    assert not {100, 110, 161} & {gid for row in await library.rows() for gid in row[:2]}

    for book in originals.values():
        await library.put(book)
    await library.settle()

    assert await library.rows() == full


# -- decisions ---------------------------------------------------------------


async def test_an_ignored_pair_stays_ignored_and_a_newcomer_only_adds_its_own(library) -> None:
    await library.fill(books=BOOKS[:4], clouds=())
    await library.settle()
    async with library.factory() as session, session.begin():
        await write_decisions(session, [(100, 101)], "distinct")

    async with library.factory() as session, session.begin():
        await links.mark_all_stale(session)
    await library.settle()
    await library.put(Book(102, pages("a", 12)))
    await library.settle()

    async with library.factory() as session:
        groups = await views.load_groups(session, scope="library", status="open")
        decided = (await session.scalars(select(DuplicateDecision.verdict))).all()
    shown = {(x.a, x.b) for group in groups for x in group.links}
    assert (100, 101) not in shown
    assert any(102 in group.members for group in groups)
    assert decided == ["distinct"]  # a recompute never writes decisions


# -- data changing while it is computed --------------------------------------


@pytest.mark.parametrize("victim", [100, 101], ids=["the_gallery_computed", "a_candidate"])
async def test_a_gallery_changed_mid_computation_is_computed_again(
    library, monkeypatch, victim
) -> None:
    await library.fill(books=BOOKS[:2], clouds=())
    original = DedupLinkRepository.candidates
    changes = [replace(library.books[victim], content=pages("z", 12))]

    async def candidates_then_change(repo, own, **kwargs):
        rows = await original(repo, own, **kwargs)
        if own.gid == 100 and changes:
            book = changes.pop()
            library.books[victim] = book
            await library.store(book)  # what was just read is out of date now
        return rows

    monkeypatch.setattr(DedupLinkRepository, "candidates", candidates_then_change)
    await links.recompute_pending(library.factory, limit=1)

    if victim == 100:
        assert library.ids[100] in await library.pending()
    await library.settle()

    assert await library.relations() == expected(library.books.values())
    assert await library.pending() == []


async def test_a_gallery_deleted_mid_computation_leaves_no_relation(library, monkeypatch) -> None:
    await library.fill(books=BOOKS[:2], clouds=())
    original = DedupLinkRepository.candidates

    async def candidates_then_delete(repo, own, **kwargs):
        rows = await original(repo, own, **kwargs)
        if 101 in library.books and own.gid == 100:
            await library.drop(101)
        return rows

    monkeypatch.setattr(DedupLinkRepository, "candidates", candidates_then_delete)
    await library.settle()

    assert await library.rows() == []


async def test_relations_of_vanished_galleries_are_dropped(library) -> None:
    async with library.factory() as session, session.begin():
        session.add(DuplicateLink(gid_a=1, gid_b=2, tier="review", kind="title"))

    await links.recompute_cloud(library.factory)

    assert await library.rows() == []


# -- the author block limit --------------------------------------------------


async def test_crossing_the_author_limit_both_ways_equals_a_full_computation(
    library, monkeypatch
) -> None:
    monkeypatch.setattr(fingerprints, "AUTHOR_BLOCK_LIMIT", 2)
    monkeypatch.setattr(gallery_dedup.content, "AUTHOR_BLOCK_LIMIT", 2)
    two = [b for b in BOOKS if b.gid in (150, 151)]
    for book in two:
        await library.put(book)
    await library.settle()
    assert by_pair(await library.relations())[150, 151] == "part_look"

    third = Book(152, pages("k", 7), authors=("heron",))
    await library.put(third)
    await fingerprints._sync_skipped_authors(library.factory)
    await library.settle()
    # only the author block reaches this pair, and it is over the limit now
    assert await library.relations() == expected([*two, third]) == []

    await library.drop(152)
    await fingerprints._sync_skipped_authors(library.factory)
    await library.settle()
    assert await library.relations() == expected(two)
    assert by_pair(await library.relations())[150, 151] == "part_look"


# -- cloud-only favourites ---------------------------------------------------


async def test_writing_relations_clears_the_cloud_digest(library) -> None:
    await library.fill()
    await library.settle()
    assert await library.signature() is not None

    await library.put(replace(BOOKS[0], title="Something New Altogether"))
    await links.recompute_pending(library.factory)

    assert await library.signature() is None


async def test_a_kill_between_the_two_steps_is_made_up_later(library) -> None:
    await library.fill()
    await library.settle()
    await library.put(replace(library.books[170], title="The Lantern Keeper Returns"))
    await links.recompute_pending(library.factory)  # killed here

    await links.recompute_cloud(library.factory)

    assert await library.relations() == expected(library.books.values(), CLOUD)


@pytest.mark.parametrize("step", ["recompute_pending", "recompute_cloud"])
async def test_a_database_that_cannot_be_reached_stops_the_relations(
    library, monkeypatch, caplog, step
) -> None:
    await library.fill()
    if step == "recompute_cloud":
        await links.recompute_pending(library.factory)
    factory = Severable(library.factory)
    related, real = [], links._relate_all

    def cut_off(*args):
        related.append(True)
        factory.sever()
        return real(*args)

    monkeypatch.setattr(links, "_relate_all", cut_off)

    with pytest.raises(OSError):
        await getattr(links, step)(factory)

    assert len(related) == 1
    assert not [message for message in caplog.messages if message.endswith("elations failed")]


async def test_the_cloud_step_runs_only_when_something_it_reads_changed(library) -> None:
    await library.fill()
    await links.recompute_pending(library.factory)

    assert await links.recompute_cloud(library.factory) == len(CLOUD)
    assert await links.recompute_cloud(library.factory) == 0
    await library.cloud(Cloud(905, "One More Cloud Entry Here"))
    assert await links.recompute_cloud(library.factory) == len(CLOUD) + 1
    async with library.factory() as session, session.begin():
        await DedupLinkRepository(session).clear_cloud_signature()
    assert await links.recompute_cloud(library.factory) == len(CLOUD) + 1


async def test_a_version_chain_arriving_late_links_the_cloud_item(library) -> None:
    await library.fill(books=BOOKS[-2:], clouds=(Cloud(910, "Nothing Alike At All"),))
    await library.settle()
    assert await library.rows() == []

    # same gid, same title, and no chain it could have changed: only its own
    await library.cloud(Cloud(910, "Nothing Alike At All", parent=190))
    await links.recompute_cloud(library.factory)

    assert by_pair(await library.relations()) == {(190, 910): "chain"}


@pytest.mark.parametrize("interruption", ["failure", "cleared", "overwritten"])
async def test_an_incomplete_cloud_step_runs_again(library, monkeypatch, interruption) -> None:
    await library.fill()
    await links.recompute_pending(library.factory)
    original = DedupLinkRepository.replace_links
    calls = []

    async def interrupted(repo, gid, found):
        calls.append(gid)
        if len(calls) == 2:
            if interruption == "failure":
                raise RuntimeError("made up failure")
            async with library.factory() as session, session.begin():
                if interruption == "cleared":
                    await DedupLinkRepository(session).clear_cloud_signature()
                else:
                    await session.execute(
                        update(AppConfig).where(AppConfig.key == CLOUD_SIG_KEY).values(value={})
                    )
        await original(repo, gid, found)

    monkeypatch.setattr(DedupLinkRepository, "replace_links", interrupted)
    await links.recompute_cloud(library.factory)
    assert await library.signature() is None
    monkeypatch.setattr(DedupLinkRepository, "replace_links", original)

    assert await links.recompute_cloud(library.factory) == len(CLOUD)
    assert await library.relations() == expected(BOOKS, CLOUD)


# -- running as a worker -----------------------------------------------------


async def test_a_limit_counts_done_galleries_and_the_next_call_resumes(library) -> None:
    await library.fill(books=BOOKS[:6], clouds=())

    assert await links.recompute_pending(library.factory, limit=4) == 4
    assert len(await library.pending()) == 2
    assert await links.recompute_pending(library.factory, limit=4) == 2
    assert await links.recompute_pending(library.factory) == 0


async def test_one_gallery_that_blows_up_neither_stops_nor_blocks_the_rest(
    library, monkeypatch, caplog
) -> None:
    await library.fill(books=BOOKS[:4], clouds=())
    original = DedupLinkRepository.candidates

    async def explode_on_the_first(repo, own, **kwargs):
        if own.gid == 100:
            raise RuntimeError("made up failure")
        return await original(repo, own, **kwargs)

    monkeypatch.setattr(DedupLinkRepository, "candidates", explode_on_the_first)

    with caplog.at_level(logging.ERROR, logger=links.__name__):
        assert await links.recompute_pending(library.factory, limit=1) == 1
        assert await links.recompute_pending(library.factory) == 2

    assert await library.pending() == [library.ids[100]]
    assert "Relations failed" in caplog.text


async def test_no_connection_is_held_while_pairs_are_compared(library, monkeypatch) -> None:
    await library.fill()
    held = []
    original = links.relate

    def watching(*args, **kwargs):
        held.append(library.engine.pool.checkedout())
        return original(*args, **kwargs)

    monkeypatch.setattr(links, "relate", watching)
    await library.settle()

    assert held and set(held) == {0}


async def test_recomputing_relations_leaves_the_evidence_timestamp(library) -> None:
    # §5.2 compares updated_at with thumbnail times and the error retry interval.
    await library.fill(books=BOOKS[:2], clouds=())
    stamps = select(GalleryFingerprint.updated_at).order_by(GalleryFingerprint.gallery_id)
    async with library.factory() as session:
        before = (await session.scalars(stamps)).all()

    await library.settle()
    async with library.factory() as session, session.begin():
        await links.mark_all_stale(session)
    await library.settle()

    async with library.factory() as session:
        assert (await session.scalars(stamps)).all() == before


ADVERTS = pages("advert", 4)
ADVERT_LOOKS = frozenset(pattern(name) for name in ADVERTS)
SHELF_AUTHORS = ("wren", "lark", "crane", "stork", "ibis")


def shelf(count: int) -> list[Book]:
    return [
        Book(300 + n, (*pages(f"shelf{n}-", 12), *ADVERTS), authors=(author,))
        for n, author in enumerate(SHELF_AUTHORS[:count])
    ]


def boilerplate(books) -> frozenset[int]:
    items = dict(zip((book.gid for book in books), items_of(books), strict=True))
    holders = defaultdict(list)
    for book in books:
        for name in set(book.content if book.look is None else book.look):
            holders[pattern(name)].append(items[book.gid])
    return common_looks(holders)


def in_memory(books) -> list[Link]:
    return find_duplicates(items_of(books), common_looks=boilerplate(books))[0]


async def test_pages_that_unrelated_galleries_end_with_relate_nobody(library) -> None:
    books = [*shelf(5), *BOOKS[:4]]
    await library.fill(books=books, clouds=())

    await library.settle()

    assert boilerplate(books) == await library.common() == ADVERT_LOOKS
    assert await library.relations() == in_memory(books)
    assert by_pair(expected(books))[300, 301] == "partial_look"
    assert (300, 301) not in by_pair(await library.relations())
    assert by_pair(await library.relations())[100, 101] == "identical"


@pytest.mark.parametrize(
    "names",
    [("mika", "ミカ", "みか", "blue circle"), ("", "", "", "", "")],
    ids=["under_four_names", "without_any_author"],
)
async def test_a_work_uploaded_again_and_again_keeps_its_pages(library, names) -> None:
    books = [
        Book(400 + n, pages(f"copy{n}-", 14), look=pages("work", 14), title="青空", authors=(name,) * bool(name))
        for n, name in enumerate(names)
    ]
    await library.fill(books=books, clouds=())

    await library.settle()

    assert await library.common() == frozenset()
    kinds = by_pair(await library.relations())
    assert len(kinds) == len(books) * (len(books) - 1) // 2
    assert set(kinds.values()) == {"visual_dense"}


async def test_boilerplate_takes_nothing_from_what_bytes_prove(library) -> None:
    booklets = [
        Book(320, ADVERTS, authors=("finch",)),
        Book(321, ADVERTS, authors=("swift",)),
        Book(322, (*ADVERTS, *pages("more", 2)), authors=("heron",)),
    ]
    books = [*shelf(5), *booklets]
    await library.fill(books=books, clouds=())

    await library.settle()

    assert await library.common() == ADVERT_LOOKS
    found = {(x.a, x.b): (x.tier, x.kind, x.redundant) for x in await library.relations()}
    assert found[320, 321] == ("deletable", "identical", 320)
    assert found[320, 322] == ("deletable", "contained", 320)
    assert found[300, 320] == ("deletable", "contained", 320)
    assert await library.relations() == in_memory(books)
    assert [x for x in in_memory(books) if x.tier == "deletable"] == [
        x for x in expected(books) if x.tier == "deletable"
    ]


async def test_a_page_turning_boilerplate_recomputes_only_its_holders(library) -> None:
    first, fourth = shelf(3), shelf(4)[3]
    await library.fill(books=[*first, *BOOKS[:4]], clouds=())
    await library.settle()
    assert await library.common() == frozenset()

    await library.put(fourth)
    await links.refresh_common_looks(library.factory)
    assert await library.pending_gids() == {300, 301, 302, 303}
    await library.settle()
    assert await library.common() == ADVERT_LOOKS

    await library.drop(303)
    assert await links.refresh_common_looks(library.factory) == 0
    assert await library.common() == ADVERT_LOOKS
    await library.put(fourth)
    assert await links.refresh_common_looks(library.factory) == 0
    assert await library.pending_gids() == {303}
    await library.settle()

    await library.drop(303)
    await library.drop(302)
    await links.refresh_common_looks(library.factory)
    assert await library.pending_gids() == {300, 301}
    await library.settle()
    assert await library.common() == frozenset()
    assert await library.relations() == in_memory(list(library.books.values()))
    assert by_pair(await library.relations())[300, 301] == "partial_look"


async def test_a_recount_that_dies_starts_over_and_leaves_no_old_relation(
    library, monkeypatch
) -> None:
    await library.fill(books=shelf(3), clouds=())
    await library.settle()
    assert len(await library.relations()) == 3
    await library.put(shelf(4)[3])

    async def die(repo, gallery_ids):
        raise RuntimeError("made up crash")

    with monkeypatch.context() as patch:
        patch.setattr(DedupLinkRepository, "mark_stale", die)
        with pytest.raises(RuntimeError):
            await links.refresh_common_looks(library.factory)
    assert await library.common() == frozenset()

    await links.refresh_common_looks(library.factory)
    assert await library.common() == ADVERT_LOOKS
    assert await links.recompute_pending(library.factory, limit=1) == 1
    assert await library.settle() == 3

    assert await library.relations() == in_memory(shelf(4)) == []


async def test_relations_from_other_rules_are_all_computed_again(library) -> None:
    await library.fill(books=BOOKS[:6], clouds=())
    await library.settle()
    stored = select(AppConfig.value).where(AppConfig.key == COMMON_LOOKS_KEY)
    async with library.factory() as session, session.begin():
        value = await session.scalar(stored)
        assert value["rules"] == RELATION_RULES
        await session.execute(
            update(AppConfig)
            .where(AppConfig.key == COMMON_LOOKS_KEY)
            .values(value={**value, "rules": RELATION_RULES - 1})
        )

    assert await links.refresh_common_looks(library.factory) == 6

    assert len(await library.pending()) == 6
    async with library.factory() as session:
        assert (await session.scalar(stored))["rules"] == RELATION_RULES


async def test_pages_are_counted_again_only_when_what_they_are_counted_from_changed(
    library, monkeypatch
) -> None:
    await library.fill(books=BOOKS[:6], clouds=())
    await library.settle()
    counted = []
    original = DedupLinkRepository.look_holders

    async def counting(repo, keep):
        counted.append(len(keep))
        return await original(repo, keep)

    monkeypatch.setattr(DedupLinkRepository, "look_holders", counting)

    await library.settle()
    await library.put(replace(BOOKS[0], content=pages("a-other-bytes", 12), look=pages("a", 12)))
    assert await library.settle() == 1
    assert counted == []

    await library.put(replace(BOOKS[2], title="A Title Nobody Had Before"))
    await library.settle()
    assert counted == [0]


# -- recycled and restored, through all three steps --------------------------

TWIN_TITLE = "Glass Harbour Annual"
TWINS = (10, 11)
IDENTICAL = [(10, 11, "deletable", "identical")]
TITLE_ONLY = [(10, 11, "review", "title")]


@pytest.fixture
async def files(tmp_path):
    async with throwaway_database() as (_, factory):
        yield GalleryFiles(factory, tmp_path)


async def favourite_twins(files) -> int:
    """Two favourited copies of one work, on disk; returns the row of gid 11."""
    content = [f"twin{index}" for index in range(8)]
    ids = [await files.add(gid, content, title=TWIN_TITLE) for gid in TWINS]
    async with files.factory() as session, session.begin():
        session.add_all(
            FavoriteItem(favcat=0, gid=gid, token="t", title=TWIN_TITLE, url="u") for gid in TWINS
        )
    return ids[1]


async def flag(files, gallery_id: int, **values: bool) -> None:
    async with files.factory() as session, session.begin():
        await session.execute(update(Gallery).where(Gallery.id == gallery_id).values(**values))


async def relation_steps(factory) -> None:
    await links.recompute_pending(factory)
    await links.recompute_cloud(factory)


async def whole_round(files) -> None:
    await files.refresh()
    await relation_steps(files.factory)


async def tiers(factory) -> list[tuple]:
    columns = (DuplicateLink.gid_a, DuplicateLink.gid_b, DuplicateLink.tier, DuplicateLink.kind)
    async with factory() as session:
        stmt = select(*columns).order_by(DuplicateLink.gid_a, DuplicateLink.gid_b)
        return [tuple(row) for row in await session.execute(stmt)]


async def rebuilt(files) -> list[tuple]:
    async with files.factory() as session, session.begin():
        await links.mark_all_stale(session)
    await whole_round(files)
    return await tiers(files.factory)


@pytest.mark.parametrize("state", ["trashed", "expunged"])
async def test_a_favourite_recycled_mid_round_keeps_its_title_relation(files, state) -> None:
    copy = await favourite_twins(files)
    await files.refresh()
    # Recycled after the fingerprint step: its row is only dropped next round.
    await flag(files, copy, **{state: True})
    await relation_steps(files.factory)
    await whole_round(files)

    assert await tiers(files.factory) == TITLE_ONLY
    assert await rebuilt(files) == TITLE_ONLY


@pytest.mark.parametrize("state", ["trashed", "expunged"])
async def test_a_favourite_recycled_and_restored_keeps_its_byte_relation(files, state) -> None:
    copy = await favourite_twins(files)
    await files.refresh()
    await flag(files, copy, **{state: True})
    await relation_steps(files.factory)
    await flag(files, copy, **{state: False})
    await whole_round(files)

    assert await tiers(files.factory) == IDENTICAL
    assert await rebuilt(files) == IDENTICAL


@pytest.mark.parametrize("state", ["trashed", "expunged"])
async def test_recycling_and_restoring_equal_a_full_computation(files, state) -> None:
    copy = await favourite_twins(files)
    await whole_round(files)
    assert await tiers(files.factory) == IDENTICAL

    await flag(files, copy, **{state: True})
    await whole_round(files)
    assert await tiers(files.factory) == TITLE_ONLY == await rebuilt(files)

    await flag(files, copy, **{state: False})
    await whole_round(files)
    assert await tiers(files.factory) == IDENTICAL == await rebuilt(files)
