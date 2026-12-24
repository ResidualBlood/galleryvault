"""Series rebuild keeps manual decisions (docs/specs/dedup-series.md §3.6, §6.2, §8.7).

The rebuild tests run the real service against PostgreSQL in a throwaway
database, so the shared test database is never rewritten.  They are skipped
when no database is reachable; the container acceptance requires 0 skipped.
"""

import asyncio
import uuid
from contextlib import asynccontextmanager

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, event, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from galleryvault.app import dependencies
from galleryvault.app.routers.series import (
    SeriesCloudItemsRequest,
    SeriesCreateRequest,
    SeriesItemsRequest,
    add_series_cloud_items,
    add_series_items,
    create_series,
    delete_series,
    delete_series_tombstone,
    list_series,
    list_series_tombstones,
    remove_series_cloud_items,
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
from galleryvault.services import series as series_service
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
        manual_cloud=kw.get("manual_cloud", set()),
    )


def placed(plan) -> dict[int | None, list[int]]:
    return {w.series_id: w.local for w in plan.writes}


def clusters_of(*feats):
    return cluster_series(feats)[0]


def cloud_feat(gid: int, title: str) -> GalleryFeatures:
    return GalleryFeatures(None, gid=gid, title=title, is_local=False)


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


def test_a_removed_gid_stays_out_of_that_series_only() -> None:
    clusters = clusters_of(harbor(1, 1), harbor(2, 2), harbor(3, 3))
    series = stored(7, {1: "auto", 2: "auto"})

    plan = plan_series(clusters, [series], SeriesDecisions(removed={(7, 1003)}))
    assert placed(plan) == {7: [1, 2]}

    elsewhere = plan_series(clusters, [series], SeriesDecisions(removed={(99, 1003)}))
    assert placed(elsewhere) == {7: [1, 2, 3]}


def test_a_series_emptied_by_hand_is_kept_so_the_removals_survive() -> None:
    # Dropping the row would cascade the removal records and the next rebuild
    # would put every removed member back.
    clusters = clusters_of(harbor(1, 1), harbor(2, 2))
    emptied = stored(7, {})

    plan = plan_series(
        clusters, [emptied], SeriesDecisions(removed={(7, 1001), (7, 1002)})
    )

    assert plan.drop == []
    assert placed(plan) == {7: []}
    assert plan.writes[0].match_key == "s::alpha::quietharbor"


@pytest.mark.parametrize(
    ("kw", "members_", "decisions"),
    [
        ({"name_manual": True}, {1: "auto", 2: "auto"}, SeriesDecisions()),
        ({}, {1: "auto", 2: "auto", 9: "manual"}, SeriesDecisions()),
        ({}, {1: "auto", 2: "auto"}, SeriesDecisions(removed={(7, 1003)})),
    ],
    ids=["renamed", "holds a manual member", "holds a removal"],
)
def test_a_series_the_user_touched_keeps_key_and_members(kw, members_, decisions) -> None:
    plan = plan_series([], [stored(7, members_, **kw)], decisions)

    assert plan.drop == []
    assert [(w.series_id, w.match_key, w.local) for w in plan.writes] == [
        (7, "s::alpha::quietharbor", [1, 2])
    ]


def test_an_untouched_series_that_disperses_is_dropped() -> None:
    plan = plan_series([], [stored(7, {1: "auto", 2: "auto"})], SeriesDecisions())

    assert (plan.writes, plan.drop) == ([], [7])


def test_a_dispersed_touched_series_gives_up_members_placed_elsewhere() -> None:
    renamed = stored(7, {1: "auto", 5: "auto"}, name_manual=True, match_key="s::x::gone")
    clusters = clusters_of(harbor(1, 1), harbor(2, 2), harbor(3, 3))
    other = stored(8, {2: "auto", 3: "auto"})

    plan = plan_series(clusters, [renamed, other], SeriesDecisions())

    assert placed(plan) == {8: [1, 2, 3], 7: [5]}


def test_a_touched_series_keeps_its_members_over_a_namesake_cluster() -> None:
    renamed = stored(7, {8: "auto", 9: "auto"}, name_manual=True)

    plan = plan_series(clusters_of(harbor(1, 1), harbor(2, 2)), [renamed], SeriesDecisions())

    assert [(w.series_id, w.match_key, w.local) for w in plan.writes] == [
        (None, "s::alpha::quietharbor::2", [1, 2]),
        (7, "s::alpha::quietharbor", [8, 9]),
    ]


def test_equal_overlap_goes_to_the_lowest_series_id() -> None:
    clusters = clusters_of(harbor(1, 1), harbor(2, 2))

    plan = plan_series(
        clusters,
        [stored(8, {2: "auto"}, name_manual=True), stored(7, {1: "auto"})],
        SeriesDecisions(),
    )

    assert placed(plan)[7] == [1, 2]


def test_a_manual_cloud_member_stays_put_and_is_not_offered_elsewhere() -> None:
    clusters = clusters_of(
        harbor(1, 1), harbor(2, 2), cloud_feat(55, "[Alpha] Quiet Harbor 3")
    )
    holder = stored(8, {}, match_key="s::beta::other", manual_cloud={55})

    plan = plan_series(clusters, [stored(7, {1: "auto"}), holder], SeriesDecisions())

    assert [(w.series_id, w.cloud) for w in plan.writes if w.cloud] == []
    assert plan.drop == []
    assert plan.kept_manual == 1


def test_a_downloaded_cloud_member_still_counts_for_its_series() -> None:
    plan = plan_series(
        clusters_of(harbor(1, 1), harbor(2, 2)),
        [stored(7, {}, match_key="s::alpha::oldkey", cloud={1001, 1002})],
        SeriesDecisions(),
    )

    assert placed(plan) == {7: [1, 2]}


@pytest.mark.parametrize(
    ("key", "gids", "blocked"),
    [
        ("s::alpha::quietharbor", {1001}, True),
        ("s::alpha::quietharbor::2", {1001}, True),
        ("s::alpha::renamed", {1001, 1002}, True),
        ("s::alpha::renamed", {1001}, False),
        ("s::alpha::quietharbor", {5001, 5002}, False),
        ("s::alpha::quietharbor", set(), False),
    ],
    ids=[
        "same key, shares a member",
        "same key behind a collision suffix",
        "mostly deleted members",
        "new key, a third of the members",
        "same key, no member in common",
        "empty tombstone",
    ],
)
def test_tombstones_block_by_members(key, gids, blocked) -> None:
    clusters = clusters_of(harbor(1, 1), harbor(2, 2), harbor(3, 3))

    plan = plan_series(
        clusters, [], SeriesDecisions(tombstones=[(key, frozenset(gids))])
    )

    assert (plan.writes == []) is blocked
    assert plan.skipped_tombstoned == int(blocked)


def test_a_tombstone_does_not_block_an_unrelated_cloud_only_series() -> None:
    cloud = [cloud_feat(gid, f"[Alpha] Quiet Harbor {gid}") for gid in (1, 2)]

    plan = plan_series(
        cluster_series(cloud)[0],
        [],
        SeriesDecisions(tombstones=[("s::alpha::quietharbor", frozenset({5, 6}))]),
    )

    assert [w.cloud for w in plan.writes] == [[1, 2]]


def test_a_removed_cloud_member_is_not_offered_again() -> None:
    clusters = clusters_of(
        harbor(1, 1), harbor(2, 2), cloud_feat(55, "[Alpha] Quiet Harbor 3")
    )

    plan = plan_series(
        clusters, [stored(7, {1: "auto"})], SeriesDecisions(removed={(7, 55)})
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
        # a cloud member.
        hand_made = await add_series(
            factory, "My Shelf", None, {g[6]: "manual", g[9]: "manual"}, name_manual=True
        )
        async with factory() as session, session.begin():
            session.add(SeriesCloudItem(series_id=hand_made, gid=7001))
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
        g |= await add_galleries(factory, {4: "[Alpha] Quiet Harbor 4"})
        await rebuild_series_groups(factory)
        assert await snapshot(factory) == {}

        listed = await call(factory, list_series_tombstones)
        assert [(t["match_key"], t["member_gids"]) for t in listed] == [
            ("s::alpha::quietharbor", [1001, 1002, 1003])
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


def serve_duplicates_with(monkeypatch, saved: str, fallback: tuple[str, ...] = ()) -> None:
    settings = get_settings().model_copy(update={"dedup_engine": saved})
    monkeypatch.setattr(
        dependencies, "get_current_settings", lambda: settings.with_dedup_fallback(fallback)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("saved", "fallback"),
    [("title", ()), ("content", ("relations_missing",))],
    ids=["title", "content fallen back to title"],
)
async def test_versions_bring_nobody_in_unless_the_content_engine_serves(
    monkeypatch, saved, fallback
) -> None:
    serve_duplicates_with(monkeypatch, saved, fallback)
    async with throwaway_database() as (_, factory):
        g = await add_galleries(
            factory,
            {
                1: "[Alpha] Quiet Harbor 1",
                2: "[Alpha] Quiet Harbor 2",
                3: "[Alpha] Translated Edition",
            },
        )
        async with factory() as session, session.begin():
            session.add(
                DuplicateLink(gid_a=1001, gid_b=1003, tier="version", kind="visual_dense")
            )

        await rebuild_series_groups(factory)
        assert members(await snapshot(factory), "[Alpha] Quiet Harbor") == {g[1], g[2]}

        serve_duplicates_with(monkeypatch, "content")
        await rebuild_series_groups(factory)
        assert members(await snapshot(factory), "[Alpha] Quiet Harbor") == {g[1], g[2], g[3]}

        serve_duplicates_with(monkeypatch, saved, fallback)
        await rebuild_series_groups(factory)
        assert members(await snapshot(factory), "[Alpha] Quiet Harbor") == {g[1], g[2]}


@pytest.mark.asyncio
async def test_versions_come_from_duplicate_links(monkeypatch) -> None:
    serve_duplicates_with(monkeypatch, "content")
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
async def test_a_pair_judged_distinct_brings_nobody_into_a_series(monkeypatch) -> None:
    serve_duplicates_with(monkeypatch, "content")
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


async def favourite(factory, *gids: int, title: str = "[Alpha] Quiet Harbor") -> None:
    async with factory() as session, session.begin():
        session.add_all(
            FavoriteItem(
                gid=gid, favcat=0, title=f"{title} {gid}", url=f"u{gid}", token="t"
            )
            for gid in gids
        )


async def cloud_rows(factory) -> set[tuple[int, int, str]]:
    async with factory() as session:
        rows = (await session.scalars(select(SeriesCloudItem))).all()
    return {(r.series_id, r.gid, r.source) for r in rows}


@pytest.mark.asyncio
async def test_hand_added_cloud_members_survive_and_follow_the_download() -> None:
    async with throwaway_database() as (_, factory):
        g = await add_galleries(
            factory, {n: f"[Alpha] Quiet Harbor {n}" for n in (1, 2)}
        )
        await favourite(factory, 2001, title="Amber Meadow")
        # Two namesakes: without the shelf's claim on 2002 they would cluster.
        await favourite(factory, 2002, 2003, title="[Gamma] Paper Lantern")
        await rebuild_series_groups(factory)
        auto = (await snapshot(factory))["[Alpha] Quiet Harbor"][0]
        shelf = (await call(factory, create_series, SeriesCreateRequest(name="Shelf")))["id"]
        for series_id, gid in ((auto, 2001), (shelf, 2002)):
            await call(
                factory, add_series_cloud_items, series_id, SeriesCloudItemsRequest(gids=[gid])
            )

        # The pair clustered before one of them was put on the shelf.
        stats = await rebuild_series_groups(factory)
        assert stats["kept_manual"] == 1
        assert await cloud_rows(factory) == {(auto, 2001, "manual"), (shelf, 2002, "manual")}
        async with factory() as session:
            page = await list_series(
                page=1, page_size=25, show_all=1, tags_limit=None, session=session
            )
        assert {
            (item["id"], m["gid"]): m["source"]
            for item in page["items"]
            for m in item["galleries"]
        } == {(auto, 1001): "auto", (auto, 1002): "auto", (auto, 2001): "manual", (shelf, 2002): "manual"}

        # Both get downloaded; the next rebuild turns them into local members.
        g |= await add_galleries(factory, {1001: "Downloaded One", 1002: "Downloaded Two"})
        await rebuild_series_groups(factory)

        assert await cloud_rows(factory) == set()
        state = await snapshot(factory)
        assert state["[Alpha] Quiet Harbor"][2] == {
            g[1]: "auto",
            g[2]: "auto",
            g[1001]: "manual",
        }
        assert state["Shelf"][2] == {g[1002]: "manual"}


@pytest.mark.asyncio
async def test_a_cloud_member_that_cannot_be_converted_is_left_alone() -> None:
    async with throwaway_database() as (_, factory):
        g = await add_galleries(factory, {1001: "Downloaded", 1002: "File Gone"})
        first = await add_series(factory, "First", None, {g[1001]: "manual"})
        second = await add_series(factory, "Second", None, {})
        async with factory() as session, session.begin():
            (await session.get(Gallery, g[1002])).expunged = True
            session.add_all(
                [
                    SeriesCloudItem(series_id=first, gid=2001, source="manual"),
                    SeriesCloudItem(series_id=second, gid=2001, source="manual"),
                    SeriesCloudItem(series_id=second, gid=2002, source="manual"),
                ]
            )

        await rebuild_series_groups(factory)

        # The gallery can sit in one series: the other keeps its cloud entry, and
        # a row whose files are gone is not a local gallery to convert to.
        assert await cloud_rows(factory) == {(second, 2001, "manual"), (second, 2002, "manual")}
        assert (await snapshot(factory))["First"][2] == {g[1001]: "manual"}


@pytest.mark.asyncio
async def test_deleting_one_series_leaves_its_namesakes_alone() -> None:
    async with throwaway_database() as (_, factory):
        g = await add_galleries(
            factory, {n: f"[Alpha] Quiet Harbor {n}" for n in (1, 2)}
        )
        await rebuild_series_groups(factory)
        series_id = (await snapshot(factory))["[Alpha] Quiet Harbor"][0]
        await favourite(factory, 3)
        await rebuild_series_groups(factory)
        await call(factory, delete_series, series_id)
        listed = await call(factory, list_series_tombstones)
        assert listed[0]["member_gids"] == [3, 1001, 1002]

        # Same key, none of the same works.
        async with factory() as session, session.begin():
            for gallery_id in g.values():
                (await session.get(Gallery, gallery_id)).trashed = True
            await session.execute(text("DELETE FROM favorite_items"))
        h = await add_galleries(
            factory, {n: f"[Alpha] Quiet Harbor {n}" for n in (8, 9)}
        )
        await rebuild_series_groups(factory)

        assert members(await snapshot(factory), "[Alpha] Quiet Harbor") == set(h.values())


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


# ---- galleries without a gid (§6.2) ------------------------------------------


async def drop_gids(factory, *gallery_ids: int) -> None:
    async with factory() as session, session.begin():
        for gallery_id in gallery_ids:
            (await session.get(Gallery, gallery_id)).gid = None


@pytest.mark.asyncio
async def test_a_gallery_without_a_gid_stays_removed() -> None:
    """Removals are keyed by gid; without one the global exclusion records it."""
    async with throwaway_database() as (_, factory):
        g = await add_galleries(
            factory, {n: f"[Alpha] Quiet Harbor {n}" for n in (1, 2, 3)}
        )
        await drop_gids(factory, g[3])
        await rebuild_series_groups(factory)
        series_id = (await snapshot(factory))["[Alpha] Quiet Harbor"][0]
        body = SeriesItemsRequest(gallery_ids=[g[3]])

        await call(factory, remove_series_items, series_id, body)
        await rebuild_series_groups(factory)
        assert members(await snapshot(factory), "[Alpha] Quiet Harbor") == {g[1], g[2]}

        await call(factory, add_series_items, series_id, body)
        await rebuild_series_groups(factory)
        state = await snapshot(factory)
        assert state["[Alpha] Quiet Harbor"][2][g[3]] == "manual"
        async with factory() as session:
            assert (await session.scalars(select(SeriesExclusion))).all() == []


@pytest.mark.asyncio
async def test_a_series_without_any_gid_leaves_no_tombstone() -> None:
    """An empty tombstone would block nothing, so deleting must not claim one."""
    async with throwaway_database() as (_, factory):
        g = await add_galleries(
            factory, {n: f"[Alpha] Quiet Harbor {n}" for n in (1, 2)}
        )
        await drop_gids(factory, *g.values())
        await rebuild_series_groups(factory)
        series_id = (await snapshot(factory))["[Alpha] Quiet Harbor"][0]

        answer = await call(factory, delete_series, series_id)

        assert answer["tombstoned"] is False
        assert await call(factory, list_series_tombstones) == []


# ---- adding back lifts cloud removals (§8.7) ----------------------------------


@pytest.mark.asyncio
async def test_adding_back_clears_the_cloud_removal() -> None:
    async with throwaway_database() as (_, factory):
        await add_galleries(factory, {n: f"[Alpha] Quiet Harbor {n}" for n in (1, 2)})
        await favourite(factory, 2001, 2002)
        await rebuild_series_groups(factory)
        series_id = (await snapshot(factory))["[Alpha] Quiet Harbor"][0]
        await call(
            factory,
            remove_series_cloud_items,
            series_id,
            SeriesCloudItemsRequest(gids=[2001, 2002]),
        )
        async with factory() as session:
            assert await SeriesRepository(session).get_removals() == {
                (series_id, 2001),
                (series_id, 2002),
            }

        # One is added back while still in the cloud, the other after download.
        await call(
            factory,
            add_series_cloud_items,
            series_id,
            SeriesCloudItemsRequest(gids=[2001]),
        )
        downloaded = (await add_galleries(factory, {3: "[Alpha] Quiet Harbor 3"}))[3]
        async with factory() as session, session.begin():
            (await session.get(Gallery, downloaded)).gid = 2002
        await call(
            factory,
            add_series_items,
            series_id,
            SeriesItemsRequest(gallery_ids=[downloaded]),
        )

        async with factory() as session:
            assert await SeriesRepository(session).get_removals() == set()


# ---- the table lock (§6.2: an edit is never overwritten) ----------------------


@asynccontextmanager
async def impatient_sessions(engine):
    """Sessions that give up quickly instead of queueing behind a lock."""
    other = create_async_engine(
        engine.url, connect_args={"server_settings": {"lock_timeout": "300ms"}}
    )
    try:
        yield async_sessionmaker(other, expire_on_commit=False)
    finally:
        await other.dispose()


@pytest.mark.asyncio
async def test_edits_wait_while_the_plan_is_applied(monkeypatch) -> None:
    async with throwaway_database() as (engine, factory):
        g = await add_galleries(
            factory, {n: f"[Alpha] Quiet Harbor {n}" for n in (1, 2)}
        )
        await rebuild_series_groups(factory)
        series_id = (await snapshot(factory))["[Alpha] Quiet Harbor"][0]
        extra = (await add_galleries(factory, {5: "Unrelated Standalone Work"}))[5]
        apply_plan = series_service._apply_plan

        async with impatient_sessions(engine) as impatient:

            async def edit_then_apply(*args):
                with pytest.raises(DBAPIError, match="lock timeout"):
                    async with impatient() as session, session.begin():
                        await SeriesRepository(session).add_items(series_id, [extra])
                return await apply_plan(*args)

            monkeypatch.setattr(series_service, "_apply_plan", edit_then_apply)
            await rebuild_series_groups(factory)

        assert members(await snapshot(factory), "[Alpha] Quiet Harbor") == set(
            g.values()
        )


@pytest.mark.asyncio
async def test_slow_reads_block_nobody_and_later_edits_are_kept(monkeypatch) -> None:
    async with throwaway_database() as (engine, factory):
        g = await add_galleries(
            factory, {n: f"[Alpha] Quiet Harbor {n}" for n in (1, 2, 3, 4, 5)}
        )
        await drop_gids(factory, g[5])
        await favourite(factory, 2001)
        await rebuild_series_groups(factory)
        series_id = (await snapshot(factory))["[Alpha] Quiet Harbor"][0]
        shelf = (
            await call(factory, create_series, SeriesCreateRequest(name="Shelf"))
        )["id"]
        load_features = series_service._load_features

        async with impatient_sessions(engine) as impatient:

            async def load_then_edit(repo):
                features = await load_features(repo)
                # Everything read so far is out of date after these edits.
                await call(
                    impatient,
                    add_series_items,
                    shelf,
                    SeriesItemsRequest(gallery_ids=[g[3]]),
                )
                await call(
                    impatient,
                    add_series_cloud_items,
                    shelf,
                    SeriesCloudItemsRequest(gids=[2001]),
                )
                await call(
                    impatient,
                    remove_series_items,
                    series_id,
                    SeriesItemsRequest(gallery_ids=[g[5]]),
                )
                async with impatient() as session, session.begin():
                    await session.execute(delete(Gallery).where(Gallery.id == g[4]))
                return features

            monkeypatch.setattr(series_service, "_load_features", load_then_edit)
            await rebuild_series_groups(factory)

        state = await snapshot(factory)
        assert members(state, "[Alpha] Quiet Harbor") == {g[1], g[2]}
        assert state["[Alpha] Quiet Harbor"][3] == []
        assert state["Shelf"][2] == {g[3]: "manual"}
        assert state["Shelf"][3] == [2001]


@pytest.mark.asyncio
async def test_a_gallery_being_deleted_does_not_fail_either_side(monkeypatch) -> None:
    """The delete holds the gallery row and waits for the lock; writing that
    gallery anyway would deadlock the two."""
    async with throwaway_database() as (_, factory):
        g = await add_galleries(
            factory, {n: f"[Alpha] Quiet Harbor {n}" for n in (1, 2, 3)}
        )
        await rebuild_series_groups(factory)
        lock = SeriesRepository.lock_for_rebuild
        deletions = []

        async def delete_third() -> None:
            async with factory() as session, session.begin():
                await session.execute(delete(Gallery).where(Gallery.id == g[3]))

        async def lock_then_delete(repo) -> None:
            await lock(repo)
            deletions.append(asyncio.create_task(delete_third()))
            await asyncio.sleep(0.3)

        monkeypatch.setattr(SeriesRepository, "lock_for_rebuild", lock_then_delete)
        await rebuild_series_groups(factory)
        await deletions[0]

        assert members(await snapshot(factory), "[Alpha] Quiet Harbor") == {g[1], g[2]}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "as_cloud", [False, True], ids=["library member", "cloud member now downloaded"]
)
async def test_a_manual_member_does_not_decide_where_the_others_go(
    as_cloud: bool,
) -> None:
    async with throwaway_database() as (_, factory):
        g = await add_galleries(
            factory,
            {
                1: "[Gamma] Quiet Harbor 1",
                2: "Quiet Harbor 2",
                3: "[Alpha] Quiet Harbor 3",
            },
        )
        by_hand = {} if as_cloud else {g[1]: "manual"}
        shelf = await add_series(factory, "Shelf", "s::gamma::quietharbor", by_hand)
        if as_cloud:
            async with factory() as session, session.begin():
                session.add(
                    SeriesCloudItem(series_id=shelf, gid=1001, source="manual")
                )

        await rebuild_series_groups(factory)
        state = await snapshot(factory)

        assert any({g[2], g[3]} <= members(state, name) for name in state)
        assert state["Shelf"][2][g[1]] == "manual"
        await rebuild_series_groups(factory)
        assert await snapshot(factory) == state


async def add_tags(factory, tags: dict[int, list[tuple[str, str]]]) -> None:
    async with factory() as session, session.begin():
        rows: dict[tuple[str, str], Tag] = {}
        for gallery_id, pairs in tags.items():
            for namespace, name in pairs:
                if (namespace, name) not in rows:
                    row = Tag(namespace=namespace, name=name)
                    session.add(row)
                    await session.flush()
                    rows[namespace, name] = row
                session.add(
                    GalleryTag(gallery_id=gallery_id, tag_id=rows[namespace, name].id)
                )


@pytest.mark.asyncio
async def test_a_manual_member_does_not_join_two_series() -> None:
    """The hand-added gallery matches both series, which do not match each other."""
    async with throwaway_database() as (_, factory):
        g = await add_galleries(
            factory,
            {
                1: "[Alpha] Quiet Harbor 1",
                2: "[Alpha] Quiet Harbor 2",
                3: "[Beta] Quiet Harbor Extra 1",
                4: "[Beta] Quiet Harbor Extra 2",
                5: "[Beta] Quiet Harbor",
                6: "[Gamma] Paper Lantern 1",
                7: "[Gamma] Paper Lantern 2",
            },
        )
        circle, parody = ("group", "harbor club"), ("parody", "made up show")
        await add_tags(
            factory,
            {
                g[1]: [circle, parody],
                g[2]: [circle, parody],
                g[3]: [circle],
                g[4]: [circle],
                g[5]: [circle, parody],
            },
        )
        await add_series(
            factory, "One", "s::alpha::quietharbor", {g[1]: "auto", g[2]: "auto"}
        )
        await add_series(
            factory, "Two", "s::beta::quietharborextra", {g[3]: "auto", g[4]: "auto"}
        )
        await add_series(
            factory,
            "Three",
            "s::gamma::paperlantern",
            {g[6]: "auto", g[7]: "auto", g[5]: "manual"},
        )

        await rebuild_series_groups(factory)
        state = await snapshot(factory)

        assert sorted(sorted(row[2]) for row in state.values()) == sorted(
            sorted(g[n] for n in series) for series in ([1, 2], [3, 4], [5, 6, 7])
        )
        # Nor does it name the series it was put in, or give it its key.
        assert state["[Gamma] Paper Lantern"][1] == "s::gamma::paperlantern"


@pytest.mark.asyncio
async def test_removing_a_gallery_without_a_gid_keeps_its_series() -> None:
    """Two members: what is left no longer clusters, yet the user touched it."""
    async with throwaway_database() as (_, factory):
        g = await add_galleries(
            factory, {n: f"[Alpha] Quiet Harbor {n}" for n in (1, 2)}
        )
        await drop_gids(factory, g[2])
        await rebuild_series_groups(factory)
        series_id = (await snapshot(factory))["[Alpha] Quiet Harbor"][0]
        body = SeriesItemsRequest(gallery_ids=[g[2]])

        await call(factory, remove_series_items, series_id, body)
        await rebuild_series_groups(factory)
        state = await snapshot(factory)
        assert [(row[0], set(row[2])) for row in state.values()] == [(series_id, {g[1]})]

        await call(factory, add_series_items, series_id, body)
        await rebuild_series_groups(factory)
        state = await snapshot(factory)
        assert state["[Alpha] Quiet Harbor"][0] == series_id
        assert members(state, "[Alpha] Quiet Harbor") == {g[1], g[2]}


@pytest.mark.asyncio
@pytest.mark.parametrize("renamed", [False, True], ids=["untouched", "renamed"])
async def test_a_cloud_member_no_longer_favourited_goes_at_the_next_rebuild(
    renamed: bool,
) -> None:
    """What a favourite removed while a rebuild was running can leave behind."""
    async with throwaway_database() as (_, factory):
        g = await add_galleries(factory, {1: "[Alpha] Quiet Harbor 1"})
        await favourite(factory, 2002, title="[Beta] Silver Orchard")
        series_id = await add_series(
            factory,
            "Shelf",
            "s::alpha::gone",
            {g[1]: "auto"},
            name_manual=renamed,
        )
        async with factory() as session, session.begin():
            session.add_all(
                SeriesCloudItem(series_id=series_id, gid=gid) for gid in (2001, 2002)
            )

        await rebuild_series_groups(factory)

        # The one still favourited stays with a series the user touched.
        expected = {(series_id, 2002, "auto")} if renamed else set()
        assert await cloud_rows(factory) == expected


async def removed_one_by_one(factory, *gallery_ids: int) -> int:
    await rebuild_series_groups(factory)
    series_id = (await snapshot(factory))["[Alpha] Quiet Harbor"][0]
    for gallery_id in gallery_ids:
        body = SeriesItemsRequest(gallery_ids=[gallery_id])
        await call(factory, remove_series_items, series_id, body)
        await rebuild_series_groups(factory)
    return series_id


@pytest.mark.asyncio
async def test_a_deleted_series_emptied_by_hand_does_not_come_back() -> None:
    async with throwaway_database() as (_, factory):
        g = await add_galleries(
            factory, {n: f"[Alpha] Quiet Harbor {n}" for n in (1, 2)}
        )
        series_id = await removed_one_by_one(factory, *g.values())

        answer = await call(factory, delete_series, series_id)
        await rebuild_series_groups(factory)

        assert await snapshot(factory) == {}
        assert answer["tombstoned"] is True


@pytest.mark.asyncio
async def test_removed_members_of_a_deleted_series_stay_apart() -> None:
    async with throwaway_database() as (_, factory):
        g = await add_galleries(
            factory, {n: f"[Alpha] Quiet Harbor {n}" for n in (1, 2, 3)}
        )
        series_id = await removed_one_by_one(factory, g[1], g[2])

        await call(factory, delete_series, series_id)
        await set_trashed(factory, g[3], True)
        await rebuild_series_groups(factory)

        assert await snapshot(factory) == {}


@pytest.mark.asyncio
async def test_a_deleted_series_emptied_of_cloud_members_does_not_come_back() -> None:
    async with throwaway_database() as (_, factory):
        await favourite(factory, 2001, 2002)
        await rebuild_series_groups(factory)
        series_id = (await snapshot(factory))["[Alpha] Quiet Harbor"][0]
        body = SeriesCloudItemsRequest(gids=[2001, 2002])
        await call(factory, remove_series_cloud_items, series_id, body)

        answer = await call(factory, delete_series, series_id)
        await rebuild_series_groups(factory)

        assert await snapshot(factory) == {}
        assert answer["tombstoned"] is True


@pytest.mark.asyncio
async def test_a_hand_added_member_locked_elsewhere_keeps_its_series() -> None:
    async with throwaway_database() as (_, factory):
        g = await add_galleries(
            factory, {1: "[Alpha] Quiet Harbor 1", 2: "Hand Added Extra"}
        )
        by_hand = {g[1]: "auto", g[2]: "manual"}
        series_id = await add_series(factory, "Shelf", "s::alpha::quietharbor", by_hand)

        async with factory() as other, other.begin():
            await other.execute(
                update(Gallery).where(Gallery.id == g[2]).values(path_hash="moved")
            )
            await asyncio.wait_for(rebuild_series_groups(factory), 30)
        await rebuild_series_groups(factory)

        state = await snapshot(factory)
        assert state["Shelf"][0] == series_id
        assert state["Shelf"][2] == by_hand
