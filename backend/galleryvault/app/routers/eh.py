from __future__ import annotations

import re
import time
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from ...services.eh_client import (
    EhClientError,
    EhSearchResult,
    SearchGallery,
    check_page_range,
    normalize_jump,
    normalize_seek,
)
from ...services.tag_translation import translated_tag
from ..core.eh_client_manager import EhClientManager
from ..core.uow import UnitOfWork
from ..dependencies import (
    db_error,
    get_eh_client_manager,
    get_session,
    get_unit_of_work,
    resolve_session,
)
from ..exceptions import EhClientUnavailableError
from ..state import app_state

router = APIRouter()

_EH_CAT_BITS: dict[str, int] = {
    "doujinshi": 1,
    "manga": 2,
    "artistcg": 4,
    "gamecg": 8,
    "western": 16,
    "non-h": 32,
    "image_set": 64,
    "cosplay": 128,
    "asianporn": 256,
    "misc": 512,
}
_EH_CAT_ALL = 1023
_NEXT_CURSOR_RE = re.compile(r"^\d+(-\d+)?$")
_TOPLIST_CURSOR_RE = re.compile(r"^\d+$")
_SEARCH_TTL_OK = 90.0
_SEARCH_TTL_ERR = 15.0
_SEARCH_CACHE_MAX = 64


def parse_category_param(category: str | None) -> int | None:
    if category is None:
        return None
    raw = str(category).strip()
    if not raw:
        return None
    if raw.isdigit():
        value = int(raw)
        if 0 <= value <= _EH_CAT_ALL:
            return value
        raise HTTPException(status_code=422, detail="category out of range")
    enabled = 0
    for part in raw.split(","):
        name = part.strip().casefold().replace(" ", "_")
        if name in {"imageset", "image-set"}:
            name = "image_set"
        if name in {"asian_porn", "asian-porn"}:
            name = "asianporn"
        if name == "nonh":
            name = "non-h"
        bit = _EH_CAT_BITS.get(name)
        if bit is None:
            raise HTTPException(status_code=422, detail="unknown category")
        enabled |= bit
    if enabled in (0, _EH_CAT_ALL):
        return 0
    return _EH_CAT_ALL ^ enabled


def _search_cache_key(
    q: str,
    f_cats: int | None,
    min_rating: float | None,
    next_cursor: str | None,
    list_type: str = "search",
    tl: int | None = None,
    prev_cursor: str | None = None,
    jump: str | None = None,
    seek: str | None = None,
    min_pages: int | None = None,
    max_pages: int | None = None,
) -> tuple[str, ...]:
    rating = "" if min_rating is None else str(min_rating)
    cats = "" if f_cats is None else str(f_cats)
    tl_key = "" if list_type != "toplist" or tl is None else str(tl)
    return (
        q or "",
        cats,
        rating,
        next_cursor or "",
        list_type or "search",
        tl_key,
        prev_cursor or "",
        jump or "",
        seek or "",
        "" if min_pages is None else str(min_pages),
        "" if max_pages is None else str(max_pages),
    )


def _search_cache_get(key: tuple[str, ...]) -> dict[str, Any] | None:
    cache = app_state.extra.get("eh_search_cache")
    if not isinstance(cache, dict):
        return None
    hit = cache.get(key)
    if not hit:
        return None
    expires, payload = hit
    if float(expires) < time.monotonic():
        cache.pop(key, None)
        return None
    return payload


def _search_cache_set(key: tuple[str, ...], payload: dict[str, Any], ttl: float) -> None:
    cache = app_state.extra.get("eh_search_cache")
    if not isinstance(cache, dict):
        cache = {}
        app_state.extra["eh_search_cache"] = cache
    now = time.monotonic()
    if len(cache) >= _SEARCH_CACHE_MAX:
        expired = [k for k, (exp, _) in cache.items() if float(exp) < now]
        for old in expired:
            cache.pop(old, None)
        while len(cache) >= _SEARCH_CACHE_MAX:
            oldest = min(cache, key=lambda k: cache[k][0])
            cache.pop(oldest, None)
    cache[key] = (now + ttl, payload)


def _gallery_payload(item: SearchGallery) -> dict[str, Any]:
    return {
        "gid": item.gid,
        "token": item.token,
        "title": item.title,
        "url": item.url,
        "thumb": item.thumb,
        "category": item.category,
        "pages": item.pages,
        "rating": item.rating,
        "tags": [
            {
                "namespace": tag["namespace"],
                "name": tag["name"],
                "display": translated_tag(tag["namespace"], tag["name"])[1],
            }
            for tag in item.tags
        ],
        "posted": item.posted,
        "posted_text": item.posted_text,
        "uploader": item.uploader,
    }


async def attach_search_badges(
    session: Any, items: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    gids = [int(it["gid"]) for it in items if it.get("gid") is not None]
    if not gids:
        return items
    from .eh_online import local_gallery_status

    status = await local_gallery_status(session, gids)
    for it in items:
        info = status.get(int(it["gid"]), {})
        it["in_library"] = bool(info.get("in_library"))
        it["gallery_id"] = info.get("gallery_id")
        it["favorited"] = bool(info.get("favorited"))
        it["favcat"] = info.get("favcat")
        it["downloaded"] = it["in_library"]
        download = info.get("download") or {}
        it["download_status"] = download.get("status")
    return items


def _result_items(result: EhSearchResult) -> list[dict[str, Any]]:
    return [_gallery_payload(item) for item in result.items]


_EH_LISTS = frozenset({"search", "popular", "watched", "toplist"})
_EH_TOPLIST_TL = frozenset({11, 12, 13, 15})


def _resolve_client_manager(manager: Any) -> EhClientManager:
    if isinstance(manager, EhClientManager):
        return manager
    return get_eh_client_manager()


@router.get("/api/eh/search")
async def eh_search(
    q: str = "",
    category: str | None = None,
    min_rating: float | None = Query(default=None, ge=0, le=5),
    next_cursor: str | None = Query(default=None, alias="next"),
    prev_cursor: Annotated[str | None, Query(alias="prev")] = None,
    jump: str | None = None,
    seek: str | None = None,
    list_type: Annotated[str, Query(alias="list")] = "search",
    tl: int | None = None,
    min_pages: Annotated[int | None, Query(ge=1)] = None,
    max_pages: Annotated[int | None, Query(ge=1)] = None,
    session: AsyncSession = Depends(get_session),  # noqa: B008
    uow: UnitOfWork = Depends(get_unit_of_work),  # noqa: B008
    client_mgr: EhClientManager = Depends(get_eh_client_manager),  # noqa: B008
) -> dict[str, Any]:
    kind = (list_type or "search").strip().lower()
    if kind not in _EH_LISTS:
        raise HTTPException(status_code=422, detail="invalid list")
    if kind == "toplist":
        tl = 15 if tl is None else int(tl)
        if tl not in _EH_TOPLIST_TL:
            raise HTTPException(status_code=422, detail="invalid toplist tl")
    else:
        tl = None
    if next_cursor:
        next_cursor = str(next_cursor).strip()
        if kind == "toplist":
            if not _TOPLIST_CURSOR_RE.fullmatch(next_cursor) or not (
                0 <= int(next_cursor) < 200
            ):
                raise HTTPException(status_code=422, detail="invalid next cursor")
        else:
            if not _NEXT_CURSOR_RE.fullmatch(next_cursor):
                raise HTTPException(status_code=422, detail="invalid next cursor")
    else:
        next_cursor = None
    if prev_cursor:
        prev_cursor = str(prev_cursor).strip()
        if kind == "toplist":
            if not _TOPLIST_CURSOR_RE.fullmatch(prev_cursor) or not (
                0 <= int(prev_cursor) < 200
            ):
                raise HTTPException(status_code=422, detail="invalid prev cursor")
        else:
            if not _NEXT_CURSOR_RE.fullmatch(prev_cursor):
                raise HTTPException(status_code=422, detail="invalid prev cursor")
    else:
        prev_cursor = None
    if next_cursor and prev_cursor:
        raise HTTPException(status_code=422, detail="next and prev are mutually exclusive")
    try:
        jump = normalize_jump(jump)
        seek = normalize_seek(seek)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if jump and seek:
        raise HTTPException(status_code=422, detail="jump and seek are mutually exclusive")
    if jump or seek:
        if kind == "toplist":
            raise HTTPException(
                status_code=422, detail="toplist uses page cursors, not date jump"
            )
        if not (next_cursor or prev_cursor):
            raise HTTPException(status_code=422, detail="date jump requires a cursor")
    try:
        check_page_range(kind, min_pages, max_pages)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    f_cats = parse_category_param(category)
    key = _search_cache_key(
        q.strip() if q else "",
        f_cats,
        min_rating,
        next_cursor,
        kind,
        tl,
        prev_cursor,
        jump,
        seek,
        min_pages,
        max_pages,
    )
    payload = _search_cache_get(key)
    if payload is None:
        mgr = _resolve_client_manager(client_mgr)
        try:
            async with mgr.client_context() as client:
                result = await client.search_galleries(
                    q=q,
                    f_cats=f_cats,
                    min_rating=min_rating,
                    next_cursor=next_cursor,
                    prev_cursor=prev_cursor,
                    list_type=kind,
                    tl=tl,
                    jump=jump,
                    seek=seek,
                    min_pages=min_pages,
                    max_pages=max_pages,
                )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except (EhClientError, EhClientUnavailableError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        payload = {
            "state": result.state,
            "items": _result_items(result),
            "next": result.next_cursor,
            "prev": result.prev_cursor,
        }
        ttl = _SEARCH_TTL_OK if result.state in {"ok", "empty"} else _SEARCH_TTL_ERR
        _search_cache_set(key, payload, ttl)

    items = [dict(it) for it in payload.get("items") or []]
    state = str(payload.get("state") or "ok")
    if items and state == "ok":
        actual_session = await resolve_session(session, fallback_dep=get_session)
        try:
            items = await attach_search_badges(actual_session, items)
        except SQLAlchemyError as exc:
            raise db_error(exc) from exc
    else:
        for it in items:
            it.setdefault("in_library", False)
            it.setdefault("gallery_id", None)
            it.setdefault("favorited", False)
            it.setdefault("favcat", None)
            it.setdefault("downloaded", False)
    return {
        "state": state,
        "items": items,
        "next": payload.get("next"),
        "prev": payload.get("prev"),
        "q": q or "",
        "category": category,
        "min_rating": min_rating,
        "list": kind,
        "tl": tl,
        "jump": jump,
        "seek": seek,
    }
