from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

__all__ = ["LibraryDeps"]


@dataclass(frozen=True)
class LibraryDeps:
    repo_factory: Callable[[Any], Any]
    serialize_summary: Callable[..., dict[str, Any]] | None = None
    attr: Callable[[Any, str, Any], Any] | None = None
    delete_local: Callable[..., Awaitable[list[dict[str, Any]]]] | None = None
    record_delete_log: Callable[[list[dict[str, Any]], bool], None] | None = None
