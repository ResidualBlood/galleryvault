from __future__ import annotations

import asyncio
import html
import logging
import re
from dataclasses import replace
from typing import Any
from urllib.parse import parse_qs, parse_qsl, urlencode, urljoin, urlparse, urlunparse

import httpx

from ...logging import log_extra
from ..eh_parsers import (
    IMAGE_RE,
    PAGE_RE,
    SHOWKEY_RE,
    SHOWPAGE_IMAGE_RE,
    SHOWPAGE_ORIGIN_PROMPT_RE,
    SHOWPAGE_ORIGIN_RE,
    SHOWPAGE_SKIP_KEY_RE,
    VIEWER_HREF_RE,
    EhAuthRequiredError,
    EhBannedError,
    EhChallengeError,
    EhClientError,
    EhParseError,
    EhQuotaExceededError,
    GalleryData,
    GalleryGoneError,
    GalleryPageData,
    OnlineGalleryDetail,
    PreviewPage,
    ShowkeyState,
    _is_auth_failure_page,
    _is_exhentai_org_host,
    _is_ip_banned_page,
    _parse_category,
    _parse_file_size,
    _parse_gallery_titles,
    _parse_tags,
    parse_gallery_preview,
    parse_gallery_url,
    parse_login_state,
    parse_newer_gallery,
    parse_online_gallery,
)
from ..http_client import InvalidProxyError
from . import cooldown
from .session import EXHENTAI_API_CHUNK_SIZE, _quota_exceeded_error

logger = logging.getLogger("galleryvault.services.eh_client")

def _page_token_from_href(absolute: str) -> str | None:
    viewer = VIEWER_HREF_RE.search(absolute)
    if viewer:
        return viewer.group("ptoken")
    legacy = PAGE_RE.search(urlparse(absolute).path)
    if legacy:
        return legacy.group("page")
    return parse_qs(urlparse(absolute).query).get("p", [""])[0] or None

async def check_login(client) -> tuple[str, str]:
    last_error: Exception | None = None
    last_response: httpx.Response | None = None
    for _ in range(2):
        try:
            response = await client._request("GET", "/uconfig.php")
        except EhBannedError as exc:
            return "ip_banned", str(exc)
        except InvalidProxyError as exc:
            return "failed", exc.message
        except httpx.RequestError as exc:
            last_error = exc
            last_response = None
            continue
        last_response = response
        if response.status_code in (401, 403) or "login" in str(response.url).lower():
            return "not_logged_in", f"HTTP {response.status_code}"
        body = response.text
        if _is_ip_banned_page(body):
            return "ip_banned", f"HTTP {response.status_code}"
        if _is_auth_failure_page(body):
            return "no_exhentai_access", f"HTTP {response.status_code}"
        if not body or not body.strip():
            continue
        host = (
            urlparse(str(response.url)).hostname
            or urlparse(client.settings.exhentai_base_url).hostname
        )
        return (
            parse_login_state(body, host=host),
            f"HTTP {response.status_code}",
        )
    if last_response is not None:
        host = (
            urlparse(str(last_response.url)).hostname
            or urlparse(client.settings.exhentai_base_url).hostname
        )
        state = "no_exhentai_access" if _is_exhentai_org_host(host) else "failed"
        return state, f"HTTP {last_response.status_code}"
    return "failed", type(last_error).__name__

async def probe_challenge(client, sample_path: str = "/") -> bool:
    try:
        response = await client._get(sample_path)
        url_str = str(response.url)
        if "remoteapi.php" in url_str or "poni=no" in url_str:
            return False
        return not (sample_path.startswith("/g/") and not str(response.url.path).startswith("/g/"))
    except Exception:  # noqa: BLE001
        return False

async def fetch_gallery_metadata(client, gid: int, token: str) -> GalleryData:
    response = await client._get(f"/g/{int(gid)}/{token}/")
    if not str(response.url.path).startswith("/g/"):
        raise EhChallengeError("ExHentai is challenging this client (temporary anti-abuse)")
    body = response.text
    if _is_auth_failure_page(body) or _is_ip_banned_page(body):
        raise EhClientError("ExHentai authentication is required or expired")
    if not body or not body.strip():
        raise EhClientError("ExHentai returned empty gallery page (temporary anti-abuse)")
    title, title_jpn = _parse_gallery_titles(body)
    tags = _parse_tags(body)
    newer = parse_newer_gallery(body, int(gid))
    if not title and newer is None:
        raise GalleryGoneError("gallery does not exist on ExHentai")
    return GalleryData(
        int(gid), token, title, [], tags, _parse_category(body), title_jpn,
        _parse_file_size(body),
    )

async def _fetch_gallery_html(
    client, gid: int, token: str, *, page: int | None = None
) -> httpx.Response:
    base = f"/g/{int(gid)}/{token}/"
    kwargs: dict[str, Any] = {}
    if page is not None:
        kwargs["params"] = {"p": int(page)}
    try:
        response = await client._request("GET", base, **kwargs)
        await response.aread()
    except httpx.RequestError as exc:
        logger.warning(
            "ExHentai gallery fetch failed", extra=log_extra(error=type(exc).__name__)
        )
        raise EhClientError("ExHentai request failed") from exc
    if response.status_code in (401, 403) or "login" in str(response.url).lower():
        raise EhAuthRequiredError("ExHentai authentication is required or expired")
    if response.status_code in (429, 509):
        raise _quota_exceeded_error(response)
    body = response.text
    if _is_ip_banned_page(body):
        raise EhBannedError("ExHentai IP address is banned")
    if _is_auth_failure_page(body):
        raise EhAuthRequiredError("ExHentai authentication is required or expired")
    if response.status_code >= 400:
        client._raise_for_status(response, gallery_404=True)
    if not str(response.url.path).startswith("/g/"):
        raise EhChallengeError("ExHentai is challenging this client (temporary anti-abuse)")
    if not body.strip():
        raise EhClientError("ExHentai returned empty gallery page (temporary anti-abuse)")
    return response

async def fetch_online_gallery(client, gid: int, token: str) -> OnlineGalleryDetail:
    response = await client._fetch_gallery_html(int(gid), token)
    gdata: dict[str, Any] = {}
    try:
        fetched = await client.fetch_gmetadata([(int(gid), token)])
    except EhClientError as exc:
        logger.warning(
            "ExHentai gdata lookup failed for online detail",
            extra=log_extra(error=str(exc)),
        )
    else:
        gdata = fetched.get(int(gid)) or {}
    return parse_online_gallery(response.text, int(gid), token, gdata=gdata)

async def fetch_gallery_preview_page(
    client, gid: int, token: str, page: int = 0
) -> PreviewPage:
    response = await client._fetch_gallery_html(int(gid), token, page=page)
    return parse_gallery_preview(response.text, int(gid))

async def fetch_gallery(
    client,
    gid: int | str,
    token: str | None = None,
    max_pages: int | None = None,
    *,
    resolve_urls: bool = True,
) -> GalleryData:
    if token is None:
        gid, token = parse_gallery_url(str(gid), client.settings.exhentai_base_url)
    if resolve_urls:
        cooldown.raise_if_blocked(cooldown.BANNED, cooldown.QUOTA)
    base = f"/g/{int(gid)}/{token}/"
    response = await client._get(base)
    if not str(response.url.path).startswith("/g/"):
        raise EhChallengeError("ExHentai is challenging this client (temporary anti-abuse)")
    body = response.text
    title, title_jpn = _parse_gallery_titles(body)
    newer = parse_newer_gallery(body, int(gid))
    if newer is not None:
        logger.info(
            "newer version notice ignored",
            extra=log_extra(gid=int(gid), new_gid=newer[0]),
        )
    page_hrefs: list[str] = []
    seen: set[str] = set()
    gid_pattern = re.compile(rf"/s/[0-9a-fA-F]+/{int(gid)}-\d+", re.IGNORECASE)

    def _extract_hrefs(page_body: str) -> list[str]:
        found: list[str] = []
        local_seen: set[str] = set()
        for href in re.findall(
            r'<a[^>]+href=["\']([^"\']+)["\']', page_body, re.IGNORECASE
        ):
            if gid_pattern.search(href) and href not in local_seen:
                local_seen.add(href)
                found.append(href)
        return found

    def _collect_hrefs(page_body: str, limit: int | None = None) -> int:
        collected = 0
        for href in _extract_hrefs(page_body):
            if href not in seen:
                seen.add(href)
                page_hrefs.append(href)
                collected += 1
        if limit is not None and limit > 0 and len(page_hrefs) >= limit:
            del page_hrefs[limit:]
            seen.clear()
            seen.update(page_hrefs)
        return collected

    estimate = 0
    try:
        gdata = await client.fetch_gmetadata([(int(gid), token)])
        info = gdata.get(int(gid)) or {}
        estimate = int(info.get("file_count") or 0)
    except (EhBannedError, EhQuotaExceededError):
        raise
    except Exception:  # noqa: BLE001
        estimate = 0
    gallery_pages = max(1, (estimate + 19) // 20) if estimate > 0 else 0
    _collect_hrefs(body, max_pages)
    first_page_empty = False
    if not page_hrefs and (estimate > 0 or title):
        retry_first = await client._get(base)
        if not str(retry_first.url.path).startswith("/g/"):
            raise EhChallengeError("ExHentai is challenging this client (temporary anti-abuse)")
        _collect_hrefs(retry_first.text, max_pages)
        if not page_hrefs:
            if estimate > 0:
                raise EhClientError("ExHentai gallery preview page 0 returned no page links")
            first_page_empty = True
    start = 1
    truncated_by_limit = (
        max_pages is not None and max_pages > 0 and len(page_hrefs) >= max_pages
    )
    if gallery_pages > 1 and not truncated_by_limit:
        offsets = list(range(1, min(gallery_pages, 512)))

        gate = asyncio.Semaphore(max(1, int(client.settings.exhentai_max_concurrency)))
        refused = False

        async def _fetch_page(offset: int) -> tuple[int, str]:
            nonlocal refused
            async with gate:
                if refused:
                    return offset, ""
                try:
                    page_response = await client._get(f"{base}?p={offset}")
                except (EhBannedError, EhQuotaExceededError):
                    refused = True
                    raise
            if not str(page_response.url.path).startswith("/g/"):
                raise EhChallengeError("ExHentai is challenging this client (temporary anti-abuse)")
            return offset, page_response.text

        results = await asyncio.gather(
            *(_fetch_page(o) for o in offsets),
            return_exceptions=True,
        )
        for item in results:
            if isinstance(item, BaseException) and not isinstance(item, Exception):
                raise item
            if isinstance(item, (EhBannedError, EhChallengeError, EhQuotaExceededError)):
                raise item

        fetched: dict[int, str] = {}
        failed_offsets: list[int] = []
        for offset, item in zip(offsets, results, strict=True):
            if isinstance(item, Exception):
                failed_offsets.append(offset)
            else:
                fetched[item[0]] = item[1]

        for offset in failed_offsets:
            _, text = await _fetch_page(offset)
            fetched[offset] = text

        extracted = {offset: _extract_hrefs(fetched[offset]) for offset in offsets}
        for idx, offset in enumerate(offsets):
            collected = _collect_hrefs(fetched[offset], max_pages)
            if collected == 0:
                later_has_new = any(
                    any(href not in seen for href in extracted[later])
                    for later in offsets[idx + 1 :]
                )
                under_estimate = estimate > 0 and len(page_hrefs) < estimate
                if later_has_new or under_estimate:
                    _, retry_text = await _fetch_page(offset)
                    collected = _collect_hrefs(retry_text, max_pages)
                if collected == 0:
                    if later_has_new or under_estimate:
                        raise EhClientError(
                            f"ExHentai gallery preview page {offset} returned no page links"
                        )
                    break
            if max_pages is not None and max_pages > 0 and len(page_hrefs) >= max_pages:
                truncated_by_limit = True
                break
        start = max(offsets) + 1
    if not truncated_by_limit:
        offset = start
        empty_streak = 0
        pending_empty_offset: int | None = None
        while True:
            if offset > 5000:
                break
            page_response = await client._get(f"{base}?p={offset}")
            if not str(page_response.url.path).startswith("/g/"):
                raise EhChallengeError("ExHentai is challenging this client (temporary anti-abuse)")
            page_new_hrefs = [
                href for href in _extract_hrefs(page_response.text) if href not in seen
            ]
            if not page_new_hrefs:
                empty_streak += 1
                if pending_empty_offset is None:
                    pending_empty_offset = offset
                if empty_streak >= 2:
                    break
                offset += 1
                continue
            if pending_empty_offset is not None:
                retry_response = await client._get(f"{base}?p={pending_empty_offset}")
                if not str(retry_response.url.path).startswith("/g/"):
                    raise EhChallengeError(
                        "ExHentai is challenging this client (temporary anti-abuse)"
                    )
                if _collect_hrefs(retry_response.text, max_pages) == 0:
                    raise EhClientError(
                        f"ExHentai gallery preview page {pending_empty_offset} returned no page links"
                    )
                pending_empty_offset = None
                if max_pages is not None and max_pages > 0 and len(page_hrefs) >= max_pages:
                    break
            _collect_hrefs(page_response.text, max_pages)
            empty_streak = 0
            if max_pages is not None and max_pages > 0 and len(page_hrefs) >= max_pages:
                break
            offset += 1
    if first_page_empty and page_hrefs:
        raise EhClientError("ExHentai gallery preview page 0 returned no page links")
    if not page_hrefs:
        raise EhParseError("gallery HTML did not contain a title and page links")
    if resolve_urls:
        pages = await client._resolve_gallery_pages(int(gid), str(response.url), page_hrefs)
    else:
        pages = [
            GalleryPageData(
                index,
                urljoin(str(response.url), html.unescape(href)),
                _page_token_from_href(
                    urljoin(str(response.url), html.unescape(href))
                ),
            )
            for index, href in enumerate(page_hrefs)
        ]
    if not title:
        raise EhParseError("gallery HTML did not contain a title and page links")
    tags = _parse_tags(body)
    return GalleryData(
        int(gid), token, title, pages, tags, _parse_category(body), title_jpn
    )

async def _resolve_gallery_pages(
    client, gid: int, base_url: str, page_hrefs: list[str]
) -> list[GalleryPageData]:
    showkey = ShowkeyState()

    async def _resolve_page_html(href: str) -> GalleryPageData:
        absolute = urljoin(base_url, html.unescape(href))
        p_token = _page_token_from_href(absolute)
        page_response = await client._get(absolute)
        body = page_response.text
        image_match = None
        for image_tag in IMAGE_RE.finditer(body):
            tag = image_tag.group(0)
            if re.search(r'\bid=["\']img["\']', tag, re.IGNORECASE):
                image_match = re.search(r'\bsrc=["\']([^"\']+)["\']', tag, re.IGNORECASE)
                if image_match:
                    break
        if not image_match:
            raise EhClientError(f"viewer page has no image: {absolute}")
        image_url = urljoin(str(page_response.url), html.unescape(image_match.group(1)))
        origin_match = re.search(
            r'<a[^>]+href=["\']([^"\']+)fullimg([^"\']+)["\']', body, re.IGNORECASE
        )
        nl_match = re.search(r"nl\(\s*['\"](.*?)['\"]\s*\)", body)
        showkey_match = SHOWKEY_RE.search(body)
        if showkey_match:
            showkey.value = showkey_match.group(1)
        origin_url = (
            urljoin(str(page_response.url), html.unescape(origin_match.group(1)))
            + "fullimg"
            + html.unescape(origin_match.group(2))
            if origin_match
            else None
        )
        return GalleryPageData(
            -1,
            absolute,
            p_token or "",
            image_url,
            origin_url,
            html.unescape(nl_match.group(1)) if nl_match else None,
        )

    async def _resolve_page_api(href: str) -> GalleryPageData:
        absolute = urljoin(base_url, html.unescape(href))
        viewer = VIEWER_HREF_RE.search(absolute)
        if not viewer:
            return await _resolve_page_html(href)
        p_token = viewer.group("ptoken")
        page = int(viewer.group("page"))
        if not showkey.value:
            return await _resolve_page_html(href)
        try:
            info = await client._showpage(gid, page, p_token, showkey.value, absolute)
        except (EhBannedError, EhQuotaExceededError):
            raise
        except EhClientError:
            return await _resolve_page_html(href)
        return GalleryPageData(
            -1,
            absolute,
            p_token,
            info["image_url"],
            info["origin_url"],
            info["skip_hath_key"],
        )

    if page_hrefs:
        first = await _resolve_page_html(page_hrefs[0])
        pages = [first]
        if len(page_hrefs) > 1:
            pages.extend(
                await asyncio.gather(
                    *(_resolve_page_api(h) for h in page_hrefs[1:])
                )
            )
    return [
        GalleryPageData(
            index, r.url, r.token, r.image_url, r.origin_url, r.skip_hath_key
        )
        for index, r in enumerate(pages)
    ]

async def resolve_page(
    client,
    gid: int,
    page: GalleryPageData,
    showkey: ShowkeyState | None = None,
    *,
    skip_hath: bool = False,
) -> GalleryPageData:
    cooldown.raise_if_blocked(cooldown.BANNED, cooldown.QUOTA)
    if showkey is None:
        showkey = ShowkeyState()
    if skip_hath:
        if not page.skip_hath_key:
            page = await client._resolve_page_from_html(gid, page, showkey)
        if page.skip_hath_key:
            parsed = urlparse(page.url)
            query_pairs = [
                (k, v)
                for k, v in parse_qsl(parsed.query, keep_blank_values=True)
                if k != "nl"
            ]
            query_pairs.append(("nl", page.skip_hath_key))
            target_url = urlunparse(
                (
                    parsed.scheme,
                    parsed.netloc,
                    parsed.path,
                    parsed.params,
                    urlencode(query_pairs),
                    parsed.fragment,
                )
            )
            target_page = replace(page, url=target_url)
            return await client._resolve_page_from_html(gid, target_page, showkey)
    absolute = page.url
    viewer = VIEWER_HREF_RE.search(absolute)
    p_token = viewer.group("ptoken") if viewer else (page.token or "")
    page_num = int(viewer.group("page")) if viewer else page.index + 1
    if showkey.value:
        try:
            info = await client._showpage(
                gid, page_num, p_token, showkey.value, absolute
            )
        except (EhBannedError, EhQuotaExceededError):
            raise
        except EhClientError:
            return await client._resolve_page_from_html(gid, page, showkey)
        return GalleryPageData(
            page.index,
            absolute,
            p_token,
            info["image_url"],
            info["origin_url"],
            info["skip_hath_key"],
        )
    return await client._resolve_page_from_html(gid, page, showkey)

async def _resolve_page_from_html(
    client, gid: int, page: GalleryPageData, showkey: ShowkeyState | None = None
) -> GalleryPageData:
    absolute = page.url
    p_token = _page_token_from_href(absolute)
    page_response = await client._get(absolute)
    body = page_response.text
    image_match = None
    for image_tag in IMAGE_RE.finditer(body):
        tag = image_tag.group(0)
        if re.search(r'\bid=["\']img["\']', tag, re.IGNORECASE):
            image_match = re.search(r'\bsrc=["\']([^"\']+)["\']', tag, re.IGNORECASE)
            if image_match:
                break
    if not image_match:
        raise EhClientError(f"viewer page has no image: {absolute}")
    image_url = urljoin(str(page_response.url), html.unescape(image_match.group(1)))
    origin_match = re.search(
        r'<a[^>]+href=["\']([^"\']+)fullimg([^"\']+)["\']', body, re.IGNORECASE
    )
    nl_match = re.search(r"nl\(\s*['\"](.*?)['\"]\s*\)", body)
    showkey_match = SHOWKEY_RE.search(body)
    if showkey_match and showkey is not None:
        showkey.value = showkey_match.group(1)
    origin_url = (
        urljoin(str(page_response.url), html.unescape(origin_match.group(1)))
        + "fullimg"
        + html.unescape(origin_match.group(2))
        if origin_match
        else None
    )
    return GalleryPageData(
        page.index,
        absolute,
        p_token or "",
        image_url,
        origin_url,
        html.unescape(nl_match.group(1)) if nl_match else None,
    )

async def _showpage(
    client,
    gid: int,
    page: int,
    p_token: str,
    showkey: str,
    referer: str | None = None,
) -> dict[str, str]:
    payload = {
        "method": "showpage",
        "gid": int(gid),
        "page": int(page),
        "imgkey": p_token,
        "showkey": showkey,
    }
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if referer:
        headers["Referer"] = referer
    headers["Origin"] = client.settings.exhentai_base_url.rstrip("/")
    try:
        response = await client._request(
            "POST",
            "/api.php",
            json=payload,
            headers=headers,
        )
    except httpx.RequestError as exc:
        logger.warning(
            "ExHentai showpage request failed",
            extra=log_extra(error=type(exc).__name__),
        )
        raise EhClientError("ExHentai request failed") from exc
    client._raise_for_status(response)
    try:
        body = response.json()
    except ValueError as exc:
        raise EhClientError("ExHentai showpage response was not JSON") from exc
    error = body.get("error")
    if error:
        raise EhClientError(f"ExHentai showpage error: {error}")
    i3 = body.get("i3") or ""
    i6 = body.get("i6") or ""
    i7 = body.get("i7")
    image_match = SHOWPAGE_IMAGE_RE.search(i3)
    if not image_match:
        raise EhClientError("ExHentai showpage returned no image URL")
    image_url = urljoin(str(response.url), html.unescape(image_match.group(1)))
    skip_match = SHOWPAGE_SKIP_KEY_RE.search(i6)
    skip_hath_key = html.unescape(skip_match.group(1)) if skip_match else None
    origin_url = None
    if i7 is not None:
        origin_match = SHOWPAGE_ORIGIN_RE.search(i7)
        if origin_match:
            origin_url = urljoin(
                str(response.url),
                html.unescape(origin_match.group(1))
                + "fullimg"
                + html.unescape(origin_match.group(2)),
            )
    if origin_url is None:
        prompt_match = SHOWPAGE_ORIGIN_PROMPT_RE.search(i6)
        if prompt_match:
            origin_url = urljoin(str(response.url), html.unescape(prompt_match.group(1)))
    return {
        "image_url": image_url,
        "origin_url": origin_url,
        "skip_hath_key": skip_hath_key,
    }

async def fetch_gmetadata(
    client, pairs: list[tuple[int, str]]
) -> dict[int, dict[str, Any]]:
    result: dict[int, dict[str, Any]] = {}
    chunk_count = 0
    failed_chunks = 0
    last_error: EhClientError | None = None
    for start in range(0, len(pairs), EXHENTAI_API_CHUNK_SIZE):
        chunk_count += 1
        chunk = pairs[start : start + EXHENTAI_API_CHUNK_SIZE]
        payload = {
            "method": "gdata",
            "gidlist": [[int(gid), token] for gid, token in chunk],
            "namespace": 1,
        }
        try:
            response = await client._request(
                "POST",
                "/api.php",
                json=payload,
                headers={
                    "Content-Type": "application/json",
                    "Origin": client.settings.exhentai_base_url.rstrip("/"),
                },
            )
            client._raise_for_status(response)
            try:
                body = response.json()
            except ValueError as exc:
                raise EhClientError("ExHentai gdata response was not JSON") from exc
        except EhQuotaExceededError:
            raise
        except EhClientError as exc:
            failed_chunks += 1
            last_error = exc
            logger.warning(
                "ExHentai gdata chunk failed",
                extra=log_extra(gids=len(chunk), error=str(exc)),
            )
            continue
        for gallery in body.get("gmetadata", []) or []:
            if gallery.get("error") or gallery.get("gid") is None:
                continue
            gid = int(gallery.get("gid"))
            parent = gallery.get("parent") or gallery.get("parent_gid") or ""
            parent_gid = int(parent) if str(parent).isdigit() else None
            result[gid] = {
                "token": gallery.get("token") or "",
                "thumb": html.unescape(gallery.get("thumb", "") or ""),
                "title": html.unescape(gallery.get("title", "") or ""),
                "title_jpn": (
                    html.unescape(gallery["title_jpn"])
                    if gallery.get("title_jpn")
                    else None
                ),
                "category": gallery.get("category") or None,
                "file_count": int(gallery.get("filecount") or 0),
                "file_size": int(gallery.get("filesize") or 0) or None,
                "tags": gallery.get("tags", []) or [],
                "posted": int(gallery.get("posted") or 0),
                "expunged": bool(gallery.get("expunged")),
                "uploader": gallery.get("uploader") or None,
                "rating": float(gallery.get("rating") or 0) or None,
                "parent_gid": parent_gid,
            }
    if failed_chunks and not result and last_error is not None:
        raise last_error
    if failed_chunks:
        logger.warning(
            "ExHentai gdata returned partial metadata",
            extra=log_extra(failed_chunks=failed_chunks, total_chunks=chunk_count),
        )
    return result

async def fetch_gallery_by_category(client, category: str) -> tuple[int, str] | None:
    masks = {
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
    mask = masks.get(category)
    if mask is None:
        return None
    response = await client._get("/", params={"f_cats": mask})
    match = re.search(r"/g/(\d+)/([0-9a-f]+)/", response.text)
    if not match:
        return None
    return int(match.group(1)), match.group(2)
