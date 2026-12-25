from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import inspect as sa_inspect
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..app.state import app_state
from ..db.models import Gallery, GalleryMetadata
from ..db.repositories.galleries import GalleryRepository
from ..db.session import release_session, safe_transaction
from ..logging import log_extra
from .eh_client import (
    EhBannedError,
    EhChallengeError,
    EhClient,
    EhClientError,
    EhQuotaExceededError,
    GalleryGoneError,
)

if TYPE_CHECKING:
    from ..scanners.base import GalleryMeta

logger = logging.getLogger(__name__)

EXHENTAI_API_CHUNK_SIZE = 25


def _explicit_transaction_context(session: Any) -> bool:
    sync_session = getattr(session, "sync_session", session)
    return getattr(sync_session, "_trans_context_manager", None) is not None


def _live_instance_count(session: Any) -> int:
    identity_map = getattr(session, "identity_map", None)
    if identity_map is None:
        return 0
    try:
        return sum(1 for obj in identity_map.values() if not sa_inspect(obj).expired)
    except Exception:  # noqa: BLE001
        try:
            return len(identity_map)
        except TypeError:
            return 0


def is_metadata_complete(meta: dict[str, Any] | None) -> bool:
    if not meta:
        return False
    if meta.get("expunged"):
        return True
    return bool(
        meta.get("category")
        and meta.get("uploader")
        and meta.get("posted_at") is not None
    )


async def refresh_gdata(
    session: AsyncSession,
    pairs: Sequence[tuple[int, str]],
    client: EhClient | None = None,
    *,
    force: bool = False,
    batch_size: int = EXHENTAI_API_CHUNK_SIZE,
    blocked: list[Exception] | None = None,
) -> dict[int, dict[str, Any]]:
    if not pairs:
        return {}

    caller_instances = _live_instance_count(session)
    repo = GalleryRepository(session)
    gids = [int(gid) for gid, _ in pairs]
    cached = await repo.metadata_map(gids)

    if force:
        missing = [(int(gid), str(token)) for gid, token in pairs if token]
    else:
        missing = [
            (int(gid), str(token))
            for gid, token in pairs
            if token and (int(gid) not in cached or not is_metadata_complete(cached[int(gid)]))
        ]

    if not missing:
        return cached

    active_client = client or app_state.eh_client
    if active_client is None or not hasattr(active_client, "fetch_gmetadata"):
        return cached

    can_release = not _explicit_transaction_context(session) and caller_instances == 0
    if can_release:
        await release_session(session)

    fetched: dict[int, dict[str, Any]] = {}
    for start in range(0, len(missing), batch_size):
        chunk = missing[start : start + batch_size]
        try:
            chunk_meta = await active_client.fetch_gmetadata(chunk)
            fetched.update(chunk_meta)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "gdata batch failed during metadata resolution",
                extra=log_extra(error=type(exc).__name__, count=len(chunk)),
            )
            if blocked is not None and isinstance(exc, (EhBannedError, EhQuotaExceededError)):
                blocked.append(exc)
            if isinstance(exc, EhQuotaExceededError):
                break

    if fetched:
        entries = [{"gid": gid, **meta} for gid, meta in fetched.items()]
        if not can_release:
            await repo.upsert_metadata(entries)
            refreshed = await repo.metadata_map(list(fetched.keys()))
        else:
            async with safe_transaction(session):
                await repo.upsert_metadata(entries)
                refreshed = await repo.metadata_map(list(fetched.keys()))
        cached.update(refreshed)

    return cached


async def _confirm_expunged_via_gdata(
    client: Any,
    gid: int,
    token: str,
) -> bool:
    fetch_gmeta = getattr(client, "fetch_gmetadata", None)
    if fetch_gmeta is None or not token:
        return False
    try:
        result = await fetch_gmeta([(int(gid), str(token))])
    except (EhBannedError, EhQuotaExceededError):
        raise
    except Exception:  # noqa: BLE001
        return False
    entry = result.get(int(gid)) if isinstance(result, dict) else None
    return bool(entry and entry.get("expunged"))


async def enrich_html_newer(
    session: AsyncSession,
    gid: int,
    token: str,
    client: EhClient | None = None,
) -> tuple[int, str] | None:
    active_client = client or app_state.eh_client
    if active_client is None:
        return None

    fetch_meta = getattr(active_client, "fetch_gallery_metadata", None)
    if fetch_meta is None:
        fetch_meta = getattr(active_client, "fetch_gallery", None)
    if fetch_meta is None:
        return None

    try:
        data = await fetch_meta(gid, token)
        replaced = getattr(data, "replaced_by", None)
        newer_gid = int(replaced[0]) if replaced else None
        is_replaced = replaced is not None

        now = datetime.now(UTC)
        stmt = (
            pg_insert(GalleryMetadata)
            .values(
                gid=int(gid),
                token=str(token),
                newer_gid=newer_gid,
                is_replaced=is_replaced,
                updated_at=now,
            )
            .on_conflict_do_update(
                index_elements=["gid"],
                set_={
                    "newer_gid": newer_gid,
                    "is_replaced": is_replaced,
                },
            )
        )
        async with safe_transaction(session):
            await session.execute(stmt)
        return replaced
    except GalleryGoneError:
        if await _confirm_expunged_via_gdata(active_client, int(gid), str(token)):
            now = datetime.now(UTC)
            stmt = (
                pg_insert(GalleryMetadata)
                .values(
                    gid=int(gid),
                    token=str(token),
                    expunged=True,
                    newer_gid=None,
                    is_replaced=False,
                    updated_at=now,
                )
                .on_conflict_do_update(
                    index_elements=["gid"],
                    set_={
                        "expunged": True,
                        "newer_gid": None,
                        "is_replaced": False,
                    },
                )
            )
            async with safe_transaction(session):
                await session.execute(stmt)
        raise
    except (EhChallengeError, EhClientError) as exc:
        logger.warning(
            "enrich_html_newer failed",
            extra=log_extra(gid=gid, error=type(exc).__name__),
        )
        raise


async def apply_cached_metadata(
    session: AsyncSession,
    galleries: Sequence[Gallery] | None = None,
    *,
    favcat: int | None = None,
    limit: int = 200,
) -> int:
    repo = GalleryRepository(session)
    return await repo.apply_cached_metadata(galleries, favcat=favcat, limit=limit)


def apply_cached_metadata_to_meta(
    gallery: GalleryMeta | Any,
    meta: dict[str, Any],
) -> None:
    tags = getattr(gallery, "tags", None)
    if not tags and meta.get("tags"):
        gallery.tags = [
            {"namespace": str(t.get("namespace") or "misc"), "name": str(t.get("name") or "")}
            for t in meta["tags"]
            if str(t.get("name") or "").strip()
        ]
    if hasattr(gallery, "category"):
        gallery.category = getattr(gallery, "category", None) or meta.get("category")
    if hasattr(gallery, "title_jpn"):
        gallery.title_jpn = getattr(gallery, "title_jpn", None) or meta.get("title_jpn")
    if hasattr(gallery, "rating") and meta.get("rating") is not None and getattr(gallery, "rating", None) is None:
        gallery.rating = meta["rating"]
    if hasattr(gallery, "posted_at"):
        gallery.posted_at = getattr(gallery, "posted_at", None) or meta.get("posted_at")
    if hasattr(gallery, "uploader"):
        gallery.uploader = getattr(gallery, "uploader", None) or meta.get("uploader")
    if hasattr(gallery, "file_count"):
        gallery.file_count = getattr(gallery, "file_count", None) or meta.get("file_count")
    if hasattr(gallery, "source_meta") and meta.get("parent_gid") is not None:
        source_meta = dict(getattr(gallery, "source_meta", None) or {})
        source_meta["parent_gid"] = meta["parent_gid"]
        gallery.source_meta = source_meta
