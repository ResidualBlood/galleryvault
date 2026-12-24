from __future__ import annotations

import logging
from typing import Any

import httpx

from ..app.exceptions import GalleryVaultError
from ..config import Settings

logger = logging.getLogger(__name__)


class InvalidProxyError(GalleryVaultError, httpx.ProxyError, ValueError):
    def __init__(self) -> None:
        super().__init__(
            "代理地址无法解析：需带协议头（http://、https:// 或 socks5://），"
            "用户名和密码里的特殊字符要做 URL 编码（# 写成 %23，/ 写成 %2F，? 写成 %3F）。"
            "改正并保存前，E 站、Telegram 和标签同步不会发出请求",
            code="INVALID_PROXY",
            status_code=422,
        )


class _BlockedTransport(httpx.AsyncBaseTransport):
    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        raise InvalidProxyError


def check_proxy(proxy: str | None) -> None:
    if not proxy:
        return
    try:
        url = httpx.URL(proxy)
        if "@" in url.path or "@" in url.query.decode() or "@" in url.fragment:
            raise ValueError
        httpx.Proxy(url)
    except (ValueError, httpx.InvalidURL):
        raise InvalidProxyError from None


def proxy_usable(settings: Settings) -> bool:
    try:
        check_proxy(settings.socks5_proxy or settings.http_proxy)
    except InvalidProxyError:
        return False
    return True


def proxied_client(settings: Settings, **options: Any) -> httpx.AsyncClient:
    proxy = settings.socks5_proxy or settings.http_proxy
    try:
        check_proxy(proxy)
        return httpx.AsyncClient(proxy=proxy, **options)
    except (ValueError, httpx.InvalidURL):
        logger.error("%s", InvalidProxyError())
        blocked = {**options, "transport": _BlockedTransport(), "trust_env": False}
        return httpx.AsyncClient(**blocked)
