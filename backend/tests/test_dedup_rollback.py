import importlib.util
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import delete, select, update
from test_series_plan import add_galleries, add_series, snapshot, throwaway_database

from galleryvault.db.models import (
    AppConfig,
    DuplicateDecision,
    DuplicateGroup,
    Gallery,
    Series,
    SeriesCloudExclusion,
    SeriesCloudItem,
    SeriesExclusion,
    SeriesItem,
    SeriesItemRemoval,
    SeriesTombstone,
    TaskRun,
)
from galleryvault.services.series import rebuild_series_groups

VERSIONS = Path(__file__).resolve().parent.parent / "alembic" / "versions"
WHEN = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


def _migration():
    (path,) = VERSIONS.glob("*_dedup_content.py")
    spec = importlib.util.spec_from_file_location("dedup_content_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def migrate(engine, *directions: str) -> None:
    migration = _migration()

    def run(connection):
        with Operations.context(MigrationContext.configure(connection)):
            for direction in directions:
                getattr(migration, direction)()

    async with engine.begin() as connection:
        await connection.run_sync(run)


@pytest.fixture
async def database():
    async with throwaway_database() as found:
        yield found


async def seed(factory) -> None:
    async with factory() as session, session.begin():
        session.add_all(
            [
                Series(id=1, name="Invented Auto", match_key="invented auto"),
                Series(id=2, name="Invented Manual", match_key=None),
                Series(id=3, name="Invented Gone", match_key="invented gone"),
            ]
        )
        await session.flush()
        session.add_all(
            [
                DuplicateDecision(gid_a=1, gid_b=2, verdict="distinct", decided_at=WHEN),
                DuplicateDecision(gid_a=3, gid_b=4, verdict="same", decided_at=WHEN),
                DuplicateDecision(
                    gid_a=5, gid_b=6, verdict="distinct", source="migrated", decided_at=WHEN
                ),
                SeriesItemRemoval(series_id=1, gid=11, removed_at=WHEN),
                SeriesItemRemoval(series_id=3, gid=12, removed_at=WHEN),
                SeriesTombstone(match_key="invented deleted", member_gids=[21, 22], deleted_at=WHEN),
                SeriesCloudItem(series_id=1, gid=31, source="manual"),
                SeriesCloudItem(series_id=1, gid=32, source="auto"),
                SeriesCloudItem(series_id=1, gid=35, source="auto"),
                SeriesCloudItem(series_id=2, gid=33, source="manual"),
                SeriesCloudItem(series_id=3, gid=34, source="manual"),
            ]
        )


async def manual_rows(factory) -> dict[str, set]:
    async with factory() as session:
        return {
            "decisions": {
                (r.gid_a, r.gid_b, r.verdict, r.source, r.decided_at)
                for r in await session.scalars(select(DuplicateDecision))
            },
            "removals": {
                (r.series_id, r.gid, r.removed_at)
                for r in await session.scalars(select(SeriesItemRemoval))
            },
            "tombstones": {
                (r.match_key, tuple(r.member_gids), r.deleted_at)
                for r in await session.scalars(select(SeriesTombstone))
            },
            "cloud_items": {
                (r.series_id, r.gid, r.source)
                for r in await session.scalars(select(SeriesCloudItem))
            },
        }


async def export(factory) -> dict:
    from galleryvault.scripts.dedup_manual_data import export_manual_data

    async with factory() as session:
        return json.loads(json.dumps(await export_manual_data(session)))


async def restore(factory, data) -> dict:
    from galleryvault.scripts.dedup_manual_data import import_manual_data

    async with factory() as session, session.begin():
        return await import_manual_data(session, data)


async def rebuild_as_the_previous_release(factory, *, forgets: int) -> None:
    async with factory() as session, session.begin():
        await session.execute(delete(SeriesCloudItem).where(SeriesCloudItem.gid == forgets))


async def test_downgrade_forgets_the_dedup_settings(database) -> None:
    engine, factory = database
    stored = {"dedup_engine": "content", "dedup_worker_enabled": True, "title_display": "japanese"}
    async with factory() as session, session.begin():
        session.add(AppConfig(key="user_settings", value=stored))
        session.add(AppConfig(key="runtime_auth", value={"dedup_engine": "kept"}))

    await migrate(engine, "downgrade")

    async with factory() as session:
        rows = {row.key: row.value for row in await session.scalars(select(AppConfig))}
    assert rows == {
        "user_settings": {"title_display": "japanese"},
        "runtime_auth": {"dedup_engine": "kept"},
    }


async def test_a_round_trip_keeps_every_decision(database) -> None:
    engine, factory = database
    await seed(factory)
    before = await manual_rows(factory)
    data = await export(factory)

    await migrate(engine, "downgrade", "upgrade")
    await rebuild_as_the_previous_release(factory, forgets=31)
    report = await restore(factory, data)

    assert await manual_rows(factory) == before
    assert report["skipped"] == []
    assert report["restored"] == {
        "decisions": 3,
        "removals": 2,
        "tombstones": 1,
        "cloud_items": 2,
        "manual_items": 0,
        "cloud_exclusions": 0,
    }
    assert (await restore(factory, data))["restored"] == report["restored"]
    assert len((await manual_rows(factory))["tombstones"]) == 1


async def test_later_choices_of_the_old_release_win(database) -> None:
    engine, factory = database
    await seed(factory)
    data = await export(factory)
    await migrate(engine, "downgrade", "upgrade")

    async with factory() as session, session.begin():
        session.add(
            DuplicateGroup(
                kind="cross_gid",
                status="dismissed",
                group_key="made|up",
                member_gids=[3, 4],
                payload={},
                present=True,
            )
        )
        session.add(SeriesCloudExclusion(series_id=1, gid=31))
        await session.execute(
            delete(SeriesCloudItem).where(
                SeriesCloudItem.series_id == 1, SeriesCloudItem.gid == 31
            )
        )
        await session.execute(delete(Series).where(Series.id == 3))
        session.add(Series(id=9, name="Invented Gone", match_key="invented gone"))

    report = await restore(factory, data)

    after = await manual_rows(factory)
    assert {row[:3] for row in after["decisions"]} == {(1, 2, "distinct"), (5, 6, "distinct")}
    assert after["removals"] == {(1, 11, WHEN)}
    assert after["cloud_items"] == {(1, 32, "auto"), (1, 35, "auto"), (2, 33, "manual")}
    assert sorted((row["table"], row["reason"]) for row in report["skipped"]) == [
        ("cloud_items", "removed_later"),
        ("cloud_items", "series_gone"),
        ("decisions", "dismissed_later"),
        ("removals", "series_gone"),
    ]


async def test_a_file_from_elsewhere_is_refused(database) -> None:
    _, factory = database

    with pytest.raises(ValueError):
        await restore(factory, {"format": 2})


async def test_downgrade_drops_the_dedup_run_records(database) -> None:
    engine, factory = database
    async with factory() as session, session.begin():
        session.add_all(
            TaskRun(name=name, run_id=name, status="success", started_at=WHEN, completed_at=WHEN)
            for name in ("dedup-compute", "dedup-verify", "series-rebuild")
        )

    await migrate(engine, "downgrade")

    async with factory() as session:
        assert list(await session.scalars(select(TaskRun.name))) == ["series-rebuild"]


DELETED_KEY = "s::alpha::quietharbor"
ORCHARD_KEY = "s::beta::silverorchard"
TITLES = {
    1: "[Alpha] Quiet Harbor 1",
    2: "[Alpha] Quiet Harbor 2",
    4: "[Beta] Silver Orchard 4",
    5: "[Beta] Silver Orchard 5",
    6: "[Beta] Silver Orchard 6",
    7: "Loose Scans",
    8: "Other Scans",
}


async def run_import(factory, data, *, dry_run: bool = False) -> dict:
    from galleryvault.scripts.dedup_manual_data import run_import as run

    return await run(factory, data, dry_run=dry_run)


async def library(factory, *without_gid: int) -> dict[int, int]:
    ids = await add_galleries(factory, TITLES)
    async with factory() as session, session.begin():
        for label in without_gid:
            (await session.get(Gallery, ids[label])).gid = None
    return ids


async def take_out(session, gallery_id: int) -> None:
    await session.execute(delete(SeriesItem).where(SeriesItem.gallery_id == gallery_id))
    session.add(SeriesExclusion(gallery_id=gallery_id))


async def reset_to_auto(session, series_id: int) -> None:
    await session.execute(
        update(SeriesItem).where(SeriesItem.series_id == series_id).values(source="auto")
    )


def reasons(report: dict, table: str) -> list[str]:
    return [row["reason"] for row in report["skipped"] if row["table"] == table]


async def deleted_then_built_again(database, factory, *without_gid: int):
    engine, _ = database
    ids = await library(factory, *without_gid)
    await add_series(factory, "Silver Orchard", ORCHARD_KEY, {ids[5]: "auto", ids[6]: "auto"})
    async with factory() as session, session.begin():
        session.add(
            SeriesTombstone(match_key=DELETED_KEY, member_gids=[1001, 1002], deleted_at=WHEN)
        )
    data = await export(factory)
    await migrate(engine, "downgrade", "upgrade")
    members = {ids[1]: "auto", ids[2]: "auto"} | {ids[n]: "auto" for n in without_gid}
    returned = await add_series(factory, "Quiet Harbor", DELETED_KEY, members)
    return data, ids, returned


async def test_import_names_a_deleted_series_the_old_release_built_again(database) -> None:
    _, factory = database
    data, _ids, returned = await deleted_then_built_again(database, factory)
    before = await snapshot(factory)

    for dry_run in (True, False):
        report = await run_import(factory, data, dry_run=dry_run)

        assert report["returned_series"] == [
            {"id": returned, "name": "Quiet Harbor", "members": 2}
        ]
        assert report["counts"]["returned_series"] == 1
        assert await snapshot(factory) == before

    async with factory() as session, session.begin():
        await session.execute(delete(Series).where(Series.id == returned))
    await rebuild_series_groups(factory)
    assert DELETED_KEY not in [row[1] for row in (await snapshot(factory)).values()]


async def test_import_deletes_no_series_after_a_member_without_gid_was_taken_out(
    database,
) -> None:
    _, factory = database
    data, ids, returned = await deleted_then_built_again(database, factory, 7, 8)
    async with factory() as session, session.begin():
        await take_out(session, ids[7])
    before = await snapshot(factory)

    report = await run_import(factory, data)

    assert await snapshot(factory) == before
    assert report["returned_series"] == [
        {"id": returned, "name": "Quiet Harbor", "members": 3}
    ]


async def exported_hand_picks(database, factory):
    engine, _ = database
    ids = await library(factory, 7)
    shelf = await add_series(factory, "Shelf", None, {ids[4]: "manual"})
    orchard = await add_series(
        factory,
        "Silver Orchard",
        ORCHARD_KEY,
        {ids[1]: "auto", ids[2]: "auto", ids[5]: "auto", ids[6]: "manual", ids[7]: "manual"},
    )
    async with factory() as session, session.begin():
        session.add(SeriesItemRemoval(series_id=orchard, gid=1008, removed_at=WHEN))
    data = await export(factory)
    await migrate(engine, "downgrade", "upgrade")
    async with factory() as session, session.begin():
        await reset_to_auto(session, orchard)
        await session.execute(delete(SeriesItem).where(SeriesItem.gallery_id == ids[7]))
    return data, ids, orchard, shelf


async def test_import_brings_back_the_galleries_added_by_hand(database) -> None:
    _, factory = database
    data, ids, _orchard, _ = await exported_hand_picks(database, factory)
    before = await snapshot(factory)

    assert (await run_import(factory, data, dry_run=True))["restored"]["manual_items"] == 2
    assert await snapshot(factory) == before

    for _ in range(2):
        report = await run_import(factory, data)
        assert report["restored"]["manual_items"] == 2
        assert report["restored"]["removals"] == 1
        assert report["skipped"] == []
        members = (await snapshot(factory))["Silver Orchard"][2]
        assert (members[ids[6]], members[ids[7]]) == ("manual", "manual")


@pytest.mark.parametrize("reason", ["gallery_gone", "removed_later", "moved_later"])
async def test_import_leaves_out_a_hand_pick_changed_since(database, reason) -> None:
    _, factory = database
    data, ids, _orchard, shelf = await exported_hand_picks(database, factory)
    async with factory() as session, session.begin():
        if reason == "gallery_gone":
            await session.execute(delete(Gallery).where(Gallery.id == ids[6]))
        if reason == "removed_later":
            await take_out(session, ids[6])
        if reason == "moved_later":
            item = await session.scalar(
                select(SeriesItem).where(SeriesItem.gallery_id == ids[6])
            )
            item.series_id, item.source = shelf, "manual"

    report = await run_import(factory, data)

    assert reasons(report, "manual_items") == [reason]
    assert ids[6] not in (await snapshot(factory))["Silver Orchard"][2]


@pytest.mark.parametrize(
    "change, reason",
    [
        ("deleted", "series_gone"),
        ("made_again", "series_gone"),
        ("given_to_another_work", "series_changed"),
        ("mostly_other_members", "series_changed"),
    ],
)
async def test_import_writes_nothing_into_a_series_it_cannot_identify(
    database, change, reason
) -> None:
    _, factory = database
    data, ids, orchard, _ = await exported_hand_picks(database, factory)
    async with factory() as session, session.begin():
        if change in ("deleted", "made_again"):
            await session.execute(delete(Series).where(Series.id == orchard))
        if change == "given_to_another_work":
            (await session.get(Series, orchard)).match_key = "s::gamma::other"
        if change == "mostly_other_members":
            await session.execute(
                delete(SeriesItem).where(
                    SeriesItem.gallery_id.in_([ids[2], ids[5], ids[6]])
                )
            )
    if change == "made_again":
        await add_series(factory, "Silver Orchard", ORCHARD_KEY, {ids[5]: "auto"})
    before = await snapshot(factory), (await manual_rows(factory))["removals"]

    report = await run_import(factory, data)

    assert reasons(report, "manual_items") == [reason, reason]
    assert reasons(report, "removals") == [reason]
    assert (await snapshot(factory), (await manual_rows(factory))["removals"]) == before


@pytest.mark.parametrize(
    "change, expected",
    [("made_again", ["series_gone"]), ("readded", ["present_again"])],
)
async def test_import_says_why_a_cloud_removal_was_not_restored(
    database, change, expected
) -> None:
    engine, factory = database
    old = await add_series(factory, "Cloudy", "s::alpha::cloudy", {})
    async with factory() as session, session.begin():
        session.add(SeriesCloudItem(series_id=old, gid=4002, source="auto"))
        session.add(SeriesCloudExclusion(series_id=old, gid=4001, created_at=WHEN))
    data = await export(factory)
    await migrate(engine, "downgrade", "upgrade")
    series_id = old
    async with factory() as session, session.begin():
        if change == "made_again":
            await session.execute(delete(Series).where(Series.id == old))
    if change == "made_again":
        series_id = await add_series(factory, "Cloudy", "s::alpha::cloudy", {})
    async with factory() as session, session.begin():
        await session.execute(delete(SeriesCloudExclusion))
        session.add(SeriesCloudItem(series_id=series_id, gid=4001, source="manual"))

    report = await run_import(factory, data)

    assert reasons(report, "cloud_exclusions") == expected
    assert report["skipped"][-1]["row"]["name"] == "Cloudy"
    after = await manual_rows(factory)
    assert (series_id, 4001, "manual") in after["cloud_items"]
    async with factory() as session:
        assert list(await session.scalars(select(SeriesCloudExclusion))) == []


async def test_import_restores_a_cloud_removal_lost_from_the_same_series(database) -> None:
    engine, factory = database
    series_id = await add_series(factory, "Cloudy", "s::alpha::cloudy", {})
    async with factory() as session, session.begin():
        session.add(SeriesCloudItem(series_id=series_id, gid=4002, source="auto"))
        session.add(SeriesCloudExclusion(series_id=series_id, gid=4001, created_at=WHEN))
    data = await export(factory)
    await migrate(engine, "downgrade", "upgrade")
    async with factory() as session, session.begin():
        await session.execute(delete(SeriesCloudExclusion))

    report = await run_import(factory, data)

    assert report["restored"]["cloud_exclusions"] == 1


async def test_import_leaves_the_dedup_settings_alone(database) -> None:
    engine, factory = database
    stored = {"dedup_engine": "content", "dedup_worker_enabled": True, "title_display": "japanese"}
    async with factory() as session, session.begin():
        session.add(AppConfig(key="user_settings", value=stored))
    data = await export(factory)
    await migrate(engine, "downgrade", "upgrade")

    await run_import(factory, data)

    async with factory() as session:
        value = (await session.get(AppConfig, "user_settings")).value
    assert value == {"title_display": "japanese"}


async def test_an_export_in_the_older_format_still_imports(database) -> None:
    _, factory = database
    data, _ids, returned = await deleted_then_built_again(database, factory)
    data["auto_series"] = list(data.pop("series_members").values())
    for name in ("manual_items", "cloud_exclusions"):
        del data[name]
    before = await snapshot(factory)

    report = await run_import(factory, data)

    assert report["restored"]["tombstones"] == 1
    assert [row["id"] for row in report["returned_series"]] == [returned]
    assert await snapshot(factory) == before


async def test_an_older_export_cannot_confirm_a_series(database) -> None:
    _, factory = database
    data, _ids, _orchard, _ = await exported_hand_picks(database, factory)
    data["auto_series"] = list(data.pop("series_members").values())

    report = await run_import(factory, data)

    assert reasons(report, "removals") == ["unverifiable"]
    assert report["restored"]["manual_items"] == 0
