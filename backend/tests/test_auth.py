import base64
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from galleryvault.app.main import app
from galleryvault.auth import create_session, hash_password, verify_password, verify_session
from galleryvault.services.tag_sync import GalleryGidMissing, TagSyncResult


@pytest.fixture
def client() -> TestClient:
    from galleryvault.app.state import app_state

    original = app_state.settings or app.state.settings
    updated = original.model_copy(
        update={
            "auth_secret": "unit-test-secret",
            "auth_password_hash": hash_password("correct horse"),
            "auth_password": None,
        }
    )
    app_state.settings = updated
    app.state.settings = updated
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app_state.settings = original
        app.state.settings = original


@pytest.fixture(autouse=True)
def db_isolated() -> None:
    pass


def test_password_hash_and_verify() -> None:
    encoded = hash_password("secret")
    assert encoded.startswith("pbkdf2_sha256$")
    assert verify_password("secret", encoded)
    assert not verify_password("wrong", encoded)


def test_verify_login_password_none_rejects_default() -> None:
    from galleryvault.auth import verify_login_password

    assert verify_login_password("p1a2s3s4", None) is False
    assert verify_login_password("p1a2s3s4", "") is False
    assert verify_login_password("wrong_password", None) is False


def test_uninitialized_login_accepts_only_default_password(client: TestClient) -> None:
    from galleryvault.app.main import app
    from galleryvault.app.state import app_state

    original = app_state.settings or app.state.settings
    updated = original.model_copy(
        update={
            "auth_required": True,
            "auth_secret": "unit-test-secret",
            "auth_password": None,
            "auth_password_hash": None,
        }
    )
    app_state.settings = updated
    app.state.settings = updated
    try:
        successful = client.post(
            "/login", data={"password": "p1a2s3s4"}, follow_redirects=False
        )
        assert successful.status_code == 303
        assert successful.headers["location"] == "/"
        assert "galleryvault_session" in successful.headers.get("set-cookie", "")
        assert client.get("/api/auth/session").json()["must_change_password"] is True

        failed = client.post("/login", data={"password": "wrong"}, follow_redirects=False)
        assert failed.status_code == 303
        assert "error=1" in failed.headers["location"]
    finally:
        app_state.settings = original
        app.state.settings = original


def test_session_expiry_and_tampering() -> None:
    expired = create_session("secret", -1)
    valid = create_session("secret", 60)
    assert not verify_session(expired, "secret")
    assert verify_session(valid, "secret")
    assert not verify_session(valid + "x", "secret")
    assert not verify_session(valid, "other-secret")


def test_protected_api_and_login_flow(client: TestClient) -> None:
    assert client.get("/api/galleries").status_code == 401
    failed = client.post("/login", data={"password": "wrong"}, follow_redirects=False)
    assert failed.status_code == 303 and "error=1" in failed.headers["location"]
    successful = client.post("/login", data={"password": "correct horse"}, follow_redirects=False)
    assert successful.status_code == 303
    cookie = successful.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie
    assert client.get("/").status_code == 404
    assert client.get("/login", follow_redirects=False).status_code == 303


def test_tag_sync_requires_authentication(client: TestClient) -> None:
    assert client.post("/api/galleries/7/sync-tags").status_code == 401


def test_tag_sync_success_and_upstream_failure_are_safe(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from galleryvault.app.routers import galleries as galleries_router
    from galleryvault.app.state import app_state

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        def begin(self):
            return self

    class Service:
        def __init__(self, client, repository):
            pass

        async def fetch_plan(self, identifier: int) -> dict[str, object]:
            if identifier == 7:
                return {"gid": 42, "title": "title", "source": "network"}
            if identifier == 8:
                raise GalleryGidMissing("Gallery has no ExHentai gid")
            raise RuntimeError("cookie=secret-token")

        async def apply_plan(self, identifier: int, plan: dict[str, object]) -> int:
            return 2

        async def sync(self, identifier: int):
            if identifier == 7:
                return TagSyncResult(42, "title", 2, datetime.now(UTC))
            if identifier == 8:
                raise GalleryGidMissing("Gallery has no ExHentai gid")
            raise RuntimeError("cookie=secret-token")

    orig_factory = app_state.session_factory
    orig_client = app_state.eh_client
    app_state.session_factory = lambda: Session()
    app_state.eh_client = object()
    monkeypatch.setattr(galleries_router, "TagSyncService", Service)
    try:
        client.cookies.set("galleryvault_session", create_session("unit-test-secret", 60))
        success = client.post("/api/galleries/7/sync-tags")
        assert success.status_code == 200
        assert success.json()["gid"] == 42 and success.json()["count"] == 2
        assert client.post("/api/galleries/8/sync-tags").status_code == 422
        failure = client.post("/api/galleries/9/sync-tags")
        assert failure.status_code == 502
        assert "secret-token" not in failure.text

        class LegacyService:
            def __init__(self, client, repository):
                pass

            async def sync(self, identifier: int):
                if identifier == 7:
                    return TagSyncResult(42, "title", 2, datetime.now(UTC))
                if identifier == 8:
                    raise GalleryGidMissing("Gallery has no ExHentai gid")
                raise RuntimeError("cookie=secret-token")

        monkeypatch.setattr(galleries_router, "TagSyncService", LegacyService)
        legacy_success = client.post("/api/galleries/7/sync-tags")
        assert legacy_success.status_code == 200
        assert legacy_success.json()["gid"] == 42 and legacy_success.json()["count"] == 2
        assert client.post("/api/galleries/8/sync-tags").status_code == 422
        legacy_failure = client.post("/api/galleries/9/sync-tags")
        assert legacy_failure.status_code == 502
        assert "secret-token" not in legacy_failure.text
    finally:
        app_state.session_factory = orig_factory
        app_state.eh_client = orig_client


def test_pagination_validation_does_not_touch_database(client: TestClient) -> None:
    client.cookies.set("galleryvault_session", create_session("unit-test-secret", 60))
    assert client.get("/api/galleries?page=0").status_code == 422
    assert client.get("/api/galleries?page_size=101").status_code == 200
    assert client.get("/api/galleries?page_size=501").status_code == 422


def test_settings_api_exposes_configuration_groups(client: TestClient) -> None:
    client.cookies.set("galleryvault_session", create_session("unit-test-secret", 60))
    response = client.get("/api/settings")
    assert response.status_code == 200
    data = response.json()
    assert all(
        key in data
        for key in ("library_roots", "exhentai_base_url", "download_root", "favorites_categories")
    )
    assert data.get("download_title") == "japanese"


def test_exhentai_test_endpoint_maps_status_codes(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from galleryvault.app.state import app_state
    from galleryvault.config import get_settings

    client.cookies.set("galleryvault_session", create_session("unit-test-secret", 60))

    class FakeLogin:
        def __init__(self) -> None:
            self.result: tuple[str, str] = ("ok", "HTTP 200")

        async def check_login(self) -> tuple[str, str]:
            return self.result

        async def aclose(self) -> None:
            pass

    fake = FakeLogin()
    orig_client = app_state.eh_client
    app_state.eh_client = fake
    real_settings = app_state.settings or get_settings()
    app_state.settings = real_settings.model_copy(
        update={"exhentai_cookies": {"ipb_member_id": "12345"}}
    )

    try:
        assert client.post("/api/settings/exhentai/test").status_code == 200
        fake.result = ("not_logged_in", "HTTP 200")
        assert client.post("/api/settings/exhentai/test").status_code == 401
        fake.result = ("no_exhentai_access", "HTTP 200")
        assert client.post("/api/settings/exhentai/test").status_code == 403
        fake.result = ("failed", "ConnectError")
        assert client.post("/api/settings/exhentai/test").status_code == 502

        app_state.settings = real_settings.model_copy(update={"exhentai_cookies": {}})
        assert client.post("/api/settings/exhentai/test").status_code == 400
    finally:
        app_state.settings = real_settings
        app_state.eh_client = orig_client


def test_settings_save_persists_auth_required(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from galleryvault.app.routers import settings as settings_router
    from galleryvault.app.state import app_state

    client.cookies.set("galleryvault_session", create_session("unit-test-secret", 60))
    saved: dict[str, object] = {}

    class FakeRepo:
        def __init__(self, session: object) -> None:
            self.session = session

        async def get(self) -> dict[str, object]:
            return dict(saved)

        async def save(self, values: dict[str, object]) -> None:
            saved.clear()
            saved.update(values)

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        def begin(self):
            return self

    monkeypatch.setattr(settings_router, "SettingsRepository", FakeRepo)
    orig_factory = app_state.session_factory
    app_state.session_factory = lambda: Session()
    try:
        response = client.post(
            "/api/settings",
            json={"auth_required": False, "page_concurrency": 8, "confirm_security_change": True},
        )
        assert response.status_code == 200
        assert saved["auth_required"] is False
        assert saved["page_concurrency"] == 8
        assert (app_state.settings.auth_required if app_state.settings else True) is False
    finally:
        app_state.session_factory = orig_factory


def test_protected_api_requires_authentication(client: TestClient) -> None:
    assert client.get("/api/settings", follow_redirects=False).status_code == 401
    assert client.get("/api/downloads", follow_redirects=False).status_code == 401


@pytest.mark.asyncio
async def test_refresh_services_restarts_telegram_bot(monkeypatch: pytest.MonkeyPatch) -> None:
    from galleryvault.services import settings_service

    started = []

    def fake_start() -> None:
        started.append(1)

    class FakeNotifier:
        async def aclose(self):
            pass

        async def flush_summary(self) -> bool:
            return False

    class FakeClient:
        async def aclose(self):
            pass

    monkeypatch.setattr(settings_service, "start_telegram_bot", fake_start)
    monkeypatch.setattr(settings_service, "EhClient", lambda settings, **kwargs: FakeClient())
    monkeypatch.setattr(settings_service, "Downloader", lambda *a, **k: object())
    monkeypatch.setattr(settings_service, "TelegramNotifier", lambda settings: FakeNotifier())
    monkeypatch.setattr(settings_service, "FavoritesService", lambda *a, **k: object())
    monkeypatch.setattr(settings_service, "FavoriteDownloadQueue", lambda: object())

    await settings_service.refresh_services()
    assert started == [1]


@pytest.mark.asyncio
async def test_settings_service_refresh_services_syncs_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from galleryvault.app import dependencies
    from galleryvault.app.main import app
    from galleryvault.app.state import app_state
    from galleryvault.services import settings_service

    closed = []

    class FakeClient:
        async def aclose(self):
            closed.append("eh_client")

    class FakeNotifier:
        client = object()

        async def aclose(self):
            closed.append("telegram")

        async def flush_summary(self) -> bool:
            return False

    old_client = FakeClient()
    old_notifier = FakeNotifier()
    app_state.eh_client = old_client
    app_state.telegram = old_notifier
    app.state.eh_client = old_client
    app.state.telegram = old_notifier

    new_client = FakeClient()
    new_dl = object()
    new_tg = FakeNotifier()
    new_fav = object()

    monkeypatch.setattr(settings_service, "EhClient", lambda *a, **k: new_client)
    monkeypatch.setattr(settings_service, "Downloader", lambda *a, **k: new_dl)
    monkeypatch.setattr(settings_service, "TelegramNotifier", lambda *a, **k: new_tg)
    monkeypatch.setattr(settings_service, "FavoritesService", lambda *a, **k: new_fav)
    monkeypatch.setattr(settings_service, "start_telegram_bot", lambda: None)

    await settings_service.refresh_services()

    assert "eh_client" in closed
    assert "telegram" in closed
    assert app_state.downloader is new_dl
    assert app.state.downloader is new_dl
    assert app_state.eh_client is new_client
    assert app.state.eh_client is new_client
    assert dependencies.get_downloader() is new_dl
    assert dependencies.get_eh_client() is new_client


def test_gallery_search_and_pagination_api(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    gallery = SimpleNamespace(
        id=7, gid=42, title="A <title>", title_english="A <title>", title_jpn="",
        page_count=3, storage_type="folder", category=None,
    )

    async def list_page(self, page: int, page_size: int, q: str | None = None, *_a, **_k):
        assert (page, page_size, q) == (2, 24, "needle")
        return 25, [gallery]

    from galleryvault.db.repository import GalleryRepository

    async def fake_tags(self, gids, **kwargs):
        return {}

    monkeypatch.setattr(GalleryRepository, "list_page", list_page)
    monkeypatch.setattr(GalleryRepository, "tags_for_galleries", fake_tags)
    client.cookies.set("galleryvault_session", create_session("unit-test-secret", 60))
    response = client.get("/api/galleries?page=2&q=needle")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 25 and body["page"] == 2
    assert body["items"][0]["title"] == "A <title>"


def test_gallery_list_category_not_fav_forwards_exclude_favorited(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from galleryvault.db.repository import GalleryRepository

    calls = []

    async def list_page(self, page: int, page_size: int, q: str | None = None,
                        tags=(), *args, **kwargs):
        category = kwargs.get("category")
        exclude_favorited = kwargs.get("exclude_favorited", False)
        calls.append((category, exclude_favorited))
        return 0, []

    monkeypatch.setattr(GalleryRepository, "list_page", list_page)
    client.cookies.set("galleryvault_session", create_session("unit-test-secret", 60))
    response = client.get("/api/galleries?category=__not_fav__")
    assert response.status_code == 200
    assert calls[-1] == (None, True)
    assert response.json()["category"] == "__not_fav__"


def test_gallery_list_not_fav_with_real_category_still_rejects_unknown(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    client.cookies.set("galleryvault_session", create_session("unit-test-secret", 60))
    assert client.get("/api/galleries?category=bogus").status_code == 422


def test_gallery_detail_includes_spider_info(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from galleryvault.app.routers import galleries as galleries_router

    gallery = SimpleNamespace(
        id=7,
        gid=42,
        title="Reader title",
        title_english="Reader title",
        title_jpn="",
        storage_type="folder",
        category=None,
        token=None,
        tags_synced_at=None,
        file_size=None,
        source_meta={"version": "1.0", "start_page": 0, "mode": "local"},
    )
    page = SimpleNamespace(page_index=0, member_name="one.jpg", media_type="jpeg")

    async def get_gallery(identifier: int):
        return gallery, [page]

    async def get_tags(gallery_id: int):
        return []

    async def get_series(gallery_id: int, session=None):
        return None

    monkeypatch.setattr(galleries_router, "_gallery_lookup", get_gallery)
    monkeypatch.setattr(galleries_router, "_gallery_tags_lookup", get_tags)
    monkeypatch.setattr(galleries_router, "_gallery_series", get_series)
    client.cookies.set("galleryvault_session", create_session("unit-test-secret", 60))
    response = client.get("/api/galleries/7")
    assert response.status_code == 200
    assert response.json()["spider_info"]["version"] == "1.0"


def _fake_request(headers, client_host="127.0.0.1"):
    class _Headers(dict):
        def get(self, key, default=None):
            return super().get(key.lower(), default)

    return SimpleNamespace(
        headers=_Headers({k.lower(): v for k, v in headers.items()}),
        client=SimpleNamespace(host=client_host),
    )


def test_client_ip_prefers_trusted_x_real_ip() -> None:
    from galleryvault.auth import client_ip as _client_ip

    assert _client_ip(_fake_request({"x-real-ip": "1.2.3.4"})) == "1.2.3.4"
    assert _client_ip(_fake_request({"X-Real-IP": "  1.2.3.4  "})) == "1.2.3.4"


def test_client_ip_falls_back_to_socket_peer() -> None:
    from galleryvault.auth import client_ip as _client_ip

    assert _client_ip(_fake_request({}, client_host="9.9.9.9")) == "9.9.9.9"
    assert _client_ip(_fake_request({"x-real-ip": ""}, client_host="9.9.9.9")) == "9.9.9.9"
    assert (
        _client_ip(_fake_request({"x-real-ip": " "}, client_host="7.7.7.7")) == "7.7.7.7"
    )


def test_client_ip_unknown_without_client() -> None:
    from galleryvault.auth import client_ip as _client_ip

    assert _client_ip(SimpleNamespace(headers={}, client=None)) == "unknown"


def test_login_rate_limit_keys_on_x_real_ip(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from galleryvault import auth

    monkeypatch.setattr(auth, "ACCOUNT_FAILURE_THRESHOLD", 10_000)
    original = auth._login_attempts
    original_lock = auth._login_lock
    auth._login_attempts = {}
    auth._login_lock = __import__("asyncio").Lock()

    def reset():
        auth._login_attempts = original
        auth._login_lock = original_lock

    try:
        for _ in range(auth.LOGIN_RATE_MAX + 1):
            resp = client.post(
                "/login",
                data={"password": "wrong"},
                follow_redirects=False,
                headers={"X-Real-IP": "5.5.5.5"},
            )
            assert resp.status_code in {303, 429}
        limited = client.post(
            "/login",
            data={"password": "wrong"},
            follow_redirects=False,
            headers={"X-Real-IP": "5.5.5.5"},
        )
        assert limited.status_code == 429
        other = client.post(
            "/login",
            data={"password": "wrong"},
            follow_redirects=False,
            headers={"X-Real-IP": "6.6.6.6"},
        )
        assert other.status_code == 303
    finally:
        reset()


def test_client_ip_ignores_spoofed_headers_from_untrusted_socket() -> None:
    from galleryvault.auth import client_ip as _client_ip

    fake_req = SimpleNamespace(
        headers={"x-real-ip": "1.2.3.4", "x-forwarded-for": "8.8.8.8"},
        client=SimpleNamespace(host="8.8.8.8"),
    )
    assert _client_ip(fake_req) == "8.8.8.8"

    trusted_req = SimpleNamespace(
        headers={"x-real-ip": "198.51.100.22"},
        client=SimpleNamespace(host="127.0.0.1"),
    )
    assert _client_ip(trusted_req) == "198.51.100.22"


def test_cross_origin_api_request_rejected(client: TestClient) -> None:
    client.cookies.set("galleryvault_session", create_session("unit-test-secret", 60))
    resp = client.post(
        "/api/tasks/scan",
        headers={"Sec-Fetch-Site": "cross-site", "Origin": "http://evil.com"},
    )
    assert resp.status_code == 403
    assert resp.json() == {"detail": "Cross-origin request rejected"}


def test_origin_null_request_rejected(client: TestClient) -> None:
    client.cookies.set("galleryvault_session", create_session("unit-test-secret", 60))
    resp = client.post(
        "/api/tasks/scan",
        headers={"Origin": "null"},
    )
    assert resp.status_code == 403
    assert resp.json() == {"detail": "Cross-origin request rejected"}


def test_missing_origin_csrf_token_enforcement(client: TestClient) -> None:
    with TestClient(
        app, client=("192.168.1.50", 50000), base_url="http://galleryvault.local"
    ) as ext_client:
        ext_client.cookies.set("galleryvault_session", create_session("unit-test-secret", 60))

        resp_no_csrf = ext_client.post("/api/tasks/scan")
        assert resp_no_csrf.status_code == 403
        assert resp_no_csrf.json() == {"detail": "CSRF token required"}

        ext_client.cookies.set("galleryvault_csrf", "valid-csrf-token")
        resp_valid_csrf = ext_client.post(
            "/api/tasks/scan",
            headers={"x-csrf-token": "valid-csrf-token"},
        )
        assert resp_valid_csrf.status_code != 403


def test_basic_auth_ignored_on_other_api_routes(client: TestClient) -> None:
    auth_header = "Basic " + base64.b64encode(b"galleryvault:correct horse").decode()

    resp_settings = client.get("/api/settings", headers={"Authorization": auth_header})
    assert resp_settings.status_code == 401
    assert resp_settings.json() == {"detail": "Authentication required"}
    assert "www-authenticate" not in resp_settings.headers

    resp_gallery = client.get("/api/galleries/123", headers={"Authorization": auth_header})
    assert resp_gallery.status_code == 401
    assert resp_gallery.json() == {"detail": "Authentication required"}
    assert "www-authenticate" not in resp_gallery.headers

    resp_thumb = client.get(
        "/api/galleries/123/thumbnail", headers={"Authorization": auth_header}
    )
    assert resp_thumb.status_code == 401
    assert resp_thumb.json() == {"detail": "Authentication required"}
    assert "www-authenticate" not in resp_thumb.headers


def test_basic_auth_non_get_rejected(client: TestClient) -> None:
    auth_header = "Basic " + base64.b64encode(b"galleryvault:correct horse").decode()

    resp_post_opds = client.post("/api/opds", headers={"Authorization": auth_header})
    assert resp_post_opds.status_code == 401
    assert resp_post_opds.json() == {"detail": "Authentication required"}
    assert "www-authenticate" not in resp_post_opds.headers


def test_other_api_cookie_only_unchanged(client: TestClient) -> None:
    client.cookies.set("galleryvault_session", create_session("unit-test-secret", 60))
    resp = client.get("/api/settings")
    assert resp.status_code == 200
    assert "library_roots" in resp.json()


def test_client_ip_behind_external_trusted_proxy_ignores_nginx_x_real_ip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from galleryvault.app.state import app_state
    from galleryvault.auth import client_ip as _client_ip
    from galleryvault.config import Settings

    orig = app_state.settings
    app_state.settings = Settings(
        trusted_proxies=["172.16.0.0/12", "192.168.1.0/24"],
        auth_required=False,
    )
    try:
        proxied = _fake_request(
            {
                "x-real-ip": "192.168.1.10",
                "x-forwarded-for": "203.0.113.50, 192.168.1.10",
            },
            client_host="192.168.1.10",
        )
        assert _client_ip(proxied) == "203.0.113.50"

        spoofed = _fake_request(
            {
                "x-real-ip": "192.168.1.10",
                "x-forwarded-for": "1.1.1.1, 203.0.113.50, 192.168.1.10",
            },
            client_host="192.168.1.10",
        )
        assert _client_ip(spoofed) == "203.0.113.50"

        flood = ",".join(f"198.51.100.{i}" for i in range(1, 22))
        flooded = _fake_request(
            {
                "x-real-ip": "192.168.1.10",
                "x-forwarded-for": f"{flood}, 203.0.113.77, 192.168.1.10",
            },
            client_host="192.168.1.10",
        )
        assert _client_ip(flooded) == "203.0.113.77"

        lan_client = _fake_request(
            {
                "x-real-ip": "192.168.1.10",
                "x-forwarded-for": "192.168.1.55, 192.168.1.10",
            },
            client_host="192.168.1.10",
        )
        assert _client_ip(lan_client) == "192.168.1.55"
    finally:
        app_state.settings = orig


def test_csrf_ignores_x_forwarded_host_from_untrusted_peer(client: TestClient) -> None:
    from galleryvault.app.state import app_state

    with TestClient(
        app, client=("198.51.100.9", 50000), base_url="http://galleryvault.local"
    ) as ext_client:
        ext_client.cookies.set("galleryvault_session", create_session("unit-test-secret", 60))
        resp = ext_client.post(
            "/api/tasks/scan",
            headers={
                "Origin": "http://evil.example",
                "X-Forwarded-Host": "evil.example",
            },
        )
        assert resp.status_code == 403
        assert resp.json() == {"detail": "Cross-origin request rejected"}

    orig = app_state.settings
    assert orig is not None
    app_state.settings = orig.model_copy(update={"trusted_proxies": ["192.168.1.0/24"]})
    try:
        with TestClient(
            app, client=("192.168.1.10", 50000), base_url="http://backend:8001"
        ) as proxy_client:
            proxy_client.cookies.set(
                "galleryvault_session", create_session("unit-test-secret", 60)
            )
            resp = proxy_client.post(
                "/api/tasks/scan",
                headers={
                    "Origin": "https://vault.example",
                    "X-Forwarded-Host": "vault.example",
                },
            )
            assert resp.status_code != 403
    finally:
        app_state.settings = orig

