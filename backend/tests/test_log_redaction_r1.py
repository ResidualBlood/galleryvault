from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
import traceback
from collections.abc import Callable
from functools import partial
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from galleryvault.app.main import app
from galleryvault.app.routers.auth import ChangePasswordRequest
from galleryvault.app.schemas import SettingsRequest
from galleryvault.app.state import app_state
from galleryvault.config import Settings
from galleryvault.logging import configure_logging
from galleryvault.services.eh.session import EhSession
from galleryvault.services.tag_sync_worker import fetch_translation_db
from galleryvault.services.telegram import TelegramNotifier

BOT_SECRET = "AAFakeFakeFakeFakeFakeFakeFake_-x9"
BOT_TOKEN = "123456789" + ":" + BOT_SECRET
PASSWORD = "fakeProxyPass42"
BACKEND_DIR = Path(__file__).resolve().parents[1]
PROXY_ENV_NAMES = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "SOCKS5_PROXY", "NO_PROXY")


@pytest.fixture(autouse=True)
def _no_proxy_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in PROXY_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)


def _eh_session(settings: Settings) -> httpx.AsyncClient:
    return EhSession(None, settings).client


def _telegram_on_start(settings: Settings) -> httpx.AsyncClient:
    with_token = settings.model_copy(update={"telegram_bot_token": BOT_TOKEN})
    client = TelegramNotifier(with_token).client
    assert client is not None
    return client


def _telegram_per_call(settings: Settings) -> httpx.AsyncClient:
    return TelegramNotifier(settings)._get_client(httpx.Timeout(1.0))[0]


CLIENT_SITES: list[Callable[[Settings], httpx.AsyncClient]] = [
    _eh_session,
    _telegram_on_start,
    _telegram_per_call,
]


def _request_through(
    site: Callable[[Settings], httpx.AsyncClient], settings: Settings
) -> None:
    asyncio.run(site(settings).get("https://blocked.invalid/"))


def _translation_download(settings: Settings) -> None:
    original = app_state.settings
    app_state.settings = settings
    try:
        asyncio.run(fetch_translation_db())
    finally:
        app_state.settings = original


REQUEST_SITES: list[Callable[[Settings], object]] = [
    *(partial(_request_through, site) for site in CLIENT_SITES),
    _translation_download,
]

BROKEN_PROXIES = [
    f"proxyuser:{PASSWORD}@127.0.0.1:1",
    f"127.0.0.1:{PASSWORD}",
    f"http://proxyuser:{PASSWORD}#9@127.0.0.1:1",
    f"http://proxyuser:{PASSWORD}/9@127.0.0.1:1",
    f"http://proxyuser:{PASSWORD}?9@127.0.0.1:1",
    f"socks5://proxyuser:{PASSWORD}#9@127.0.0.1:1",
    f"http://proxyuser:12#{PASSWORD}@127.0.0.1:1",
    f"ftp://proxyuser:{PASSWORD}@127.0.0.1:1",
]


def _assert_safe_proxy_error(call: Callable[[], object]) -> None:
    with pytest.raises(Exception) as caught:
        call()
    rendered = "".join(traceback.format_exception(caught.value))
    assert PASSWORD not in rendered
    assert "代理地址无法解析" in str(caught.value)


@pytest.mark.parametrize("site", REQUEST_SITES)
@pytest.mark.parametrize("proxy", BROKEN_PROXIES)
def test_broken_proxy_error_never_carries_the_address(
    site: Callable[[Settings], object], proxy: str
) -> None:
    field = "socks5_proxy" if proxy.startswith("socks") else "http_proxy"
    settings = Settings(**{field: proxy})
    _assert_safe_proxy_error(lambda: site(settings))


def test_broken_environment_proxy_is_reported_without_the_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", f"http://proxyuser:{PASSWORD}#9@127.0.0.1:1")
    _assert_safe_proxy_error(lambda: _request_through(_telegram_per_call, Settings()))


@pytest.mark.parametrize(
    "proxy",
    [
        "http://127.0.0.1:7890",
        "https://proxy.example.org:443",
        "http://127.0.0.1:7890/",
        "HTTP://127.0.0.1:7890",
        "http://proxy_host",
        "http://[::1]:7890",
        "socks5://127.0.0.1:1080",
        "socks5h://127.0.0.1:1080",
        f"http://proxyuser:{PASSWORD}@127.0.0.1:7890",
        f"socks5://proxyuser:{PASSWORD}@127.0.0.1:1080",
        "http://proxyuser@127.0.0.1:7890",
        "http://:@127.0.0.1:7890",
        "http://user%40example.org:p%23a%2Fs%3Fs@127.0.0.1:7890",
        "http://proxyuser:p@ss@127.0.0.1:7890",
        "http://proxyuser:p!$&'()*+,;=:@127.0.0.1:7890",
        "http://proxyuser:密码@127.0.0.1:7890",
    ],
)
@pytest.mark.parametrize("site", CLIENT_SITES)
def test_working_proxy_spellings_still_build_a_proxied_client(
    site: Callable[[Settings], httpx.AsyncClient], proxy: str
) -> None:
    field = "socks5_proxy" if proxy.startswith("socks") else "http_proxy"
    client = site(Settings(**{field: proxy}))
    assert client._transport_for_url(httpx.URL("https://exhentai.org/")) is not client._transport


def test_the_configured_proxy_is_the_one_mounted() -> None:
    session = EhSession(None, Settings(http_proxy="http://127.0.0.1:7890"))
    transport = session.client._transport_for_url(httpx.URL("https://exhentai.org/"))
    assert transport._pool._proxy_url.port == 7890


@pytest.mark.skipif(not os.path.exists("/dev/full"), reason="needs /dev/full")
def test_failed_log_write_is_reported_without_arguments(
    capsys: pytest.CaptureFixture[str], restore_logging: None
) -> None:
    configure_logging("INFO", log_file="/dev/full")
    logger = logging.getLogger("galleryvault.full_disk")
    url = httpx.URL(f"https://api.telegram.org/bot{BOT_TOKEN}/getUpdates")
    logger.warning("HTTP Request: %s %s", "GET", url)
    one_placeholder = "one placeholder %s"
    logger.warning(one_placeholder, url, "extra")
    errors = capsys.readouterr().err

    assert errors.count("Logging failed") >= 2
    assert "logger=galleryvault.full_disk" in errors
    assert "error=OSError" in errors
    assert "error=TypeError" in errors
    assert BOT_SECRET not in errors


def _validation_client() -> TestClient:
    probe = FastAPI(exception_handlers=app.exception_handlers)

    @probe.post("/settings")
    def settings_probe(body: SettingsRequest) -> None:
        return None

    @probe.post("/password")
    def password_probe(body: ChangePasswordRequest) -> None:
        return None

    return TestClient(probe)


@pytest.mark.parametrize(
    ("path", "body"),
    [
        (
            "/settings",
            {
                "http_proxy": f"http://u:{PASSWORD}@h:1",
                "socks5_proxy": f"socks5://u:{PASSWORD}@h:1",
                "telegram_bot_token": BOT_TOKEN,
                "ipb_pass_hash": PASSWORD,
                "exhentai_cookies": {"sk": PASSWORD},
                "current_password": PASSWORD,
                "download_root": "/downloads",
            },
        ),
        ("/settings", {"exhentai_cookies": PASSWORD}),
        ("/settings", {"exhentai_cookies": {"ipb_pass_hash": [PASSWORD]}}),
        ("/settings", {"telegram_bot_token": [BOT_TOKEN]}),
        ("/settings", [{"telegram_bot_token": BOT_TOKEN}]),
        ("/password", {"current": PASSWORD}),
        ("/password", {"current": "x", "new": PASSWORD * 30}),
    ],
)
def test_validation_errors_do_not_echo_credentials(path: str, body: object) -> None:
    response = _validation_client().post(path, json=body)
    detail = response.json()["detail"]

    assert response.status_code == 422
    assert all({"type", "loc", "msg", "input"} <= set(item) for item in detail)
    assert PASSWORD not in response.text
    assert BOT_SECRET not in response.text


def test_validation_error_for_unparsed_body_does_not_echo_it() -> None:
    response = _validation_client().post(
        "/password",
        content=f'{{"current": "{PASSWORD}"}}',
        headers={"content-type": "text/plain"},
    )
    assert response.status_code == 422
    assert PASSWORD not in response.text


def test_validation_errors_keep_other_fields() -> None:
    response = _validation_client().post(
        "/settings", json={"download_concurrency": 99, "telegram_bot_token": BOT_TOKEN}
    )
    [item] = response.json()["detail"]
    assert item["loc"] == ["body", "download_concurrency"]
    assert item["input"] == 99


@pytest.mark.parametrize(
    ("environment", "named"),
    [
        (
            {
                "HTTP_PROXY": f"http://u:{PASSWORD}@h:1",
                "SOCKS5_PROXY": f"socks5://u:{PASSWORD}@h:1",
                "TELEGRAM_BOT_TOKEN": BOT_TOKEN,
            },
            "configure only one proxy",
        ),
        ({"AUTH_SESSION_TTL": PASSWORD}, "auth_session_ttl"),
    ],
)
def test_startup_configuration_error_names_the_setting_without_values(
    environment: dict[str, str], named: str
) -> None:
    result = subprocess.run(
        [sys.executable, "-c", "import galleryvault.app.main"],
        cwd=BACKEND_DIR,
        env={**os.environ, **environment},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    output = result.stdout + result.stderr

    assert result.returncode != 0
    assert named in output
    assert "input_value" not in output
    assert PASSWORD not in output
    assert BOT_SECRET[-12:] not in output
