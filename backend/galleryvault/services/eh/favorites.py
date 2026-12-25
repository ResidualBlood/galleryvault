from __future__ import annotations

import html
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import parse_qs, urljoin, urlparse

import httpx

from ...logging import log_extra
from ..eh_parsers import (
    EhAuthRequiredError,
    EhBannedError,
    EhChallengeError,
    EhClientError,
    EhQuotaExceededError,
    FavoriteData,
    FavoriteItems,
    _favorites_next_url,
    _favorites_page_favcats,
    _is_auth_failure_page,
    _is_favorites_auth_failure_page,
    _is_ip_banned_page,
    _parse_favorite_categories,
    _parse_favorite_counts,
    _search_item_window,
    _text,
    parse_favorite_note,
    parse_gallery_url,
)
from .session import EXHENTAI_API_CHUNK_SIZE

logger = logging.getLogger("galleryvault.services.eh_client")

def _validate_favorites_write_response(
    response: httpx.Response, *, target_favcat: int | None = None
) -> None:
    if response.status_code in (401, 403) or "login" in str(response.url).lower():
        raise EhAuthRequiredError("ExHentai authentication is required or expired")
    body = response.text or ""
    if _is_ip_banned_page(body):
        raise EhBannedError("ExHentai IP address is banned")
    if _is_favorites_auth_failure_page(body):
        raise EhAuthRequiredError("ExHentai authentication is required or expired")
    if not body.strip():
        raise EhClientError("ExHentai favorites response was empty")
    favcats = _favorites_page_favcats(body)
    if not favcats:
        raise EhClientError("ExHentai favorites response was not the favorites page")
    if target_favcat is not None and int(target_favcat) not in favcats:
        raise EhClientError(
            f"ExHentai favorites move to folder {int(target_favcat)} was not confirmed"
        )


_TRANSPORT_CIRCUIT_BREAKER_LIMIT = 3
_HTTP_5XX_RE = re.compile(r"\bhttp\s+5\d\d\b")


def _is_transport_favorites_error(exc: Exception) -> bool:
    if isinstance(exc, (httpx.RequestError, TimeoutError, OSError)):
        return True
    return isinstance(exc.__cause__, (httpx.RequestError, TimeoutError, OSError))


def _is_fatal_favorites_error(exc: Exception) -> bool:
    if isinstance(
        exc, (EhAuthRequiredError, EhBannedError, EhQuotaExceededError, EhChallengeError)
    ):
        return True
    if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code >= 500:
        return True
    if isinstance(exc, EhClientError):
        msg = str(exc).lower()
        if _HTTP_5XX_RE.search(msg):
            return True
        return any(
            marker in msg
            for marker in (
                "authentication",
                "expired",
                "banned",
                "rate limited",
                "challenging",
                "was empty",
                "not the favorites page",
                "left the favorites page",
                "was not confirmed",
                "disallowed redirect host",
            )
        )
    return False


async def _mutate_favorites_batched(
    gids: list[int],
    post_batch: Callable[[list[int]], Awaitable[None]],
    *,
    action: str,
    extra_ctx: dict[str, Any] | None = None,
) -> list[int]:
    chunks = [
        gids[i : i + EXHENTAI_API_CHUNK_SIZE]
        for i in range(0, len(gids), EXHENTAI_API_CHUNK_SIZE)
    ]
    failed: list[int] = []
    succeeded_any = False
    consecutive_transport_failures = 0
    ctx = dict(extra_ctx or {})

    for chunk_idx, chunk in enumerate(chunks):
        try:
            await post_batch(chunk)
            succeeded_any = True
            consecutive_transport_failures = 0
            continue
        except Exception as exc:
            if _is_fatal_favorites_error(exc):
                if not succeeded_any:
                    raise
                remaining = [g for rest in chunks[chunk_idx:] for g in rest]
                logger.warning(
                    f"batch favorites {action} stopped on fatal error after partial success",
                    extra=log_extra(remaining=len(remaining), error=str(exc), **ctx),
                )
                failed.extend(remaining)
                break
            if len(chunk) == 1:
                if (
                    isinstance(exc, EhClientError)
                    and not succeeded_any
                    and chunk_idx == len(chunks) - 1
                ):
                    raise
                logger.warning(
                    f"per-gid favorites {action} failed on cloud",
                    extra=log_extra(gid=chunk[0], error=str(exc), **ctx),
                )
                failed.append(chunk[0])
                if _is_transport_favorites_error(exc):
                    consecutive_transport_failures += 1
                    if consecutive_transport_failures >= _TRANSPORT_CIRCUIT_BREAKER_LIMIT:
                        remaining = [g for rest in chunks[chunk_idx + 1 :] for g in rest]
                        logger.warning(
                            f"per-gid favorites {action} tripped transport circuit breaker",
                            extra=log_extra(
                                gid=chunk[0],
                                remaining=len(remaining),
                                error=str(exc),
                                **ctx,
                            ),
                        )
                        failed.extend(remaining)
                        break
                else:
                    consecutive_transport_failures = 0
                continue
            if _is_transport_favorites_error(exc) and consecutive_transport_failures > 0:
                consecutive_transport_failures += 1
                if consecutive_transport_failures >= _TRANSPORT_CIRCUIT_BREAKER_LIMIT:
                    remaining = [g for rest in chunks[chunk_idx:] for g in rest]
                    logger.warning(
                        f"batch favorites {action} tripped transport circuit breaker",
                        extra=log_extra(remaining=len(remaining), error=str(exc), **ctx),
                    )
                    failed.extend(remaining)
                    break
            elif not _is_transport_favorites_error(exc):
                consecutive_transport_failures = 0
            logger.info(
                f"batch favorites {action} failed; retrying per gid",
                extra=log_extra(chunk_size=len(chunk), error=str(exc), **ctx),
            )
            abort_batch = False
            for idx, gid in enumerate(chunk):
                try:
                    await post_batch([gid])
                    succeeded_any = True
                    consecutive_transport_failures = 0
                except Exception as single_exc:
                    if _is_fatal_favorites_error(single_exc):
                        if not succeeded_any:
                            raise
                        remaining = list(chunk[idx:]) + [
                            g for rest in chunks[chunk_idx + 1 :] for g in rest
                        ]
                        logger.warning(
                            f"per-gid favorites {action} stopped on fatal error after partial success",
                            extra=log_extra(
                                gid=gid,
                                remaining=len(remaining),
                                error=str(single_exc),
                                **ctx,
                            ),
                        )
                        failed.extend(remaining)
                        abort_batch = True
                        break
                    logger.warning(
                        f"per-gid favorites {action} failed on cloud",
                        extra=log_extra(gid=gid, error=str(single_exc), **ctx),
                    )
                    failed.append(gid)
                    if _is_transport_favorites_error(single_exc):
                        consecutive_transport_failures += 1
                        if consecutive_transport_failures >= _TRANSPORT_CIRCUIT_BREAKER_LIMIT:
                            remaining = list(chunk[idx + 1 :]) + [
                                g for rest in chunks[chunk_idx + 1 :] for g in rest
                            ]
                            logger.warning(
                                f"per-gid favorites {action} tripped transport circuit breaker",
                                extra=log_extra(
                                    gid=gid,
                                    remaining=len(remaining),
                                    error=str(single_exc),
                                    **ctx,
                                ),
                            )
                            failed.extend(remaining)
                            abort_batch = True
                            break
                    else:
                        consecutive_transport_failures = 0
            if abort_batch:
                break
            if not succeeded_any:
                remaining = [g for rest in chunks[chunk_idx + 1 :] for g in rest]
                if remaining:
                    logger.warning(
                        f"batch favorites {action} stopped after degraded chunk had zero successes",
                        extra=log_extra(remaining=len(remaining), **ctx),
                    )
                    failed.extend(remaining)
                break
    return failed

async def fetch_favorites(
    client,
    favcat: int,
    progress: Callable[[int], object] | None = None,
    *,
    max_pages: int | None = None,
) -> FavoriteItems:
    result = FavoriteItems()
    seen: set[int] = set()
    header_counts: dict[int, int] | None = None
    url = "/favorites.php"
    params: dict[str, object] = {"favcat": int(favcat)}
    pages = 0
    while True:
        response = await client._get(url, params=params)
        final_path = urlparse(str(response.url)).path.rstrip("/")
        if final_path != "/favorites.php":
            raise EhClientError(
                f"ExHentai favorites request left the favorites page ({final_path or '/'})"
            )
        if _is_favorites_auth_failure_page(response.text):
            raise EhClientError("ExHentai authentication is required or expired")
        if header_counts is None:
            header_counts = _parse_favorite_counts(response.text)
        thumbs: dict[int, str] = {}
        for tm in re.finditer(
            r'<a[^>]+href=["\']([^"\']*(?:/g/|/gallery/)[^"\']*)["\'][^>]*>'
            r'\s*<img[^>]+src=["\']([^"\']+)["\']',
            response.text,
            re.IGNORECASE | re.DOTALL,
        ):
            try:
                tgid, _ = parse_gallery_url(tm.group(1), client.settings.exhentai_base_url)
            except ValueError:
                continue
            thumbs[tgid] = html.unescape(tm.group(2))
        items: list[FavoriteData] = []
        for href, label in re.findall(
            r'<a[^>]+href=["\']([^"\']*(?:/g/|/gallery/)[^"\']*)["\'][^>]*>(?![^<]*<img)(.*?)</a>',
            response.text,
            re.IGNORECASE | re.DOTALL,
        ):
            try:
                gid, token = parse_gallery_url(href, client.settings.exhentai_base_url)
            except ValueError:
                continue
            if gid in seen:
                continue
            seen.add(gid)
            glink = re.search(
                r'<div[^>]*class=["\']glink["\'][^>]*>(.*?)</div>',
                label,
                re.IGNORECASE | re.DOTALL,
            )
            title = _text(glink.group(1)) if glink else _text(label)
            snippet = _search_item_window(response.text, gid, token)
            items.append(
                FavoriteData(
                    gid,
                    token,
                    title,
                    urljoin(str(response.url), href),
                    thumbs.get(gid),
                    parse_favorite_note(snippet, gid),
                )
            )
        if not items:
            break
        result.extend(items)
        if progress is not None:
            progress(len(result))
        pages += 1
        if max_pages is not None and pages >= max_pages:
            break
        next_url = html.unescape(_favorites_next_url(response.text))
        if not next_url:
            break
        parsed = urlparse(next_url)
        url = parsed.path or "/favorites.php"
        params = {key: values[0] for key, values in parse_qs(parsed.query).items()}
    cloud_count = header_counts.get(int(favcat)) if header_counts else None
    result.cloud_count = cloud_count
    result.confirmed_empty = not result and cloud_count == 0
    result.truncated = cloud_count is not None and len(result) < cloud_count
    return result

async def fetch_favorite_categories(client) -> dict[int, str]:
    response = await client._get("/favorites.php")
    return _parse_favorite_categories(response.text)

async def fetch_favorite_counts(client) -> dict[int, int] | None:
    response = await client._get("/favorites.php")
    final_path = urlparse(str(response.url)).path.rstrip("/")
    if final_path != "/favorites.php":
        raise EhClientError(
            f"ExHentai favorites counts request left the favorites page "
            f"({final_path or '/'})"
        )
    if _is_favorites_auth_failure_page(response.text):
        raise EhClientError("ExHentai authentication is required or expired")
    return _parse_favorite_counts(response.text)

async def remove_favorites(client, gids: list[int]) -> list[int]:
    if not gids:
        return []

    async def _post(gids_batch: list[int]) -> None:
        form = {
            "ddact": "delete",
            "apply": "Apply",
            "modifygids[]": [str(int(g)) for g in gids_batch],
        }
        response = await client._request(
            "POST",
            "/favorites.php",
            data=form,
            headers={
                "Referer": urljoin(str(client.client.base_url), "/favorites.php"),
                "Origin": client.settings.exhentai_base_url.rstrip("/"),
            },
        )
        client._raise_for_status(response)
        _validate_favorites_write_response(response)

    return await _mutate_favorites_batched(gids, _post, action="remove")

async def move_favorites(client, gids: list[int], target_favcat: int) -> list[int]:
    if not gids:
        return []
    if not (0 <= target_favcat <= 9):
        raise ValueError("target_favcat must be between 0 and 9")

    async def _post(gids_batch: list[int]) -> None:
        form = {
            "ddact": f"fav{int(target_favcat)}",
            "apply": "Apply",
            "modifygids[]": [str(int(g)) for g in gids_batch],
        }
        response = await client._request(
            "POST",
            "/favorites.php",
            data=form,
            headers={
                "Referer": urljoin(str(client.client.base_url), "/favorites.php"),
                "Origin": client.settings.exhentai_base_url.rstrip("/"),
            },
        )
        client._raise_for_status(response)
        _validate_favorites_write_response(response, target_favcat=target_favcat)

    return await _mutate_favorites_batched(
        gids,
        _post,
        action="move",
        extra_ctx={"target_favcat": target_favcat},
    )

async def add_favorite(
    client, gid: int, token: str, favcat: int, note: str = ""
) -> None:
    if not (0 <= favcat <= 9):
        raise ValueError("favcat must be between 0 and 9")
    form = {
        "favcat": str(int(favcat)),
        "favnote": note or "",
        "update": "1",
        "submit": "Apply Changes",
    }
    url = f"/gallerypopups.php?gid={int(gid)}&t={token}&act=addfav"
    response = await client._request(
        "POST",
        url,
        data=form,
        headers={
            "Referer": urljoin(str(client.client.base_url), url),
            "Origin": client.settings.exhentai_base_url.rstrip("/"),
        },
    )
    if (
        response.status_code in (401, 403)
        or "login" in str(response.url).lower()
        or _is_auth_failure_page(response.text)
        or _is_ip_banned_page(response.text)
    ):
        raise EhClientError("ExHentai authentication is required or expired")
    client._raise_for_status(response)

async def add_favorites(
    client, items: list[tuple[int, str]], favcat: int, note: str = ""
) -> list[int]:
    if not items:
        return []
    if not (0 <= favcat <= 9):
        raise ValueError("favcat must be between 0 and 9")
    failed: list[int] = []
    finished: set[int] = set()
    try:
        for i, (gid, token) in enumerate(items):
            try:
                await client.add_favorite(gid, token, favcat, note=note)
                finished.add(gid)
            except EhClientError as exc:
                logger.warning(
                    "add favorite failed on cloud",
                    extra=log_extra(gid=gid, favcat=favcat, error=str(exc)),
                )
                failed.append(gid)
                finished.add(gid)
                msg = str(exc).lower()
                if isinstance(exc, EhQuotaExceededError) or "authentication" in msg or "expired" in msg:
                    failed.extend(g for g, _ in items[i + 1 :])
                    break
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "add favorite failed on cloud",
                    extra=log_extra(gid=gid, favcat=favcat, error=str(exc)),
                )
                failed.append(gid)
                finished.add(gid)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "add favorites aborted",
            extra=log_extra(favcat=favcat, error=str(exc)),
        )
        failed.extend(
            items[idx][0]
            for idx in range(len(items))
            if items[idx][0] not in finished
        )
    return failed
