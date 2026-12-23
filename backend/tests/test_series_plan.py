"""Series rebuild keeps manual decisions (docs/specs/dedup-series.md §3.6, §6.2, §8.7).

The rebuild tests run the real service against PostgreSQL in a throwaway
database, so the shared test database is never rewritten.  They are skipped
when no database is reachable; the container acceptance requires 0 skipped.
"""

import uuid
from contextlib import asynccontextmanager

import pytest
from fastapi import HTTPException
from sqlalchemy import event, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from galleryvault.app.routers.series import (
    SeriesCreateRequest,
    SeriesItemsRequest,
    add_series_items,
    create_series,
    delete_series,
    delete_series_tombstone,
    list_series,
    list_series_tombstones,
    remove_series_items,
    rename_series,
)
from galleryvault.config import get_settings
from galleryvault.db.models import (
    Base,
    DuplicateDecision,
    DuplicateLink,
    FavoriteItem,
    Gallery,
    GalleryTag,
    Series,
    SeriesCloudExclusion,
    SeriesCloudItem,
    SeriesExclusion,
    SeriesItem,
    SeriesItemRemoval,
    SeriesTombstone,
    Tag,
)
from galleryvault.db.repositories.series import SeriesRepository
from galleryvault.services.series import (
    GalleryFeatures,
    SeriesDecisions,
    StoredSeries,
    cluster_series,
    plan_series,
    rebuild_series_groups,
)

# ---- clustering: versions (§3.6 rule 2) -------------------------------------


def feat(local_id: int, title: str, tags=None) -> GalleryFeatures:
    return GalleryFeatures(
        Gallery(id=local_id, gid=1000 + local_id, title=title), tags or []
    )


def ids(clusters) -> list[list[int]]:
    return [[f.local_id for f in members] for members in clusters]


def harbor(local_id: int, number: int) -> GalleryFeatures:
    return feat(local_id, f"[Alpha] Quiet Harbor {number}")


def test_a_lone_version_follows_its_partner_into_the_series() -> None:
    feats = [harbor(1, 1), harbor(2, 2), feat(3, "[Alpha] Translated Edition")]

    clusters, _ = cluster_series(feats, [(1001, 1003)])

    assert ids(clusters) == [[1, 2, 3]]


def test_a_chain_of_versions_is_followed_in_any_order() -> None:
    feats = [
        harbor(1, 1),
        harbor(2, 2),
        feat(3, "[Alpha] Translated Edition"),
        feat(4, "[Alpha] Rescanned Volume"),
    ]
    pairs = [(1003, 1004), (1002, 1003)]

    assert ids(cluster_series(feats, pairs)[0]) == [[1, 2, 3, 4]]
    assert ids(cluster_series(feats[::-1], pairs[::-1])[0]) == [[1, 2, 3, 4]]


def test_versions_never_merge_two_series_nor_start_one() -> None:
    feats = [
        harbor(1, 1),
        harbor(2, 2),
        feat(3, "[Alpha] Silver Orchard 1"),
        feat(4, "[Alpha] Silver Orchard 2"),
        feat(5, "[Alpha] Lonely Original"),
        feat(6, "[Alpha] Lonely Translation"),
    ]

    clusters, _ = cluster_series(feats, [(1001, 1003), (1005, 1006)])

    assert ids(clusters) == [[1, 2], [3, 4]]


# ---- planning: decisions are inputs (§6.2) ----------------------------------


def stored(series_id: int, members: dict[int, str], **kw) -> StoredSeries:
    return StoredSeries(
        id=series_id,
        match_key=kw.get("match_key", "s::alpha::quietharbor"),
        name=kw.get("name", "Quiet Harbor"),
        name_manual=kw.get("name_manual", False),
        members=members,
        cloud=kw.get("cloud", set()),
    )


def placed(plan) -> dict[int | None, list[int]]:
    return {w.series_id: w.local for w in plan.writes}


def clusters_of(*feats):
    return cluster_series(feats)[0]


def test_a_manual_member_pins_only_itself() -> None:
    # 12 was moved by hand from T into S; T's cluster must not follow it.
    clusters = clusters_of(
        harbor(10, 1),
        harbor(11, 2),
        harbor(12, 3),
        feat(20, "[Beta] Silver Orchard 1"),
        feat(21, "[Beta] Silver Orchard 2"),
    )
    t = stored(7, {10: "auto", 11: "auto"})
    s = stored(8, {20: "auto", 21: "auto", 12: "manual"}, match_key="s::beta::silverorchard")

    plan = plan_series(clusters, [t, s], SeriesDecisions())

    assert placed(plan) == {7: [10, 11], 8: [20, 21]}
    assert plan.drop == []
    assert plan.kept_manual == 1


def test_a_removed_member_stays_out_of_that_series_only() -> None:
    clusters = clusters_of(harbor(1, 1), harbor(2, 2), harbor(3, 3))
    series = stored(7, {1: "auto", 2: "auto"})

    plan = plan_series(clusters, [series], SeriesDecisions(removed={(7, 3)}))
    assert placed(plan) == {7: [1, 2]}

    elsewhere = plan_series(clusters, [series], SeriesDecisions(removed={(99, 3)}))
    assert placed(elsewhere) == {7: [1, 2, 3]}


def test_a_series_emptied_by_hand_is_kept_so_the_removals_survive() -> None:
    # Dropping the row would cascade the removal records and the next rebuild
    # would put every removed member back.
    clusters = clusters_of(harbor(1, 1), harbor(2, 2))
    emptied = stored(7, {})

    plan = plan_series(
        clusters, [emptied], SeriesDecisions(removed={(7, 1), (7, 2)})
    )

    assert plan.drop == []
    assert placed(plan) == {7: []}
    assert plan.writes[0].match_key == "s::alpha::quietharbor"


@pytest.mark.parametrize(
    ("key", "members"),
    [
        ("s::alpha::quietharbor", frozenset()),
        ("s::alpha::renamed", frozenset({1, 2, 3})),
    ],
    ids=["same key", "subset of the deleted members"],
)
def test_a_deleted_series_is_not_rebuilt(key, members) -> None:
    clusters = clusters_of(harbor(1, 1), harbor(2, 2))

    plan = plan_series(clusters, [], SeriesDecisions(tombstones=[(key, members)]))

    assert plan.writes == []
    assert plan.skipped_tombstoned == 1


def test_an_unrelated_tombstone_does_not_block_a_cloud_only_series() -> None:
    cloud = [
        GalleryFeatures(
            None, gid=gid, title=f"[Alpha] Quiet Harbor {gid}", is_local=False
        )
        for gid in (1, 2)
    ]

    plan = plan_series(
        cluster_series(cloud)[0],
        [],
        SeriesDecisions(tombstones=[("s::beta::other", frozenset({5, 6}))]),
    )

    assert [w.cloud for w in plan.writes] == [[1, 2]]


def test_a_renamed_series_that_disperses_keeps_its_key_and_members() -> None:
    renamed = stored(7, {1: "auto", 2: "auto"}, name="My Name", name_manual=True)

    plan = plan_series([], [renamed], SeriesDecisions())

    assert plan.drop == []
    assert [(w.series_id, w.match_key, w.name, w.local) for w in plan.writes] == [
        (7, "s::alpha::quietharbor", None, [1, 2])
    ]


def test_a_dispersed_renamed_series_gives_up_members_placed_elsewhere() -> None:
    renamed = stored(7, {1: "auto", 5: "auto"}, name_manual=True, match_key="s::x::gone")
    clusters = clusters_of(harbor(1, 1), harbor(2, 2), harbor(3, 3))
    other = stored(8, {2: "auto", 3: "auto"})

    plan = plan_series(clusters, [renamed, other], SeriesDecisions())

    assert placed(plan) == {8: [1, 2, 3], 7: [5]}


def test_cloud_exclusions_are_respected() -> None:
    cloud = GalleryFeatures(None, gid=55, title="[Alpha] Quiet Harbor 3", is_local=False)
    clusters = clusters_of(harbor(1, 1), harbor(2, 2), cloud)

    plan = plan_series(
        clusters, [stored(7, {1: "auto"})], SeriesDecisions(cloud_excluded={(7, 55)})
    )

    assert [w.cloud for w in plan.writes] == [[]]


# ---- the real rebuild on PostgreSQL ------------------------------------------


@asynccontextmanager
async def throwaway_database():
    url = make_url(get_settings().database_url)
    admin = create_async_engine(url, isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        await admin.dispose()
        pytest.skip(f"Database connection unavailable: {exc}")
    name = f"gv_series_{uuid.uuid4().hex[:10]}"
    async with admin.connect() as conn:
        await conn.execute(text(f"CREATE DATABASE {name}"))
    engine = create_async_engine(url.set(database=name))
    try:
        async with engine.begin() as conn:
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
            await conn.run_sync(Base.metadata.create_all)
        yield engine, async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()
        async with admin.connect() as conn:
            await conn.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
        await admin.dispose()


def gallery(local: int, title: str) -> Gallery:
    return Gallery(
        gid=1000 + local,
        title=title,
        category="manga",
        storage_type="folder",
        storage_path=f"/nowhere/{local}",
        path_hash=f"hash-{local}",
        storage_signature="sig",
        page_count=10,
        trashed=False,
    )


async def add_galleries(factory, titles: dict[int, str]) -> dict[int, int]:
    """Insert galleries; returns label -> gallery id."""
    async with factory() as session, session.begin():
        rows = {label: gallery(label, title) for label, title in titles.items()}
        session.add_all(rows.values())
        await session.flush()
        return {label: row.id for label, row in rows.items()}


async def add_series(
    factory, name: str, match_key: str | None, members: dict[int, str], **kw
) -> int:
    async with factory() as session, session.begin():
        row = Series(
            name=name, match_key=match_key, name_manual=kw.get("name_manual", False)
        )
        session.add(row)
        await session.flush()
        session.add_all(
            SeriesItem(series_id=row.id, gallery_id=gid, source=source)
            for gid, source in members.items()
        )
        return row.id


async def snapshot(factory) -> dict[str, tuple]:
    """name -> (series id, match key, {gallery id: source}, cloud gids)."""
    async with factory() as session:
        series = (await session.scalars(select(Series).order_by(Series.id))).all()
        items = (await session.scalars(select(SeriesItem))).all()
        cloud = (await session.scalars(select(SeriesCloudItem))).all()
    return {
        s.name: (
            s.id,
            s.match_key,
            {i.gallery_id: i.source for i in items if i.series_id == s.id},
            sorted(c.gid for c in cloud if c.series_id == s.id),
        )
        for s in series
    }


async def set_trashed(factory, gallery_id: int, trashed: bool) -> None:
    async with factory() as session, session.begin():
        (await session.get(Gallery, gallery_id)).trashed = trashed


async def call(factory, endpoint, *args):
    async with factory() as session:
        return await endpoint(*args, session=session)


def members(state: dict[str, tuple], name: str) -> set[int]:
    return set(state[name][2])


@pytest.mark.asyncio
async def test_existing_user_data_survives_the_first_rebuild() -> None:
    """What the database may already hold when the new rebuild first runs."""
    async with throwaway_database() as (_, factory):
        g = await add_galleries(
            factory,
            {
                1: "[Alpha] Quiet Harbor 1",
                2: "[Alpha] Quiet Harbor 2",
                3: "[Alpha] Hand Added Extra",
                4: "[Beta] Silver Orchard 1",
                5: "[Beta] Silver Orchard 2",
                6: "[Gamma] Paper Lantern 1",
                7: "[Gamma] Paper Lantern 2",
                8: "[Gamma] Paper Lantern 3",
                9: "[Delta] Collected Favourites",
            },
        )
        # The shipped rebuild never produced "source=manual" outside what the
        # user added, in either kind of series.
        await add_series(
            factory,
            "[Alpha] Quiet Harbor",
            "s::alpha::quietharbor",
            {g[1]: "auto", g[2]: "auto", g[3]: "manual"},
        )
        await add_series(
            factory,
            "My Orchard",
            "s::beta::silverorchard",
            {g[4]: "auto", g[5]: "auto"},
            name_manual=True,
        )
        # Hand-made series holding galleries that would otherwise cluster, plus
        # a cloud member that has since been downloaded.
        hand_made = await add_series(
            factory, "My Shelf", None, {g[6]: "manual", g[9]: "manual"}, name_manual=True
        )
        async with factory() as session, session.begin():
            session.add(SeriesCloudItem(series_id=hand_made, gid=1001))
            session.add(SeriesExclusion(gallery_id=g[8]))
        before = await snapshot(factory)

        stats = await rebuild_series_groups(factory)
        after = await snapshot(factory)

        assert after == before
        assert stats["kept_manual"] == 1
        async with factory() as session:
            excluded = (await session.scalars(select(SeriesExclusion.gallery_id))).all()
        assert excluded == [g[8]]
        # Paper Lantern 2 has no partner left: 6 is hand-made, 8 is excluded.
        assert g[7] not in {gid for row in after.values() for gid in row[2]}

        await rebuild_series_groups(factory)
        assert await snapshot(factory) == after


@pytest.mark.asyncio
async def test_globally_excluded_galleries_never_come_back() -> None:
    # Rows the old remove endpoint wrote; nothing writes new ones for removals.
    async with throwaway_database() as (_, factory):
        g = await add_galleries(
            factory, {n: f"[Alpha] Quiet Harbor {n}" for n in (1, 2, 3)}
        )
        await add_series(
            factory,
            "[Alpha] Quiet Harbor",
            "s::alpha::quietharbor",
            {g[1]: "auto", g[2]: "auto", g[3]: "auto"},
        )
        async with factory() as session, session.begin():
            session.add(SeriesExclusion(gallery_id=g[3]))

        for _ in range(2):
            await rebuild_series_groups(factory)
            state = await snapshot(factory)
            assert members(state, "[Alpha] Quiet Harbor") == {g[1], g[2]}


@pytest.mark.asyncio
async def test_removing_adding_back_and_deleting_through_the_routes() -> None:
    async with throwaway_database() as (_, factory):
        g = await add_galleries(
            factory, {n: f"[Alpha] Quiet Harbor {n}" for n in (1, 2, 3)}
        )
        await rebuild_series_groups(factory)
        state = await snapshot(factory)
        series_id = state["[Alpha] Quiet Harbor"][0]

        await call(
            factory, remove_series_items, series_id, SeriesItemsRequest(gallery_ids=[g[3]])
        )
        await rebuild_series_groups(factory)
        assert members(await snapshot(factory), "[Alpha] Quiet Harbor") == {g[1], g[2]}
        async with factory() as session:
            assert (await session.scalars(select(SeriesExclusion))).all() == []

        # Adding it back clears the removal record.
        await call(
            factory, add_series_items, series_id, SeriesItemsRequest(gallery_ids=[g[3]])
        )
        async with factory() as session:
            assert (await session.scalars(select(SeriesItemRemoval))).all() == []
        await rebuild_series_groups(factory)
        state = await snapshot(factory)
        assert state["[Alpha] Quiet Harbor"][2] == {
            g[1]: "auto",
            g[2]: "auto",
            g[3]: "manual",
        }
        async with factory() as session:
            page = await list_series(page=1, page_size=25, show_all=1, tags_limit=None, session=session)
        assert [m["source"] for m in page["items"][0]["galleries"]] == [
            "auto",
            "auto",
            "manual",
        ]

        deleted = await call(factory, delete_series, series_id)
        assert deleted == {"deleted": True, "id": series_id, "tombstoned": True}
        stats = await rebuild_series_groups(factory)
        assert await snapshot(factory) == {}
        assert stats["skipped_tombstoned"] == 1

        listed = await call(factory, list_series_tombstones)
        assert [(t["match_key"], t["member_gallery_ids"]) for t in listed] == [
            ("s::alpha::quietharbor", [g[1], g[2], g[3]])
        ]
        assert listed[0]["deleted_at"]
        undone = await call(factory, delete_series_tombstone, listed[0]["id"])
        assert undone == {"deleted": True, "id": listed[0]["id"]}
        with pytest.raises(HTTPException) as missing:
            await call(factory, delete_series_tombstone, listed[0]["id"])
        assert missing.value.status_code == 404
        assert missing.value.detail["code"] == "tombstone_not_found"

        await rebuild_series_groups(factory)
        assert members(await snapshot(factory), "[Alpha] Quiet Harbor") == set(g.values())


@pytest.mark.asyncio
async def test_hand_made_series_leave_no_records() -> None:
    async with throwaway_database() as (_, factory):
        g = await add_galleries(factory, {1: "[Alpha] Hand Picked"})
        created = await call(factory, create_series, SeriesCreateRequest(name="Mine"))
        series_id = created["id"]
        await call(
            factory, add_series_items, series_id, SeriesItemsRequest(gallery_ids=[g[1]])
        )
        await call(
            factory, remove_series_items, series_id, SeriesItemsRequest(gallery_ids=[g[1]])
        )
        deleted = await call(factory, delete_series, series_id)

        assert deleted["tombstoned"] is False
        async with factory() as session:
            for model in (SeriesItemRemoval, SeriesTombstone, SeriesExclusion):
                assert (await session.scalars(select(model))).all() == []


@pytest.mark.asyncio
async def test_renamed_series_and_removals_survive_an_emptied_series() -> None:
    async with throwaway_database() as (_, factory):
        g = await add_galleries(
            factory, {n: f"[Alpha] Quiet Harbor {n}" for n in (1, 2)}
        )
        await rebuild_series_groups(factory)
        series_id = (await snapshot(factory))["[Alpha] Quiet Harbor"][0]
        await call(factory, rename_series, series_id, SeriesCreateRequest(name="Kept"))
        await call(
            factory,
            remove_series_items,
            series_id,
            SeriesItemsRequest(gallery_ids=list(g.values())),
        )

        for _ in range(2):
            await rebuild_series_groups(factory)
            assert await snapshot(factory) == {
                "Kept": (series_id, "s::alpha::quietharbor", {}, [])
            }


@pytest.mark.asyncio
async def test_versions_come_from_duplicate_links() -> None:
    async with throwaway_database() as (_, factory):
        g = await add_galleries(
            factory,
            {
                1: "[Alpha] Quiet Harbor 1",
                2: "[Alpha] Quiet Harbor 2",
                3: "[Alpha] Translated Edition",
                4: "[Alpha] Single Page Extract",
                5: "[Alpha] Maybe The Same",
                6: "[Alpha] Subset Of The First",
            },
        )
        # An empty table is the normal state before the dedup worker has run.
        await rebuild_series_groups(factory)
        assert members(await snapshot(factory), "[Alpha] Quiet Harbor") == {g[1], g[2]}

        async with factory() as session, session.begin():
            session.add_all(
                [
                    DuplicateLink(gid_a=1001, gid_b=1003, tier="version", kind="visual_dense"),
                    # One-directional and unconfirmed relations bring nobody in.
                    DuplicateLink(
                        gid_a=1001, gid_b=1004, tier="version", kind="part_look", inside_gid=1004
                    ),
                    DuplicateLink(gid_a=1002, gid_b=1005, tier="review", kind="title"),
                    DuplicateLink(
                        gid_a=1001, gid_b=1006, tier="deletable", kind="contained", redundant_gid=1006
                    ),
                ]
            )
        await rebuild_series_groups(factory)

        assert members(await snapshot(factory), "[Alpha] Quiet Harbor") == {
            g[1],
            g[2],
            g[3],
        }


@pytest.mark.asyncio
async def test_moving_a_member_by_hand_leaves_the_rest_of_its_series() -> None:
    async with throwaway_database() as (_, factory):
        g = await add_galleries(
            factory,
            {
                10: "[Alpha] Quiet Harbor 1",
                11: "[Alpha] Quiet Harbor 2",
                12: "[Alpha] Quiet Harbor 3",
                20: "[Beta] Silver Orchard 1",
                21: "[Beta] Silver Orchard 2",
            },
        )
        await rebuild_series_groups(factory)
        state = await snapshot(factory)
        orchard = state["[Beta] Silver Orchard"][0]

        await call(
            factory, add_series_items, orchard, SeriesItemsRequest(gallery_ids=[g[12]])
        )
        await rebuild_series_groups(factory)
        state = await snapshot(factory)

        assert members(state, "[Alpha] Quiet Harbor") == {g[10], g[11]}
        assert members(state, "[Beta] Silver Orchard") == {g[20], g[21], g[12]}


@pytest.mark.asyncio
async def test_a_dispersed_renamed_series_is_reused_when_it_reappears() -> None:
    async with throwaway_database() as (_, factory):
        g = await add_galleries(
            factory, {n: f"[Alpha] Quiet Harbor {n}" for n in (1, 2)}
        )
        await rebuild_series_groups(factory)
        series_id = (await snapshot(factory))["[Alpha] Quiet Harbor"][0]
        await call(factory, rename_series, series_id, SeriesCreateRequest(name="Kept"))

        await set_trashed(factory, g[2], True)
        await rebuild_series_groups(factory)
        dispersed = await snapshot(factory)
        await set_trashed(factory, g[2], False)
        await rebuild_series_groups(factory)

        expected = {
            "Kept": (series_id, "s::alpha::quietharbor", {g[1]: "auto", g[2]: "auto"}, [])
        }
        assert dispersed == expected
        assert await snapshot(factory) == expected


@pytest.mark.asyncio
async def test_a_pair_judged_distinct_brings_nobody_into_a_series() -> None:
    async with throwaway_database() as (_, factory):
        g = await add_galleries(
            factory,
            {
                1: "[Alpha] Quiet Harbor 1",
                2: "[Alpha] Quiet Harbor 2",
                3: "[Alpha] Looks Like The First",
            },
        )
        async with factory() as session, session.begin():
            session.add(
                DuplicateLink(gid_a=1001, gid_b=1003, tier="version", kind="visual_dense")
            )
            session.add(
                DuplicateDecision(gid_a=1001, gid_b=1003, verdict="distinct", source="user")
            )

        await rebuild_series_groups(factory)

        assert members(await snapshot(factory), "[Alpha] Quiet Harbor") == {g[1], g[2]}


@pytest.mark.asyncio
async def test_cloud_members_and_key_reuse() -> None:
    async with throwaway_database() as (_, factory):
        await add_galleries(factory, {1: "[Alpha] Quiet Harbor 1"})
        async with factory() as session, session.begin():
            session.add_all(
                FavoriteItem(
                    gid=gid, favcat=0, title=f"[Alpha] Quiet Harbor {gid}", url=f"u{gid}", token="t"
                )
                for gid in (2, 3)
            )
        # Another auto row already owns the key the reused row is about to take.
        await add_series(factory, "Stale", "s::alpha::quietharbor", {})
        reused = await add_series(factory, "Old", "s::alpha::oldkey", {})
        async with factory() as session, session.begin():
            session.add(SeriesCloudItem(series_id=reused, gid=2))
            session.add(SeriesCloudExclusion(series_id=reused, gid=3))

        stats = await rebuild_series_groups(factory)
        state = await snapshot(factory)

        assert list(state) == ["[Alpha] Quiet Harbor"]
        assert state["[Alpha] Quiet Harbor"][0] == reused
        assert state["[Alpha] Quiet Harbor"][1] == "s::alpha::quietharbor"
        assert state["[Alpha] Quiet Harbor"][3] == [2]
        assert stats["created"] == 0 and stats["merged"] == 2


@pytest.mark.asyncio
async def test_a_failed_write_leaves_the_old_series_untouched(monkeypatch) -> None:
    async with throwaway_database() as (_, factory):
        g = await add_galleries(
            factory, {n: f"[Alpha] Quiet Harbor {n}" for n in (1, 2)}
        )
        await add_series(factory, "Before", "s::alpha::before", {g[1]: "auto"})
        before = await snapshot(factory)

        async def fail(self, rows):
            raise RuntimeError("write failed")

        monkeypatch.setattr(SeriesRepository, "insert_items", fail)
        with pytest.raises(RuntimeError, match="write failed"):
            await rebuild_series_groups(factory)

        assert await snapshot(factory) == before


@pytest.mark.asyncio
async def test_the_rebuild_writes_in_batches() -> None:
    async with throwaway_database() as (engine, factory):
        titles = {
            n * 10 + part: f"[Writer{n}] Long Running Story {n:02d}x {part}"
            for n in range(60)
            for part in (1, 2)
        }
        g = await add_galleries(factory, titles)
        async with factory() as session, session.begin():
            tag = Tag(namespace="artist", name="shared tag")
            session.add(tag)
            await session.flush()
            session.add(GalleryTag(gallery_id=g[1], tag_id=tag.id))
        statements: list[str] = []
        event.listen(
            engine.sync_engine,
            "before_cursor_execute",
            lambda conn, cursor, statement, *rest: statements.append(statement),
        )

        first = await rebuild_series_groups(factory)
        created = len(statements)
        statements.clear()
        second = await rebuild_series_groups(factory)

        assert first["created"] == 60 and second["created"] == 0
        assert created < 30 and len(statements) < 30
