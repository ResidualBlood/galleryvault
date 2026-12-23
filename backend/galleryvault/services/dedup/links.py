"""Compute and store the relations between galleries (docs/specs/dedup-series.md §5.3).

``gallery_dedup.relate`` decides; this module feeds it from the fingerprint
table.  Only the dedup worker writes, one gallery at a time, and no
transaction or connection is held while pairs are compared.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections import defaultdict
from collections.abc import Collection, Iterable
from typing import Any

from gallery_dedup import Item, Link, make_item, page_sizes, relate, title_tokens
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ...db.repositories.dedup_fingerprints import DedupFingerprintRepository
from ...db.repositories.dedup_links import DedupLinkRepository
from ...logging import log_extra
from .fingerprints import version_chains

logger = logging.getLogger(__name__)


class _Chains:
    """The ``parent_gid`` components of the whole library."""

    def __init__(self, edges: Iterable[tuple[int, int]]) -> None:
        self.root = version_chains(edges)
        self._members: dict[int, set[int]] = defaultdict(set)
        for gid, root in self.root.items():
            self._members[root].add(gid)

    @classmethod
    async def load(cls, session: AsyncSession) -> _Chains:
        return cls(await DedupFingerprintRepository(session).version_edges())

    def peers(self, gid: int) -> set[int]:
        root = self.root.get(gid)
        return set() if root is None else self._members[root] - {gid}


def _local_item(row: Any, chains: _Chains) -> Item:
    # Without exact keys only the size half of a page key is evidence; the other
    # half is a checksum §5.2 keeps to compare against later (spec §4.1).
    page_keys = row.page_keys if row.keys_exact else page_sizes(row.page_keys)
    return make_item(
        gid=row.gid,
        title=row.title,
        title_jpn=row.title_jpn,
        authors=row.author_keys,
        page_count=row.page_count,
        page_keys=page_keys,
        exact_keys=row.keys_exact,
        looks=row.looks,
        looks_count=row.looks_count,
        chain=chains.root.get(row.gid),
        favorited=row.favorited,
    )


def _relate_all(own: Item, others: Iterable[Item], skipped: Collection[str] = ()) -> list[Link]:
    cache: dict = {}
    found = (relate(own, other, skipped_authors=skipped, cache=cache) for other in others)
    return [link for link in found if link is not None]


def _log_failure(exc: Exception, message: str, **context: int) -> None:
    """One gallery must not stop the rest (§5.5); a lost database stops everything."""
    if isinstance(exc, DBAPIError) and exc.connection_invalidated:
        raise exc
    logger.error(message, exc_info=exc, extra=log_extra(**context))


async def _recompute_one(
    session_factory: async_sessionmaker[AsyncSession], gallery_id: int, chains: _Chains
) -> bool:
    async with session_factory() as session:
        repo = DedupLinkRepository(session)
        own = await repo.evidence(gallery_id)
        if own is None:
            return False
        rows = await repo.candidates(
            own,
            title_lookup=title_tokens(own.title, own.title_jpn, own.gid).lookup,
            chain_gids=chains.peers(own.gid),
        )
    links = _relate_all(
        _local_item(own, chains),
        (_local_item(row, chains) for row in rows),
        # Every key this gallery shares with another is one of its own.
        own.author_skipped,
    )
    async with session_factory() as session, session.begin():
        repo = DedupLinkRepository(session)
        # A revision that moved meanwhile no longer equals this one: still stale.
        if not await repo.mark_computed(gallery_id, own.revision):
            return False
        await repo.replace_local_links(own.gid, links)
        await repo.clear_cloud_signature()
    return True


async def recompute_pending(
    session_factory: async_sessionmaker[AsyncSession], *, limit: int | None = None
) -> int:
    """Recompute the galleries whose relations are stale; returns how many were done."""
    async with session_factory() as session:
        chains = await _Chains.load(session)
        queue = await DedupLinkRepository(session).pending()
    done = 0
    for gallery_id in queue:
        if limit is not None and done >= limit:
            break
        try:
            done += await _recompute_one(session_factory, gallery_id, chains)
        except Exception as exc:  # noqa: BLE001 - left stale for the next round
            _log_failure(exc, "Relations failed", gallery_id=gallery_id)
    return done


def _cloud_digest(favorites: list[tuple[int, str]], chains: _Chains) -> str:
    rows = [(gid, title, chains.root.get(gid)) for gid, title in favorites]
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()


async def _recompute_cloud_items(
    session_factory: async_sessionmaker[AsyncSession],
    favorites: list[tuple[int, str]],
    chains: _Chains,
) -> tuple[int, bool]:
    """Replace the relations of every cloud-only favourite; ``(done, all succeeded)``."""
    # A cloud item has a title, a version chain and the fact that it is a favourite.
    items = {
        gid: make_item(gid=gid, title=title, chain=chains.root.get(gid), favorited=True)
        for gid, title in favorites
    }
    titled: dict[str, list[int]] = defaultdict(list)
    for gid, item in items.items():
        for token in title_tokens(item.title, None, gid).stored:
            titled[token].append(gid)

    done, complete = 0, True
    for gid, item in items.items():
        lookup = title_tokens(item.title, None, gid).lookup
        peers = chains.peers(gid)
        try:
            async with session_factory() as session:
                rows = await DedupLinkRepository(session).title_or_chain(
                    title_lookup=lookup, chain_gids=peers
                )
            others = {row.gid: _local_item(row, chains) for row in rows}
            cloud = {other for token in lookup for other in titled.get(token, ())}
            others.update((other, items[other]) for other in cloud | (peers & items.keys()))
            others.pop(gid, None)
            links = _relate_all(item, others.values())
            async with session_factory() as session, session.begin():
                await DedupLinkRepository(session).replace_links(gid, links)
            done += 1
        except Exception as exc:  # noqa: BLE001 - the digest stays unsettled, so it reruns
            complete = False
            _log_failure(exc, "Cloud favourite relations failed", gid=gid)
    return done, complete


async def recompute_cloud(session_factory: async_sessionmaker[AsyncSession]) -> int:
    """Steps 3 and 4 of §5.1; returns how many cloud-only favourites were recomputed.

    Cloud items are redone when their gids, titles or chains changed, or a
    relation was written since.  Dangling relations are dropped either way.
    """
    run = uuid.uuid4().hex
    async with session_factory() as session, session.begin():
        repo = DedupLinkRepository(session)
        chains = await _Chains.load(session)
        favorites = await repo.cloud_favorites()
        digest = _cloud_digest(favorites, chains)
        stale = await repo.cloud_signature() != digest
        if stale:
            await repo.claim_cloud_signature(run)
    done = 0
    if stale:
        done, complete = await _recompute_cloud_items(session_factory, favorites, chains)
        if complete:
            async with session_factory() as session, session.begin():
                await DedupLinkRepository(session).settle_cloud_signature(run, digest)
    async with session_factory() as session, session.begin():
        await DedupLinkRepository(session).prune()
    return done


async def mark_all_stale(session: AsyncSession) -> int:
    """Full rebuild: every relation is computed again; returns the number of galleries.

    The caller owns the transaction.
    """
    repo = DedupLinkRepository(session)
    await repo.clear_cloud_signature()
    return await repo.mark_all_stale()
