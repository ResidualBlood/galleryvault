from __future__ import annotations

import logging
import re
from typing import Any

import httpx

from ...logging import log_extra
from ..eh_parsers import (
    _NEXT_CURSOR_RE,
    _TOPLIST_CURSOR_RE,
    EhBannedError,
    EhClientError,
    EhSearchResult,
    _toplist_next_cursor,
    classify_search_body,
    normalize_jump,
    normalize_seek,
    parse_search_page,
    parse_search_prev_cursor,
)

logger = logging.getLogger("galleryvault.services.eh_client")

def _search_response_urls(response: httpx.Response) -> list[str]:
    urls = [str(response.url)]
    urls.extend(str(hist.url) for hist in (response.history or []))
    loc = response.headers.get("location")
    if loc:
        urls.append(str(loc))
    return urls

def classify_search_response(response: httpx.Response) -> str:
    status = response.status_code
    if status in (429, 509):
        return "rate_limited"
    if any("remoteapi.php" in url.lower() for url in _search_response_urls(response)):
        return "challenge"
    if status in (401, 403):
        return "not_logged_in"
    if "login" in str(response.url).lower():
        return "not_logged_in"
    return "ok"

def check_page_range(kind: str, min_pages: int | None, max_pages: int | None) -> None:
    if min_pages is None and max_pages is None:
        return
    if kind not in {"search", "watched"}:
        raise ValueError("page range is only supported for search and watched")
    if min_pages is not None and not 1 <= min_pages <= 1000:
        raise ValueError("min_pages must be between 1 and 1000")
    if max_pages is not None and max_pages < 10:
        raise ValueError("max_pages must be at least 10")
    if (
        min_pages is not None
        and max_pages is not None
        and (max_pages - min_pages < 20 or min_pages * 5 > max_pages * 4)
    ):
        raise ValueError("page range is too narrow")


async def search_galleries(
    client,
    *,
    q: str = "",
    f_cats: int | None = None,
    min_rating: float | None = None,
    next_cursor: str | None = None,
    prev_cursor: str | None = None,
    list_type: str = "search",
    tl: int | None = None,
    jump: str | None = None,
    seek: str | None = None,
    min_pages: int | None = None,
    max_pages: int | None = None,
) -> EhSearchResult:
    kind = (list_type or "search").strip().lower()
    if kind not in {"search", "popular", "watched", "toplist"}:
        raise ValueError("invalid list")
    if next_cursor and prev_cursor:
        raise ValueError("next and prev are mutually exclusive")
    jump_value = normalize_jump(jump)
    seek_value = normalize_seek(seek)
    if jump_value and seek_value:
        raise ValueError("jump and seek are mutually exclusive")
    if jump_value or seek_value:
        if kind == "toplist":
            raise ValueError("toplist uses page cursors, not date jump")
        if not (next_cursor or prev_cursor):
            raise ValueError("date jump requires a cursor")
    check_page_range(kind, min_pages, max_pages)
    params: dict[str, object] = {}
    path = "/"
    if kind == "popular":
        path = "/popular"
    elif kind == "watched":
        path = "/watched"
    elif kind == "toplist":
        path = "https://e-hentai.org/toplist.php"
        tl_value = 15 if tl is None else int(tl)
        if tl_value not in {11, 12, 13, 15}:
            raise ValueError("invalid toplist tl")
        params["tl"] = tl_value
    if kind in {"search", "watched"} and q and str(q).strip():
        params["f_search"] = str(q).strip()
    if kind == "search" and f_cats is not None:
        params["f_cats"] = int(f_cats)
    cur_p = 0
    if next_cursor:
        if kind == "toplist":
            if not _TOPLIST_CURSOR_RE.fullmatch(str(next_cursor)) or not (
                0 <= int(next_cursor) < 200
            ):
                raise ValueError("invalid next cursor")
            cur_p = int(next_cursor)
            if cur_p > 0:
                params["p"] = cur_p
        else:
            if not _NEXT_CURSOR_RE.fullmatch(str(next_cursor)):
                raise ValueError("invalid next cursor")
            params["next"] = str(next_cursor)
    elif prev_cursor:
        if kind == "toplist":
            if not _TOPLIST_CURSOR_RE.fullmatch(str(prev_cursor)) or not (
                0 <= int(prev_cursor) < 200
            ):
                raise ValueError("invalid prev cursor")
            cur_p = int(prev_cursor)
            if cur_p > 0:
                params["p"] = cur_p
        else:
            if not _NEXT_CURSOR_RE.fullmatch(str(prev_cursor)):
                raise ValueError("invalid prev cursor")
            params["prev"] = str(prev_cursor)
    if jump_value:
        params["jump"] = jump_value
    if seek_value:
        params["seek"] = seek_value
    if kind in {"search", "watched"} and min_rating is not None:
        srdd = max(2, min(5, int(min_rating)))
        params["advsearch"] = 1
        params["f_sr"] = "on"
        params["f_srdd"] = srdd
    if min_pages is not None or max_pages is not None:
        params["advsearch"] = 1
        params["f_sp"] = "on"
        if min_pages is not None:
            params["f_spf"] = min_pages
        if max_pages is not None:
            params["f_spt"] = max_pages
    req_kwargs: dict[str, Any] = {"params": params}
    if kind == "toplist":
        raw_cookies = getattr(client.settings, "exhentai_cookies", None)
        cookies: dict[str, str] = {}
        if isinstance(raw_cookies, dict):
            cookies = {str(k): str(v) for k, v in raw_cookies.items()}
        elif isinstance(raw_cookies, str) and raw_cookies.strip():
            try:
                import json as _json

                parsed = _json.loads(raw_cookies)
                if isinstance(parsed, dict):
                    cookies = {str(k): str(v) for k, v in parsed.items()}
            except Exception:  # noqa: BLE001, S110
                pass
        if cookies:
            cookies["nw"] = "1"
            cookie_str = "; ".join(f"{k}={v}" for k, v in cookies.items())
            req_kwargs["headers"] = {"Cookie": cookie_str}
    try:
        response = await client._request("GET", path, **req_kwargs)
    except EhBannedError:
        return EhSearchResult(items=[], next_cursor=None, state="ip_banned")
    except httpx.RequestError as exc:
        logger.warning("ExHentai search failed", extra=log_extra(error=type(exc).__name__))
        raise EhClientError("ExHentai request failed") from exc
    state = classify_search_response(response)
    if state != "ok":
        return EhSearchResult(items=[], next_cursor=None, state=state)
    if response.status_code >= 400:
        raise EhClientError(f"ExHentai returned HTTP {response.status_code}")
    try:
        await response.aread()
    except httpx.RequestError as exc:
        raise EhClientError("ExHentai request failed") from exc
    body = response.text
    state = classify_search_body(body)
    if state != "ok":
        return EhSearchResult(items=[], next_cursor=None, state=state)
    items, nxt = parse_search_page(
        body, "https://e-hentai.org" if kind == "toplist" else str(client.settings.exhentai_base_url)
    )
    if kind == "toplist":
        nxt = _toplist_next_cursor(body, cur_p)
        prv = str(cur_p - 1) if cur_p > 0 else None
    else:
        prv = parse_search_prev_cursor(body)
    if items:
        return EhSearchResult(
            items=items, next_cursor=nxt, state="ok", prev_cursor=prv
        )
    if next_cursor or prev_cursor:
        return EhSearchResult(
            items=[], next_cursor=None, state="ok", prev_cursor=prv
        )
    if re.search(r"No hits found", body, re.IGNORECASE):
        return EhSearchResult(items=[], next_cursor=None, state="empty")
    if 'name="f_search"' in body or "itg" in body.lower():
        return EhSearchResult(items=[], next_cursor=None, state="empty")
    return EhSearchResult(items=[], next_cursor=None, state="challenge")
