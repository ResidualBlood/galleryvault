from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    delete,
    exists,
    func,
    insert,
    literal,
    or_,
    select,
    text,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ..models import (
    DuplicateDecision,
    DuplicateLink,
    FavoriteItem,
    Gallery,
    GalleryMetadata,
    GalleryTag,
    Series,
    SeriesCloudExclusion,
    SeriesCloudItem,
    SeriesExclusion,
    SeriesItem,
    SeriesItemRemoval,
    SeriesTombstone,
    Tag,
)
from .base import BaseRepository, count_select

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


#: rows per multi-row insert (asyncpg allows 32767 bind parameters)
_INSERT_CHUNK = 5000


def _held_cloud() -> Any:
    """A cloud member placed by hand, on a row joined with its series."""
    return or_(SeriesCloudItem.source == "manual", Series.match_key.is_(None))


def _placeable() -> tuple[Any, ...]:
    """Conditions on ``Gallery`` for a rebuild to be allowed to place it."""
    in_hand_made = exists().where(
        SeriesItem.gallery_id == Gallery.id,
        SeriesItem.series_id == Series.id,
        Series.match_key.is_(None),
    )
    # A cloud member of a hand-made series becomes its local member.
    listed_by_hand = exists().where(
        SeriesCloudItem.gid == Gallery.gid,
        SeriesCloudItem.series_id == Series.id,
        Series.match_key.is_(None),
    )
    return (
        Gallery.trashed.is_(False),
        ~exists().where(SeriesExclusion.gallery_id == Gallery.id),
        ~in_hand_made,
        ~listed_by_hand,
    )


class SeriesRepository(BaseRepository[Series]):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, Series)

    async def list_all(self) -> list[tuple[Series, int, list[Any]]]:
        """List all series with their gallery count and member galleries."""
        series_rows = list(
            (
                await self.session.scalars(
                    select(Series).order_by(Series.id.desc())
                )
            ).all()
        )
        if not series_rows:
            return []

        item_rows = (
            await self.session.execute(
                select(SeriesItem.series_id, Gallery, FavoriteItem.favcat, SeriesItem.source)
                .join(Gallery, Gallery.id == SeriesItem.gallery_id)
                .outerjoin(FavoriteItem, FavoriteItem.gid == Gallery.gid)
                .order_by(SeriesItem.series_id.desc(), Gallery.id.asc())
            )
        ).all()

        members_by_series: dict[int, list[Any]] = {}
        seen_local: set[tuple[int, int]] = set()
        for sid, gallery, favcat, source in item_rows:
            if (sid, gallery.id) in seen_local:
                continue
            seen_local.add((sid, gallery.id))
            gallery.favcat = favcat
            gallery.series_source = source
            gallery.is_local = True
            members_by_series.setdefault(sid, []).append(gallery)

        cloud_rows = (
            await self.session.execute(
                select(
                    SeriesCloudItem.series_id,
                    SeriesCloudItem.gid,
                    SeriesCloudItem.source,
                    FavoriteItem.favcat,
                    FavoriteItem.token,
                    FavoriteItem.title,
                    FavoriteItem.url,
                    FavoriteItem.thumb,
                    GalleryMetadata.category,
                    GalleryMetadata.file_count,
                    GalleryMetadata.tags,
                )
                .outerjoin(FavoriteItem, FavoriteItem.gid == SeriesCloudItem.gid)
                .outerjoin(GalleryMetadata, GalleryMetadata.gid == SeriesCloudItem.gid)
                .order_by(SeriesCloudItem.series_id.desc(), SeriesCloudItem.gid.asc())
            )
        ).all()

        by_id = {s.id: s for s in series_rows}
        seen_cloud: set[tuple[int, int]] = set()
        for sid, gid, source, favcat, token, title, url, thumb, category, file_count, tags in cloud_rows:
            if (sid, gid) in seen_cloud:
                continue
            seen_cloud.add((sid, gid))
            c_item = {
                "source": _cloud_source(by_id[sid], source),
                "is_local": False,
                "gallery_id": None,
                "id": None,
                "gid": gid,
                "favcat": favcat,
                "token": token,
                "url": url or (f"https://e-hentai.org/g/{gid}/{token}/" if token else None),
                "title": title or f"gid {gid}",
                "category": category or "other",
                "page_count": file_count or 0,
                "cover_url": (
                    f"/api/favorites/cover?gid={int(gid)}&token={token}"
                    if gid and token
                    else None
                ),
                "tags": tags or [],
            }
            members_by_series.setdefault(sid, []).append(c_item)

        return [
            (s, len(members_by_series.get(s.id, [])), members_by_series.get(s.id, []))
            for s in series_rows
        ]

    async def list_paged(
        self,
        page: int = 1,
        page_size: int = 25,
        show_all: bool = False,
    ) -> tuple[list[tuple[Series, int, list[Any]]], int]:
        """List series with backend group filtering and pagination.

        Default (show_all=False):
        - Only series with at least one gallery of category doujinshi/manga are returned.
        - Member galleries are filtered to doujinshi/manga only.
        show_all=True:
        - All series and all member gallery categories are returned.
        """
        series_query = select(Series)
        if not show_all:
            valid_local_sids = (
                select(SeriesItem.series_id)
                .join(Gallery, Gallery.id == SeriesItem.gallery_id)
                .where(func.lower(Gallery.category).in_(["doujinshi", "manga"]))
            )
            valid_cloud_sids = (
                select(SeriesCloudItem.series_id)
                .join(GalleryMetadata, GalleryMetadata.gid == SeriesCloudItem.gid)
                .where(func.lower(GalleryMetadata.category).in_(["doujinshi", "manga"]))
            )
            valid_sids_subq = valid_local_sids.union(valid_cloud_sids).subquery()
            series_query = series_query.where(Series.id.in_(select(valid_sids_subq.c.series_id)))

        total = await count_select(self.session, series_query)
        if total == 0:
            return [], 0

        offset = (page - 1) * page_size
        series_page_query = (
            series_query.order_by(Series.id.desc())
            .offset(offset)
            .limit(page_size)
        )
        paged_series = list((await self.session.scalars(series_page_query)).all())
        if not paged_series:
            return [], total

        paged_sids = [s.id for s in paged_series]
        local_stmt = (
            select(SeriesItem.series_id, Gallery, FavoriteItem.favcat, SeriesItem.source)
            .join(Gallery, Gallery.id == SeriesItem.gallery_id)
            .outerjoin(FavoriteItem, FavoriteItem.gid == Gallery.gid)
            .where(SeriesItem.series_id.in_(paged_sids))
        )
        if not show_all:
            local_stmt = local_stmt.where(
                func.lower(Gallery.category).in_(["doujinshi", "manga"])
            )
        local_stmt = local_stmt.order_by(SeriesItem.series_id.desc(), Gallery.id.asc())
        local_rows = (await self.session.execute(local_stmt)).all()

        members_by_series: dict[int, list[Any]] = {}
        seen_local_ids: set[tuple[int, int]] = set()
        for sid, gallery, favcat, source in local_rows:
            if (sid, gallery.id) in seen_local_ids:
                continue
            seen_local_ids.add((sid, gallery.id))
            gallery.favcat = favcat
            gallery.series_source = source
            gallery.is_local = True
            members_by_series.setdefault(sid, []).append(gallery)

        cloud_stmt = (
            select(
                SeriesCloudItem.series_id,
                SeriesCloudItem.gid,
                SeriesCloudItem.source,
                FavoriteItem.favcat,
                FavoriteItem.token,
                FavoriteItem.title,
                FavoriteItem.url,
                FavoriteItem.thumb,
                GalleryMetadata.category,
                GalleryMetadata.file_count,
                GalleryMetadata.tags,
            )
            .outerjoin(FavoriteItem, FavoriteItem.gid == SeriesCloudItem.gid)
            .outerjoin(GalleryMetadata, GalleryMetadata.gid == SeriesCloudItem.gid)
            .where(SeriesCloudItem.series_id.in_(paged_sids))
        )
        if not show_all:
            cloud_stmt = cloud_stmt.where(
                func.lower(GalleryMetadata.category).in_(["doujinshi", "manga"])
            )
        cloud_stmt = cloud_stmt.order_by(
            SeriesCloudItem.series_id.desc(), SeriesCloudItem.gid.asc()
        )
        cloud_rows = (await self.session.execute(cloud_stmt)).all()

        by_id = {s.id: s for s in paged_series}
        seen_cloud_gids: set[tuple[int, int]] = set()
        for sid, gid, source, favcat, token, title, url, thumb, category, file_count, tags in cloud_rows:
            if (sid, gid) in seen_cloud_gids:
                continue
            seen_cloud_gids.add((sid, gid))
            c_item = {
                "source": _cloud_source(by_id[sid], source),
                "is_local": False,
                "gallery_id": None,
                "id": None,
                "gid": gid,
                "favcat": favcat,
                "token": token,
                "url": url or (f"https://e-hentai.org/g/{gid}/{token}/" if token else None),
                "title": title or f"gid {gid}",
                "category": category or "other",
                "page_count": file_count or 0,
                "cover_url": (
                    f"/api/favorites/cover?gid={int(gid)}&token={token}"
                    if gid and token
                    else None
                ),
                "tags": tags or [],
            }
            members_by_series.setdefault(sid, []).append(c_item)

        items = [
            (s, len(members_by_series.get(s.id, [])), members_by_series.get(s.id, []))
            for s in paged_series
        ]
        return items, total

    async def get(self, series_id: int) -> Series | None:
        return await self.session.get(Series, series_id)

    async def get_with_galleries(self, series_id: int) -> tuple[Series, list[Any]] | None:
        row = await self.get(series_id)
        if row is None:
            return None
        local_rows = (
            await self.session.execute(
                select(Gallery, FavoriteItem.favcat, SeriesItem.source)
                .join(SeriesItem, SeriesItem.gallery_id == Gallery.id)
                .outerjoin(FavoriteItem, FavoriteItem.gid == Gallery.gid)
                .where(SeriesItem.series_id == series_id)
                .order_by(Gallery.id.asc())
            )
        ).all()
        seen_local_ids = set()
        members: list[Any] = []
        for gallery, favcat, source in local_rows:
            if gallery.id in seen_local_ids:
                continue
            seen_local_ids.add(gallery.id)
            gallery.favcat = favcat
            gallery.series_source = source
            gallery.is_local = True
            members.append(gallery)

        cloud_rows = (
            await self.session.execute(
                select(
                    SeriesCloudItem.gid,
                    SeriesCloudItem.source,
                    FavoriteItem.favcat,
                    FavoriteItem.token,
                    FavoriteItem.title,
                    FavoriteItem.url,
                    FavoriteItem.thumb,
                    GalleryMetadata.category,
                    GalleryMetadata.file_count,
                    GalleryMetadata.tags,
                )
                .outerjoin(FavoriteItem, FavoriteItem.gid == SeriesCloudItem.gid)
                .outerjoin(GalleryMetadata, GalleryMetadata.gid == SeriesCloudItem.gid)
                .where(SeriesCloudItem.series_id == series_id)
                .order_by(SeriesCloudItem.gid.asc())
            )
        ).all()
        seen_cloud_gids = set()
        for gid, source, favcat, token, title, url, thumb, category, file_count, tags in cloud_rows:
            if gid in seen_cloud_gids:
                continue
            seen_cloud_gids.add(gid)
            c_item = {
                "source": _cloud_source(row, source),
                "is_local": False,
                "gallery_id": None,
                "id": None,
                "gid": gid,
                "favcat": favcat,
                "token": token,
                "url": url or (f"https://e-hentai.org/g/{gid}/{token}/" if token else None),
                "title": title or f"gid {gid}",
                "category": category or "other",
                "page_count": file_count or 0,
                "cover_url": (
                    f"/api/favorites/cover?gid={int(gid)}&token={token}"
                    if gid and token
                    else None
                ),
                "tags": tags or [],
            }
            members.append(c_item)

        return row, members

    async def create(
        self, name: str, match_key: str | None = None, name_manual: bool = False
    ) -> Series:
        row = Series(
            name=name.strip(),
            match_key=match_key,
            name_manual=name_manual,
            created_at=datetime.now(UTC),
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def rename(self, series_id: int, name: str) -> Series | None:
        row = await self.get(series_id)
        if row is None:
            return None
        row.name = name.strip()
        row.name_manual = True
        await self.session.flush()
        return row

    async def delete_series(self, series_id: int) -> bool:
        row = await self.get(series_id)
        if row is None:
            return False
        await self.session.delete(row)
        await self.session.flush()
        return True

    async def add_items(
        self, series_id: int, gallery_ids: list[int], source: str = "manual"
    ) -> int:
        ids = sorted({int(gid) for gid in gallery_ids if gid})
        if not ids:
            return 0
        existing = set(
            (
                await self.session.scalars(select(Gallery.id).where(Gallery.id.in_(ids)))
            ).all()
        )
        valid_ids = [gid for gid in ids if gid in existing]
        if not valid_ids:
            return 0

        # Un-exclude if explicitly added back
        await self.session.execute(
            delete(SeriesExclusion).where(SeriesExclusion.gallery_id.in_(valid_ids))
        )
        await self._forget_removals(
            series_id,
            list(
                (
                    await self.session.scalars(
                        select(Gallery.gid).where(
                            Gallery.id.in_(valid_ids), Gallery.gid.is_not(None)
                        )
                    )
                ).all()
            ),
        )

        # Upsert: if already in another series, move to this series
        rows = [
            {"series_id": series_id, "gallery_id": gid, "source": source}
            for gid in valid_ids
        ]
        stmt = (
            pg_insert(SeriesItem)
            .values(rows)
            .on_conflict_do_update(
                index_elements=["gallery_id"],
                set_={"series_id": series_id, "source": source},
            )
        )
        await self.session.execute(stmt)
        await self.session.flush()
        return len(valid_ids)

    async def remove_items(self, series_id: int, gallery_ids: list[int]) -> int:
        ids = [int(gid) for gid in gallery_ids if gid]
        if not ids:
            return 0
        removed = (
            await self.session.scalars(
                delete(SeriesItem)
                .where(SeriesItem.series_id == series_id, SeriesItem.gallery_id.in_(ids))
                .returning(SeriesItem.gallery_id)
            )
        ).all()
        row = await self.get(series_id)
        # A rebuild never touches a hand-made series, so only automatic ones
        # need to remember what was taken out (docs/specs/dedup-series.md §8.7).
        if removed and row is not None and row.match_key is not None:
            await self.session.execute(
                pg_insert(SeriesItemRemoval)
                .from_select(
                    ["series_id", "gid"],
                    select(literal(series_id), Gallery.gid)
                    .where(Gallery.id.in_(removed), Gallery.gid.is_not(None))
                    .distinct(),
                )
                .on_conflict_do_nothing(index_elements=["series_id", "gid"])
            )
            # Nothing to key the record on: exclude the gallery row itself.
            excluded = await self.session.scalars(
                pg_insert(SeriesExclusion)
                .from_select(
                    ["gallery_id"],
                    select(Gallery.id).where(
                        Gallery.id.in_(removed), Gallery.gid.is_(None)
                    ),
                )
                .on_conflict_do_nothing(index_elements=["gallery_id"])
                .returning(SeriesExclusion.gallery_id)
            )
            if excluded.all():
                # The exclusion does not name the series, so the series row has
                # to say it was touched, or a rebuild may drop it (§6.2).
                row.name_manual = True
        await self.session.flush()
        return len(removed)

    async def _forget_removals(self, series_id: int, gids: list[int]) -> None:
        """Adding something back lifts both kinds of removal record."""
        if not gids:
            return
        for model in (SeriesItemRemoval, SeriesCloudExclusion):
            await self.session.execute(
                delete(model).where(model.series_id == series_id, model.gid.in_(gids))
            )
        # The same work listed as a cloud member would now show up twice.
        await self.session.execute(
            delete(SeriesCloudItem).where(
                SeriesCloudItem.series_id == series_id,
                SeriesCloudItem.gid.in_(
                    select(Gallery.gid).where(
                        Gallery.gid.in_(gids), Gallery.trashed.is_(False)
                    )
                ),
            )
        )

    async def get_removals(self) -> set[tuple[int, int]]:
        """(series id, gid) the user took out, as a library or a cloud member."""
        rows = (
            await self.session.execute(
                select(SeriesItemRemoval.series_id, SeriesItemRemoval.gid).union(
                    select(SeriesCloudExclusion.series_id, SeriesCloudExclusion.gid)
                )
            )
        ).all()
        return {(series_id, gid) for series_id, gid in rows}

    async def add_tombstone(self, series: Series) -> bool:
        """Remember a deleted automatic series; call before deleting the row.

        A tombstone is matched by gid, so without any there is nothing to store.
        """
        local = (
            select(Gallery.gid)
            .join(SeriesItem, SeriesItem.gallery_id == Gallery.id)
            .where(SeriesItem.series_id == series.id, Gallery.gid.is_not(None))
        )
        cloud = select(SeriesCloudItem.gid).where(SeriesCloudItem.series_id == series.id)
        removed = [
            select(model.gid).where(model.series_id == series.id)
            for model in (SeriesItemRemoval, SeriesCloudExclusion)
        ]
        gids = (await self.session.scalars(local.union(cloud, *removed))).all()
        if not gids:
            return False
        self.session.add(
            SeriesTombstone(match_key=series.match_key, member_gids=sorted(gids))
        )
        await self.session.flush()
        return True

    async def list_tombstones(self) -> list[SeriesTombstone]:
        return list(
            (
                await self.session.scalars(
                    select(SeriesTombstone).order_by(
                        SeriesTombstone.deleted_at.desc(), SeriesTombstone.id.desc()
                    )
                )
            ).all()
        )

    async def delete_tombstone(self, tombstone_id: int) -> bool:
        result = await self.session.execute(
            delete(SeriesTombstone).where(SeriesTombstone.id == tombstone_id)
        )
        return bool(result.rowcount)

    async def get_version_pairs(self) -> list[tuple[int, int]]:
        """gid pairs that are versions of each other, from the duplicate engine.

        One-directional relations (``inside_gid``, byte containment),
        unconfirmed ``review`` pairs and pairs the user judged distinct are
        not versions of a work.
        """
        rows = (
            await self.session.execute(
                select(DuplicateLink.gid_a, DuplicateLink.gid_b).where(
                    DuplicateLink.tier.in_(["deletable", "version"]),
                    DuplicateLink.kind != "contained",
                    DuplicateLink.inside_gid.is_(None),
                    ~exists().where(
                        DuplicateDecision.gid_a == DuplicateLink.gid_a,
                        DuplicateDecision.gid_b == DuplicateLink.gid_b,
                        DuplicateDecision.verdict == "distinct",
                    ),
                )
            )
        ).all()
        return [(gid_a, gid_b) for gid_a, gid_b in rows]

    async def get_auto_series(self) -> list[Series]:
        return list(
            (
                await self.session.scalars(
                    select(Series)
                    .where(Series.match_key.is_not(None))
                    .order_by(Series.id.asc())
                )
            ).all()
        )

    async def get_auto_series_members(
        self, series_ids: list[int]
    ) -> dict[int, dict[int, str]]:
        """series id -> {gallery id: source}."""
        if not series_ids:
            return {}
        rows = (
            await self.session.execute(
                select(SeriesItem.series_id, SeriesItem.gallery_id, SeriesItem.source).where(
                    SeriesItem.series_id.in_(series_ids)
                )
            )
        ).all()
        result: dict[int, dict[int, str]] = {}
        for sid, gallery_id, source in rows:
            result.setdefault(sid, {})[gallery_id] = source
        return result

    async def get_auto_series_cloud(
        self, series_ids: list[int]
    ) -> dict[int, dict[int, str]]:
        """series id -> {gid: source} of the cloud members."""
        if not series_ids:
            return {}
        rows = (
            await self.session.execute(
                select(
                    SeriesCloudItem.series_id, SeriesCloudItem.gid, SeriesCloudItem.source
                ).where(SeriesCloudItem.series_id.in_(series_ids))
            )
        ).all()
        result: dict[int, dict[int, str]] = {}
        for sid, gid, source in rows:
            result.setdefault(sid, {})[gid] = source
        return result

    async def convert_downloaded_cloud_members(self) -> int:
        """Turn hand-added cloud members that are now in the library into local ones.

        Every member of a hand-made series counts as hand-added.  A gallery sits
        in one series only, so a row that cannot be converted because another
        series holds the gallery by hand is left as it is (§6.2).
        """
        rows = (
            await self.session.execute(
                select(
                    SeriesCloudItem.series_id,
                    SeriesCloudItem.gid,
                    Gallery.id,
                    SeriesItem.series_id,
                    SeriesItem.source,
                )
                .join(Series, Series.id == SeriesCloudItem.series_id)
                .join(
                    Gallery,
                    (Gallery.gid == SeriesCloudItem.gid)
                    & Gallery.trashed.is_(False)
                    & Gallery.expunged.is_not(True),
                )
                .outerjoin(SeriesItem, SeriesItem.gallery_id == Gallery.id)
                .where(_held_cloud())
                .with_for_update(
                    read=True, key_share=True, skip_locked=True, of=Gallery
                )
                .order_by(SeriesCloudItem.gid, SeriesCloudItem.series_id, Gallery.id)
            )
        ).all()
        galleries: dict[int, int] = {}
        held: dict[int, set[int]] = {}
        wanted: dict[int, set[int]] = {}
        for series_id, gid, gallery_id, home, source in rows:
            wanted.setdefault(gid, set()).add(series_id)
            if source == "manual":
                held.setdefault(gid, set()).add(home)
            else:
                galleries.setdefault(gid, gallery_id)
        converted: list[dict[str, Any]] = []
        done: list[tuple[int, int]] = []
        for gid, series_ids in wanted.items():
            homes = held.get(gid)
            if not homes:
                homes = {min(series_ids)}
                converted.append(
                    {"series_id": min(series_ids), "gallery_id": galleries[gid], "source": "manual"}
                )
            done.extend((series_id, gid) for series_id in sorted(series_ids & homes))
        if converted:
            stmt = pg_insert(SeriesItem).values(converted)
            await self.session.execute(
                stmt.on_conflict_do_update(
                    index_elements=["gallery_id"],
                    set_={"series_id": stmt.excluded.series_id, "source": "manual"},
                )
            )
        if done:
            await self.session.execute(
                delete(SeriesCloudItem).where(
                    tuple_(SeriesCloudItem.series_id, SeriesCloudItem.gid).in_(done)
                )
            )
        return len(converted)

    async def get_rebuild_candidate_galleries(self) -> list[Gallery]:
        """Galleries a rebuild may place: unassigned or in automatic series."""
        stmt = select(Gallery).where(*_placeable()).order_by(Gallery.id.asc())
        return list((await self.session.scalars(stmt)).all())

    async def get_placeable_gallery_ids(self, gallery_ids: list[int]) -> set[int]:
        """Which of these may still be placed, asked again under the lock."""
        found: set[int] = set()
        for start in range(0, len(gallery_ids), _INSERT_CHUNK):
            found.update(
                await self.session.scalars(
                    select(Gallery.id).where(
                        Gallery.id.in_(gallery_ids[start : start + _INSERT_CHUNK]),
                        *_placeable(),
                    )
                )
            )
        return found

    async def lock_galleries(self, gallery_ids: list[int]) -> set[int]:
        """Hold these galleries against deletion until commit; return those held.

        One being deleted right now is skipped: its delete holds the row and is
        waiting for our table lock, so writing it would deadlock both.
        """
        held: set[int] = set()
        for start in range(0, len(gallery_ids), _INSERT_CHUNK):
            held.update(
                await self.session.scalars(
                    select(Gallery.id)
                    .where(Gallery.id.in_(gallery_ids[start : start + _INSERT_CHUNK]))
                    .with_for_update(read=True, key_share=True, skip_locked=True)
                )
            )
        return held

    async def get_held_cloud_gids(self) -> set[int]:
        """Cloud gids that belong to one series by hand (§6.2)."""
        rows = await self.session.scalars(
            select(SeriesCloudItem.gid)
            .join(Series, Series.id == SeriesCloudItem.series_id)
            .where(_held_cloud())
        )
        return set(rows)

    async def lock_for_rebuild(self) -> None:
        """Make series edits wait until the rebuild commits; reads go on."""
        await self.session.execute(
            text("LOCK TABLE series, series_items, series_cloud_items IN SHARE ROW EXCLUSIVE MODE")
        )

    async def clear_auto_series_items(self, series_ids: list[int]) -> None:
        """Drop what a rebuild derives: keys, cloud items, non-manual members."""
        if not series_ids:
            return
        await self.session.execute(
            delete(SeriesItem).where(
                SeriesItem.series_id.in_(series_ids), SeriesItem.source != "manual"
            )
        )
        await self.session.execute(
            delete(SeriesCloudItem).where(
                SeriesCloudItem.series_id.in_(series_ids), SeriesCloudItem.source != "manual"
            )
        )
        await self.session.execute(
            update(Series).where(Series.id.in_(series_ids)).values(match_key=None)
        )

    async def delete_series_many(self, series_ids: list[int]) -> None:
        if series_ids:
            await self.session.execute(delete(Series).where(Series.id.in_(series_ids)))

    async def update_series(self, rows: list[dict[str, Any]]) -> None:
        """Bulk update by primary key; rows without ``name`` keep their name."""
        if rows:
            # Grouped by column set so each set is one executemany.
            await self.session.execute(update(Series), sorted(rows, key=len))

    async def create_series_many(self, rows: list[dict[str, Any]]) -> dict[str, int]:
        """Insert automatic series; returns match key -> id."""
        if not rows:
            return {}
        result = await self.session.execute(
            insert(Series).returning(Series.match_key, Series.id), rows
        )
        return {match_key: series_id for match_key, series_id in result.all()}

    async def insert_items(self, rows: list[dict[str, Any]]) -> None:
        await self._insert_arrays(SeriesItem, rows)

    async def insert_cloud_items(self, rows: list[dict[str, Any]]) -> None:
        await self._insert_arrays(SeriesCloudItem, rows)

    async def _insert_arrays(self, model: Any, rows: list[dict[str, Any]]) -> None:
        """Insert rows as one array per column.

        The statement is the same for any number of rows, so nothing has to be
        compiled for thousands of values while series edits wait.
        """
        if not rows:
            return
        table = model.__table__
        names = list(rows[0])
        await self.session.execute(
            insert(model).from_select(
                names,
                select(
                    *(
                        func.unnest(
                            literal([row[name] for row in rows], ARRAY(table.c[name].type))
                        )
                        for name in names
                    )
                ),
            )
        )

    async def get_cloud_candidates(
        self, series_id: int, q: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        local_gids_stmt = (
            select(Gallery.gid)
            .join(SeriesItem, SeriesItem.gallery_id == Gallery.id)
            .where(SeriesItem.series_id == series_id, Gallery.gid.is_not(None))
        )
        cloud_gids_stmt = select(SeriesCloudItem.gid).where(
            SeriesCloudItem.series_id == series_id
        )
        existing_gids_subq = local_gids_stmt.union(cloud_gids_stmt).subquery()

        stmt = (
            select(
                FavoriteItem.gid,
                FavoriteItem.title,
                FavoriteItem.favcat,
                FavoriteItem.thumb,
                FavoriteItem.token,
                FavoriteItem.url,
            )
            .outerjoin(
                existing_gids_subq,
                existing_gids_subq.c.gid == FavoriteItem.gid,
            )
            .where(existing_gids_subq.c.gid.is_(None))
        )

        if q and q.strip():
            search_str = f"%{q.strip()}%"
            if q.strip().isdigit():
                stmt = stmt.where(
                    or_(
                        FavoriteItem.title.ilike(search_str),
                        FavoriteItem.gid == int(q.strip()),
                    )
                )
            else:
                stmt = stmt.where(FavoriteItem.title.ilike(search_str))

        stmt = stmt.order_by(FavoriteItem.gid.desc()).limit(max(1, limit) * 2)
        rows = (await self.session.execute(stmt)).all()
        seen = set()
        results: list[dict[str, Any]] = []
        for r in rows:
            if r.gid in seen:
                continue
            seen.add(r.gid)
            results.append(
                {
                    "gid": r.gid,
                    "title": r.title,
                    "favcat": r.favcat,
                    "thumb": r.thumb,
                    "token": r.token,
                    "url": r.url,
                }
            )
            if len(results) >= limit:
                break
        return results

    async def add_cloud_items_flow(
        self, series_id: int, gids: list[int]
    ) -> dict[str, int]:
        unique_gids = sorted({int(g) for g in gids if g and int(g) > 0})
        if not unique_gids:
            return {"added_local": 0, "added_cloud": 0, "skipped": 0}
        await self._forget_removals(series_id, unique_gids)

        local_gallery_rows = (
            await self.session.execute(
                select(Gallery.id, Gallery.gid).where(
                    Gallery.gid.in_(unique_gids),
                    Gallery.trashed.is_(False),
                )
            )
        ).all()
        local_gids = {row.gid for row in local_gallery_rows}
        local_gallery_ids = [row.id for row in local_gallery_rows]

        added_local = 0
        if local_gallery_ids:
            await self.session.execute(
                delete(SeriesExclusion).where(
                    SeriesExclusion.gallery_id.in_(local_gallery_ids)
                )
            )
            rows = [
                {"series_id": series_id, "gallery_id": gid, "source": "manual"}
                for gid in local_gallery_ids
            ]
            stmt = (
                pg_insert(SeriesItem)
                .values(rows)
                .on_conflict_do_update(
                    index_elements=["gallery_id"],
                    set_={"series_id": series_id, "source": "manual"},
                )
            )
            await self.session.execute(stmt)
            await self.session.execute(
                delete(SeriesCloudItem).where(SeriesCloudItem.gid.in_(local_gids))
            )
            added_local = len(local_gallery_ids)

        rem_gids = [g for g in unique_gids if g not in local_gids]
        added_cloud = 0
        skipped = 0

        if rem_gids:
            fav_gids = set(
                (
                    await self.session.scalars(
                        select(FavoriteItem.gid).where(FavoriteItem.gid.in_(rem_gids))
                    )
                ).all()
            )
            valid_cloud_gids = [g for g in rem_gids if g in fav_gids]
            skipped = len(rem_gids) - len(valid_cloud_gids)

            if valid_cloud_gids:
                cloud_rows = [
                    {"series_id": series_id, "gid": g, "source": "manual"}
                    for g in valid_cloud_gids
                ]
                cloud_stmt = (
                    pg_insert(SeriesCloudItem)
                    .values(cloud_rows)
                    .on_conflict_do_update(
                        index_elements=["series_id", "gid"],
                        set_={"source": "manual"},
                    )
                )
                await self.session.execute(cloud_stmt)
                added_cloud = len(valid_cloud_gids)

        await self.session.flush()
        return {
            "added_local": added_local,
            "added_cloud": added_cloud,
            "skipped": skipped,
        }

    async def remove_cloud_items(self, series_id: int, gids: list[int]) -> int:
        clean_gids = sorted({int(g) for g in gids if g and int(g) > 0})
        if not clean_gids:
            return 0
        res = await self.session.execute(
            delete(SeriesCloudItem).where(
                SeriesCloudItem.series_id == series_id,
                SeriesCloudItem.gid.in_(clean_gids),
            )
        )
        excl_rows = [
            {"series_id": series_id, "gid": g, "created_at": datetime.now(UTC)}
            for g in clean_gids
        ]
        await self.session.execute(
            pg_insert(SeriesCloudExclusion)
            .values(excl_rows)
            .on_conflict_do_nothing(index_elements=["series_id", "gid"])
        )
        await self.session.flush()
        return int(res.rowcount or 0)

    async def get_rebuild_candidate_cloud_items(self) -> list[dict[str, Any]]:
        local_gids_subq = (
            select(Gallery.gid.label("gid"))
            .where(Gallery.gid.is_not(None), Gallery.trashed.is_(False))
            .distinct()
            .subquery()
        )
        stmt = (
            select(
                FavoriteItem.gid,
                FavoriteItem.title,
                GalleryMetadata.category,
                GalleryMetadata.tags,
            )
            .outerjoin(GalleryMetadata, GalleryMetadata.gid == FavoriteItem.gid)
            .outerjoin(local_gids_subq, local_gids_subq.c.gid == FavoriteItem.gid)
            .where(
                local_gids_subq.c.gid.is_(None),
                # A hand-added cloud member belongs to that series alone (§6.2).
                ~exists()
                .where(
                    SeriesCloudItem.gid == FavoriteItem.gid,
                    SeriesCloudItem.series_id == Series.id,
                    _held_cloud(),
                ),
            )
            .order_by(FavoriteItem.gid.asc())
        )
        rows = (await self.session.execute(stmt)).all()
        seen_gids: set[int] = set()
        candidates: list[dict[str, Any]] = []
        for row in rows:
            if row.gid in seen_gids:
                continue
            seen_gids.add(row.gid)
            candidates.append(
                {
                    "gid": row.gid,
                    "title": row.title,
                    "category": row.category,
                    "tags": row.tags or [],
                }
            )
        return candidates

    async def get_tags_for_galleries(
        self, gallery_ids: list[int], chunk_size: int = 1000
    ) -> dict[int, list[tuple[str, str]]]:
        """Fetch tags for candidate galleries, filtered to artist/group/parody/other."""
        if not gallery_ids:
            return {}
        unique_ids = sorted(set(gallery_ids))
        result: dict[int, list[tuple[str, str]]] = {}
        for i in range(0, len(unique_ids), chunk_size):
            chunk = unique_ids[i : i + chunk_size]
            stmt = (
                select(GalleryTag.gallery_id, Tag.namespace, Tag.name)
                .join(Tag, Tag.id == GalleryTag.tag_id)
                .where(
                    GalleryTag.gallery_id.in_(chunk),
                    Tag.namespace.in_(["artist", "group", "parody", "other"]),
                )
                .order_by(GalleryTag.gallery_id.asc(), Tag.namespace.asc(), Tag.name.asc())
            )
            rows = (await self.session.execute(stmt)).all()
            for gid, ns, name in rows:
                result.setdefault(gid, []).append((ns, name))
        return result


def _cloud_source(series: Series, source: str) -> str:
    # In a hand-made series every member counts as added by hand (§6.2).
    return "manual" if series.match_key is None else source
