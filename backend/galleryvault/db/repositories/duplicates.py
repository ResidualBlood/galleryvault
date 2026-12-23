"""Persistence for duplicate groups detected by the three duplicate scanners.

A single table replaces the three former sources of truth (``duplicate_records``,
the in-memory cross-gid snapshot and ``favorite_duplicate_ignores``).  Every
scan funnels through :meth:`DuplicateGroupRepository.sync`, which is the only
writer: it reconciles the scan result against the stored rows so a dismissed
group survives key drift and temporarily-disappearing groups.

``plan_sync`` keeps the merge rules pure so they can be tested without a
database.  The rules (Batch 5 of PLAN-backend-hardening):

* rows are matched by ``(kind, group_key)``;
* an unmatched group inherits a dismissed row of the same kind when their
  ``legacy_keys`` intersect or the new members are a subset of the stored ones
  (the key drifts when upstream versions/merges change the display key);
* dismissed rows that are missing from the scan are kept with
  ``present=false``; open rows that are missing are deleted;
* a new member joining a dismissed group reopens it;
* the three kinds never share rows, even when their ``group_key``s collide.

The status of the ``cross_gid`` and ``favorites`` groups a scan finds is not
taken from the row: it follows the pair decisions, which both engines share
(docs/specs/dedup-series.md §7.3).

The read queries behind the content engine's group lists are here too.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import combinations
from typing import Any

from gallery_dedup import DISTINCT
from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import (
    DuplicateGroup,
    FavoriteItem,
    Gallery,
    GalleryFingerprint,
    GalleryMetadata,
    TaskRun,
)
from .base import _chunked
from .dedup_fingerprints import ACTIVE_GALLERY

KINDS: tuple[str, ...] = ("same_gid", "cross_gid", "favorites")
#: Kinds whose dismissal is a statement about pairs of galleries.
PAIR_KINDS: tuple[str, ...] = ("cross_gid", "favorites")
STATUSES: tuple[str, ...] = ("open", "dismissed")

_SAME_GID_FIELDS = ("policy", "winner_path", "copies")


@dataclass
class SyncUpsert:
    """One row to insert or update, produced by :func:`plan_sync`."""

    group_key: str
    status: str
    member_gids: list[int]
    legacy_keys: list[str]
    title: str | None
    artist: str | None
    payload: dict[str, Any]
    present: bool
    dismissed_at: datetime | None
    row_id: int | None = None


@dataclass
class SyncPlan:
    """Result of reconciling a scan with the stored rows of one kind."""

    upserts: list[SyncUpsert] = field(default_factory=list)
    deletes: list[int] = field(default_factory=list)


def _value(row: Any, name: str, default: Any = None) -> Any:
    if isinstance(row, Mapping):
        return row.get(name, default)
    return getattr(row, name, default)


def _int_gids(values: Iterable[Any] | None) -> list[int]:
    gids: set[int] = set()
    for value in values or []:
        if value is None or isinstance(value, bool):
            continue
        try:
            gids.add(int(value))
        except (TypeError, ValueError):
            continue
    return sorted(gids)


def _str_keys(values: Iterable[Any] | None) -> list[str]:
    return sorted({str(value) for value in values or [] if value})


def _validate_kind(kind: str) -> None:
    if kind not in KINDS:
        raise ValueError(f"unknown duplicate kind: {kind!r}")


def normalize_group(kind: str, group: Mapping[str, Any]) -> dict[str, Any]:
    """Coerce a scanner result into the canonical stored shape."""
    _validate_kind(kind)

    items = list(group.get("items") or [])
    member_gids = group.get("member_gids")
    if member_gids is None:
        member_gids = [
            item.get("gid")
            for item in items
            if isinstance(item, Mapping) and item.get("gid") is not None
        ]
    member_gids = _int_gids(member_gids)
    if not member_gids and kind == "same_gid" and group.get("gid") is not None:
        member_gids = _int_gids([group.get("gid")])

    group_key = group.get("group_key") or group.get("key")
    if not group_key and kind == "same_gid" and member_gids:
        group_key = str(member_gids[0])
    if not group_key:
        raise ValueError("duplicate group has neither group_key nor key")

    payload = group.get("payload")
    if payload is None:
        if kind == "same_gid":
            payload = {name: group.get(name) for name in _SAME_GID_FIELDS}
        else:
            payload = {"items": items}
    if not isinstance(payload, Mapping):
        raise TypeError("duplicate group payload must be a mapping")

    return {
        "group_key": str(group_key),
        "member_gids": member_gids,
        "legacy_keys": _str_keys(group.get("legacy_keys")),
        "title": group.get("title"),
        "artist": group.get("artist"),
        "payload": dict(payload),
    }


def plan_sync(kind: str, groups: Iterable[Mapping[str, Any]], existing: Iterable[Any]) -> SyncPlan:
    """Pure reconciliation of one scan result against stored rows.

    ``existing`` may contain rows of other kinds (they are ignored) and accepts
    ``DuplicateGroup`` instances or plain mappings.
    """
    _validate_kind(kind)

    rows = [row for row in existing if _value(row, "kind") == kind]
    consumed: set[int] = set()

    # Deduplicate the scan by key; the last occurrence wins.
    normalized: dict[str, dict[str, Any]] = {}
    for raw in groups:
        group = normalize_group(kind, raw)
        normalized[group["group_key"]] = group

    matched: dict[str, int] = {}
    by_key: dict[str, list[int]] = {}
    for index, row in enumerate(rows):
        by_key.setdefault(str(_value(row, "group_key")), []).append(index)

    for key in normalized:
        candidates = [index for index in by_key.get(key, []) if index not in consumed]
        if candidates:
            matched[key] = candidates[0]
            consumed.add(candidates[0])

    # Key drift: a dismissed row whose legacy keys or member set still identify
    # the same group keeps its dismissed state under the new key.
    for key, group in normalized.items():
        if key in matched:
            continue
        gids = set(group["member_gids"])
        keys = set(group["legacy_keys"])
        for index, row in enumerate(rows):
            if index in consumed or _value(row, "status") != "dismissed":
                continue
            legacy = set(_str_keys(_value(row, "legacy_keys")))
            stored_gids = set(_int_gids(_value(row, "member_gids")))
            if (keys & legacy) or (gids and gids <= stored_gids):
                matched[key] = index
                consumed.add(index)
                break

    plan = SyncPlan()
    for key, group in normalized.items():
        index = matched.get(key)
        if index is None:
            plan.upserts.append(
                SyncUpsert(
                    group_key=key,
                    status="open",
                    member_gids=list(group["member_gids"]),
                    legacy_keys=list(group["legacy_keys"]),
                    title=group["title"],
                    artist=group["artist"],
                    payload=group["payload"],
                    present=True,
                    dismissed_at=None,
                )
            )
            continue

        row = rows[index]
        stored_status = _value(row, "status")
        stored_gids = set(_int_gids(_value(row, "member_gids")))
        new_members = set(group["member_gids"]) - stored_gids
        status = stored_status if stored_status == "dismissed" and not new_members else "open"
        dismissed_at = _value(row, "dismissed_at") if status == "dismissed" else None
        plan.upserts.append(
            SyncUpsert(
                group_key=key,
                status=status,
                member_gids=list(group["member_gids"]),
                legacy_keys=sorted(
                    set(group["legacy_keys"]) | set(_str_keys(_value(row, "legacy_keys")))
                ),
                title=group["title"] or _value(row, "title"),
                artist=group["artist"] or _value(row, "artist"),
                payload=group["payload"],
                present=True,
                dismissed_at=dismissed_at,
                row_id=_value(row, "id"),
            )
        )

    for index, row in enumerate(rows):
        if index in consumed:
            continue
        row_id = _value(row, "id")
        if _value(row, "status") == "dismissed":
            plan.upserts.append(
                SyncUpsert(
                    group_key=str(_value(row, "group_key")),
                    status="dismissed",
                    member_gids=_int_gids(_value(row, "member_gids")),
                    legacy_keys=_str_keys(_value(row, "legacy_keys")),
                    title=_value(row, "title"),
                    artist=_value(row, "artist"),
                    payload=dict(_value(row, "payload") or {}),
                    present=False,
                    dismissed_at=_value(row, "dismissed_at"),
                    row_id=row_id,
                )
            )
        elif row_id is not None:
            plan.deletes.append(row_id)

    return plan


def derive_statuses(plan: SyncPlan, decisions: Mapping[tuple[int, int], str]) -> None:
    """Dismissed: two or more members, every pair of them ``distinct`` (§7.3).

    Rows the scan no longer finds are left as they are.
    """
    for upsert in plan.upserts:
        if not upsert.present:
            continue
        ignored = len(upsert.member_gids) >= 2 and all(
            decisions.get(pair) == DISTINCT for pair in combinations(upsert.member_gids, 2)
        )
        upsert.status = "dismissed" if ignored else "open"
        upsert.dismissed_at = (
            upsert.dismissed_at or datetime.now(UTC) if ignored else None
        )


class DuplicateGroupRepository:
    """Read/write access to the converged ``duplicate_groups`` table."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def sync(self, kind: str, groups: Iterable[Mapping[str, Any]]) -> list[DuplicateGroup]:
        """Reconcile one kind with a scan result and persist the differences.

        The caller owns the transaction; ``sync`` flushes but never commits.
        Returns the rows that are present in this scan, in scan order.
        """
        _validate_kind(kind)
        if kind in PAIR_KINDS:
            # Imported here: that module builds on this one.
            from .dedup_decisions import import_dismissed_groups, load_decisions

            # Before any member list is rewritten.  A failure takes the whole
            # sync with it: without the pairs a dismissed group would reopen.
            await import_dismissed_groups(self.session)
        rows = list(
            (
                await self.session.scalars(
                    select(DuplicateGroup).where(DuplicateGroup.kind == kind)
                )
            ).all()
        )
        plan = plan_sync(kind, groups, rows)
        if kind in PAIR_KINDS:
            derive_statuses(plan, await load_decisions(self.session))
        by_id = {row.id: row for row in rows}
        now = datetime.now(UTC)

        saved: list[DuplicateGroup] = []
        for upsert in plan.upserts:
            row = by_id.get(upsert.row_id) if upsert.row_id is not None else None
            if row is None:
                row = DuplicateGroup(kind=kind, group_key=upsert.group_key)
                self.session.add(row)
            row.group_key = upsert.group_key
            row.status = upsert.status
            row.member_gids = upsert.member_gids
            row.legacy_keys = upsert.legacy_keys
            row.title = upsert.title
            row.artist = upsert.artist
            row.payload = upsert.payload
            row.present = upsert.present
            row.dismissed_at = upsert.dismissed_at
            if upsert.present:
                row.last_seen_at = now
            row.updated_at = now
            saved.append(row)

        for row_id in plan.deletes:
            row = by_id.get(row_id)
            if row is not None:
                await self.session.delete(row)

        await self.session.flush()
        return saved

    async def get(self, group_id: int) -> DuplicateGroup | None:
        return await self.session.get(DuplicateGroup, group_id)

    async def list(
        self,
        kind: str | None = None,
        status: str | None = None,
        present: bool | None = None,
    ) -> list[DuplicateGroup]:
        stmt = select(DuplicateGroup)
        if kind is not None:
            _validate_kind(kind)
            stmt = stmt.where(DuplicateGroup.kind == kind)
        if status is not None:
            if status not in STATUSES:
                raise ValueError(f"unknown duplicate status: {status!r}")
            stmt = stmt.where(DuplicateGroup.status == status)
        if present is not None:
            stmt = stmt.where(DuplicateGroup.present.is_(present))
        stmt = stmt.order_by(DuplicateGroup.id)
        return list((await self.session.scalars(stmt)).all())

    async def set_status(self, group_id: int, status: str) -> DuplicateGroup | None:
        if status not in STATUSES:
            raise ValueError(f"unknown duplicate status: {status!r}")
        row = await self.session.get(DuplicateGroup, group_id)
        if row is None:
            return None
        row.status = status
        row.dismissed_at = datetime.now(UTC) if status == "dismissed" else None
        await self.session.flush()
        return row

    async def delete(self, group_id: int) -> bool:
        row = await self.session.get(DuplicateGroup, group_id)
        if row is None:
            return False
        await self.session.delete(row)
        await self.session.flush()
        return True

    # -- content engine ------------------------------------------------------

    async def member_details(self, gids: Iterable[int]) -> dict[int, dict[str, Any]]:
        """The list fields of §8.1 for galleries and cloud-only favourites."""
        wanted = sorted(set(gids))
        local: dict[int, Any] = {}
        favorites: dict[int, Any] = {}
        cached: dict[int, Any] = {}
        for chunk in _chunked(wanted):
            stmt = select(
                Gallery.gid,
                Gallery.id,
                Gallery.title,
                Gallery.title_jpn,
                Gallery.token,
                Gallery.category,
                Gallery.page_count,
                Gallery.file_count,
                Gallery.file_size,
                Gallery.storage_type,
                Gallery.storage_path,
            ).where(ACTIVE_GALLERY, Gallery.gid.in_(chunk))
            local.update((row.gid, row) for row in await self.session.execute(stmt))
            stmt = (
                select(
                    FavoriteItem.gid,
                    FavoriteItem.favcat,
                    FavoriteItem.token,
                    FavoriteItem.title,
                    FavoriteItem.url,
                    FavoriteItem.file_size,
                )
                .where(FavoriteItem.gid.in_(chunk))
                .order_by(FavoriteItem.gid, FavoriteItem.favcat)
            )
            for row in await self.session.execute(stmt):
                favorites.setdefault(row.gid, row)
            stmt = select(
                GalleryMetadata.gid,
                GalleryMetadata.title_jpn,
                GalleryMetadata.category,
                GalleryMetadata.file_count,
                GalleryMetadata.file_size,
            ).where(GalleryMetadata.gid.in_([gid for gid in chunk if gid not in local]))
            cached.update((row.gid, row) for row in await self.session.execute(stmt))
        return {
            gid: _member(gid, local.get(gid), favorites.get(gid), cached.get(gid))
            for gid in wanted
        }

    async def cached_tags(self, gids: Iterable[int]) -> dict[int, Any]:
        """The stored gdata tags of galleries that are not in the library."""
        found: dict[int, Any] = {}
        for chunk in _chunked(sorted(set(gids))):
            stmt = select(GalleryMetadata.gid, GalleryMetadata.tags).where(
                GalleryMetadata.gid.in_(chunk)
            )
            found.update((row.gid, row.tags) for row in await self.session.execute(stmt))
        return found

    async def links_stale(self) -> bool:
        """Is there a gallery whose relations still have to be recomputed?"""
        stale = exists().where(
            GalleryFingerprint.links_revision.is_distinct_from(GalleryFingerprint.revision)
        )
        return bool(await self.session.scalar(select(stale)))

    async def task_succeeded(self, name: str) -> bool:
        done = exists().where(TaskRun.name == name, TaskRun.status == "success")
        return bool(await self.session.scalar(select(done)))

    async def unknown_gids(self, gids: Iterable[int]) -> list[int]:
        """Those that are neither a gallery here nor a favourite."""
        wanted = set(gids)
        known: set[int] = set()
        for column in (Gallery.gid, FavoriteItem.gid):
            for chunk in _chunked(sorted(wanted - known)):
                stmt = select(column).where(column.in_(chunk))
                known.update((await self.session.scalars(stmt)).all())
        return sorted(wanted - known)


def _of(row: Any, name: str) -> Any:
    return getattr(row, name, None)


def _member(gid: int, gallery: Any, favorite: Any, cached: Any) -> dict[str, Any]:
    """One entry of a group's ``items``; ``storage_path`` only names the folder."""
    pages = (
        gallery.page_count or gallery.file_count
        if gallery is not None
        else _of(cached, "file_count")
    )
    return {
        "gid": gid,
        "gallery_id": _of(gallery, "id"),
        "title": _of(gallery, "title") or _of(favorite, "title") or f"gid {gid}",
        "title_jpn": _of(gallery, "title_jpn") or _of(cached, "title_jpn"),
        "url": _of(favorite, "url"),
        "token": _of(gallery, "token") or _of(favorite, "token"),
        "favorited": favorite is not None,
        "category": _of(gallery, "category") or _of(cached, "category"),
        "favcat": _of(favorite, "favcat"),
        "pages": pages or None,
        "page_count": pages or None,
        "file_size": _of(gallery, "file_size")
        or _of(favorite, "file_size")
        or _of(cached, "file_size"),
        "storage_type": _of(gallery, "storage_type"),
        "storage_path": _of(gallery, "storage_path"),
    }
