"""Process-wide pause after an ExHentai IP ban or an exhausted image quota.

``banned`` stops every site request; ``quota`` only stops work that spends image
quota.  Deadlines are wall-clock so they can be persisted across restarts.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from typing import Any

from ..eh_parsers import (
    EhBannedError,
    EhClientError,
    EhGpRequiredError,
    EhQuotaExceededError,
    _is_ip_banned_page,
    parse_ban_seconds,
)

BANNED = "banned"
QUOTA = "quota"
_DEFAULT_SECONDS = {BANNED: 3600.0, QUOTA: 1800.0}
_MAX_SECONDS = 7 * 86400.0

_until: dict[str, float] = {}
# Set by work that must stop sending for its own reasons (a download that needs
# quota or has failed); checked once a request holds its slot.
guard: ContextVar[Callable[[], None] | None] = ContextVar("eh_request_guard", default=None)
# Galleries whose tag sync job waits out a pause, with the time it was put off
# to, so that lifting the pause releases only those still waiting for it.
held_jobs: dict[int, datetime] = {}
# Bans of proxy exits switched away from: clients built before the switch still
# leave through them.
exit_bans: dict[str, float] = {}
# ``(kind, until, fresh)``; ``until == 0`` means the pause was lifted by hand.
_listener: Callable[[str, float, bool], None] | None = None


def set_listener(listener: Callable[[str, float, bool], None] | None) -> None:
    global _listener
    _listener = listener


def setting_key(kind: str) -> str:
    return f"eh_cooldown_{kind}_until"


def remaining(*kinds: str) -> float:
    """Seconds left on the longest of ``kinds`` (all kinds when omitted)."""
    now = time.time()
    return max([0.0, *(_until.get(k, 0.0) - now for k in kinds or _DEFAULT_SECONDS)])


def start(kind: str, seconds: float | None = None) -> None:
    """Begin or extend a pause; an existing later deadline is never shortened."""
    now = time.time()
    fresh = _until.get(kind, 0.0) <= now
    until = now + min(seconds or _DEFAULT_SECONDS[kind], _MAX_SECONDS)
    if until <= _until.get(kind, 0.0):
        return
    _until[kind] = until
    if _listener is not None:
        _listener(kind, until, fresh)


def restore(persisted: Mapping[str, Any]) -> None:
    """Reload deadlines saved before a restart."""
    now = time.time()
    for kind in _DEFAULT_SECONDS:
        until = persisted.get(setting_key(kind))
        if isinstance(until, (int, float)) and until > now:
            _until[kind] = min(float(until), now + _MAX_SECONDS)


def until(kind: str) -> float:
    """The wall-clock deadline in force for ``kind``, 0 when there is none."""
    return _until.get(kind, 0.0)


def clear(*kinds: str) -> None:
    """Lift ``kinds`` (all of them when omitted)."""
    for kind in [k for k in kinds or tuple(_until) if k in _until]:
        del _until[kind]
        if _listener is not None:
            _listener(kind, 0.0, False)


def exit_of(settings: Any) -> str:
    """The proxy ``settings`` leave through, ``""`` when connecting directly."""
    proxy = getattr(settings, "socks5_proxy", None) or getattr(settings, "http_proxy", None)
    return str(proxy or "")


def switch_exit(old: str, new: str) -> None:
    """The proxy changed: pauses belong to the exit they were met on."""
    now = time.time()
    if _until.get(BANNED, 0.0) > now:
        exit_bans[old] = _until[BANNED]
    clear()
    left = exit_bans.get(new, 0.0) - now
    if left > 0:
        start(BANNED, left)


def check_guard() -> None:
    check = guard.get()
    if check is not None:
        check()


@contextmanager
def needs_quota() -> Iterator[None]:
    """Requests sent within must also stop once the image quota runs out."""
    outer = guard.get()

    def _check() -> None:
        raise_if_blocked(QUOTA)
        if outer is not None:
            outer()

    token = guard.set(_check)
    try:
        yield
    finally:
        guard.reset(token)


def banned_error(seconds: float | None = None) -> EhBannedError:
    minutes = int((remaining(BANNED) if seconds is None else seconds) // 60) + 1
    return EhBannedError(f"ExHentai IP address is banned; paused for about {minutes} min")


def raise_if_blocked(*kinds: str) -> None:
    """Refuse to send a request while one of ``kinds`` is paused."""
    if BANNED in kinds and remaining(BANNED):
        raise banned_error()
    if QUOTA in kinds and remaining(QUOTA):
        raise EhQuotaExceededError(
            "ExHentai image limit reached; paused", retry_after=remaining(QUOTA)
        )


def quota_hit(message: str, retry_after: float | None = None) -> EhQuotaExceededError:
    start(QUOTA, retry_after)
    return EhQuotaExceededError(message, retry_after=retry_after)


def error_for_body(body: str) -> EhClientError | None:
    """Classify a plain-text refusal that ExHentai sends instead of content."""
    head = (body or "").lstrip()[:600]
    if _is_ip_banned_page(head):
        seconds = parse_ban_seconds(head)
        start(BANNED, seconds + 60 if seconds else None)
        return banned_error()
    if head.startswith("You have exceeded your image") or "reached the image limit" in head:
        return quota_hit("ExHentai image limit reached")
    if "requires GP" in head:
        return EhGpRequiredError(
            "original download requires GP and the balance is insufficient; "
            "retry later or download the resample"
        )
    return None
