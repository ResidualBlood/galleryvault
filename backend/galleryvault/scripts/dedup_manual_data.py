"""Save and restore what the user decided, around a downgrade (spec §7.4).

    python -m galleryvault.scripts.dedup_manual_data export > decisions.json
    python -m galleryvault.scripts.dedup_manual_data import --dry-run < decisions.json
    python -m galleryvault.scripts.dedup_manual_data import < decisions.json

Downgrading past the content dedup migration drops pair decisions, series
removals, deleted-series records and which cloud members were added by hand.
``import`` also removes the automatic series the old release rebuilt although
they had been deleted, unless the user touched them there; ``--dry-run`` only
reports.  Run everything with the backend stopped, ``import`` right after the
upgrade.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import Counter
from datetime import datetime
from typing import Any

from sqlalchemy import delete, select, update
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
    SeriesItem,
    SeriesItemRemoval,
    SeriesTombstone,
)
from ..db.repositories.series import SeriesRepository
from ..services.series import blocked_by_tombstone

FORMAT = 1
_PAIR_KINDS = ("cross_gid", "favorites")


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
    return {
        "format": FORMAT,
        "decisions": await rows(select(DuplicateDecision.__table__)),
        "removals": await rows(
            select(SeriesItemRemoval.__table__, series.c.match_key).join(series)
        ),
        "tombstones": await rows(
            select(
                SeriesTombstone.match_key,
                SeriesTombstone.member_gids,
                SeriesTombstone.deleted_at,
            )
        ),
        "cloud_items": await rows(
            select(SeriesCloudItem.__table__, series.c.match_key).join(series)
        ),
        "auto_series": [sorted(gids) for gids in (await _auto_series_gids(session)).values()],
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


async def _drop_series_brought_back(
    session: AsyncSession, before: list[set[int]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    repo = SeriesRepository(session)
    tombstones = [
        (t.match_key, frozenset(t.member_gids)) for t in await repo.list_tombstones()
    ]
    removed_from = {series_id for series_id, _ in await repo.get_removals()}
    added_to = set(
        await session.scalars(
            select(SeriesItem.series_id).where(SeriesItem.source == "manual")
        )
    )
    cloud_added: dict[int, set[int]] = {}
    for series_id, gid in await session.execute(
        select(SeriesCloudItem.series_id, SeriesCloudItem.gid).where(
            SeriesCloudItem.source == "manual"
        )
    ):
        cloud_added.setdefault(series_id, set()).add(gid)
    members = await _auto_series_gids(session)
    automatic = await session.execute(
        select(Series.id, Series.match_key, Series.name, Series.name_manual)
        .where(Series.match_key.is_not(None))
        .order_by(Series.id)
    )

    dropped: list[dict[str, Any]] = []
    kept: list[dict[str, Any]] = []
    for series_id, match_key, name, name_manual in automatic.all():
        gids = members.get(series_id, set())
        hits = [
            tombstone
            for tombstone in tombstones
            if blocked_by_tombstone(match_key, gids, [tombstone])
        ]
        if not hits:
            continue
        deleted_gids = frozenset().union(*(gone for _, gone in hits))
        traces = {
            "renamed": name_manual,
            "hand_added": series_id in added_to
            or bool(cloud_added.get(series_id, set()) - deleted_gids),
            "members_removed": series_id in removed_from,
            "existed_at_export": any(2 * len(gids & old) > len(gids) for old in before),
        }
        reasons = [reason for reason, found in traces.items() if found]
        row = {"id": series_id, "name": name, "match_key": match_key, "gids": sorted(gids)}
        if reasons:
            kept.append(row | {"reasons": reasons})
        else:
            dropped.append(row)
            await session.execute(delete(Series).where(Series.id == series_id))
    return dropped, kept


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

    found = (await session.execute(select(Series.id, Series.match_key))).all()
    ids = {series_id for series_id, _ in found}
    by_key = {key: series_id for series_id, key in found if key}

    def current_series_id(row: dict[str, Any]) -> int | None:
        same_id = row["series_id"] if row["series_id"] in ids else None
        return by_key.get(row["match_key"], same_id)

    await _import_decisions(session, data["decisions"], restored, skip)

    for row in data["removals"]:
        series_id = current_series_id(row)
        if series_id is None:
            skip("removals", "series_gone", row)
            continue
        await session.execute(
            insert(SeriesItemRemoval)
            .values(
                series_id=series_id,
                gid=row["gid"],
                removed_at=datetime.fromisoformat(row["removed_at"]),
            )
            .on_conflict_do_nothing()
        )
        restored["removals"] += 1

    for row in data["tombstones"]:
        values = {**row, "deleted_at": datetime.fromisoformat(row["deleted_at"])}
        stored = select(SeriesTombstone.id).where(
            *(getattr(SeriesTombstone, name) == value for name, value in values.items())
        )
        if await session.scalar(stored.limit(1)) is None:
            await session.execute(insert(SeriesTombstone).values(**values))
        restored["tombstones"] += 1

    excluded = select(SeriesCloudExclusion.series_id, SeriesCloudExclusion.gid)
    removed = {(row.series_id, row.gid) for row in await session.execute(excluded)}
    for row in data["cloud_items"]:
        series_id = current_series_id(row)
        key = {"series_id": series_id, "gid": row["gid"]}
        if row["source"] != "manual":
            if series_id is not None:
                await session.execute(
                    update(SeriesCloudItem).filter_by(**key).values(source=row["source"])
                )
            continue
        if series_id is None:
            skip("cloud_items", "series_gone", row)
        elif (series_id, row["gid"]) in removed:
            skip("cloud_items", "removed_later", row)
        else:
            await session.execute(
                insert(SeriesCloudItem)
                .values(**key, source="manual")
                .on_conflict_do_update(
                    index_elements=["series_id", "gid"], set_={"source": "manual"}
                )
            )
            restored["cloud_items"] += 1

    before = [set(gids) for gids in data["auto_series"]]
    dropped, kept = await _drop_series_brought_back(session, before)

    return {
        "restored": {
            name: restored[name]
            for name in ("decisions", "removals", "tombstones", "cloud_items")
        },
        "skipped": skipped,
        "removed_series": dropped,
        "kept_series": kept,
        "counts": {
            "restored": sum(restored.values()),
            "skipped": len(skipped),
            "series_removed": len(dropped),
            "series_kept": len(kept),
            "kept_by_reason": dict(Counter(r for row in kept for r in row["reasons"])),
        },
    }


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
