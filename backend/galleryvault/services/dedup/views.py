"""Duplicate groups as listed: stored relations overlaid with the user's decisions.

docs/specs/dedup-series.md §6.1 and §8.3.  Read only; nothing here computes a
relation.
"""

from __future__ import annotations

from typing import Literal

from gallery_dedup import DISTINCT, SAME, Group, Link, apply_decisions, build_groups
from sqlalchemy.ext.asyncio import AsyncSession

from ...db.repositories.dedup_decisions import load_decisions
from ...db.repositories.dedup_links import DedupLinkRepository, Scope

__all__ = ["load_decisions", "load_groups", "load_links"]

#: Decimals ``relate`` rounds its ratios to; the REAL columns blur them.
_RATIO_DIGITS = 4


async def load_links(session: AsyncSession, *, scope: Scope) -> list[Link]:
    """Relations with both sides in ``scope``, decisions not applied.

    ``library``: two valid local galleries.  ``favorites``: two favourites,
    including those that only exist in the cloud.
    """
    return [
        Link(
            a=row.gid_a,
            b=row.gid_b,
            tier=row.tier,
            kind=row.kind,
            redundant=row.redundant_gid,
            inside=row.inside_gid,
            shared=row.shared,
            a_in_b=round(row.a_in_b, _RATIO_DIGITS),
            b_in_a=round(row.b_in_a, _RATIO_DIGITS),
            looks_matched=row.looks_matched,
            coverage=None if row.coverage is None else round(row.coverage, _RATIO_DIGITS),
        )
        for row in await DedupLinkRepository(session).links_in_scope(scope)
    ]


async def load_groups(
    session: AsyncSession, *, scope: Scope, status: Literal["open", "dismissed"]
) -> list[Group]:
    """``open``: what is still to be judged; ``dismissed``: what was marked distinct."""
    links = await load_links(session, scope=scope)
    decisions = await load_decisions(session)
    if status == "dismissed":
        return build_groups(x for x in links if decisions.get((x.a, x.b)) == DISTINCT)
    # A "same" decision makes a relation out of nothing, so only pairs that are
    # in scope right now may be overlaid (§6.1).
    wanted = {gid for pair, verdict in decisions.items() if verdict == SAME for gid in pair}
    present = await DedupLinkRepository(session).gids_in_scope(scope, wanted)
    usable = {
        pair: verdict
        for pair, verdict in decisions.items()
        if verdict != SAME or present.issuperset(pair)
    }
    return build_groups(apply_decisions(links, usable))
