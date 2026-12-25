from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

_SENSITIVE_KEYS = {
    "password",
    "current",
    "auth_secret",
    "encryption_key",
    "secret",
    "token",
    "bot_token",
    "telegram_bot_token",
    "api_token",
    "ipb_pass_hash",
    "ipb_member_id",
    "ipb_session_id",
    "igneous",
    "star",
    "api_key",
    "authorization",
    "proxy-authorization",
    "refresh_token",
    "cookie",
    "set-cookie",
    "access_token",
    "client_secret",
    "auth_code",
}

_CREDENTIAL_REQUEST_FIELDS = frozenset(
    {
        "current",
        "new",
        "password",
        "current_password",
        "api_token",
        "telegram_bot_token",
        "exhentai_cookies",
        "ipb_member_id",
        "ipb_pass_hash",
        "igneous",
        "http_proxy",
        "socks5_proxy",
    }
)

_COOKIE = re.compile(
    r"(?i)\b(ipb_pass_hash|ipb_member_id|ipb_session_id|igneous|star|sk)=([^;\s&'\"\\,)}\]]+)"
)
_TELEGRAM_BOT_PATH = re.compile(
    r"(?i)(api\.telegram\.org(?::\d+)?/(?:file/)?bot)(?!\*\*\*)[^/\s'\"?#\\{]+"
)
_TELEGRAM_TOKEN = re.compile(r"(?<!\d)\d{8,11}(?::|%3[Aa])[A-Za-z0-9_-]{30,}")
_BEARER = re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9_\-.~+/=]{16,}")
_AUTHORIZATION = re.compile(
    r"(?i)(authorization['\"]?\s*[:=,]\s*b?['\"]?(?:basic|bearer)\s+)(?!\*\*\*)[^\s'\",;\\]+"
)
_URL_PARAM = re.compile(
    r"(?i)\b((?:[a-z0-9_]+_)?(?:token|secret|password|key|auth_code))=([^;&'\"\s#\\]+)"
)
_SECRET_NAME = (
    r"(?:(?:[a-z0-9]+_)*(?:token|secret|password|pass_hash|member_id|session_id)|igneous)"
)
_QUOTED_VALUE = re.compile(
    rf"(?i)((?:\b{_SECRET_NAME}=|['\"]{_SECRET_NAME}\\?['\"]\s*:\s*)b?\\?(['\"]))"
    r"(?:(?!\\?\2)[^\n])+"
)
_URL_USERINFO = re.compile(r"(://)(?!\*\*\*@)[^\s/?#'\"<>\\]+@")
_PY_BYTES = r"b(?:'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\")"
_SOCKS_AUTH = re.compile(rf"\bauth=\({_PY_BYTES}, {_PY_BYTES}\)")


def _redact_text(text: str) -> str:
    lowered = text.lower()
    has_assignment = "=" in text
    has_quote = "'" in text or '"' in text
    if "api.telegram.org" in lowered:
        text = _TELEGRAM_BOT_PATH.sub(r"\1***:TOKEN***", text)
    if ":" in text or "%3" in lowered:
        text = _TELEGRAM_TOKEN.sub("***:TOKEN***", text)
    if "://" in text and "@" in text:
        text = _URL_USERINFO.sub(r"\1***@", text)
    if "bearer" in lowered:
        text = _BEARER.sub(r"\1***", text)
    if "authorization" in lowered:
        text = _AUTHORIZATION.sub(r"\1***", text)
    if has_assignment and "auth=(" in text:
        text = _SOCKS_AUTH.sub("auth=(***)", text)
    if has_quote and (has_assignment or ":" in text):
        text = _QUOTED_VALUE.sub(r"\1***", text)
    if has_assignment:
        text = _COOKIE.sub(r"\1=***", text)
        text = _URL_PARAM.sub(r"\1=***", text)
    return text


def mask_sensitive(value: Any) -> Any:
    if isinstance(value, str):
        return _redact_text(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for k, v in value.items():
            if str(k).lower() in _SENSITIVE_KEYS:
                sanitized[k] = "***" if v is not None else None
            else:
                sanitized[k] = mask_sensitive(v)
        return sanitized
    if isinstance(value, (list, tuple)):
        masked_list = [mask_sensitive(item) for item in value]
        return type(value)(masked_list) if isinstance(value, tuple) else masked_list
    text, shown = str(value), repr(value)
    if _redact_text(text) == text and _redact_text(shown) == shown:
        return value
    return _redact_text(text)


def _hide_credential_fields(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: "***"
            if k in _CREDENTIAL_REQUEST_FIELDS and v is not None
            else _hide_credential_fields(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_hide_credential_fields(item) for item in value]
    return value


def redact_validation_errors(errors: Sequence[Any]) -> list[dict[str, Any]]:
    redacted: list[dict[str, Any]] = []
    for error in errors:
        item = dict(error)
        if "input" in item:
            loc, value = tuple(item.get("loc", ())), item["input"]
            unparsed_body = loc == ("body",) and isinstance(value, (str, bytes))
            credential_value = item.get("type") != "missing" and any(
                part in _CREDENTIAL_REQUEST_FIELDS for part in loc
            )
            item["input"] = (
                "***" if unparsed_body or credential_value else _hide_credential_fields(value)
            )
        redacted.append(item)
    return redacted
