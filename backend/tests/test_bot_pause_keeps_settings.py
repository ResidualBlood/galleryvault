from __future__ import annotations

import asyncio
from typing import Any, Self

import pytest
from fastapi.testclient import TestClient

from galleryvault.app.main import app
from galleryvault.app.state import app_state
from galleryvault.auth import hash_password
from galleryvault.config import Settings
from galleryvault.services.settings_service import update_runtime_settings
from galleryvault.services.telegram_bot import TelegramBotService

OLD_PASSWORD = "old-admin-pass"
NEW_PASSWORD = "new-admin-pass"


class _Session:
    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> bool:
        return False

    def begin(self) -> _Session:
        return self

    async def commit(self) -> None:
        pass

    async def rollback(self) -> None:
        pass


class _Notifier:
    async def send_message(self, text: str, chat_id: Any = None, **_: Any) -> bool:
        return True


@pytest.fixture
def persisted(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    stored: dict[str, Any] = {"keep": 1}

    class Repo:
        def __init__(self, _session: object) -> None:
            pass

        async def patch(self, changes: dict[str, Any], remove: Any = ()) -> None:
            stored.update(changes)

        async def save_extra(self, value: dict[str, Any]) -> None:
            pass

    from galleryvault.app.routers import auth as auth_router

    monkeypatch.setattr("galleryvault.db.repository.SettingsRepository", Repo)
    monkeypatch.setattr(auth_router, "SettingsRepository", Repo)
    return stored


@pytest.fixture
def running(persisted: dict[str, Any]) -> TelegramBotService:
    settings = Settings(
        auth_required=True,
        auth_secret="secret-at-bot-start",
        auth_password_hash=hash_password(OLD_PASSWORD),
        telegram_bot_token="tok",
        telegram_allowed_user_ids=[7],
        telegram_chat_ids=["7"],
        page_concurrency=4,
        global_paused=False,
    )
    app_state.settings = settings
    app.state.settings = settings
    app_state.session_factory = _Session
    return TelegramBotService(settings, client=None, queue=None, notifier=_Notifier())


async def _send(bot: TelegramBotService, text: str) -> None:
    await bot.handle_update(
        {"message": {"from": {"id": 7}, "chat": {"id": 7}, "text": text}}
    )


def _login(client: TestClient, password: str) -> bool:
    client.cookies.clear()
    response = client.post("/login", data={"password": password}, follow_redirects=False)
    return "error=1" not in response.headers["location"]


def _session_accepted(cookie: str) -> bool:
    client = TestClient(app)
    client.cookies.set("galleryvault_session", cookie)
    return client.get("/api/auth/session").status_code == 200


@pytest.mark.parametrize("command", ["/pause", "/resume"])
def test_bot_command_keeps_changed_password(
    running: TelegramBotService, persisted: dict[str, Any], command: str
) -> None:
    client = TestClient(app)
    assert _login(client, OLD_PASSWORD)
    old_session = client.cookies["galleryvault_session"]
    assert _session_accepted(old_session)

    changed = client.post(
        "/api/auth/change-password",
        json={"current": OLD_PASSWORD, "new": NEW_PASSWORD},
    )
    assert changed.status_code == 204
    new_session = changed.cookies["galleryvault_session"]

    asyncio.run(_send(running, command))

    accepted = {
        "old_session": _session_accepted(old_session),
        "new_session": _session_accepted(new_session),
        "old_password": _login(client, OLD_PASSWORD),
        "new_password": _login(client, NEW_PASSWORD),
    }
    assert accepted == {
        "old_session": False,
        "new_session": True,
        "old_password": False,
        "new_password": True,
    }
    assert app_state.settings.global_paused is (command == "/pause")


async def test_bot_pause_resume_keeps_other_changes_and_persists(
    running: TelegramBotService, persisted: dict[str, Any]
) -> None:
    update_runtime_settings({"page_concurrency": 9, "library_roots": ["/changed"]})

    await _send(running, "/pause")
    assert app_state.settings.global_paused is True
    assert persisted == {"keep": 1, "global_paused": True}

    await _send(running, "/resume")
    assert app_state.settings.global_paused is False
    assert persisted == {"keep": 1, "global_paused": False}

    assert app_state.settings.page_concurrency == 9
    assert app_state.settings.library_roots == ["/changed"]


async def test_resume_applies_to_bot_started_while_paused(
    running: TelegramBotService, monkeypatch: pytest.MonkeyPatch
) -> None:
    paused_snapshot = running.settings.model_copy(update={"global_paused": True})
    app_state.settings = paused_snapshot
    notifier = _Notifier()
    bot = TelegramBotService(paused_snapshot, client=None, queue=None, notifier=notifier)
    scans: list[str] = []
    monkeypatch.setattr(
        "galleryvault.services.scan_worker.run_scan", lambda *_, **__: _noop()
    )
    monkeypatch.setattr(
        "galleryvault.app.dependencies.spawn_task", lambda coro, name: scans.append(coro.close() or name)
    )

    await _send(bot, "/resume")
    await _send(bot, "/scan")

    assert len(scans) == 1


async def _noop() -> None:
    return None


@pytest.mark.parametrize("loaded_at_startup", [True, False])
def test_reading_settings_applies_database_only_without_startup_load(
    running: TelegramBotService,
    monkeypatch: pytest.MonkeyPatch,
    loaded_at_startup: bool,
) -> None:
    from galleryvault.app import lifespan
    from galleryvault.app.routers import settings as settings_router

    database = {"global_paused": False, "page_concurrency": 4}

    class StartupRepo:
        def __init__(self, _session: object) -> None:
            pass

        async def get(self) -> dict[str, Any]:
            return dict(database)

    class StaleRead:
        async def get_persisted_settings(self) -> dict[str, Any]:
            return dict(database)

        def get_public_settings(self) -> dict[str, Any]:
            return {}

    monkeypatch.setattr(lifespan, "SettingsRepository", StartupRepo)
    monkeypatch.setitem(
        app.dependency_overrides, settings_router.get_settings_service, StaleRead
    )
    if loaded_at_startup:
        asyncio.run(lifespan.load_persisted_settings())
    client = TestClient(app)
    assert _login(client, OLD_PASSWORD)
    update_runtime_settings({"page_concurrency": 9})
    asyncio.run(_send(running, "/pause"))

    assert client.get("/api/settings").status_code == 200

    assert app_state.settings.global_paused is loaded_at_startup
    assert app_state.settings.page_concurrency == (9 if loaded_at_startup else 4)


async def test_setting_changed_while_bot_persists_is_not_lost(
    running: TelegramBotService, monkeypatch: pytest.MonkeyPatch
) -> None:
    writing = asyncio.Event()
    release = asyncio.Event()

    class SlowRepo:
        def __init__(self, _session: object) -> None:
            pass

        async def patch(self, changes: dict[str, Any], remove: Any = ()) -> None:
            writing.set()
            await release.wait()

    monkeypatch.setattr("galleryvault.db.repository.SettingsRepository", SlowRepo)
    update_runtime_settings({"page_concurrency": 9})

    pausing = asyncio.create_task(_send(running, "/pause"))
    await asyncio.wait_for(writing.wait(), timeout=5)
    update_runtime_settings({"download_concurrency": 7})
    release.set()
    await pausing

    assert app_state.settings.global_paused is True
    assert app_state.settings.page_concurrency == 9
    assert app_state.settings.download_concurrency == 7
