"""Decisions on gid pairs, and the old groups whose status follows them.

docs/specs/dedup-series.md §6.1 and §7.3: a pair is ignored if and only if
``duplicate_decisions`` holds ``distinct`` for it, under either engine.  The
caller owns the transaction.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from itertools import combinations
from typing import Any

from gallery_dedup import DISTINCT
from sqlalchemy import delete, func, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import DuplicateDecision, DuplicateGroup
from .base import _chunked
from .duplicates import _int_gids

_D = DuplicateDecision
_PAIR = tuple_(_D.gid_a, _D.gid_b)
#: Group kinds whose dismissal is a statement about pairs of galleries.
_PAIR_KINDS = ("cross_gid", "favorites")

Pair = tuple[int, int]


def _ordered(pairs: Iterable[Pair]) -> list[Pair]:
    out: set[Pair] = set()
    for a, b in pairs:
        if a == b:
            raise ValueError(f"a decision needs two different gids, got {a} twice")
        out.add((a, b) if a < b else (b, a))
    return sorted(out)


def _rows(pairs: Iterable[Pair], verdict: str, source: str) -> list[dict[str, Any]]:
    return [{"gid_a": a, "gid_b": b, "verdict": verdict, "source": source} for a, b in pairs]


async def _dismissed_pairs(session: AsyncSession, holding: int | None = None) -> list[Pair]:
    """Every pair of members of the dismissed old groups (of those holding ``holding``)."""
    stmt = select(DuplicateGroup.member_gids).where(
        DuplicateGroup.kind.in_(_PAIR_KINDS), DuplicateGroup.status == "dismissed"
    )
    pairs: set[Pair] = set()
    for members in (await session.scalars(stmt)).all():
        gids = _int_gids(members)
        if holding is None or holding in gids:
            pairs.update(combinations(gids, 2))
    return sorted(pairs)


async def _decided(session: AsyncSession, pairs: list[Pair], *where: Any) -> set[Pair]:
    found: set[Pair] = set()
    for chunk in _chunked(pairs):
        stmt = select(_D.gid_a, _D.gid_b).where(_PAIR.in_(chunk), *where)
        found.update((a, b) for a, b in (await session.execute(stmt)).all())
    return found


async def load_decisions(session: AsyncSession) -> dict[Pair, str]:
    rows = (await session.execute(select(_D.gid_a, _D.gid_b, _D.verdict))).all()
    return {(a, b): verdict for a, b, verdict in rows}


async def import_dismissed_groups(session: AsyncSession, *, holding: int | None = None) -> int:
    """Fill in ``distinct`` for dismissed groups; returns the number of new pairs.

    Runs every time rather than once behind a flag: rows dismissed without
    decisions keep appearing (spec §7.3).
    """
    written = 0
    for chunk in _chunked(await _dismissed_pairs(session, holding)):
        stmt = (
            insert(_D)
            .values(_rows(chunk, DISTINCT, "migrated"))
            .on_conflict_do_nothing()
            .returning(_D.gid_a)
        )
        written += len((await session.execute(stmt)).all())
    return written


async def count_missing_dismissed_pairs(session: AsyncSession) -> int:
    """Pairs of dismissed groups that have no ``distinct`` decision."""
    pairs = await _dismissed_pairs(session)
    return len(pairs) - len(await _decided(session, pairs, _D.verdict == DISTINCT))


async def write_decisions(
    session: AsyncSession, pairs: Iterable[Pair], verdict: str, *, source: str = "user"
) -> int:
    """Set ``verdict`` on every pair; returns how many were new or changed."""
    ordered = _ordered(pairs)
    # An unimported dismissal would otherwise be lost when the group's status is
    # next derived from the decisions.
    await import_dismissed_groups(session)
    written = 0
    for chunk in _chunked(ordered):
        stmt = insert(_D).values(_rows(chunk, verdict, source))
        stmt = stmt.on_conflict_do_update(
            index_elements=[_D.gid_a, _D.gid_b],
            set_={
                "verdict": stmt.excluded.verdict,
                "source": stmt.excluded.source,
                "decided_at": func.now(),
            },
            where=_D.verdict != stmt.excluded.verdict,
        ).returning(_D.gid_a)
        written += len((await session.execute(stmt)).all())
    return written


async def revoke_decisions(session: AsyncSession, pairs: Iterable[Pair]) -> int:
    """Delete the decision of every pair, whatever it says; returns how many existed."""
    ordered = _ordered(pairs)
    # As in write_decisions: the other pairs of an unimported dismissal must
    # survive the re-derivation that reopens the group.
    await import_dismissed_groups(session)
    removed = 0
    for chunk in _chunked(ordered):
        stmt = delete(_D).where(_PAIR.in_(chunk)).returning(_D.gid_a)
        removed += len((await session.execute(stmt)).all())
    return removed


async def rederive_group_status(session: AsyncSession, gids: Collection[int]) -> int:
    """Re-derive the status of the old groups holding two of ``gids``; returns how many changed.

    Dismissed means two or more members, every pair of them ``distinct``.  Only
    the status column is written (spec §7.3).
    """
    wanted = set(gids)
    stmt = select(DuplicateGroup.id, DuplicateGroup.status, DuplicateGroup.member_gids).where(
        DuplicateGroup.kind.in_(_PAIR_KINDS)
    )
    groups = [
        (group_id, status, members)
        for group_id, status, raw in (await session.execute(stmt)).all()
        if len(wanted.intersection(members := _int_gids(raw))) >= 2
    ]
    pairs = sorted({pair for _, _, members in groups for pair in combinations(members, 2)})
    distinct = await _decided(session, pairs, _D.verdict == DISTINCT)
    changed: dict[str, list[int]] = {"open": [], "dismissed": []}
    for group_id, status, members in groups:
        ignored = all(pair in distinct for pair in combinations(members, 2))
        derived = "dismissed" if ignored else "open"
        if derived != status:
            changed[derived].append(group_id)
    for derived, ids in changed.items():
        for chunk in _chunked(ids):
            await session.execute(
                update(DuplicateGroup).where(DuplicateGroup.id.in_(chunk)).values(status=derived)
            )
    return sum(len(ids) for ids in changed.values())
