from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Any, Literal

from gallery_dedup import (
    COMMON_LOOK_GROUPS,
    LOOK_BITS,
    LOOK_MIN_POPCOUNT,
    MIN_SHARED_BANDS,
    RELATION_RULES,
    Link,
)
from sqlalchemy import Row, and_, delete, exists, func, or_, select, text, union, update
from sqlalchemy.dialects.postgresql import distinct_on, insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from ..models import (
    AppConfig,
    DuplicateLink,
    FavoriteItem,
    Gallery,
    GalleryFingerprint,
)
from .base import _chunked
from .dedup_fingerprints import ACTIVE_GALLERY

Scope = Literal["library", "favorites"]

CLOUD_SIG_KEY = "dedup_cloud_sig"

COMMON_LOOKS_KEY = "dedup_common_looks"

_LOOK_PAGES = (
    "(select f.gallery_id, substring(f.looks from page * 32 + 1 for 32) as look"
    " from (select gallery_id, page_count, looks || '\\x'::bytea as looks"
    " from gallery_fingerprints offset 0) f, generate_series(0, f.page_count - 1) as page) pages"
)
_LOOKS_OFTEN = text(
    f"select look, array_agg(distinct gallery_id) from {_LOOK_PAGES}"
    f" where bit_count(look) between {LOOK_MIN_POPCOUNT} and {LOOK_BITS - LOOK_MIN_POPCOUNT}"
    f" group by look having count(distinct gallery_id) > {COMMON_LOOK_GROUPS}"
)
_LOOKS_KEPT = text(
    f"select look, array_agg(distinct gallery_id) from {_LOOK_PAGES}"
    " join unnest(cast(:keep as bytea[])) as kept(look) using (look) group by look"
)

_F = GalleryFingerprint
_L = DuplicateLink

_GIN_LOOKUP_SETTINGS = {
    "enable_seqscan": "off",
    "enable_indexscan": "off",
    "plan_cache_mode": "force_custom_plan",
}


def _planner_settings(settings: Mapping[str, str | None]) -> Any:
    return select(*(func.set_config(name, value, True) for name, value in settings.items()))


def _valid_local(gid: Any) -> ColumnElement[bool]:
    return exists().where(Gallery.gid == gid, ACTIVE_GALLERY)


def _favorite(gid: Any) -> ColumnElement[bool]:
    return exists().where(FavoriteItem.gid == gid)


def _fingerprinted(gid: Any) -> ColumnElement[bool]:
    return exists().where(Gallery.gid == gid, _F.gallery_id == Gallery.id)


def _cloud_only(gid: Any) -> ColumnElement[bool]:
    return and_(_favorite(gid), ~_valid_local(gid), ~_fingerprinted(gid))


def _evidence_columns() -> Any:
    favorited = (
        select(FavoriteItem.id)
        .where(FavoriteItem.gid == Gallery.gid)
        .limit(1)
        .scalar_subquery()
        .is_not(None)
    )
    return select(
        _F.gallery_id,
        Gallery.gid,
        Gallery.title,
        Gallery.title_jpn,
        favorited.label("favorited"),
        _F.page_count,
        _F.page_keys,
        _F.keys_exact,
        _F.size_pairs,
        _F.looks,
        _F.looks_count,
        _F.band_keys,
        _F.author_keys,
        _F.author_skipped,
        _F.revision,
    ).join(Gallery, Gallery.id == _F.gallery_id)


def _link_values(link: Link) -> dict[str, Any]:
    return {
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
    }


class DedupLinkRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def pending(self) -> list[int]:
        stmt = (
            select(_F.gallery_id)
            .where(_F.links_revision.is_distinct_from(_F.revision))
            .order_by(_F.gallery_id)
        )
        return list((await self.session.scalars(stmt)).all())

    async def mark_computed(self, gallery_id: int, revision: int) -> bool:
        result = await self.session.execute(
            update(_F)
            .where(_F.gallery_id == gallery_id)
            .values(links_revision=revision, updated_at=_F.updated_at)
        )
        return result.rowcount > 0

    async def mark_all_stale(self) -> int:
        result = await self.session.execute(
            update(_F).values(revision=_F.revision + 1, updated_at=_F.updated_at)
        )
        return result.rowcount

    async def mark_stale(self, gallery_ids: Collection[int] | None) -> int:
        computed = _F.links_revision.is_not_distinct_from(_F.revision)
        stmt = update(_F).where(computed).values(revision=_F.revision + 1, updated_at=_F.updated_at)
        if gallery_ids is None:
            return (await self.session.execute(stmt)).rowcount
        marked = 0
        for chunk in _chunked(sorted(gallery_ids)):
            marked += (await self.session.execute(stmt.where(_F.gallery_id.in_(chunk)))).rowcount
        return marked

    async def look_sources(self) -> list[Row[Any]]:
        stmt = (
            select(
                _F.gallery_id,
                Gallery.gid,
                Gallery.title,
                Gallery.title_jpn,
                _F.author_keys,
                func.md5(_F.looks).label("looks_md5"),
            )
            .join(Gallery, Gallery.id == _F.gallery_id)
            .where(Gallery.gid.is_not(None))
            .order_by(_F.gallery_id)
        )
        return list((await self.session.execute(stmt)).all())

    async def evidence_of(self, gallery_ids: Collection[int]) -> list[Row[Any]]:
        rows: list[Row[Any]] = []
        for chunk in _chunked(sorted(gallery_ids)):
            stmt = _evidence_columns().where(_F.gallery_id.in_(chunk), Gallery.gid.is_not(None))
            rows.extend((await self.session.execute(stmt)).all())
        return rows

    async def look_holders(self, keep: Collection[int]) -> dict[int, list[int]]:
        found = list(await self.session.execute(_LOOKS_OFTEN))
        kept = [look.to_bytes(LOOK_BITS // 8, "big") for look in keep]
        if kept:
            found += list(await self.session.execute(_LOOKS_KEPT, {"keep": kept}))
        return {int.from_bytes(look, "big"): holders for look, holders in found}

    async def common_looks_state(self) -> dict[str, Any] | None:
        stmt = select(AppConfig.value).where(AppConfig.key == COMMON_LOOKS_KEY)
        state = await self.session.scalar(stmt)
        return state if state and state.get("rules") == RELATION_RULES else None

    async def common_looks(self) -> frozenset[int]:
        state = await self.common_looks_state()
        return frozenset(int(look, 16) for look in state["looks"]) if state else frozenset()

    async def store_common_looks(self, signature: str, looks: Collection[int]) -> None:
        value = {
            "rules": RELATION_RULES,
            "sig": signature,
            "looks": sorted(format(look, "x") for look in looks),
        }
        stmt = insert(AppConfig).values(key=COMMON_LOOKS_KEY, value=value)
        await self.session.execute(
            stmt.on_conflict_do_update(
                index_elements=[AppConfig.key],
                set_={"value": stmt.excluded.value, "updated_at": func.now()},
            )
        )

    async def evidence(self, gallery_id: int) -> Row[Any] | None:
        stmt = _evidence_columns().where(_F.gallery_id == gallery_id, Gallery.gid.is_not(None))
        return (await self.session.execute(stmt)).one_or_none()

    async def candidates(
        self, own: Row[Any], *, title_lookup: Sequence[str], chain_gids: Collection[int]
    ) -> list[Row[Any]]:
        sources = []

        def source(*where: ColumnElement[bool]) -> None:
            sources.append(select(_F.gallery_id).where(*where))

        page_keys = sorted({key for key in own.page_keys if key})
        if own.keys_exact and page_keys:
            source(_F.keys_exact.is_(True), _F.page_keys.overlap(page_keys))
        if own.size_pairs:
            unchecked = [_F.keys_exact.is_(False)] if own.keys_exact else []
            source(_F.size_pairs.overlap(own.size_pairs), *unchecked)
        if len(own.band_keys) >= MIN_SHARED_BANDS:
            band = func.unnest(_F.band_keys).column_valued("band_key")
            shared = select(func.count()).where(band.in_(own.band_keys)).scalar_subquery()
            source(_F.band_keys.overlap(own.band_keys), shared >= MIN_SHARED_BANDS)
        if title_lookup:
            source(*self._title_clauses(title_lookup, own.author_keys))
        authors = sorted(set(own.author_keys) - set(own.author_skipped))
        if authors:
            source(_F.author_keys.overlap(authors))
        if chain_gids:
            sources.append(self._ids_of(chain_gids))
        return await self._nominated(sources, _F.gallery_id != own.gallery_id)

    @staticmethod
    def _ids_of(gids: Collection[int]) -> Any:
        return (
            select(_F.gallery_id)
            .join(Gallery, Gallery.id == _F.gallery_id)
            .where(Gallery.gid.in_(sorted(gids)))
        )

    async def _nominated(
        self, sources: Sequence[Any], *where: ColumnElement[bool]
    ) -> list[Row[Any]]:
        if not sources:
            return []
        ids = await self._bitmap_only(union(*sources))
        if not ids:
            return []
        stmt = _evidence_columns().where(
            _F.gallery_id.in_(ids), Gallery.gid.is_not(None), *where
        )
        return list((await self.session.execute(stmt)).all())

    async def _bitmap_only(self, stmt: Any) -> list[int]:
        await self.session.execute(_planner_settings(_GIN_LOOKUP_SETTINGS))
        found = list((await self.session.scalars(stmt)).all())
        await self.session.execute(_planner_settings(dict.fromkeys(_GIN_LOOKUP_SETTINGS)))
        return found

    @staticmethod
    def _title_clauses(
        title_lookup: Sequence[str], authors: Sequence[str]
    ) -> list[ColumnElement[bool]]:
        clauses = [_F.title_keys.overlap(list(title_lookup))]
        if authors:
            clauses.append(
                or_(
                    func.cardinality(_F.author_keys) == 0,
                    _F.author_keys.overlap(list(authors)),
                )
            )
        return clauses

    async def title_or_chain(
        self, *, title_lookup: Sequence[str], chain_gids: Collection[int]
    ) -> list[Row[Any]]:
        sources = []
        if title_lookup:
            sources.append(
                select(_F.gallery_id).where(_F.title_keys.overlap(list(title_lookup)))
            )
        if chain_gids:
            sources.append(self._ids_of(chain_gids))
        return await self._nominated(sources)

    async def replace_local_links(self, gid: int, links: Sequence[Link]) -> None:
        await self.session.execute(
            delete(_L).where(
                or_(
                    and_(_L.gid_a == gid, _fingerprinted(_L.gid_b)),
                    and_(_L.gid_b == gid, _fingerprinted(_L.gid_a)),
                )
            )
        )
        await self._store(links)

    async def replace_links(self, gid: int, links: Sequence[Link]) -> None:
        await self.session.execute(delete(_L).where(or_(_L.gid_a == gid, _L.gid_b == gid)))
        await self._store(links)

    async def _store(self, links: Sequence[Link]) -> None:
        for chunk in _chunked(links):
            stmt = insert(_L).values([_link_values(link) for link in chunk])
            await self.session.execute(
                stmt.on_conflict_do_update(
                    index_elements=[_L.gid_a, _L.gid_b],
                    set_={
                        name: stmt.excluded[name]
                        for name in _link_values(chunk[0])
                        if name not in ("gid_a", "gid_b")
                    }
                    | {"computed_at": func.now()},
                )
            )

    async def prune(self) -> int:
        result = await self.session.execute(
            delete(_L).where(
                or_(
                    *(
                        and_(~_fingerprinted(side), ~_cloud_only(side))
                        for side in (_L.gid_a, _L.gid_b)
                    )
                )
            )
        )
        return result.rowcount

    async def cloud_favorites(self) -> list[tuple[int, str]]:
        stmt = (
            select(FavoriteItem.gid, FavoriteItem.title)
            .where(~_valid_local(FavoriteItem.gid), ~_fingerprinted(FavoriteItem.gid))
            .ext(distinct_on(FavoriteItem.gid))
            .order_by(FavoriteItem.gid, FavoriteItem.favcat)
        )
        return [(gid, title) for gid, title in (await self.session.execute(stmt)).all()]

    async def cloud_signature(self) -> str | None:
        value = await self.session.scalar(
            select(AppConfig.value).where(AppConfig.key == CLOUD_SIG_KEY)
        )
        return (value or {}).get("sig")

    async def claim_cloud_signature(self, run: str) -> None:
        stmt = insert(AppConfig).values(key=CLOUD_SIG_KEY, value={"run": run})
        await self.session.execute(
            stmt.on_conflict_do_update(
                index_elements=[AppConfig.key],
                set_={"value": stmt.excluded.value, "updated_at": func.now()},
            )
        )

    async def settle_cloud_signature(self, run: str, signature: str) -> bool:
        result = await self.session.execute(
            update(AppConfig)
            .where(AppConfig.key == CLOUD_SIG_KEY, AppConfig.value["run"].astext == run)
            .values(value={"sig": signature}, updated_at=func.now())
        )
        return result.rowcount > 0

    async def clear_cloud_signature(self) -> None:
        await self.session.execute(delete(AppConfig).where(AppConfig.key == CLOUD_SIG_KEY))

    async def links_in_scope(self, scope: Scope) -> list[Row[Any]]:
        member = _valid_local if scope == "library" else _favorite
        stmt = select(
            _L.gid_a,
            _L.gid_b,
            _L.tier,
            _L.kind,
            _L.redundant_gid,
            _L.inside_gid,
            _L.shared,
            _L.a_in_b,
            _L.b_in_a,
            _L.looks_matched,
            _L.coverage,
        ).where(member(_L.gid_a), member(_L.gid_b))
        if scope == "favorites":
            stmt = stmt.where(
                or_(
                    and_(_valid_local(_L.gid_a), _valid_local(_L.gid_b)),
                    and_(
                        _L.shared == 0,
                        _L.looks_matched == 0,
                        _L.coverage.is_(None),
                        _L.redundant_gid.is_(None),
                        _L.inside_gid.is_(None),
                    ),
                )
            )
        return list((await self.session.execute(stmt.order_by(_L.gid_a, _L.gid_b))).all())

    async def gids_in_scope(self, scope: Scope, gids: Collection[int]) -> set[int]:
        if scope == "library":
            column = Gallery.gid
            where = (ACTIVE_GALLERY,)
        else:
            column = FavoriteItem.gid
            where = ()
        found: set[int] = set()
        for chunk in _chunked(sorted(gids)):
            stmt = select(column).where(column.in_(chunk), *where)
            found.update((await self.session.scalars(stmt)).all())
        return found
