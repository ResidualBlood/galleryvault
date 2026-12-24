"""Queries behind the gallery fingerprints (docs/specs/dedup-series.md §4.1, §5.2)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection
from datetime import datetime
from typing import Any

from sqlalchemy import Row, and_, delete, func, not_, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import (
    DuplicateGroup,
    DuplicateLink,
    FavoriteItem,
    Gallery,
    GalleryFingerprint,
    GalleryMetadata,
    GalleryPage,
    GalleryTag,
    Tag,
)
from .base import _chunked

#: A valid local gallery (§4.1).
ACTIVE_GALLERY = and_(
    Gallery.gid.is_not(None),
    Gallery.expunged.is_not(True),
    Gallery.trashed.is_not(True),
)

# Keeps the order of ``author_keys``, so an unchanged subset compares equal.
# ``updated_at`` stays: a changed counter is not a check of the evidence.
_SET_SKIPPED = text(
    """
    update gallery_fingerprints as g
       set author_skipped = s.skipped, revision = g.revision + 1
      from (select gallery_id,
                   array(select u.key
                           from unnest(author_keys) with ordinality as u(key, n)
                          where u.key = any(cast(:keys as text[]))
                          order by u.n) as skipped
              from gallery_fingerprints
             where author_keys && cast(:keys as text[]) or author_skipped <> '{}') as s
     where s.gallery_id = g.gallery_id and g.author_skipped is distinct from s.skipped
    """
)

# Sums of row hashes: order-free, and any insert, delete or change moves them.
# The favorites part counts titles because cloud-only favorites are compared by
# title (§5.1 step 3).
_CHANGE_PROBE = text(
    """
    with active as (
        select id, gid, storage_type, storage_path, storage_signature, title, title_jpn
          from galleries
         where gid is not null and expunged is not true and trashed is not true
    )
    select
        row(
            (select coalesce(sum(hashtextextended(row(a.*)::text, 0)), 0) from active as a),
            (select coalesce(sum(hashtextextended(row(gt.gallery_id, t.name)::text, 0)), 0)
               from gallery_tags as gt join tags as t on t.id = gt.tag_id
              where lower(t.namespace) = 'artist'),
            (select coalesce(sum(hashtextextended(row(gid, favcat, title)::text, 0)), 0)
               from favorite_items),
            (select coalesce(sum(hashtextextended(row(gid, parent_gid)::text, 0)), 0)
               from gallery_metadata where parent_gid is not null)
        )::text as inputs,
        exists(
            select 1 from gallery_fingerprints as f join active as a on a.id = f.gallery_id
             where f.error = any(cast(:retry_errors as text[]))
               and f.updated_at < :retry_before
               and a.storage_type <> all(cast(:folder_types as text[]))
        ) as retry_due,
        exists(
            select 1 from gallery_fingerprints
             where links_revision is distinct from revision
        ) as links_stale,
        not exists(
            select 1 from app_config
             where key = 'dedup_cloud_sig' and value ->> 'sig' is not null
        ) as cloud_unsettled
    """
)


class DedupFingerprintRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def galleries(self, ids: Collection[int] | None = None) -> list[Row[Any]]:
        """Valid local galleries with what their fingerprint is made from."""
        query = select(
            Gallery.id,
            Gallery.gid,
            Gallery.title,
            Gallery.title_jpn,
            Gallery.storage_type,
            Gallery.storage_path,
            Gallery.storage_signature,
            Gallery.storage_mtime_ns,
        ).where(ACTIVE_GALLERY)
        if ids is not None:
            query = query.where(Gallery.id.in_(ids))
        return list((await self.session.execute(query.order_by(Gallery.id))).all())

    async def artist_tags(
        self, ids: Collection[int] | None = None
    ) -> dict[int, list[tuple[str, str]]]:
        query = (
            select(GalleryTag.gallery_id, Tag.namespace, Tag.name)
            .join(Tag, Tag.id == GalleryTag.tag_id)
            .where(func.lower(Tag.namespace) == "artist")
        )
        if ids is not None:
            query = query.where(GalleryTag.gallery_id.in_(ids))
        tags: dict[int, list[tuple[str, str]]] = defaultdict(list)
        for gallery_id, namespace, name in await self.session.execute(query):
            tags[gallery_id].append((namespace, name))
        return tags

    async def favorited_gids(self, gids: Collection[int] | None = None) -> set[int]:
        query = select(FavoriteItem.gid).distinct()
        if gids is not None:
            query = query.where(FavoriteItem.gid.in_(gids))
        return set(await self.session.scalars(query))

    async def version_edges(self) -> list[tuple[int, int]]:
        query = select(GalleryMetadata.gid, GalleryMetadata.parent_gid).where(
            GalleryMetadata.parent_gid.is_not(None)
        )
        return [(gid, parent) for gid, parent in await self.session.execute(query)]

    async def pages(self, gallery_id: int) -> list[Row[Any]]:
        query = (
            select(GalleryPage.page_index, GalleryPage.member_name, GalleryPage.manifest)
            .where(GalleryPage.gallery_id == gallery_id)
            .order_by(GalleryPage.page_index)
        )
        return list((await self.session.execute(query)).all())

    async def states(self) -> dict[int, Row[Any]]:
        """What decides staleness, without the large arrays."""
        query = select(
            GalleryFingerprint.gallery_id,
            GalleryFingerprint.algo,
            GalleryFingerprint.source_sig,
            GalleryFingerprint.meta_sig,
            GalleryFingerprint.error,
            GalleryFingerprint.updated_at,
            GalleryFingerprint.looks_checked_at,
            GalleryFingerprint.looks_count,
            GalleryFingerprint.page_count,
        )
        return {row.gallery_id: row for row in await self.session.execute(query)}

    async def invalid_rows(self) -> list[tuple[int, int | None]]:
        """Fingerprint rows whose gallery is no longer valid: ``(gallery_id, gid)``."""
        query = (
            select(GalleryFingerprint.gallery_id, Gallery.gid)
            .join(Gallery, Gallery.id == GalleryFingerprint.gallery_id)
            .where(not_(ACTIVE_GALLERY))
            .order_by(GalleryFingerprint.gallery_id)
        )
        return [(gallery_id, gid) for gallery_id, gid in await self.session.execute(query)]

    async def delete_row(self, gallery_id: int, gid: int | None) -> None:
        """Drop a fingerprint together with every relation of its gid."""
        await self.session.execute(
            delete(GalleryFingerprint).where(GalleryFingerprint.gallery_id == gallery_id)
        )
        if gid is not None:
            await self.session.execute(
                delete(DuplicateLink).where(
                    or_(DuplicateLink.gid_a == gid, DuplicateLink.gid_b == gid)
                )
            )

    async def checksum_queue(
        self, *, storage_types: Collection[str], algo: int, retry_before: datetime, limit: int
    ) -> list[int]:
        """Folder galleries still without page checksums and not waiting out an error."""
        query = (
            select(GalleryFingerprint.gallery_id)
            .join(Gallery, Gallery.id == GalleryFingerprint.gallery_id)
            .where(
                ACTIVE_GALLERY,
                Gallery.storage_type.in_(storage_types),
                Gallery.storage_signature == GalleryFingerprint.source_sig,
                GalleryFingerprint.algo == algo,
                GalleryFingerprint.keys_exact.is_(False),
                GalleryFingerprint.page_count > 0,
                or_(
                    GalleryFingerprint.error.is_(None),
                    GalleryFingerprint.updated_at < retry_before,
                ),
            )
            .order_by(GalleryFingerprint.gallery_id)
            .limit(limit)
        )
        return list(await self.session.scalars(query))

    # -- counts for the worker, the status page and the switch (§7.2, §8.2) --

    async def change_probe(
        self, *, folder_types: Collection[str], retry_errors: Collection[str], retry_before: datetime
    ) -> Row[Any]:
        """One cheap statement that tells whether anything needs looking at.

        ``inputs`` changes with whatever fingerprints and relations are made
        from in the database; thumbnails and files are not in it.
        """
        params = {
            "folder_types": sorted(folder_types),
            "retry_errors": sorted(retry_errors),
            "retry_before": retry_before,
        }
        return (await self.session.execute(_CHANGE_PROBE, params)).one()

    async def progress(
        self,
        *,
        algo: int,
        dense_max_pages: int,
        dense_complete: float,
        folder_types: Collection[str],
    ) -> Row[Any]:
        """Counts over the valid local galleries and their fingerprints."""
        row = GalleryFingerprint
        current = and_(row.algo == algo, row.source_sig == Gallery.storage_signature)
        dense = and_(row.page_count <= dense_max_pages, row.error.is_(None))
        complete = and_(row.page_count > 0, row.looks_count >= row.page_count)
        folder = and_(Gallery.storage_type.in_(folder_types), row.page_count > 0)
        rows = func.count(row.gallery_id)
        query = (
            select(
                func.count().label("galleries"),
                rows.label("fingerprints"),
                rows.filter(not_(current)).label("fingerprints_stale"),
                rows.filter(row.error.is_not(None)).label("errors"),
                rows.filter(row.error.in_(("missing", "unreadable"))).label("errors_retrying"),
                rows.filter(complete).label("look_complete"),
                rows.filter(dense).label("look_dense"),
                rows.filter(dense, row.looks_count >= dense_complete * row.page_count).label(
                    "look_dense_complete"
                ),
                rows.filter(folder).label("folders"),
                rows.filter(folder, row.keys_exact).label("folders_exact"),
            )
            .select_from(Gallery)
            .outerjoin(row, row.gallery_id == Gallery.id)
            .where(ACTIVE_GALLERY)
        )
        return (await self.session.execute(query)).one()

    async def links_progress(self) -> tuple[int, int]:
        """``(fingerprint rows, rows whose relations are stale)``."""
        row = GalleryFingerprint
        query = select(
            func.count(),
            func.count().filter(row.links_revision.is_distinct_from(row.revision)),
        ).select_from(row)
        total, stale = (await self.session.execute(query)).one()
        return total, stale

    async def links_ever_computed(self) -> bool:
        found = select(GalleryFingerprint.gallery_id).where(
            GalleryFingerprint.links_revision.is_not(None)
        )
        return bool(await self.session.scalar(select(found.exists())))

    async def skipped_summary(self) -> tuple[int, list[tuple[str, int]]]:
        """``(galleries with a skipped author, [(author, galleries)])``, largest first."""
        galleries = await self.session.scalar(
            select(func.count()).where(func.cardinality(GalleryFingerprint.author_skipped) > 0)
        )
        query = text(
            "select u.key, count(*) as n from gallery_fingerprints, "
            "unnest(author_skipped) as u(key) group by u.key order by n desc, u.key"
        )
        authors = [(key, count) for key, count in await self.session.execute(query)]
        return galleries or 0, authors

    async def link_counts(self) -> list[tuple[str, str, int]]:
        """``(tier, kind, relations)`` of everything stored."""
        query = select(DuplicateLink.tier, DuplicateLink.kind, func.count()).group_by(
            DuplicateLink.tier, DuplicateLink.kind
        )
        return [(tier, kind, n) for tier, kind, n in await self.session.execute(query)]

    async def links_computed_at(self) -> datetime | None:
        return await self.session.scalar(select(func.max(DuplicateLink.computed_at)))

    async def locations(self, gids: Collection[int]) -> dict[int, list[tuple[str, str]]]:
        """gid -> ``(storage_path, storage_type)`` of each valid local copy."""
        found: dict[int, list[tuple[str, str]]] = defaultdict(list)
        for chunk in _chunked(sorted(gids)):
            query = select(Gallery.gid, Gallery.storage_path, Gallery.storage_type).where(
                ACTIVE_GALLERY, Gallery.gid.in_(chunk)
            )
            for gid, path, storage_type in await self.session.execute(query):
                found[gid].append((path, storage_type))
        return found

    async def dismissed_groups(self) -> int:
        """Old groups marked as not duplicates, under the kinds that name pairs."""
        query = select(func.count()).where(
            DuplicateGroup.kind.in_(("cross_gid", "favorites")),
            DuplicateGroup.status == "dismissed",
        )
        return await self.session.scalar(query) or 0

    async def authors_over(self, limit: int) -> dict[str, int]:
        """Author key -> number of galleries, for the keys held by more than ``limit``."""
        query = text(
            "select u.key, count(*) from gallery_fingerprints, unnest(author_keys) as u(key) "
            "group by u.key having count(*) > :limit"
        )
        return dict((await self.session.execute(query, {"limit": limit})).all())

    async def skipped_authors(self) -> set[str]:
        query = text("select distinct unnest(author_skipped) from gallery_fingerprints")
        return set(await self.session.scalars(query))

    async def set_skipped_authors(self, keys: list[str]) -> None:
        """Make every row's ``author_skipped`` its share of ``keys``; changed rows go stale."""
        await self.session.execute(_SET_SKIPPED, {"keys": keys})
