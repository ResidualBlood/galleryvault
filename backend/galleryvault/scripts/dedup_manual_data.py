"""Save and restore what the user decided, around a downgrade (spec §7.4).

    python -m galleryvault.scripts.dedup_manual_data export > decisions.json
    python -m galleryvault.scripts.dedup_manual_data import --dry-run < decisions.json
    python -m galleryvault.scripts.dedup_manual_data import < decisions.json

Downgrading past the content dedup migration drops pair decisions, series
removals, deleted-series records and which cloud members were added by hand,
and the old release's series rebuild forgets members added by hand.  ``import``
writes them back where the series is provably the same one and lists the rest;
it deletes no series, and only names the deleted ones the old release built
again.  ``--dry-run`` only reports.  Run everything with the backend stopped,
``import`` right after the upgrade.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import Counter
from collections.abc import Callable, Iterator
from datetime import datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from ..config import get_settings
from ..db.models import (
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
)
from ..db.repositories.series import SeriesRepository
from ..services.series import blocked_by_tombstone

FORMAT = 1
_PAIR_KINDS = ("cross_gid", "favorites")
_TABLES = (
    "decisions",
    "removals",
    "tombstones",
    "cloud_items",
    "manual_items",
    "cloud_exclusions",
)


async def export_manual_data(session: AsyncSession) -> dict[str, Any]:
    async def rows(query: Any) -> list[dict[str, Any]]:
        return [
            {
                name: value.isoformat() if isinstance(value, datetime) else value
                for name, value in row.items()
            }
            for row in (await session.execute(query)).mappings()
        ]

    series = Series.__table__
    automatic = series.c.match_key.is_not(None)

    def of_a_series(table: Any) -> Any:
        return (
            select(table, series.c.match_key, series.c.name).join(series).where(automatic)
        )

    return {
        "format": FORMAT,
        "decisions": await rows(select(DuplicateDecision.__table__)),
        "removals": await rows(of_a_series(SeriesItemRemoval.__table__)),
        "tombstones": await rows(
            select(
                SeriesTombstone.match_key,
                SeriesTombstone.member_gids,
                SeriesTombstone.deleted_at,
            )
        ),
        "cloud_items": await rows(of_a_series(SeriesCloudItem.__table__)),
        "cloud_exclusions": await rows(of_a_series(SeriesCloudExclusion.__table__)),
        "manual_items": await rows(
            select(
                SeriesItem.series_id,
                series.c.match_key,
                series.c.name,
                Gallery.gid,
                Gallery.path_hash,
                Gallery.title,
            )
            .join(series)
            .join(Gallery, Gallery.id == SeriesItem.gallery_id)
            .where(SeriesItem.source == "manual", automatic)
        ),
        "series_members": {
            str(series_id): sorted(gids)
            for series_id, gids in (await _auto_series_gids(session)).items()
        },
    }


async def _auto_series_gids(session: AsyncSession) -> dict[int, set[int]]:
    local = (
        select(SeriesItem.series_id, Gallery.gid)
        .join(Gallery, Gallery.id == SeriesItem.gallery_id)
        .join(Series, Series.id == SeriesItem.series_id)
        .where(Series.match_key.is_not(None), Gallery.gid.is_not(None))
    )
    cloud = (
        select(SeriesCloudItem.series_id, SeriesCloudItem.gid)
        .join(Series, Series.id == SeriesCloudItem.series_id)
        .where(Series.match_key.is_not(None))
    )
    found: dict[int, set[int]] = {}
    for series_id, gid in await session.execute(local.union(cloud)):
        found.setdefault(series_id, set()).add(gid)
    return found


async def _series_brought_back(
    session: AsyncSession, before: list[set[int]]
) -> list[dict[str, Any]]:
    tombstones = [
        (t.match_key, frozenset(t.member_gids))
        for t in await SeriesRepository(session).list_tombstones()
    ]
    sizes = Counter(
        await session.scalars(
            select(SeriesItem.series_id).union_all(select(SeriesCloudItem.series_id))
        )
    )
    members = await _auto_series_gids(session)
    automatic = await session.execute(
        select(Series.id, Series.match_key, Series.name)
        .where(Series.match_key.is_not(None))
        .order_by(Series.id)
    )
    found = []
    for series_id, match_key, name in automatic:
        gids = members.get(series_id, set())
        if blocked_by_tombstone(match_key, gids, tombstones) and not any(
            2 * len(gids & old) > len(gids) for old in before
        ):
            found.append({"id": series_id, "name": name, "members": sizes[series_id]})
    return found


async def run_import(
    factory: async_sessionmaker[AsyncSession], data: dict[str, Any], *, dry_run: bool
) -> dict[str, Any]:
    async with factory() as session:
        report = await import_manual_data(session, data)
        await (session.rollback() if dry_run else session.commit())
    return {"dry_run": dry_run} | report


async def import_manual_data(session: AsyncSession, data: dict[str, Any]) -> dict[str, Any]:
    if data.get("format") != FORMAT:
        raise ValueError("not a dedup manual data export")
    restored: Counter[str] = Counter()
    skipped: list[dict[str, Any]] = []

    def skip(table: str, reason: str, row: dict[str, Any]) -> None:
        skipped.append({"table": table, "reason": reason, "row": row})

    await _import_decisions(session, data["decisions"], restored, skip)

    for row in data["tombstones"]:
        values = {**row, "deleted_at": datetime.fromisoformat(row["deleted_at"])}
        stored = select(SeriesTombstone.id).where(
            *(getattr(SeriesTombstone, name) == value for name, value in values.items())
        )
        if await session.scalar(stored.limit(1)) is None:
            await session.execute(insert(SeriesTombstone).values(**values))
        restored["tombstones"] += 1

    members = {int(key): set(gids) for key, gids in data.get("series_members", {}).items()}
    series_refusal = await _series_check(session, members)

    def of_the_same_series(table: str) -> Iterator[dict[str, Any]]:
        for row in data.get(table, []):
            if row["match_key"] is None:
                continue
            if reason := series_refusal(row):
                skip(table, reason, row)
            else:
                yield row

    for row in of_the_same_series("removals"):
        await session.execute(
            insert(SeriesItemRemoval)
            .values(
                series_id=row["series_id"],
                gid=row["gid"],
                removed_at=datetime.fromisoformat(row["removed_at"]),
            )
            .on_conflict_do_nothing()
        )
        restored["removals"] += 1

    for row in data["cloud_items"]:
        if row["source"] != "manual" and not series_refusal(row):
            await session.execute(
                update(SeriesCloudItem)
                .filter_by(series_id=row["series_id"], gid=row["gid"])
                .values(source=row["source"])
            )

    excluded = select(SeriesCloudExclusion.series_id, SeriesCloudExclusion.gid)
    removed = {(row.series_id, row.gid) for row in await session.execute(excluded)}
    for row in of_the_same_series("cloud_items"):
        if row["source"] != "manual":
            continue
        if (row["series_id"], row["gid"]) in removed:
            skip("cloud_items", "removed_later", row)
            continue
        await session.execute(
            insert(SeriesCloudItem)
            .values(series_id=row["series_id"], gid=row["gid"], source="manual")
            .on_conflict_do_update(
                index_elements=["series_id", "gid"], set_={"source": "manual"}
            )
        )
        restored["cloud_items"] += 1

    for row in of_the_same_series("cloud_exclusions"):
        if await session.get(SeriesCloudItem, (row["series_id"], row["gid"])):
            skip("cloud_exclusions", "present_again", row)
            continue
        await session.execute(
            insert(SeriesCloudExclusion)
            .values(
                series_id=row["series_id"],
                gid=row["gid"],
                created_at=datetime.fromisoformat(row["created_at"]),
            )
            .on_conflict_do_nothing()
        )
        restored["cloud_exclusions"] += 1

    await _import_manual_items(session, of_the_same_series("manual_items"), restored, skip)

    before = [set(gids) for gids in members.values() or data.get("auto_series", [])]
    returned = await _series_brought_back(session, before)

    return {
        "restored": {name: restored[name] for name in _TABLES},
        "skipped": skipped,
        "returned_series": returned,
        "counts": {
            "restored": sum(restored.values()),
            "skipped": len(skipped),
            "returned_series": len(returned),
        },
    }


async def _series_check(
    session: AsyncSession, exported: dict[int, set[int]]
) -> Callable[[dict[str, Any]], str | None]:
    keys = dict((await session.execute(select(Series.id, Series.match_key))).all())
    current = await _auto_series_gids(session)

    def refusal(row: dict[str, Any]) -> str | None:
        series_id = row["series_id"]
        if series_id not in keys:
            return "series_gone"
        if series_id not in exported:
            return "unverifiable"
        before = exported[series_id]
        kept = before & current.get(series_id, set())
        if keys[series_id] != row["match_key"] or 2 * len(kept) <= len(before):
            return "series_changed"
        return None

    return refusal


async def _import_manual_items(
    session: AsyncSession, rows: Iterator, restored: Counter, skip
) -> None:
    removals = await SeriesRepository(session).get_removals()
    for row in rows:
        series_id = row["series_id"]
        same_work = (
            Gallery.path_hash == row["path_hash"]
            if row["gid"] is None
            else Gallery.gid == row["gid"]
        )
        gallery_id = await session.scalar(
            select(Gallery.id).where(same_work, Gallery.trashed.is_(False))
        )
        if gallery_id is None:
            skip("manual_items", "gallery_gone", row)
            continue
        if (series_id, row["gid"]) in removals or await session.get(
            SeriesExclusion, gallery_id
        ):
            skip("manual_items", "removed_later", row)
            continue
        current = await session.get(SeriesItem, gallery_id)
        if current and current.source == "manual" and current.series_id != series_id:
            skip("manual_items", "moved_later", row)
            continue
        placed = {"series_id": series_id, "source": "manual"}
        await session.execute(
            insert(SeriesItem)
            .values(gallery_id=gallery_id, **placed)
            .on_conflict_do_update(index_elements=["gallery_id"], set_=placed)
        )
        restored["manual_items"] += 1


async def _import_decisions(session: AsyncSession, rows: list, restored: Counter, skip) -> None:
    ignored = [
        set(members)
        for members in await session.scalars(
            select(DuplicateGroup.member_gids).where(
                DuplicateGroup.kind.in_(_PAIR_KINDS), DuplicateGroup.status == "dismissed"
            )
        )
    ]
    for row in rows:
        pair = (row["gid_a"], row["gid_b"])
        if row["verdict"] == "same" and any(members.issuperset(pair) for members in ignored):
            skip("decisions", "dismissed_later", row)
            continue
        await session.execute(
            insert(DuplicateDecision)
            .values(**{**row, "decided_at": datetime.fromisoformat(row["decided_at"])})
            .on_conflict_do_nothing()
        )
        verdict = await session.scalar(
            select(DuplicateDecision.verdict).filter_by(gid_a=pair[0], gid_b=pair[1])
        )
        if verdict == row["verdict"]:
            restored["decisions"] += 1
        else:
            skip("decisions", "decided_later", row)


async def _run(command: str, *, dry_run: bool) -> None:
    engine = create_async_engine(get_settings().database_url)
    try:
        factory = async_sessionmaker(engine)
        if command == "export":
            async with factory() as session:
                data = await export_manual_data(session)
        else:
            data = await run_import(factory, json.load(sys.stdin), dry_run=dry_run)
    finally:
        await engine.dispose()
    json.dump(data, sys.stdout, ensure_ascii=False, indent=1)
    sys.stdout.write("\n")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("command", choices=("export", "import"))
    parser.add_argument("--dry-run", action="store_true", help="import: report only")
    args = parser.parse_args()
    if args.dry_run and args.command != "import":
        parser.error("--dry-run only applies to import")
    asyncio.run(_run(args.command, dry_run=args.dry_run))


if __name__ == "__main__":
    main()
