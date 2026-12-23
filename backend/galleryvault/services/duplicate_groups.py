"""Duplicate groups as the routers see them, under either engine.

Status helpers for the converged ``duplicate_groups`` table (T5.3).

The routers no longer remember duplicate state in process memory or in the
legacy ``favorite_duplicate_ignores`` table: every list/dismiss/restore goes
through :class:`~galleryvault.db.repositories.duplicates.DuplicateGroupRepository`
and carries the row's ``kind``.  These helpers keep the kind check and the
"ignore a group we have not scanned yet" upsert in one place so the cross-GID
and favorites routers cannot drift apart again.

Whether a pair is ignored is recorded in ``duplicate_decisions`` only
(docs/specs/dedup-series.md §7.3): every ignore and restore writes it, and the
status of the old group rows follows.  The content engine's lists (§8.1, §8.3)
are built here from the stored relations.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection
from datetime import UTC, datetime
from itertools import combinations
from pathlib import Path
from typing import Any, Literal

from gallery_dedup import DELETABLE, DISTINCT, REVIEW, SAME, VERSION, Group

from ..db.models import AppConfig, DuplicateGroup
from ..db.repositories.dedup_decisions import (
    load_decisions,
    rederive_group_status,
    revoke_decisions,
    write_decisions,
)
from ..db.repositories.dedup_fingerprints import DedupFingerprintRepository
from ..db.repositories.dedup_links import DedupLinkRepository, Scope
from ..db.repositories.duplicates import DuplicateGroupRepository
from ..db.repositories.favorites import FavoritesRepository
from ..db.repositories.task_runs import TaskRunRepository
from ..metadata.sidecar import normalize_tags
from .dedup.views import load_groups
from .tag_translation import translated_tag

#: The worker's run in ``task_runs`` while relations are pending (§5.5): its
#: ``TASK_NAME``, which cannot be imported here without an import cycle.
COMPUTE_TASK = "dedup-compute"

# ``ready`` for the cross-GID page now derives from the durable task ledger
# (T7.5) instead of the ``duplicates_scan_cross_gid`` AppConfig marker.
_KIND_TASK_NAMES = {"cross_gid": "duplicates-cross-gid"}


def _scan_marker_key(kind: str) -> str:
    return f"duplicates_scan_{kind}"


async def mark_kind_scanned(session: Any, kind: str) -> None:
    """Persist "this kind finished a scan", even when it found no group.

    Kept for the legacy ``app_config`` marker; ``kind_scanned`` answers from the
    ``task_runs`` ledger since T7.5, so the marker is only historical and can be
    dropped once an install has run a scan after upgrading.
    """
    key = _scan_marker_key(kind)
    now = datetime.now(UTC)
    row = await session.get(AppConfig, key)
    value = {"scanned_at": now.isoformat()}
    if row is None:
        session.add(AppConfig(key=key, value=value, updated_at=now))
    else:
        row.value = value
        row.updated_at = now
    await session.flush()


async def kind_scanned(session: Any, kind: str) -> bool:
    """Return whether this kind has completed at least one scan (from task_runs)."""
    task_name = _KIND_TASK_NAMES.get(kind)
    if task_name is None or not hasattr(session, "scalar"):
        # Non-ORM session doubles (router unit tests) cannot query the ledger;
        # fall back to the legacy marker.  A real session always has ``scalar``.
        return await session.get(AppConfig, _scan_marker_key(kind)) is not None
    row = await TaskRunRepository(session).latest(task_name)
    return bool(
        row is not None
        and getattr(row, "status", None) == "success"
        and getattr(row, "completed_at", None) is not None
    )


async def list_groups(
    session: Any,
    kind: str,
    *,
    status: str | None = None,
    present: bool | None = None,
) -> list[DuplicateGroup]:
    """Return the rows of one kind, optionally filtered by status/presence."""
    return await DuplicateGroupRepository(session).list(kind, status=status, present=present)


async def get_group(session: Any, kind: str, group_id: int) -> DuplicateGroup | None:
    """Return one row of ``kind``; a row of another kind is reported as missing."""
    row = await DuplicateGroupRepository(session).get(group_id)
    if row is None or row.kind != kind:
        return None
    return row


def _member_pairs(gids: Collection[int]) -> list[tuple[int, int]]:
    return list(combinations(sorted({int(gid) for gid in gids}), 2))


async def decide_pairs(
    session: Any, gids: Collection[int], verdict: str
) -> tuple[int, int]:
    """``verdict`` on every two of ``gids``; returns (pairs, newly written)."""
    pairs = _member_pairs(gids)
    written = await write_decisions(session, pairs, verdict)
    await rederive_group_status(session, gids)
    return len(pairs), written


async def revoke_pairs(session: Any, gids: Collection[int]) -> tuple[int, int]:
    """Take back the decisions between ``gids``; returns (pairs, removed)."""
    pairs = _member_pairs(gids)
    removed = await revoke_decisions(session, pairs)
    await rederive_group_status(session, gids)
    return len(pairs), removed


def _holds_decisions(session: Any, members: Collection[int]) -> bool:
    # Session doubles without SQL hold no decisions (same idiom as kind_scanned).
    return len(set(members)) >= 2 and hasattr(session, "execute")


async def _record_status(session: Any, members: Collection[int], status: str) -> None:
    """Write or drop the pairs behind an ignore or restore of a whole row (§7.3).

    Call before the row changes: a row already marked dismissed would have its
    pairs recorded as imported rather than as the user's.
    """
    if not _holds_decisions(session, members):
        return
    if status == "dismissed":
        await write_decisions(session, _member_pairs(members), DISTINCT)
    else:
        await revoke_decisions(session, _member_pairs(members))


async def set_group_status(
    session: Any, kind: str, group_id: int, status: str
) -> DuplicateGroup | None:
    """Set the status of one row of ``kind`` (``None`` when it does not exist)."""
    repo = DuplicateGroupRepository(session)
    row = await repo.get(group_id)
    if row is None or row.kind != kind:
        return None
    members = list(row.member_gids or [])
    await _record_status(session, members, status)
    row = await repo.set_status(group_id, status)
    if _holds_decisions(session, members):
        await rederive_group_status(session, members)
    return row


async def set_status_by_key(
    session: Any,
    kind: str,
    group_key: str,
    status: str,
    *,
    title: str | None = None,
    member_gids: list[int] | None = None,
) -> bool:
    """Dismiss/restore the row of ``kind`` identified by its display key.

    Ignores are keyed by ``artist|core`` on the API, so the favorites router
    cannot use the row id.  A dismissed row that does not exist yet is created
    (``present=false``): the user may ignore a group before the next scan
    reaches it, and the legacy ignore flow allowed exactly that.
    """
    repo = DuplicateGroupRepository(session)
    row = next((r for r in await repo.list(kind) if r.group_key == group_key), None)
    members = list(member_gids or (row.member_gids if row else None) or [])
    await _record_status(session, members, status)
    if row is not None:
        await repo.set_status(row.id, status)
        if title:
            row.title = title
        if member_gids:
            row.member_gids = sorted({int(gid) for gid in member_gids})
        await session.flush()
    elif status == "dismissed":
        await _add_dismissed_row(session, kind, group_key, title, members)
    else:
        return False
    if _holds_decisions(session, members):
        await rederive_group_status(session, members)
    return True


async def _add_dismissed_row(
    session: Any, kind: str, group_key: str, title: str | None, members: list[int]
) -> None:
    now = datetime.now(UTC)
    session.add(
        DuplicateGroup(
            kind=kind,
            group_key=group_key,
            status="dismissed",
            member_gids=sorted({int(gid) for gid in members}),
            legacy_keys=[],
            title=title or None,
            artist=None,
            payload={},
            present=False,
            last_seen_at=None,
            dismissed_at=now,
            created_at=now,
            updated_at=now,
        )
    )
    await session.flush()


async def delete_group_by_key(session: Any, kind: str, group_key: str) -> bool:
    """Delete the row of ``kind`` identified by its display key (if any)."""
    repo = DuplicateGroupRepository(session)
    for row in await repo.list(kind):
        if row.group_key == group_key:
            return await repo.delete(row.id)
    return False


async def remove_group_copies(
    session: Any, kind: str, group_key: str, deleted_paths: list[str]
) -> bool:
    """Drop copies that were deleted from disk from one group's payload.

    Deletes the row when no copy survives (used by the deletion service once a
    staged multi-copy delete has finished).  Returns ``True`` when a row was
    found and updated or deleted.
    """
    repo = DuplicateGroupRepository(session)
    deleted = {str(Path(str(path)).resolve()) for path in deleted_paths}
    for row in await repo.list(kind):
        if row.group_key != group_key:
            continue
        payload = dict(row.payload or {})
        remaining = [
            copy
            for copy in payload.get("copies") or []
            if str(Path(str(copy.get("path") or "")).resolve()) not in deleted
        ]
        if not remaining:
            await repo.delete(row.id)
            return True
        payload["copies"] = remaining
        winner = payload.get("winner_path")
        if winner and str(Path(str(winner)).resolve()) in deleted:
            payload["winner_path"] = str(remaining[0].get("path") or "")
        row.payload = payload
        row.updated_at = datetime.now(UTC)
        await session.flush()
        return True
    return False


# -- content engine (§8.1) ----------------------------------------------------

_TIERS = (DELETABLE, VERSION, REVIEW)
#: Review pairs, strongest evidence first (§8.1).
_REVIEW_ORDER = ("size_match", "partial", "partial_look", "title")


def _order(group: Group) -> tuple[Any, ...]:
    tier = _TIERS.index(group.tier)
    if group.tier != REVIEW:
        return (tier, min(group.members), group.key)
    link = group.links[0]
    rank = (
        _REVIEW_ORDER.index(group.kind)
        if group.kind in _REVIEW_ORDER
        else len(_REVIEW_ORDER)
    )
    return (tier, rank, -link.shared, -(link.coverage or 0.0), group.key)


async def content_groups(
    session: Any, *, scope: Scope, status: Literal["open", "dismissed"]
) -> list[Group]:
    """Every group of ``scope`` and ``status``, in the order it is listed."""
    return sorted(await load_groups(session, scope=scope, status=status), key=_order)


async def content_page(
    session: Any,
    *,
    scope: Scope,
    status: Literal["open", "dismissed"],
    tier: str | None = None,
    q: str | None = None,
    page: int = 1,
    page_size: int | None = None,
) -> dict[str, Any]:
    """One page of group objects with the totals of §8.3."""
    groups = await content_groups(session, scope=scope, status=status)
    counts = Counter(group.tier for group in groups)
    if tier:
        groups = [group for group in groups if group.tier == tier]
    repo = DuplicateGroupRepository(session)
    needle = (q or "").strip().casefold()
    details: dict[int, dict[str, Any]] | None = None
    if needle:
        details = await repo.member_details(g for group in groups for g in group.members)
        matching = {
            gid
            for gid, item in details.items()
            if any(needle in (item[name] or "").casefold() for name in ("title", "title_jpn"))
        }
        groups = [group for group in groups if matching.intersection(group.members)]
    total = len(groups)
    if page_size:
        groups = groups[(page - 1) * page_size : page * page_size]
    if details is None:
        details = await repo.member_details(g for group in groups for g in group.members)
    return {
        "groups": await _group_objects(session, groups, details, status),
        "total_groups": total,
        "counts": {name: counts[name] for name in _TIERS},
        "stale": await repo.links_stale(),
    }


async def content_progress(session: Any, *, stale: bool) -> dict[str, Any]:
    """The scan progress fields of the favourites page under the content engine.

    Running while relations are pending, or the cloud step has been asked for
    and has not finished (§8.6).
    """
    running = stale or await DedupLinkRepository(session).cloud_signature() is None
    run = await TaskRunRepository(session).latest(COMPUTE_TASK)
    active = running and run is not None and run.status == "running"
    failed = run is not None and run.status == "failed"
    return {
        "running": running,
        "stage": "computing" if running else "done",
        "done": run.done if active else 0,
        "total": run.total if active else 0,
        "last_error": run.last_error if failed else None,
    }


def group_lead(group: Group) -> int:
    """The member listed first: the keeper, the whole, else the smallest gid."""
    return group.keeper if group.keeper is not None else min(group.members)


def _role(group: Group, gid: int) -> str:
    if group.tier == DELETABLE:
        return "keeper" if gid == group.keeper else "redundant"
    if group.parts:
        return "whole" if gid == group.keeper else "part"
    return "member"


async def _page_tags(
    session: Any, members: list[dict[str, Any]]
) -> dict[int, list[dict[str, str]]]:
    """Tags per gid, one query per source, in the shape the title scan stores."""
    local = {m["gallery_id"]: m["gid"] for m in members if m["gallery_id"] is not None}
    cloud = [m["gid"] for m in members if m["gallery_id"] is None]
    found = {
        local[gallery_id]: tags
        for gallery_id, tags in (
            await FavoritesRepository(session).tags_for_gallery_ids(list(local))
        ).items()
    }
    for gid, tags in (await DuplicateGroupRepository(session).cached_tags(cloud)).items():
        found[gid] = [(tag["namespace"], tag["name"]) for tag in normalize_tags(tags)]
    return {
        gid: [
            {"namespace": ns, "name": name, "display": translated_tag(ns, name)[1]}
            for ns, name in tags
        ]
        for gid, tags in found.items()
    }


def _item(details: dict[str, Any], tags: list[dict[str, str]]) -> dict[str, Any]:
    from ..app.dependencies import resolve_display_title

    item = dict(details)
    path = item.pop("storage_path")
    item["display_title"] = (
        resolve_display_title(item["title"], item["title_jpn"], Path(path).name if path else "")
        or item["title"]
    )
    cover = None
    if item["gallery_id"] is not None:
        if item["page_count"]:
            cover = f"/api/galleries/{item['gallery_id']}/thumb/0"
    elif item["token"]:
        cover = f"/api/favorites/cover?gid={item['gid']}&token={item['token']}"
    item["cover_url"] = cover
    item["cover_data"] = None
    item["tags"] = tags
    return item


async def _group_objects(
    session: Any,
    groups: list[Group],
    details: dict[int, dict[str, Any]],
    status: str,
) -> list[dict[str, Any]]:
    # Imported here: series builds on the title scan, which builds on this module.
    from .series import gallery_authors

    if not groups:
        return []
    decisions = await load_decisions(session)
    leads = [details[group_lead(group)] for group in groups]
    artists = await DedupFingerprintRepository(session).artist_tags(
        [lead["gallery_id"] for lead in leads if lead["gallery_id"] is not None]
    )
    tags = await _page_tags(session, [details[g] for group in groups for g in group.members])
    objects = []
    for group, lead in zip(groups, leads, strict=True):
        authors = gallery_authors(lead["title"], lead["title_jpn"], artists.get(lead["gallery_id"]))
        first = group_lead(group)
        members = sorted(group.members, key=lambda gid: (gid != first, gid))
        objects.append(
            {
                "key": group.key,
                "id": None,
                "status": status,
                "tier": group.tier,
                "kind": group.kind,
                "artist": min(authors, default=None),
                "keeper_gid": group.keeper if group.tier == DELETABLE else None,
                "redundant_gids": list(group.redundant),
                "whole_gid": group.keeper if group.parts else None,
                "part_gids": list(group.parts),
                "links": [
                    {
                        "gid_a": link.a,
                        "gid_b": link.b,
                        "tier": link.tier,
                        "kind": link.kind,
                        "redundant_gid": link.redundant,
                        "inside_gid": link.inside,
                        "shared": link.shared,
                        "a_in_b": link.a_in_b,
                        "b_in_a": link.b_in_a,
                        "looks_matched": link.looks_matched,
                        "coverage": link.coverage,
                        "decision": SAME if decisions.get((link.a, link.b)) == SAME else None,
                    }
                    for link in group.links
                ],
                "items": [
                    _item(details[gid], tags.get(gid, [])) | {"role": _role(group, gid)}
                    for gid in members
                ],
            }
        )
    return objects
