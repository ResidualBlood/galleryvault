from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from ...app.state import app_state


@dataclass
class DownloadWorkerPool:
    events: set[asyncio.Event] = field(default_factory=set)
    tasks: list[asyncio.Task] = field(default_factory=list)
    target: int = 2


pool = DownloadWorkerPool()

_worker_events = pool.events


def _get_background_session_factory() -> Any:
    return getattr(app_state, "background_session_factory", None) or app_state.session_factory


def notify_new_task() -> None:
    for ev in list(pool.events):
        ev.set()
