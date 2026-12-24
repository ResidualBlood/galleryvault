import os
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import and_, delete, false, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from ...scanners.base import ExistingGallery, GalleryMeta
from ..models import (
    Gallery,
    GalleryPage,
    GalleryTag,
    Tag,
)
from . import galleries_common
from .base import _chunked, path_hash
from .duplicates import DuplicateGroupRepository
from .updates import GalleryUpdatesRepository


def storage_tier_for(
    path: Path | str,
    cold_roots: Path | str | Sequence[Path | str] | None = None,
) -> str:
    from ...storage_paths import is_under_cold

    return "cold" if is_under_cold(path, cold_roots) else "hot"


def _storage_tier_for(path: Path | str) -> str:
    return storage_tier_for(path)


def sync_storage_tier(
    gallery: Any,
    path: Path | str,
    *,
    cold_roots: Path | str | Sequence[Path | str] | None = None,
) -> str:
    tier = storage_tier_for(path, cold_roots)
    gallery.storage_tier = tier
    if tier == "cold":
        if getattr(gallery, "cold_at", None) is None:
            gallery.cold_at = datetime.now(UTC)
    else:
        gallery.cold_at = None
    return tier


class GalleryIngestMixin:
    session: AsyncSession

    async def upsert_many(self, galleries: Sequence[GalleryMeta]) -> None:
        if not galleries:
            return
        unique: dict[tuple[str, object], GalleryMeta] = {}
        for gallery in galleries:
            key = (
                ("gid", gallery.gid)
                if gallery.gid is not None
                else ("path", path_hash(gallery.path))
            )
            unique[key] = gallery
        values_by_key = {
            key: {
                "gid": gallery.gid,
                "token": gallery.token,
                "title": gallery.title,
                "title_jpn": gallery.title_jpn,
                "category": gallery.category,
                "uploader": gallery.uploader,
                "file_count": gallery.file_count,
                "file_size": gallery.file_size,
                "rating": gallery.rating,
                "posted_at": gallery.posted_at,
                "storage_type": gallery.storage_type,
                "storage_path": str(gallery.path),
                "storage_tier": _storage_tier_for(gallery.path),
                "path_hash": path_hash(gallery.path),
                "storage_mtime_ns": gallery.storage_mtime_ns,
                "storage_size": gallery.storage_size,
                "storage_signature": gallery.storage_signature,
                "image_quality": gallery.image_quality,
                "expunged": False,
                "cover_path": gallery.pages[0].name if gallery.pages else None,
                "page_count": len(gallery.pages),
                "source_meta": {**gallery.source_meta, "warnings": gallery.warnings},
                "updated_at": datetime.now(UTC),
            }
            for key, gallery in unique.items()
        }
        gids = [gallery.gid for gallery in unique.values() if gallery.gid is not None]
        hashes = [path_hash(gallery.path) for gallery in unique.values()]
        where: list[object] = []
        if gids:
            where.append(Gallery.gid.in_(gids))
        if hashes:
            where.append(Gallery.path_hash.in_(hashes))
        stmt = (
            select(Gallery).where(or_(*where))
            if where
            else select(Gallery).where(false())
        )
        existing = list((await self.session.scalars(stmt)).all())
        existing_by_gid: dict[int, Gallery] = {}
        existing_by_path: dict[str, Gallery] = {}
        for row in existing:
            if row.gid is not None:
                existing_by_gid[row.gid] = row
            if row.path_hash:
                existing_by_path[row.path_hash] = row

        changed: list[tuple[Gallery, GalleryMeta]] = []
        reidentified: list[int] = []
        for key, gallery in unique.items():
            p_hash = path_hash(gallery.path)
            row: Gallery | None = None
            if gallery.gid is not None:
                row = existing_by_gid.get(gallery.gid)
            if row is None and p_hash:
                row = existing_by_path.get(p_hash)

            if row is None:
                row = Gallery(**values_by_key[key])
                if row.storage_tier == "cold":
                    row.cold_at = values_by_key[key]["updated_at"]
                self.session.add(row)
                if row.gid is not None:
                    existing_by_gid[row.gid] = row
                if row.path_hash:
                    existing_by_path[row.path_hash] = row
                changed.append((row, gallery))
            elif (
                row.storage_signature != gallery.storage_signature
                or row.expunged
                or (gallery.gid is not None and row.gid != gallery.gid)
                or row.path_hash != p_hash
            ):
                if None not in (row.gid, gallery.gid) and row.gid != gallery.gid:
                    reidentified.append(row.id)
                for name, value in values_by_key[key].items():
                    if name == "image_quality" and value is None:
                        continue
                    if name in ("gid", "token") and value is None and getattr(row, name) is not None:
                        continue
                    setattr(row, name, value)
                if row.storage_tier == "cold":
                    if row.cold_at is None:
                        row.cold_at = values_by_key[key]["updated_at"]
                else:
                    row.cold_at = None
                if row.gid is not None:
                    existing_by_gid[row.gid] = row
                if row.path_hash:
                    existing_by_path[row.path_hash] = row
                changed.append((row, gallery))
        if reidentified:
            await GalleryUpdatesRepository(self.session).withdraw_confirmations(reidentified)
        if changed:
            await self.session.flush()
        if not changed:
            return
        changed_ids = [row.id for row, _ in changed]

        existing_pages = list(
            (
                await self.session.scalars(
                    select(GalleryPage).where(GalleryPage.gallery_id.in_(changed_ids))
                )
            ).all()
        )
        existing_pages_by_key = {
            (p.gallery_id, p.page_index): p for p in existing_pages
        }

        pages_to_add: list[GalleryPage] = []
        page_ids_to_delete: list[int] = []
        desired_page_keys: set[tuple[int, int]] = set()

        for row, gallery in changed:
            for page in gallery.pages:
                k = (row.id, page.index)
                desired_page_keys.add(k)
                existing_page = existing_pages_by_key.get(k)
                manifest_val = {"size": page.size, "mtime_ns": page.mtime_ns}
                if existing_page is None:
                    pages_to_add.append(
                        GalleryPage(
                            gallery_id=row.id,
                            page_index=page.index,
                            member_name=page.name,
                            media_type=page.media_type,
                            manifest=manifest_val,
                        )
                    )
                else:
                    if existing_page.member_name != page.name:
                        existing_page.member_name = page.name
                    if existing_page.media_type != page.media_type:
                        existing_page.media_type = page.media_type
                    if existing_page.manifest != manifest_val:
                        existing_page.manifest = manifest_val

        for p in existing_pages:
            if (p.gallery_id, p.page_index) not in desired_page_keys:
                page_ids_to_delete.append(p.id)

        if page_ids_to_delete:
            await self.session.execute(
                delete(GalleryPage).where(GalleryPage.id.in_(page_ids_to_delete))
            )
        if pages_to_add:
            self.session.add_all(pages_to_add)

        tag_keys: set[tuple[str, str]] = set()
        for _, gallery in changed:
            tag_keys.update(
                (
                    str(item.get("namespace", "misc")).strip() or "misc",
                    str(item.get("name", "")).strip(),
                )
                for item in gallery.tags
                if str(item.get("name", "")).strip()
            )
        if tag_keys:
            tag_rows = list(
                (
                    await self.session.scalars(
                        select(Tag).where(tuple_(Tag.namespace, Tag.name).in_(tag_keys))
                    )
                ).all()
            )
            tag_map = {(tag.namespace, tag.name): tag for tag in tag_rows}
            missing = [
                Tag(namespace=ns, name=name) for ns, name in tag_keys if (ns, name) not in tag_map
            ]
            if missing:
                await self.session.execute(
                    pg_insert(Tag)
                    .values([{"namespace": tag.namespace, "name": tag.name} for tag in missing])
                    .on_conflict_do_nothing(index_elements=["namespace", "name"])
                )
                tag_rows = list(
                    (
                        await self.session.scalars(
                            select(Tag).where(tuple_(Tag.namespace, Tag.name).in_(tag_keys))
                        )
                    ).all()
                )
                tag_map = {(tag.namespace, tag.name): tag for tag in tag_rows}

            existing_gallery_tags = list(
                (
                    await self.session.scalars(
                        select(GalleryTag).where(GalleryTag.gallery_id.in_(changed_ids))
                    )
                ).all()
            )
            existing_tag_pairs = {(gt.gallery_id, gt.tag_id) for gt in existing_gallery_tags}

            desired_tag_pairs: set[tuple[int, int]] = set()
            for row, gallery in changed:
                for item in gallery.tags:
                    ns = str(item.get("namespace", "misc")).strip() or "misc"
                    name = str(item.get("name", "")).strip()
                    if name and (ns, name) in tag_map:
                        desired_tag_pairs.add((row.id, tag_map[(ns, name)].id))

            tags_to_add = desired_tag_pairs - existing_tag_pairs
            tags_to_remove = existing_tag_pairs - desired_tag_pairs

            if tags_to_remove:
                await self.session.execute(
                    delete(GalleryTag).where(
                        tuple_(GalleryTag.gallery_id, GalleryTag.tag_id).in_(list(tags_to_remove))
                    )
                )
            if tags_to_add:
                self.session.add_all(
                    GalleryTag(gallery_id=gid, tag_id=tid) for gid, tid in tags_to_add
                )
        else:
            await self.session.execute(
                delete(GalleryTag).where(GalleryTag.gallery_id.in_(changed_ids))
            )
        uploader_pairs = [
            (row.id, gallery.uploader)
            for row, gallery in changed
            if gallery.uploader
        ]
        if uploader_pairs:
            await galleries_common._upsert_uploader_tag(self.session, uploader_pairs)
        await self.session.flush()

    async def fetch_existing_rows_raw(
        self, roots: Sequence[str | Path]
    ) -> list[dict[str, Any]]:
        if not roots:
            return []
        normalized = [str(Path(root).resolve()) for root in roots]
        stmt = select(
            Gallery.path_hash,
            Gallery.storage_signature,
            Gallery.storage_path,
            Gallery.gid,
            Gallery.id,
            Gallery.storage_type,
            Gallery.title,
            Gallery.title_jpn,
            Gallery.file_count,
            Gallery.file_size,
            Gallery.posted_at,
            Gallery.local_rating,
        ).where(
            and_(
                Gallery.expunged.is_(False),
                or_(*(Gallery.storage_path.startswith(root) for root in normalized)),
            )
        )
        if hasattr(self.session, "execute"):
            result = await self.session.execute(stmt)
            if hasattr(result, "mappings"):
                return [dict(m) for m in result.mappings().all()]
            return [
                dict(row._mapping) if hasattr(row, "_mapping") else row
                for row in (result.all() if hasattr(result, "all") else [])
            ]
        else:
            result = await self.session.stream(stmt)
            raw = [row async for row in result]
            return [
                dict(row._mapping) if hasattr(row, "_mapping") else row
                for row in raw
            ]

    @staticmethod
    def parse_existing_rows(
        raw_rows: Sequence[Mapping[str, Any] | Any],
        roots: Sequence[str | Path],
        *,
        custom_tag_ids: set[int] | None = None,
        fav_gids: set[int] | None = None,
        local_list_ids: set[int] | None = None,
    ) -> dict[str, ExistingGallery]:
        if not roots or not raw_rows:
            return {}
        normalized = [str(Path(root).resolve()) for root in roots]
        out: dict[str, ExistingGallery] = {}
        for row in raw_rows:
            m = row._mapping if hasattr(row, "_mapping") else row
            path = m["storage_path"]
            if any(Path(path).resolve().is_relative_to(root) for root in normalized):
                gid = m.get("gid")
                gallery_id = m.get("id")
                local_rating = m.get("local_rating")

                gid_int = int(gid) if gid is not None else None
                id_int = int(gallery_id) if gallery_id is not None else None

                if "has_custom_tags" in m and m["has_custom_tags"] is not None:
                    has_custom_tags = bool(m["has_custom_tags"])
                elif custom_tag_ids is not None and id_int is not None:
                    has_custom_tags = id_int in custom_tag_ids
                else:
                    has_custom_tags = False

                if "is_favorited" in m and m["is_favorited"] is not None:
                    is_fav = bool(m["is_favorited"])
                elif fav_gids is not None and gid_int is not None:
                    is_fav = gid_int in fav_gids
                else:
                    is_fav = False

                if "in_local_list" in m and m["in_local_list"] is not None:
                    in_list = bool(m["in_local_list"])
                elif local_list_ids is not None and id_int is not None:
                    in_list = id_int in local_list_ids
                else:
                    in_list = False

                is_starred = bool(
                    (local_rating is not None and local_rating == 5)
                    or is_fav
                    or in_list
                )
                out[m["path_hash"]] = ExistingGallery(
                    path=path,
                    signature=m["storage_signature"],
                    gid=gid,
                    gallery_id=gallery_id,
                    storage_type=m["storage_type"],
                    title=m["title"],
                    title_jpn=m["title_jpn"],
                    file_count=m["file_count"],
                    file_size=m["file_size"],
                    posted_at=m["posted_at"],
                    local_rating=local_rating,
                    is_starred=is_starred,
                    rating=int(local_rating or 0),
                    has_custom_tags=has_custom_tags,
                )
        return out

    async def existing_rows(self, roots: Sequence[str | Path]) -> dict[str, ExistingGallery]:
        if not roots:
            return {}
        raw_rows = await self.fetch_existing_rows_raw(roots)
        custom_tag_ids, fav_gids, local_list_ids = await self.fetch_starred_and_custom_tag_metadata()
        return await run_in_threadpool(
            self.parse_existing_rows,
            raw_rows,
            roots,
            custom_tag_ids=custom_tag_ids,
            fav_gids=fav_gids,
            local_list_ids=local_list_ids,
        )

    async def sync_duplicates(self, records) -> int:
        normalized: list[dict[str, Any]] = []
        for record in records:
            if not isinstance(record, Mapping):
                continue
            gid = record.get("gid")
            if gid is None or isinstance(gid, bool):
                continue
            copies = record.get("copies") or []
            normalized.append(
                {
                    "gid": int(gid),
                    "policy": record.get("policy"),
                    "winner_path": record.get("winner_path"),
                    "copies": [dict(copy) for copy in copies if isinstance(copy, Mapping)],
                    "suggestion": record.get("suggestion"),
                }
            )

        current = [record["gid"] for record in normalized]
        live_rows = list(
            (
                await self.session.scalars(
                    select(Gallery).where(Gallery.gid.in_(current))
                )
            ).all()
        )
        live_by_gid = {row.gid: row for row in live_rows}
        for record in normalized:
            live = live_by_gid.get(record["gid"])
            for copy in record["copies"]:
                copy["is_current"] = live is not None and copy["path"] == live.storage_path
                copy["gallery_id"] = (
                    live.id
                    if live is not None and copy["path"] == live.storage_path
                    else copy.get("gallery_id")
                )

        groups = [
            {
                "group_key": str(record["gid"]),
                "gid": record["gid"],
                "payload": {name: value for name, value in record.items() if name != "gid"},
            }
            for record in normalized
        ]
        saved = await DuplicateGroupRepository(self.session).sync("same_gid", groups)
        return len(saved)

    async def fetch_expunge_candidates(self) -> list[dict[str, Any]]:
        stmt = select(Gallery.id, Gallery.path_hash, Gallery.storage_path).where(
            Gallery.expunged.is_(False), Gallery.trashed.is_(False)
        )
        if hasattr(self.session, "execute"):
            result = await self.session.execute(stmt)
            if hasattr(result, "mappings"):
                return [dict(m) for m in result.mappings().all()]
            return [
                dict(row._mapping) if hasattr(row, "_mapping") else row
                for row in (result.all() if hasattr(result, "all") else [])
            ]
        else:
            result = await self.session.stream(stmt)
            raw = [row async for row in result]
            return [
                dict(row._mapping) if hasattr(row, "_mapping") else row
                for row in raw
            ]

    @staticmethod
    def find_missing_ids(
        candidates: Sequence[Mapping[str, Any] | Any],
        roots: Sequence[str | Path],
        seen: set[str],
    ) -> list[int]:
        if not roots or not candidates:
            return []
        resolved_roots = [Path(root).resolve() for root in roots]
        literal_roots = [*resolved_roots]
        literal_roots.extend(Path(os.path.abspath(str(root))) for root in roots)
        missing_ids: list[int] = []
        for row in candidates:
            m = row._mapping if hasattr(row, "_mapping") else row
            storage_path = m["storage_path"]
            if not storage_path:
                continue
            path = Path(storage_path).resolve()
            in_roots = any(path.is_relative_to(root) for root in resolved_roots)
            if not in_roots:
                literal = Path(os.path.abspath(str(storage_path)))
                in_roots = any(literal.is_relative_to(root) for root in literal_roots)
            if in_roots and m["path_hash"] not in seen:
                missing_ids.append(m["id"])
        return missing_ids

    async def mark_expunged(self, ids: list[int]) -> int:
        if not ids:
            return 0
        for start in range(0, len(ids), 5000):
            await self._mark_expunged(ids[start : start + 5000])
        await self.session.flush()
        return len(ids)

    async def expunge_missing(self, roots: Sequence[str | Path], seen: set[str]) -> int:
        candidates = await self.fetch_expunge_candidates()
        missing_ids = await run_in_threadpool(self.find_missing_ids, candidates, roots, seen)
        if missing_ids:
            await self.mark_expunged(missing_ids)
        return len(missing_ids)

    async def _mark_expunged(self, ids: list[int]) -> None:
        await self.session.execute(
            update(Gallery)
            .where(Gallery.id.in_(ids))
            .values(expunged=True, updated_at=datetime.now(UTC))
        )

    async def restore_galleries(self, ids: list[int]) -> int:
        if not ids:
            return 0
        result = await self.session.execute(
            update(Gallery)
            .where(Gallery.id.in_(ids), Gallery.trashed.is_(True))
            .values(trashed=False, trashed_at=None, updated_at=datetime.now(UTC))
        )
        await self.session.flush()
        return int(result.rowcount or 0)

    async def purge_galleries(self, ids: list[int]) -> int:
        if not ids:
            return 0
        rows = await self.session.scalars(select(Gallery).where(Gallery.id.in_(ids)))
        count = 0
        for row in rows:
            await self.session.delete(row)
            count += 1
        await self.session.flush()
        return count

    async def repair_deleted_misclassified(self, gids: list[int] | None = None) -> int:
        filt = [Gallery.category == "deleted", Gallery.expunged.is_(False), Gallery.gid.is_not(None)]
        if gids:
            filt.append(Gallery.gid.in_(list(dict.fromkeys(gids))))
        result = await self.session.execute(select(Gallery).where(and_(*filt)))
        rows = list(result.scalars().all())
        if not rows:
            return 0
        gid_list = [int(r.gid) for r in rows if r.gid is not None]
        meta_map = await self.metadata_map(gid_list)
        repaired = 0
        for row in rows:
            gid = int(row.gid) if row.gid is not None else None
            meta = meta_map.get(gid) if gid is not None else None
            if meta is not None and meta.get("expunged"):
                continue
            new_cat = None
            if meta and meta.get("category") and meta.get("category") != "deleted":
                new_cat = meta["category"]
            elif meta is None:
                new_cat = "other"
            else:
                new_cat = "other"
            row.category = new_cat
            row.tags_synced_at = None
            row.category_refreshed_at = None
            repaired += 1
        await self.session.flush()
        return repaired

    async def delete_ids(self, ids: list[int]) -> int:
        if not ids:
            return 0
        rows = await self.session.scalars(select(Gallery).where(Gallery.id.in_(ids)))
        models = list(rows)
        for model in models:
            await self.session.delete(model)
        await self.session.flush()
        return len(models)

    async def trash_galleries(self, ids: Sequence[int]) -> int:
        valid_ids = [i for i in ids if i is not None]
        if not valid_ids:
            return 0
        now = datetime.now(UTC)
        count = 0
        for chunk in _chunked(valid_ids):
            result = await self.session.execute(
                update(Gallery)
                .where(Gallery.id.in_(chunk), Gallery.trashed.is_(False))
                .values(trashed=True, trashed_at=now, updated_at=now)
            )
            count += int(result.rowcount or 0)
        await self.session.flush()
        return count
