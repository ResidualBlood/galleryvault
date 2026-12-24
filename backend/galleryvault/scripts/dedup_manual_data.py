"""Save and restore what the user decided, around a downgrade (spec §7.4).

    python -m galleryvault.scripts.dedup_manual_data export > decisions.json
    python -m galleryvault.scripts.dedup_manual_data import < decisions.json

Downgrading past the content dedup migration drops pair decisions, series
removals, deleted-series records and which cloud members were added by hand.
Run both with the backend stopped, ``import`` right after the upgrade.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import Counter
from datetime import datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from ..config import get_settings
from ..db.models import (
    DuplicateDecision,
    DuplicateGroup,
    Series,
    SeriesCloudExclusion,
    SeriesCloudItem,
    SeriesItemRemoval,
    SeriesTombstone,
)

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
    }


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

    return {
        "restored": {
            name: restored[name]
            for name in ("decisions", "removals", "tombstones", "cloud_items")
        },
        "skipped": skipped,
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


async def _run(command: str) -> None:
    engine = create_async_engine(get_settings().database_url)
    try:
        factory = async_sessionmaker(engine)
        async with factory() as session, session.begin():
            if command == "export":
                data = await export_manual_data(session)
            else:
                data = await import_manual_data(session, json.load(sys.stdin))
    finally:
        await engine.dispose()
    json.dump(data, sys.stdout, ensure_ascii=False, indent=1)
    sys.stdout.write("\n")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("command", choices=("export", "import"))
    asyncio.run(_run(parser.parse_args().command))


if __name__ == "__main__":
    main()
