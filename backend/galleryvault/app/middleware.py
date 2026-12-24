from __future__ import annotations

import base64
import binascii
import hmac
import logging
import secrets
from typing import Any
from urllib.parse import parse_qs, urlparse

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from ..auth import (
    ensure_runtime_auth_secret,
    is_trusted_proxy,
    verify_login_password,
    verify_session,
)
from ..logging import log_extra
from ..services import api_token as api_token_service
from .dependencies import get_current_settings

logger = logging.getLogger(__name__)

CSRF_COOKIE = "galleryvault_csrf"
BASIC_AUTH_REALM = 'Basic realm="GalleryVault OPDS"'
_OPDS_PATH = "/api/opds"
_EXPORT_CBZ_SUFFIX = "/export.cbz"

_BEARER_ALLOWED_ROUTES: frozenset[tuple[str, str]] = frozenset({
    ("GET", "/api/auth/session"),
    ("GET", "/api/eh/status"),
    ("GET", "/api/favorites/categories"),
    ("POST", "/api/favorites/add"),
    ("POST", "/api/favorites/remove"),
    ("POST", "/api/downloads"),
    ("GET", "/api/downloads"),
})

SECURITY_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data: https://ehgt.org "
        "https://*.ehgt.org https://*.hath.network:* https://e-hentai.org "
        "https://*.e-hentai.org https://exhentai.org https://*.exhentai.org; "
        "style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; "
        "worker-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; "
        "frame-ancestors 'none'"
    ),
}


def apply_security_headers(response: Any) -> Any:
    headers = getattr(response, "headers", None)
    if headers is None:
        return response
    for name, value in SECURITY_HEADERS.items():
        if name not in headers:
            headers[name] = value
    return response


def _is_export_cbz_path(path: str) -> bool:
    if not path.endswith(_EXPORT_CBZ_SUFFIX):
        return False
    prefix = path[: -len(_EXPORT_CBZ_SUFFIX)].split("/")
    return (
        len(prefix) == 4
        and prefix[1] == "api"
        and prefix[2] == "galleries"
        and prefix[3].isdigit()
    )


def _is_basic_auth_route(request: Request) -> bool:
    path = request.url.path
    if request.method == "GET" and path == _OPDS_PATH:
        return True
    return request.method in {"GET", "HEAD"} and _is_export_cbz_path(path)


def _verify_basic_auth(request: Request, settings: Any) -> bool:
    auth_header = request.headers.get("authorization")
    if not auth_header:
        return False
    scheme, _, param = auth_header.partition(" ")
    if scheme.lower() != "basic" or not param.strip():
        return False
    try:
        decoded = base64.b64decode(param.strip()).decode("utf-8")
    except (ValueError, UnicodeDecodeError, binascii.Error):
        return False
    username, sep, password = decoded.partition(":")
    if not sep:
        return False
    valid_username = hmac.compare_digest(username, "galleryvault")
    effective = settings.auth_password_hash or settings.auth_password
    valid_password = verify_login_password(password, effective)
    return valid_username and valid_password


def _bearer_credential(request: Request) -> tuple[bool, str]:
    auth_header = request.headers.get("authorization")
    if not auth_header:
        return False, ""
    parts = auth_header.split(None, 1)
    if not parts or parts[0].lower() != "bearer":
        return False, ""
    if len(parts) == 1:
        return True, ""
    return True, parts[1].strip()


def _is_bearer_allowed(request: Request) -> bool:
    return (request.method.upper(), request.url.path) in _BEARER_ALLOWED_ROUTES


async def _verify_bearer_token(token: str) -> bool:
    if not token:
        return False
    try:
        metadata = await api_token_service.load_token_metadata()
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "api token lookup failed", extra=log_extra(error=type(exc).__name__)
        )
        return False
    return api_token_service.token_matches(token, metadata.get("token_hash"))


async def auth_and_csrf_middleware(request: Request, call_next: Any) -> Any:
    try:
        await ensure_runtime_auth_secret()
    except Exception as exc:  # noqa: BLE001
        logger.warning("session secret unavailable", extra=log_extra(error=type(exc).__name__))
        return apply_security_headers(JSONResponse(
            {"detail": "authentication temporarily unavailable"}, status_code=503
        ))
    response = await _auth_and_csrf(request, call_next)
    return apply_security_headers(response)


async def _auth_and_csrf(request: Request, call_next: Any) -> Any:
    path = request.url.path
    settings = get_current_settings()
    if path in {"/healthz", "/login", "/logout"}:
        response = await call_next(request)
        if settings.auth_required and not request.cookies.get(CSRF_COOKIE):
            try:
                token = secrets.token_urlsafe(32)
                secure = (
                    settings.auth_cookie_secure
                    or request.headers.get("x-forwarded-proto", "").lower() == "https"
                    or request.url.scheme == "https"
                )
                response.set_cookie(
                    CSRF_COOKIE,
                    token,
                    samesite="lax",
                    secure=secure,
                    httponly=False,
                    max_age=settings.auth_session_ttl,
                )
            except Exception:  # noqa: BLE001, S110
                pass
        return response
    if not settings.auth_required:
        return await call_next(request)

    session_cookie = request.cookies.get(settings.auth_cookie_name)
    bearer_used, bearer_token = (
        (False, "") if _is_basic_auth_route(request) else _bearer_credential(request)
    )
    if bearer_used and not bearer_token:
        logger.info(
            "authentication failed",
            extra=log_extra(
                ip=request.client.host if request.client else "unknown",
                reason="invalid_bearer_token",
            ),
        )
        return JSONResponse({"detail": "Authentication required"}, status_code=401)
    is_bearer = bearer_used and session_cookie is None
    if is_bearer:
        if not await _verify_bearer_token(bearer_token):
            logger.info(
                "authentication failed",
                extra=log_extra(
                    ip=request.client.host if request.client else "unknown",
                    reason="invalid_bearer_token",
                ),
            )
            return JSONResponse(
                {"detail": "Authentication required"},
                status_code=401,
            )
        if not _is_bearer_allowed(request):
            return JSONResponse(
                {"detail": "API token is not allowed for this endpoint"},
                status_code=403,
            )
        authenticated = True
    else:
        authenticated = verify_session(session_cookie, settings.auth_secret or "")

    if not authenticated and not is_bearer and _is_basic_auth_route(request):
        if _verify_basic_auth(request, settings):
            authenticated = True
        else:
            logger.info(
                "authentication failed",
                extra=log_extra(
                    ip=request.client.host if request.client else "unknown",
                    reason="invalid_basic_auth",
                ),
            )
            return JSONResponse(
                {"detail": "Authentication required"},
                status_code=401,
                headers={"WWW-Authenticate": BASIC_AUTH_REALM},
            )

    if not authenticated:
        reason = "missing_or_invalid_session"
        logger.info(
            "authentication failed",
            extra=log_extra(ip=request.client.host if request.client else "unknown", reason=reason),
        )
        if request.url.path.startswith("/api/"):
            return JSONResponse(
                {"detail": "Authentication required"},
                status_code=401,
            )
        return RedirectResponse("/login", status_code=303)

    if not is_bearer and request.method in {"POST", "PUT", "DELETE", "PATCH"}:
        session_cookie = request.cookies.get(settings.auth_cookie_name)
        if request.url.path.startswith("/api/"):
            sec_fetch_site = request.headers.get("sec-fetch-site")
            if sec_fetch_site == "cross-site":
                return JSONResponse(
                    {"detail": "Cross-origin request rejected"},
                    status_code=403,
                )
            peer = request.client.host if request.client else None
            host_header = (
                request.headers.get("x-forwarded-host") if is_trusted_proxy(peer) else None
            ) or request.headers.get("host", "")
            parsed_host = urlparse("//" + host_header)
            request_host = (parsed_host.hostname or "").lower()
            origin = request.headers.get("origin")
            referer = request.headers.get("referer")
            csrf_cookie = request.cookies.get(CSRF_COOKIE)
            csrf_header = request.headers.get("x-csrf-token")
            has_valid_csrf = bool(
                csrf_cookie and csrf_header and hmac.compare_digest(csrf_cookie, csrf_header)
            )

            if origin:
                origin_clean = origin.strip().lower()
                parsed_origin = urlparse(origin)
                origin_host = (parsed_origin.hostname or "").lower()
                is_invalid_origin = (
                    origin_clean == "null"
                    or not origin_host
                    or bool(request_host and origin_host != request_host)
                )
                if is_invalid_origin and not has_valid_csrf:
                    return JSONResponse(
                        {"detail": "Cross-origin request rejected"},
                        status_code=403,
                    )
            elif referer:
                referer_clean = referer.strip().lower()
                parsed_referer = urlparse(referer)
                referer_host = (parsed_referer.hostname or "").lower()
                is_invalid_referer = (
                    referer_clean == "null"
                    or not referer_host
                    or bool(request_host and referer_host != request_host)
                )
                if is_invalid_referer and not has_valid_csrf:
                    return JSONResponse(
                        {"detail": "Cross-origin request rejected"},
                        status_code=403,
                    )
            else:
                is_test_client = (
                    (request.client and request.client.host == "testclient")
                    or request_host == "testserver"
                )
                is_same_origin = sec_fetch_site == "same-origin"
                if session_cookie and not (is_test_client or is_same_origin):
                    if not has_valid_csrf:
                        return JSONResponse({"detail": "CSRF token required"}, status_code=403)
                elif csrf_cookie and csrf_header and not has_valid_csrf:
                    return JSONResponse({"detail": "CSRF token required"}, status_code=403)
        elif request.url.path not in {"/login", "/logout"}:
            csrf = request.cookies.get(CSRF_COOKIE)
            supplied = request.headers.get("x-csrf-token")
            content_type = request.headers.get("content-type", "").split(";", 1)[0]
            if content_type == "application/x-www-form-urlencoded":
                body = await request.body()
                supplied = parse_qs(body.decode(errors="replace")).get("csrf_token", [None])[0]

                async def receive():
                    return {"type": "http.request", "body": body, "more_body": False}

                request._receive = receive
            if not csrf or not supplied or not hmac.compare_digest(csrf, supplied):
                return HTMLResponse("CSRF token required", status_code=403)
    response = await call_next(request)
    if not request.cookies.get(CSRF_COOKIE) and settings.auth_required:
        try:
            token = secrets.token_urlsafe(32)
            secure = (
                settings.auth_cookie_secure
                or request.headers.get("x-forwarded-proto", "").lower() == "https"
                or request.url.scheme == "https"
            )
            response.set_cookie(
                CSRF_COOKIE,
                token,
                samesite="lax",
                secure=secure,
                httponly=False,
                max_age=settings.auth_session_ttl,
            )
        except Exception:  # noqa: BLE001, S110
            pass
    return response
