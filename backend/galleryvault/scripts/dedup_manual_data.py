"""Save and restore what the user decided, around a downgrade (spec §7.4).

    python -m galleryvault.scripts.dedup_manual_data export > decisions.json
    python -m galleryvault.scripts.dedup_manual_data import --dry-run < decisions.json
    python -m galleryvault.scripts.dedup_manual_data import < decisions.json

Downgrading past the content dedup migration drops pair decisions, series
removals, deleted-series records, which cloud members were added by hand and
the dedup settings, and the old release's series rebuild forgets members added
by hand.  ``import`` puts them back and also removes the automatic series the old release rebuilt although
they had been deleted, unless the user may have touched them there;
``--dry-run`` only reports.  Run everything with the backend stopped, ``import`` right after the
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
    SeriesExclusion,
    SeriesItem,
    SeriesItemRemoval,
    SeriesTombstone,
)
from ..db.repositories.series import SeriesRepository
from ..db.repositories.settings import SettingsRepository
from ..services.series import blocked_by_tombstone

FORMAT = 1
_PAIR_KINDS = ("cross_gid", "favorites")
_DEDUP_SETTINGS = ("dedup_engine", "dedup_worker_enabled")
_TABLES = (
    "decisions",
    "removals",
    "tombstones",
    "cloud_items",
    "manual_items",
    "cloud_exclusions",
    "renamed",
    "settings",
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
    settings = await SettingsRepository(session).get()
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
        "manual_items": await rows(
            select(
                SeriesItem.series_id,
                Series.match_key,
                Series.name,
                Gallery.gid,
                Gallery.path_hash,
                Gallery.title,
            )
            .join(Series, Series.id == SeriesItem.series_id)
            .join(Gallery, Gallery.id == SeriesItem.gallery_id)
            .where(SeriesItem.source == "manual")
        ),
        "cloud_exclusions": await rows(
            select(SeriesCloudExclusion.__table__, series.c.match_key).join(series)
        ),
        "renamed": await rows(
            select(Series.id.label("series_id"), Series.match_key, Series.name).where(
                Series.name_manual, Series.match_key.is_not(None)
            )
        ),
        "settings": {key: settings[key] for key in _DEDUP_SETTINGS if key in settings},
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
    session: AsyncSession, before: list[set[int]], picked_before: set[int]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    repo = SeriesRepository(session)
    tombstones = await repo.list_tombstones()
    removed_from = {series_id for series_id, _ in await repo.get_removals()}
    excluded_at = dict(
        (
            await session.execute(
                select(Gallery.gid, SeriesExclusion.created_at).join(
                    SeriesExclusion, SeriesExclusion.gallery_id == Gallery.id
                )
            )
        ).all()
    )
    manual_at = {
        gid: series_id
        for series_id, gid in await session.execute(
            select(SeriesItem.series_id, Gallery.gid)
            .join(Gallery, Gallery.id == SeriesItem.gallery_id)
            .where(SeriesItem.source == "manual")
        )
    }
    added_to = set(manual_at.values())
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
            t
            for t in tombstones
            if blocked_by_tombstone(
                match_key, gids, [(t.match_key, frozenset(t.member_gids))]
            )
        ]
        if not hits:
            continue
        deleted_gids = {gid for t in hits for gid in t.member_gids}
        traces = {
            "renamed": name_manual,
            "hand_added": series_id in added_to,
            "new_members": bool(gids - deleted_gids),
            "members_removed": series_id in removed_from
            or any(
                gid in excluded_at and excluded_at[gid] > t.deleted_at
                for t in hits
                for gid in t.member_gids
            ),
            "members_moved": any(
                manual_at.get(gid, series_id) != series_id
                for gid in deleted_gids - picked_before
            ),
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

    await _restore_match_keys(session, data.get("renamed", []), restored, skip)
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

    for row in data.get("cloud_exclusions", []):
        series_id = current_series_id(row)
        if series_id is None:
            skip("cloud_exclusions", "series_gone", row)
        elif await session.get(SeriesCloudItem, (series_id, row["gid"])):
            skip("cloud_exclusions", "present_again", row)
        else:
            await session.execute(
                insert(SeriesCloudExclusion)
                .values(
                    series_id=series_id,
                    gid=row["gid"],
                    created_at=datetime.fromisoformat(row["created_at"]),
                )
                .on_conflict_do_nothing()
            )
            restored["cloud_exclusions"] += 1

    manual_items = data.get("manual_items", [])
    automatic = [row for row in manual_items if row["match_key"] is not None]
    await _import_manual_items(session, automatic, current_series_id, restored, skip)
    await _import_settings(session, data.get("settings", {}), restored, skip)

    before = [set(gids) for gids in data["auto_series"]]
    picked_before = {row["gid"] for row in manual_items}
    dropped, kept = await _drop_series_brought_back(session, before, picked_before)

    return {
        "restored": {name: restored[name] for name in _TABLES},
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


async def _restore_match_keys(
    session: AsyncSession, rows: list, restored: Counter, skip
) -> None:
    for row in rows:
        series = await session.get(Series, row["series_id"])
        if series is None:
            skip("renamed", "series_gone", row)
            continue
        if series.match_key is None:
            holder = select(Series.id).where(Series.match_key == row["match_key"])
            if await session.scalar(holder) is not None:
                skip("renamed", "key_taken", row)
                continue
            series.match_key = row["match_key"]
            await session.flush()
        restored["renamed"] += 1


async def _import_manual_items(
    session: AsyncSession, rows: list, current_series_id, restored: Counter, skip
) -> None:
    removals = await SeriesRepository(session).get_removals()
    for row in rows:
        same_work = (
            Gallery.path_hash == row["path_hash"]
            if row["gid"] is None
            else Gallery.gid == row["gid"]
        )
        gallery_id = await session.scalar(
            select(Gallery.id).where(same_work, Gallery.trashed.is_(False))
        )
        series_id = current_series_id(row)
        if series_id is None:
            skip("manual_items", "series_gone", row)
            continue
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


async def _import_settings(
    session: AsyncSession, wanted: dict, restored: Counter, skip
) -> None:
    repo = SettingsRepository(session)
    current = await repo.get()
    await repo.patch({k: v for k, v in wanted.items() if k not in current})
    for key, value in wanted.items():
        if current.get(key, value) == value:
            restored["settings"] += 1
        else:
            skip("settings", "set_later", {"key": key, "value": value})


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
