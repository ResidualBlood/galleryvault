from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

from ...logging import log_extra
from ..exceptions import EhClientUnavailableError

logger = logging.getLogger(__name__)

_MAX_DRAIN_WAIT_SECONDS = 900.0


class EhClientManager:
    def __init__(
        self,
        client_getter: Callable[[], Any | None] | None = None,
        settings_getter: Callable[[], Any] | None = None,
        client_factory: Callable[[Any], Any] | None = None,
    ) -> None:
        self._client_getter = client_getter
        self._settings_getter = settings_getter
        self._client_factory = client_factory
        self._active_client: Any | None = None
        self._active_generation: int = 0
        self._retiring_clients: set[Any] = set()
        self._retire_tasks: set[asyncio.Task[Any]] = set()

    @property
    def active_generation(self) -> int:
        return self._active_generation

    @property
    def retiring_clients(self) -> set[Any]:
        return self._retiring_clients

    def update_client(self, new_client: Any) -> None:
        old_client = self._active_client
        if old_client is None:
            old_client = self._get_active_client()

        self._active_client = new_client
        self._active_generation += 1

        if old_client is not None and old_client is not new_client:
            self.retire_client(old_client)

    def retire_client(self, client: Any, delay: float | None = None) -> None:
        if client is None:
            return
        self._retiring_clients.add(client)
        grace = 120.0 if delay is None else float(delay)

        async def _drain_and_close() -> None:
            try:
                if grace > 0:
                    await asyncio.sleep(grace)
                deadline = time.monotonic() + _MAX_DRAIN_WAIT_SECONDS
                while (
                    int(getattr(client, "in_flight_requests", 0) or 0) > 0
                    and time.monotonic() < deadline
                ):
                    await asyncio.sleep(1.0)
                in_flight = int(getattr(client, "in_flight_requests", 0) or 0)
                if in_flight > 0:
                    logger.warning(
                        "Closing retired EhClient with transfers still in flight",
                        extra=log_extra(in_flight=in_flight),
                    )
                if hasattr(client, "aclose"):
                    await client.aclose()
                elif hasattr(client, "close"):
                    res = client.close()
                    if hasattr(res, "__await__"):
                        await res
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Error closing retired EhClient",
                    extra=log_extra(error=str(exc)),
                )
            finally:
                self._retiring_clients.discard(client)

        try:
            from ..dependencies import spawn_task

            task = spawn_task(_drain_and_close(), "retire eh_client")
            if task is None:
                logger.warning(
                    "No task runner for retired EhClient; spawning directly"
                )
                self._spawn_retire_task(_drain_and_close)
            else:
                self._track_retire_task(task)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Failed to schedule retired EhClient close, spawning directly",
                extra=log_extra(error=str(exc)),
            )
            self._spawn_retire_task(_drain_and_close)

    def _track_retire_task(self, task: asyncio.Task[Any]) -> None:
        self._retire_tasks.add(task)
        task.add_done_callback(self._retire_tasks.discard)

    def _spawn_retire_task(self, coro_fn: Callable[[], Any]) -> None:
        coroutine = coro_fn()
        try:
            task = asyncio.create_task(coroutine)
        except Exception as exc:  # noqa: BLE001
            close = getattr(coroutine, "close", None)
            if callable(close):
                close()
            logger.warning(
                "Could not start retired EhClient close task",
                extra=log_extra(error=str(exc)),
            )
            return
        self._track_retire_task(task)

    def _get_active_client(self) -> Any | None:
        if self._active_client is not None:
            return self._active_client
        if self._client_getter is not None:
            return self._client_getter()
        try:
            from ..state import app_state

            return app_state.eh_client
        except Exception:  # noqa: BLE001
            return None

    def _get_settings(self) -> Any:
        if self._settings_getter is not None:
            return self._settings_getter()
        from ...config import get_settings
        from ..state import app_state

        if app_state.settings is not None:
            return app_state.settings
        return get_settings()

    def _create_temp_client(self, settings: Any) -> Any:
        if self._client_factory is not None:
            return self._client_factory(settings)
        from ...services.eh_client import EhClient

        return EhClient(settings)

    def is_configured(self) -> bool:
        try:
            settings = self._get_settings()
            cookies = getattr(settings, "exhentai_cookies", None)
            return bool(cookies)
        except Exception:  # noqa: BLE001, S110
            pass
        return False

    def get_client(self) -> Any:
        client = self._get_active_client()
        if client is not None:
            return client
        raise EhClientUnavailableError("Persistent EhClient is not initialized")

    @asynccontextmanager
    async def client_context(self) -> AsyncIterator[Any]:
        active = self._get_active_client()
        if active is not None:
            yield active
            return

        settings = self._get_settings()
        try:
            temp_client = self._create_temp_client(settings)
        except Exception as exc:
            logger.error("Failed to instantiate temporary EhClient", extra=log_extra(error=str(exc)))
            raise EhClientUnavailableError(f"Could not initialize EhClient: {exc}") from exc

        try:
            if hasattr(temp_client, "__aenter__"):
                async with temp_client as client:
                    yield client
            else:
                try:
                    yield temp_client
                finally:
                    if hasattr(temp_client, "aclose"):
                        await temp_client.aclose()
                    elif hasattr(temp_client, "close"):
                        res = temp_client.close()
                        if hasattr(res, "__await__"):
                            await res
        except Exception as exc:
            if not isinstance(exc, EhClientUnavailableError):
                logger.debug("Error during EhClient context operation", extra=log_extra(error=str(exc)))
            raise
