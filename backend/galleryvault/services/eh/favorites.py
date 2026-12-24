from __future__ import annotations

import html
import logging
import re
from collections.abc import Callable
from urllib.parse import parse_qs, urljoin, urlparse

import httpx

from ...logging import log_extra
from ..eh_parsers import (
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
        raise EhClientError("ExHentai authentication is required or expired")
    body = response.text or ""
    if _is_favorites_auth_failure_page(body) or _is_ip_banned_page(body):
        raise EhClientError("ExHentai authentication is required or expired")
    if not body.strip():
        raise EhClientError("ExHentai favorites response was empty")
    favcats = _favorites_page_favcats(body)
    if not favcats:
        raise EhClientError("ExHentai favorites response was not the favorites page")
    if target_favcat is not None and int(target_favcat) not in favcats:
        raise EhClientError(
            f"ExHentai favorites move to folder {int(target_favcat)} was not confirmed"
        )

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
    failed: list[int] = []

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

    for chunk in (
        gids[i : i + EXHENTAI_API_CHUNK_SIZE]
        for i in range(0, len(gids), EXHENTAI_API_CHUNK_SIZE)
    ):
        try:
            await _post(chunk)
        except EhClientError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.info(
                "batch favorites remove failed; retrying per gid",
                extra=log_extra(chunk_size=len(chunk), error=str(exc)),
            )
            for gid in chunk:
                try:
                    await _post([gid])
                except Exception as single_exc:  # noqa: BLE001
                    logger.warning(
                        "per-gid favorites remove failed on cloud",
                        extra=log_extra(gid=gid, error=str(single_exc)),
                    )
                    failed.append(gid)
    return failed

async def move_favorites(client, gids: list[int], target_favcat: int) -> list[int]:
    if not gids:
        return []
    if not (0 <= target_favcat <= 9):
        raise ValueError("target_favcat must be between 0 and 9")
    failed: list[int] = []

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

    for chunk in (
        gids[i : i + EXHENTAI_API_CHUNK_SIZE]
        for i in range(0, len(gids), EXHENTAI_API_CHUNK_SIZE)
    ):
        try:
            await _post(chunk)
        except EhClientError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.info(
                "batch favorites move failed; retrying per gid",
                extra=log_extra(
                    chunk_size=len(chunk), target_favcat=target_favcat, error=str(exc)
                ),
            )
            for gid in chunk:
                try:
                    await _post([gid])
                except Exception as single_exc:  # noqa: BLE001
                    logger.warning(
                        "per-gid favorites move failed on cloud",
                        extra=log_extra(
                            gid=gid, target_favcat=target_favcat, error=str(single_exc)
                        ),
                    )
                    failed.append(gid)
    return failed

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
