"""Queries behind the gallery fingerprints (docs/specs/dedup-series.md §4.1, §5.2)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection
from datetime import datetime
from typing import Any

from sqlalchemy import Row, and_, delete, func, not_, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import (
    DuplicateLink,
    FavoriteItem,
    Gallery,
    GalleryFingerprint,
    GalleryMetadata,
    GalleryPage,
    GalleryTag,
    Tag,
)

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
