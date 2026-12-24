from __future__ import annotations

from typing import Any

import httpx

from ..app.exceptions import GalleryVaultError
from ..config import Settings

_PROXY_HINT = (
    "代理地址无法解析：需带协议头（http://、https:// 或 socks5://），"
    "用户名和密码里的特殊字符要做 URL 编码（# 写成 %23，/ 写成 %2F，? 写成 %3F）"
)


class InvalidProxyError(GalleryVaultError, ValueError):
    def __init__(self) -> None:
        super().__init__(_PROXY_HINT, code="INVALID_PROXY", status_code=422)


def _reject_misparsed(proxy: str) -> None:
    url = httpx.URL(proxy)
    if "@" in url.path or "@" in url.query.decode() or "@" in url.fragment:
        raise ValueError


def proxied_client(settings: Settings, **options: Any) -> httpx.AsyncClient:
    proxy = settings.socks5_proxy or settings.http_proxy
    try:
        if proxy:
            _reject_misparsed(proxy)
        return httpx.AsyncClient(proxy=proxy, **options)
    except (ValueError, httpx.InvalidURL):
        raise InvalidProxyError from None
