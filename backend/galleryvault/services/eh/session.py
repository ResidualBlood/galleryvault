from __future__ import annotations

import asyncio
import logging
import time
import weakref
from typing import Any, Self
from urllib.parse import urljoin, urlparse

import httpx

from ...config import Settings, get_settings
from ...logging import log_extra
from ...observability import observe_histogram
from ..eh_parsers import (
    EhClientError,
    EhQuotaExceededError,
    GalleryGoneError,
    _is_auth_failure_page,
    _is_ip_banned_page,
)
from ..http_client import InvalidProxyError, proxied_client
from . import cooldown

logger = logging.getLogger("galleryvault.services.eh_client")

EHVIEWER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/118.0.0.0 Safari/537.36"
)
EHVIEWER_ACCEPT = (
    "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8"
)
EHVIEWER_ACCEPT_LANGUAGE = "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7"

EXHENTAI_API_CHUNK_SIZE: int = 25


ALLOWED_EH_DOMAINS = (
    "e-hentai.org",
    "exhentai.org",
    "ehgt.org",
    "hath.network",
)

_SHARED_LIMITERS: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[tuple[str, int], asyncio.Semaphore]
] = weakref.WeakKeyDictionary()

def _is_allowed_eh_host(host: str, base_url: str | None = None) -> bool:
    if not host:
        return False
    host = host.lower()
    if base_url:
        base_host = (urlparse(base_url).hostname or "").lower()
        if base_host and (host == base_host or host.endswith("." + base_host)):
            return True
    return any(host == domain or host.endswith("." + domain) for domain in ALLOWED_EH_DOMAINS)

def _shared_limiter(kind: str, limit: int) -> asyncio.Semaphore:
    limit = max(1, int(limit))
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.Semaphore(limit)
    per_loop = _SHARED_LIMITERS.get(loop)
    if per_loop is None:
        per_loop = {}
        _SHARED_LIMITERS[loop] = per_loop
    key = (kind, limit)
    semaphore = per_loop.get(key)
    if semaphore is None:
        semaphore = asyncio.Semaphore(limit)
        per_loop[key] = semaphore
    return semaphore

def _retry_after_seconds(response: httpx.Response) -> float | None:
    raw = response.headers.get("Retry-After")
    if not raw:
        return None
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return value if value >= 0 else None

SITE_HOSTS = frozenset({"exhentai.org", "e-hentai.org"})


def _site_limit_error(response: httpx.Response) -> EhQuotaExceededError | None:
    if (urlparse(str(response.url)).hostname or "").lower() not in SITE_HOSTS:
        return None
    return cooldown.quota_hit(
        f"ExHentai rate limited (HTTP {response.status_code})", _retry_after_seconds(response)
    )


def _quota_exceeded_error(response: httpx.Response) -> EhQuotaExceededError:
    status = response.status_code
    return EhQuotaExceededError(
        f"ExHentai rate limited (HTTP {status})",
        status_code=status,
        retry_after=_retry_after_seconds(response),
    )



class EhSession:
    def __init__(
        self,
        owner: Any,
        settings: Settings | None = None,
        *,
        client: httpx.AsyncClient | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        max_concurrency: int = 6,
    ) -> None:
        self.owner = owner
        self.settings = settings or get_settings()
        self._owned = client is None
        self._semaphore = _shared_limiter("page", max(1, max_concurrency))
        self._image_semaphore = _shared_limiter(
            "image", max(8, max(1, max_concurrency) * 2)
        )
        self._archive_semaphore = _shared_limiter("archive", 2)
        self._stream_count = 0
        self.exit = cooldown.exit_of(self.settings)
        if client is not None:
            self.client = client
        else:
            raw_cookies = self.settings.exhentai_cookies
            if isinstance(raw_cookies, dict):
                cookies = dict(raw_cookies)
            elif isinstance(raw_cookies, str) and raw_cookies.strip():
                try:
                    import json as _json

                    parsed = _json.loads(raw_cookies)
                    cookies = dict(parsed) if isinstance(parsed, dict) else {}
                except Exception:  # noqa: BLE001
                    cookies = {}
            else:
                cookies = {}
            cookies["uh"] = "y" if self.settings.use_hah else "n"
            cookies["oi"] = "y" if self.settings.download_quality == "original" else "n"
            cookies["nw"] = "1"
            self.client = proxied_client(
                self.settings,
                base_url=self.settings.exhentai_base_url.rstrip("/"),
                cookies=cookies,
                timeout=30.0,
                transport=transport,
                headers={
                    "User-Agent": EHVIEWER_USER_AGENT,
                    "Accept": EHVIEWER_ACCEPT,
                    "Accept-Language": EHVIEWER_ACCEPT_LANGUAGE,
                },
                follow_redirects=True,
            )

        if isinstance(getattr(self.client, "event_hooks", None), dict):
            self.client.event_hooks.setdefault("response", []).append(self._check_redirect_host)

    async def _check_redirect_host(self, response: httpx.Response) -> None:
        if response.is_redirect:
            location = response.headers.get("Location")
            if location:
                target_url = urljoin(str(response.url), location)
                target_host = (urlparse(target_url).hostname or "").lower()
                if not _is_allowed_eh_host(target_host, self.settings.exhentai_base_url):
                    raise EhClientError(
                        f"Disallowed redirect host in EhClient request: {target_host}"
                    )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._owned:
            await self.client.aclose()

    @property
    def in_flight_requests(self) -> int:
        return self._stream_count

    def raise_if_blocked(self, *kinds: str) -> None:
        cooldown.raise_if_blocked(*kinds)
        left = cooldown.exit_bans.get(self.exit, 0.0) - time.time()
        if left > 0:
            raise cooldown.banned_error(left)
        cooldown.check_guard()

    async def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        self.raise_if_blocked(cooldown.BANNED)
        t_wait_start = time.perf_counter()
        async with self._semaphore:
            self.raise_if_blocked(cooldown.BANNED)
            wait_elapsed = time.perf_counter() - t_wait_start
            observe_histogram("gv_ehclient_semaphore_wait_seconds", wait_elapsed, {"type": "page"})
            t_req_start = time.perf_counter()
            try:
                response = await self.client.request(method, url, **kwargs)
                self._check_limits(response)
                return response
            except httpx.HTTPStatusError as exc:
                raise self._status_error(exc.response) from exc
            finally:
                req_elapsed = time.perf_counter() - t_req_start
                observe_histogram("gv_ehclient_request_duration_seconds", req_elapsed, {"method": method})

    @staticmethod
    def _check_limits(response: httpx.Response) -> None:
        body = getattr(response, "text", "")
        body = body if isinstance(body, str) else ""
        if response.status_code in (429, 509):
            cooldown.start(cooldown.QUOTA, _retry_after_seconds(response))
        if _is_ip_banned_page(body) or body.lstrip().startswith("You have exceeded your image"):
            refusal = cooldown.error_for_body(body)
            if refusal is not None:
                raise refusal

    @staticmethod
    def _status_error(response: httpx.Response) -> EhClientError:
        status = response.status_code
        if status in (429, 509):
            return _quota_exceeded_error(response)
        return EhClientError(f"ExHentai returned HTTP {status}")

    def _raise_for_status(
        self, response: httpx.Response, *, gallery_404: bool = False
    ) -> None:
        status = response.status_code
        if status in (401, 403) or "login" in str(response.url).lower():
            raise EhClientError("ExHentai authentication is required or expired")
        if status in (429, 509):
            raise _quota_exceeded_error(response)
        if status < 400:
            return
        if status == 404 and gallery_404:
            try:
                path = response.request.url.path
            except RuntimeError:
                path = ""
            if path.startswith("/g/"):
                raise GalleryGoneError("gallery does not exist on ExHentai (404)")
        raise self._status_error(response)

    async def _get(self, url: str, **kwargs: Any) -> httpx.Response:
        try:
            response = await self.owner._request("GET", url, **kwargs)
            if (
                response.status_code in (401, 403)
                or "login" in str(response.url).lower()
                or _is_auth_failure_page(response.text)
                or _is_ip_banned_page(response.text)
            ):
                raise EhClientError("ExHentai authentication is required or expired")
            self.owner._raise_for_status(response, gallery_404=True)
            await response.aread()
            return response
        except httpx.RequestError as exc:
            logger.warning("ExHentai request failed", extra=log_extra(error=type(exc).__name__))
            reason = exc.message if isinstance(exc, InvalidProxyError) else "ExHentai request failed"
            raise EhClientError(reason) from exc
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            logger.warning(
                "ExHentai returned HTTP error", extra=log_extra(status=status)
            )
            raise self._status_error(exc.response) from exc
