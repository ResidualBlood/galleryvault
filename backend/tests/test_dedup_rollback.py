import importlib.util
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import delete, select
from test_series_plan import add_galleries, add_series, snapshot, throwaway_database

from galleryvault.db.models import (
    AppConfig,
    DuplicateDecision,
    DuplicateGroup,
    Gallery,
    Series,
    SeriesCloudExclusion,
    SeriesCloudItem,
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


async def rebuild_as_the_previous_release(factory, *, series_id: int) -> None:
    async with factory() as session, session.begin():
        await session.execute(
            delete(SeriesCloudItem).where(SeriesCloudItem.series_id == series_id)
        )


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
    await rebuild_as_the_previous_release(factory, series_id=1)
    report = await restore(factory, data)

    assert await manual_rows(factory) == before | {
        "cloud_items": before["cloud_items"] - {(1, 32, "auto")}
    }
    assert report["skipped"] == []
    assert report["restored"] == {
        "decisions": 3,
        "removals": 2,
        "tombstones": 1,
        "cloud_items": 3,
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
                group_key="made|up",
                status="dismissed",
                member_gids=[3, 4],
                payload={},
                present=True,
            )
        )
        session.add(SeriesCloudExclusion(series_id=1, gid=31))
        await session.execute(delete(Series).where(Series.id == 3))
        await session.execute(delete(Series).where(Series.id == 1))
        session.add(Series(id=9, name="Invented Auto", match_key="invented auto"))
        await session.flush()
        session.add(SeriesCloudExclusion(series_id=9, gid=31))

    report = await restore(factory, data)

    after = await manual_rows(factory)
    assert {row[:3] for row in after["decisions"]} == {(1, 2, "distinct"), (5, 6, "distinct")}
    assert after["removals"] == {(9, 11, WHEN)}
    assert after["cloud_items"] == {(2, 33, "manual")}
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
TITLES = {
    1: "[Alpha] Quiet Harbor 1",
    2: "[Alpha] Quiet Harbor 2",
    4: "[Beta] Silver Orchard 4",
    5: "[Beta] Silver Orchard 5",
    6: "[Beta] Silver Orchard 6",
}


async def exported_after_a_deletion(factory) -> tuple[dict, dict[int, int]]:
    ids = await add_galleries(factory, TITLES)
    hand_made = await add_series(factory, "Shelf", None, {ids[4]: "manual"})
    await add_series(
        factory, "Silver Orchard", "s::beta::silverorchard", {ids[5]: "auto", ids[6]: "auto"}
    )
    async with factory() as session, session.begin():
        session.add(SeriesCloudItem(series_id=hand_made, gid=1001, source="manual"))
        session.add(
            SeriesTombstone(
                match_key=DELETED_KEY, member_gids=[1001, 1002, 1003], deleted_at=WHEN
            )
        )
        session.add(DuplicateDecision(gid_a=1, gid_b=2, verdict="distinct", decided_at=WHEN))
    return await export(factory), ids


async def brought_back(
    database, factory, ids, *, source: str = "auto", **series
) -> int:
    engine, _ = database
    await migrate(engine, "downgrade", "upgrade")
    series_id = await add_series(
        factory, "Quiet Harbor", DELETED_KEY, {ids[1]: source, ids[2]: "auto"}, **series
    )
    async with factory() as session, session.begin():
        session.add(SeriesCloudItem(series_id=series_id, gid=1003, source="manual"))
    return series_id


async def run_import(factory, data, *, dry_run: bool = False) -> dict:
    from galleryvault.scripts.dedup_manual_data import run_import as run

    return await run(factory, data, dry_run=dry_run)


async def galleries(factory) -> int:
    async with factory() as session:
        return len(list(await session.scalars(select(Gallery.id))))


async def test_import_drops_a_series_the_old_release_brought_back(database) -> None:
    _, factory = database
    data, ids = await exported_after_a_deletion(factory)
    series_id = await brought_back(database, factory, ids)

    report = await run_import(factory, data)

    assert [row["id"] for row in report["removed_series"]] == [series_id]
    assert report["kept_series"] == []
    assert report["counts"]["series_removed"] == 1
    after = await snapshot(factory)
    assert sorted(after) == ["Shelf", "Silver Orchard"]
    assert after["Shelf"][2:] == ({ids[4]: "manual"}, [1001])
    assert await galleries(factory) == len(TITLES)

    again = await run_import(factory, data)

    assert again["removed_series"] == []
    assert await snapshot(factory) == after
    await rebuild_series_groups(factory)
    keys = [match_key for _, match_key, _, _ in (await snapshot(factory)).values()]
    assert sorted(keys, key=str) == [None, "s::beta::silverorchard"]


async def test_a_dry_run_counts_and_changes_nothing(database) -> None:
    _, factory = database
    data, ids = await exported_after_a_deletion(factory)
    await brought_back(database, factory, ids)
    before = await snapshot(factory), await manual_rows(factory)

    report = await run_import(factory, data, dry_run=True)

    assert report["dry_run"] is True
    assert report["counts"] == {
        "restored": 3,
        "skipped": 0,
        "series_removed": 1,
        "series_kept": 0,
        "kept_by_reason": {},
    }
    assert (await snapshot(factory), await manual_rows(factory)) == before


@pytest.mark.parametrize(
    "trace", ["renamed", "hand_added", "cloud_hand_added", "members_removed"]
)
async def test_import_keeps_a_series_with_a_trace_of_the_user(database, trace) -> None:
    _, factory = database
    data, ids = await exported_after_a_deletion(factory)
    series_id = await brought_back(
        database,
        factory,
        ids,
        source="manual" if trace == "hand_added" else "auto",
        name_manual=trace == "renamed",
    )
    async with factory() as session, session.begin():
        if trace == "cloud_hand_added":
            session.add(SeriesCloudItem(series_id=series_id, gid=7777, source="manual"))
        if trace == "members_removed":
            session.add(SeriesCloudExclusion(series_id=series_id, gid=7777))

    report = await run_import(factory, data)

    reason = "hand_added" if trace == "cloud_hand_added" else trace
    assert report["removed_series"] == []
    assert [(row["id"], row["reasons"]) for row in report["kept_series"]] == [
        (series_id, [reason])
    ]
    assert report["counts"]["kept_by_reason"] == {reason: 1}
    assert "Quiet Harbor" in await snapshot(factory)


async def test_import_keeps_a_series_that_was_there_at_the_export(database) -> None:
    engine, factory = database
    ids = await add_galleries(factory, TITLES)
    await add_series(factory, "Quiet Harbor", DELETED_KEY, {ids[1]: "auto", ids[2]: "auto"})
    async with factory() as session, session.begin():
        session.add(
            SeriesTombstone(match_key=DELETED_KEY, member_gids=[1001, 1003], deleted_at=WHEN)
        )
    data = await export(factory)
    await migrate(engine, "downgrade", "upgrade")

    report = await run_import(factory, data)

    assert [row["reasons"] for row in report["kept_series"]] == [["existed_at_export"]]
    assert "Quiet Harbor" in await snapshot(factory)
