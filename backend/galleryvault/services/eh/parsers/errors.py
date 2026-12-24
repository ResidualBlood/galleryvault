from __future__ import annotations

import re

__all__ = [
    'IMAGE_LIMIT_PLAIN_RE',
    'IMAGE_LIMIT_RE',
    'IMAGE_LIMIT_SIMPLE_RE',
    '_FAVORITES_AUTH_FAILURE_MARKERS',
    '_FAVORITES_PAGE_FAVCAT_RE',
    '_UCONFIG_LOGIN_FAILURE_MARKERS',
    '_UCONFIG_POSITIVE_MARKERS',
    'ArchiveExpiredError',
    'EhAuthRequiredError',
    'EhBannedError',
    'EhChallengeError',
    'EhClientError',
    'EhGpRequiredError',
    'EhImageSlowError',
    'EhParseError',
    'EhQuotaExceededError',
    'GalleryGoneError',
    'GalleryReplacedError',
    '_favorites_page_favcats',
    '_is_auth_failure_page',
    '_is_exhentai_org_host',
    '_is_favorites_auth_failure_page',
    '_is_ip_banned_page',
    '_is_uconfig_page',
    'parse_ban_seconds',
    'parse_login_state',
]


IMAGE_LIMIT_RE = re.compile(
    r"You are currently at\s*<[^>]*>\s*([0-9][0-9,]*)\s*</[^>]*>\s*towards\s+(?:your\s+account\s+)?a?\s*limit of\s*<[^>]*>\s*([0-9][0-9,]*)\s*</",
    re.IGNORECASE,
)
IMAGE_LIMIT_SIMPLE_RE = re.compile(r"Image Limit[^0-9]*([0-9][0-9,]*)\s*/\s*([0-9][0-9,]*)", re.IGNORECASE)
IMAGE_LIMIT_PLAIN_RE = re.compile(
    r"You are currently at\s*([0-9][0-9,]*)\s*towards\s+(?:your\s+account\s+)?a?\s*limit of\s*([0-9][0-9,]*)",
    re.IGNORECASE,
)


class EhClientError(RuntimeError):
    pass


class EhImageSlowError(EhClientError):
    """A single image download was aborted because its H@H node was too slow.

    Raised when a transfer never reaches a usable throughput (or exceeds the
    total wall-clock budget) but the connection stayed alive — a trickling node
    that would otherwise hold a download worker for many minutes.  Callers
    should back off and retry the page rather than re-hitting the node in a
    tight loop.
    """


class ArchiveExpiredError(EhClientError):
    pass


class GalleryGoneError(EhClientError):
    """The gallery no longer exists on ExHentai (HTTP 404).

    Local folders for deleted galleries will never sync successfully, so callers
    should treat this as terminal (skip) rather than a transient failure.
    """


class GalleryReplacedError(EhClientError):
    def __init__(
        self,
        old_gid: int,
        new_gid: int,
        new_token: str,
        title: str | None = None,
        title_jpn: str | None = None,
    ) -> None:
        super().__init__(f"gallery {old_gid} replaced by {new_gid}")
        self.old_gid = old_gid
        self.new_gid = new_gid
        self.new_token = new_token
        self.title = title
        self.title_jpn = title_jpn


class EhParseError(EhClientError):
    pass


class EhChallengeError(EhClientError):
    """ExHentai 302 temporary anti-abuse / remoteapi.php challenge."""


class EhBannedError(EhClientError):
    """ExHentai answered with its IP-banned page.

    Kept distinct from the generic auth error so online endpoints can pass
    ``state=banned`` through to the client instead of asking the user to
    re-login.
    """


class EhGpRequiredError(EhClientError):
    """The original image costs GP the account does not have; retrying is pointless."""


class EhAuthRequiredError(EhClientError):
    """ExHentai requires a valid session (Sad Panda / expired login)."""


class EhQuotaExceededError(EhClientError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after

    def retry_delay(self, default: float = 60.0, maximum: float = 3600.0) -> float:
        value = self.retry_after if self.retry_after is not None else default
        return max(0.0, min(float(value), float(maximum)))


_FAVORITES_PAGE_FAVCAT_RE = re.compile(
    r"favorites\.php\?[^\"'<>\s]*?favcat=(?P<favcat>\d)", re.IGNORECASE
)
_FAVORITES_AUTH_FAILURE_MARKERS = (
    "sad panda",
    "you must be logged in",
    "expired login session",
    "you are not logged in",
)


def _favorites_page_favcats(body: str) -> set[int]:
    return {int(match.group("favcat")) for match in _FAVORITES_PAGE_FAVCAT_RE.finditer(body or "")}


def _is_favorites_auth_failure_page(body: str) -> bool:
    lowered = (body or "").lower()
    return any(marker in lowered for marker in _FAVORITES_AUTH_FAILURE_MARKERS)


def _is_ip_banned_page(body: str) -> bool:
    return (body or "").lstrip().startswith(("Your IP address", "This IP address"))


_BAN_DURATION_RE = re.compile(r"(\d+)\s*(day|hour|minute|second)", re.IGNORECASE)
_DURATION_SECONDS = {"day": 86400, "hour": 3600, "minute": 60, "second": 1}


def parse_ban_seconds(body: str) -> float | None:
    _, _, tail = (body or "").partition("ban expires in")
    total = sum(
        int(amount) * _DURATION_SECONDS[unit.lower()]
        for amount, unit in _BAN_DURATION_RE.findall(tail[:120])
    )
    return float(total) or None


def _is_auth_failure_page(body: str) -> bool:
    return "Sad Panda" in body


def _is_exhentai_org_host(host: str | None) -> bool:
    if not host:
        return False
    h = host.strip().lower().rstrip(".")
    return h == "exhentai.org" or h.endswith(".exhentai.org")


_UCONFIG_POSITIVE_MARKERS = (
    "uconfig.php",
    "user control panel",
    "user configuration",
    "front page settings",
    "thumbnail size",
    "archiver settings",
    'name="uh"',
    "logged in",
)
_UCONFIG_LOGIN_FAILURE_MARKERS = (
    "expired login session",
    "you are not logged in",
    "you must be logged in",
)


def _is_uconfig_page(body: str) -> bool:
    lowered = (body or "").lower()
    return any(marker in lowered for marker in _UCONFIG_POSITIVE_MARKERS)


def parse_login_state(
    body: str,
    member_id: str = "",
    has_cookies: bool = False,
    *,
    host: str | None = None,
) -> str:
    if _is_ip_banned_page(body):
        return "ip_banned"
    if _is_auth_failure_page(body):
        return "no_exhentai_access"
    if not body or not body.strip():
        return "no_exhentai_access" if _is_exhentai_org_host(host) else "failed"
    lowered = body.lower()
    if any(marker in lowered for marker in _UCONFIG_LOGIN_FAILURE_MARKERS):
        return "not_logged_in"
    if _is_uconfig_page(body):
        return "ok"
    return "failed"