from __future__ import annotations

from collections.abc import Generator
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from galleryvault.app.dependencies import get_current_settings, get_session
from galleryvault.app.main import app
from galleryvault.auth import create_session
from galleryvault.db.repositories.galleries import GalleryRepository


@pytest.fixture
def auth_client() -> Generator[TestClient, None, None]:
    settings = get_current_settings()
    secret = settings.auth_secret or "test-auth-secret"
    token = create_session(secret, settings.auth_session_ttl)

    mock_session = MagicMock()
    mock_session.in_transaction = MagicMock(return_value=True)
    mock_session.commit = AsyncMock()
    mock_session.rollback = AsyncMock()

    async def override_get_session():
        yield mock_session

    app.dependency_overrides[get_session] = override_get_session
    client = TestClient(app, cookies={settings.auth_cookie_name: token})
    try:
        yield client
    finally:
        app.dependency_overrides.pop(get_session, None)


def test_clear_endpoints_require_auth() -> None:
    client = TestClient(app)
    resp_hist = client.delete("/api/history")
    assert resp_hist.status_code == 401

    resp_prog = client.delete("/api/galleries/progress")
    assert resp_prog.status_code == 401


@pytest.mark.parametrize("query_param", ["", "?confirm=false", "?confirm=0"])
def test_clear_history_requires_confirm(auth_client: TestClient, query_param: str) -> None:
    resp = auth_client.delete(f"/api/history{query_param}")
    assert resp.status_code == 400
    assert "confirm=true is required" in resp.json().get("detail", "")


def test_clear_history_success(auth_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    mock_clear = AsyncMock(return_value=None)
    monkeypatch.setattr(GalleryRepository, "clear_history", mock_clear)

    resp = auth_client.delete("/api/history?confirm=true")
    assert resp.status_code == 204
    assert mock_clear.await_count == 1


@pytest.mark.parametrize("query_param", ["", "?confirm=false", "?confirm=0"])
def test_clear_progress_requires_confirm(auth_client: TestClient, query_param: str) -> None:
    resp = auth_client.delete(f"/api/galleries/progress{query_param}")
    assert resp.status_code == 400
    assert "confirm=true is required" in resp.json().get("detail", "")


def test_clear_progress_success(auth_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    mock_clear = AsyncMock(return_value=None)
    monkeypatch.setattr(GalleryRepository, "clear_progress", mock_clear)

    resp = auth_client.delete("/api/galleries/progress?confirm=true")
    assert resp.status_code == 204
    assert mock_clear.await_count == 1


@pytest.mark.asyncio
async def test_get_history_returns_cover_url_only_for_active_galleries_with_pages() -> None:
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from galleryvault.services.reading import ReadingDeps, get_history

    now = datetime(2026, 12, 25, 1, 0, tzinfo=UTC)
    history_rows = [
        SimpleNamespace(gallery_id=10, current_page=2, total_pages=10, last_read_at=now),
        SimpleNamespace(gallery_id=11, current_page=1, total_pages=8, last_read_at=now),
        SimpleNamespace(gallery_id=12, current_page=0, total_pages=0, last_read_at=now),
        SimpleNamespace(gallery_id=13, current_page=1, total_pages=6, last_read_at=now),
    ]
    galleries = [
        SimpleNamespace(
            id=10,
            gid=90010,
            title="Active Gallery",
            title_jpn=None,
            category="doujinshi",
            page_count=10,
            trashed_at=None,
        ),
        SimpleNamespace(
            id=11,
            gid=90011,
            title="Trashed Gallery",
            title_jpn=None,
            category="manga",
            page_count=8,
            trashed_at=now,
        ),
        SimpleNamespace(
            id=12,
            gid=90012,
            title="Empty Gallery",
            title_jpn=None,
            category="misc",
            page_count=0,
            trashed_at=None,
        ),
    ]
    repo = SimpleNamespace(
        history_page=AsyncMock(return_value=(4, history_rows)),
        find_by_ids=AsyncMock(return_value=galleries),
    )
    deps = ReadingDeps(
        gallery_repo=lambda _session: repo,
        gallery_page_count=AsyncMock(),
        display_title=lambda g: g.title,
    )

    payload = await get_history(page=1, page_size=24, session=MagicMock(), deps=deps)
    by_id = {item["gallery_id"]: item for item in payload["items"]}
    assert by_id[10]["cover_url"] == "/api/galleries/10/thumb/0"
    assert by_id[11]["cover_url"] is None
    assert by_id[12]["cover_url"] is None
    assert by_id[13]["cover_url"] is None
