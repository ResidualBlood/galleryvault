from __future__ import annotations

import asyncio
import html
import logging
import re
import time
from urllib.parse import urljoin, urlparse

import httpx

from ...logging import log_extra
from ...observability import observe_histogram
from ..eh_parsers import EhClientError, EhImageSlowError, GalleryGoneError, parse_gallery_url
from . import cooldown
from .session import SITE_HOSTS, EhSession, _is_allowed_eh_host, _site_limit_error

logger = logging.getLogger("galleryvault.services.eh_client")

def _is_509_placeholder(url: str) -> bool:
    return urlparse(url).path.rstrip("/").endswith(("/509.gif", "/509s.gif"))


async def download_image(client, url: str) -> bytes:
    content, _ = await client.download_image_with_metadata(url)
    return content

async def fetch_gallery_cover(client, gid: int | str, token: str | None = None) -> tuple[bytes, str]:
    if token is None:
        gid, token = parse_gallery_url(str(gid), client.settings.exhentai_base_url)
    response = await client._get(f"/g/{int(gid)}/{token}/")
    match = re.search(
        r'id=["\']cover["\'][^>]*src=["\']([^"\']+)["\']', response.text, re.IGNORECASE
    )
    if not match:
        match = re.search(
            r'<div[^>]*id=["\']gd1["\'][^>]*>.*?'
            r'background[^:]*:\s*(?:transparent\s*)?url\(["\']?([^"\')]+)["\']?\)',
            response.text,
            re.IGNORECASE | re.DOTALL,
        )
    if not match:
        match = re.search(
            r'<div[^>]*id=["\']gd1["\'][^>]*>.*?<img[^>]+src=["\']([^"\']+)["\']',
            response.text,
            re.IGNORECASE | re.DOTALL,
        )
    if not match:
        raise GalleryGoneError("gallery has no cover")
    cover_url = urljoin(str(response.url), html.unescape(match.group(1)))
    host = (urlparse(cover_url).hostname or "").lower()
    if not _is_allowed_eh_host(host, client.settings.exhentai_base_url):
        raise EhClientError(f"Disallowed host in gallery cover URL: {host}")
    use_image_budget = "hath.network" in host or host.endswith(".ehgt.org")
    semaphore = client._image_semaphore if use_image_budget else client._semaphore
    t_wait_start = time.perf_counter()
    client._stream_count += 1
    try:
        async with semaphore:
            wait_elapsed = time.perf_counter() - t_wait_start
            observe_histogram(
                "gv_ehclient_semaphore_wait_seconds",
                wait_elapsed,
                {"type": "image" if use_image_budget else "page"},
            )
            if host in SITE_HOSTS:
                client._session.raise_if_blocked(cooldown.BANNED)
            cover_response = await client.client.get(
                cover_url,
                headers={"Referer": str(response.url)},
                timeout=httpx.Timeout(120.0, read=30.0),
                follow_redirects=True,
            )
            if (urlparse(str(cover_response.url)).hostname or "").lower() in SITE_HOSTS:
                EhSession._check_limits(cover_response)
    finally:
        client._stream_count -= 1
    for redirect_resp in getattr(cover_response, "history", []):
        loc = redirect_resp.headers.get("Location")
        if loc:
            redirect_url = urljoin(str(redirect_resp.url), loc)
            redirect_host = (urlparse(redirect_url).hostname or "").lower()
            if not _is_allowed_eh_host(redirect_host, client.settings.exhentai_base_url):
                raise EhClientError(
                    f"Disallowed redirect host in gallery cover: {redirect_host}"
                )
    final_host = (urlparse(str(cover_response.url)).hostname or "").lower()
    if not _is_allowed_eh_host(final_host, client.settings.exhentai_base_url):
        raise EhClientError(f"Disallowed host in gallery cover response: {final_host}")
    if cover_response.status_code in (401, 403) or "login" in str(cover_response.url).lower():
        raise EhClientError("ExHentai authentication is required or expired")
    client._raise_for_status(cover_response)
    if len(cover_response.content) < 200:
        raise GalleryGoneError("gallery has no usable cover")
    return (
        cover_response.content,
        cover_response.headers.get("content-type", "image/jpeg").split(";")[0].strip(),
    )

async def download_image_with_metadata(client, url: str) -> tuple[bytes, str]:
    host = (urlparse(url).hostname or "").lower()
    if not _is_allowed_eh_host(host, client.settings.exhentai_base_url):
        raise EhClientError(f"Disallowed host in image URL: {host}")
    use_image_budget = "hath.network" in host or host.endswith(".ehgt.org")
    semaphore = client._image_semaphore if use_image_budget else client._semaphore
    t_wait_start = time.perf_counter()
    client._stream_count += 1
    try:
        async with semaphore:
            wait_elapsed = time.perf_counter() - t_wait_start
            observe_histogram(
                "gv_ehclient_semaphore_wait_seconds",
                wait_elapsed,
                {"type": "image" if use_image_budget else "page"},
            )
            timeout = httpx.Timeout(120.0, read=30.0)
            if _is_509_placeholder(url):
                raise cooldown.quota_hit("ExHentai rate limited (509 placeholder)")
            if host in SITE_HOSTS:
                client._session.raise_if_blocked(cooldown.BANNED, cooldown.QUOTA)
            else:
                cooldown.check_guard()
            deadline = float(client.settings.image_download_timeout_seconds)
            try:
                async with asyncio.timeout(deadline):
                    async with client.client.stream(
                        "GET",
                        url,
                        headers={
                            "Referer": client.settings.exhentai_base_url.rstrip("/") + "/"
                        },
                        timeout=timeout,
                    ) as response:
                        if response.status_code in (429, 509):
                            raise _site_limit_error(response) or EhClientError(
                                f"ExHentai rate limited (HTTP {response.status_code})"
                            )
                        if response.status_code in (401, 403):
                            raise EhClientError(
                                "ExHentai authentication is required or expired"
                            )
                        response.raise_for_status()
                        final_host = (
                            urlparse(str(response.url)).hostname or ""
                        ).lower()
                        if (
                            final_host != host
                            and not final_host.endswith("hath.network")
                            and not final_host.endswith(".ehgt.org")
                            and final_host not in SITE_HOSTS
                        ):
                            raise EhClientError(
                                "image download redirected to unexpected host: "
                                f"{final_host}"
                            )
                        if _is_509_placeholder(str(response.url)):
                            raise cooldown.quota_hit(
                                "ExHentai rate limited (509 placeholder)"
                            )
                        chunks: list[bytes] = []
                        total = 0
                        started = time.monotonic()
                        budget = max(
                            1, int(client.settings.image_download_timeout_seconds)
                        )
                        warmup = max(
                            1, int(client.settings.image_slow_warmup_seconds)
                        )
                        min_speed = (
                            max(1, int(client.settings.image_min_speed_kb_s)) * 1024
                        )
                        async for chunk in response.aiter_bytes():
                            chunks.append(chunk)
                            total += len(chunk)
                            elapsed = time.monotonic() - started
                            if elapsed > budget:
                                raise EhImageSlowError(
                                    f"image download exceeded {budget}s budget "
                                    f"({total / max(elapsed, 1e-6) / 1024:.0f} KB/s)"
                                )
                            if elapsed > warmup and total / elapsed < min_speed:
                                raise EhImageSlowError(
                                    "H@H node throttled "
                                    f"({total / elapsed / 1024:.0f} KB/s < "
                                    f"{int(client.settings.image_min_speed_kb_s)} KB/s)"
                                )
                        content_type = (
                            response.headers.get("content-type", "")
                            .split(";")[0]
                            .strip()
                        )
                        if content_type.lower().startswith("text/") and final_host in SITE_HOSTS:
                            refusal = cooldown.error_for_body(
                                b"".join(chunks).decode(errors="ignore")
                            )
                            if refusal is not None:
                                raise refusal
                        if not chunks or content_type.lower().startswith("text/"):
                            raise EhClientError("image response was not an image")
                        content_length = response.headers.get("content-length")
                        if (
                            content_length is not None
                            and content_length.isdigit()
                            and total != int(content_length)
                        ):
                            raise EhClientError("image download was incomplete")
                        return b"".join(chunks), content_type
            except TimeoutError as exc:
                raise EhImageSlowError(
                    f"image download exceeded {deadline:g}s budget "
                    "(end-to-end deadline)"
                ) from exc
    except httpx.RequestError as exc:
        logger.warning(
            "image download request failed",
            extra=log_extra(error=type(exc).__name__, host=host),
        )
        raise EhClientError(
            f"ExHentai image download failed: {type(exc).__name__} on {host}"
        ) from exc
    finally:
        client._stream_count -= 1
