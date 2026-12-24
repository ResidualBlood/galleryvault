from __future__ import annotations

import asyncio
import io
import json
import logging
from collections.abc import Iterator
from pathlib import Path

import httpcore
import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, insert, select, text
from starlette.exceptions import HTTPException as StarletteHTTPException
from uvicorn.logging import DefaultFormatter

from galleryvault import logging as gv_logging
from galleryvault.app.exceptions import GalleryVaultError
from galleryvault.app.main import app
from galleryvault.app.state import app_state
from galleryvault.config import Settings
from galleryvault.db.models import (
    DownloadAttempt,
    DownloadTask,
    FavoritesCheckLog,
    GalleryUpdate,
    TaskRun,
)
from galleryvault.logging import configure_logging, log_extra, mask_sensitive
from galleryvault.services import notifications
from galleryvault.services.tasks import TaskTracker
from galleryvault.services.telegram import TelegramNotifier

BOT_SECRET = "AAFakeFakeFakeFakeFakeFakeFake_-x9"
BOT_TOKEN = "123456789" + ":" + BOT_SECRET
BOT_URL = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
PROXY_PASSWORD = "fakeProxyPass42"
COOKIE_VALUE = "0123456789abcdef0123456789abcdef"
API_TOKEN = "fakeApiToken_abcdefghijklmnopqrstuvwx-"


@pytest.fixture
def restore_logging() -> Iterator[None]:
    names = ("", "uvicorn", "uvicorn.error", "uvicorn.access", "httpx", "httpcore")
    saved = {
        name: (
            logging.getLogger(name).handlers[:],
            logging.getLogger(name).level,
            logging.getLogger(name).propagate,
        )
        for name in names
    }
    log_file = gv_logging._current_log_file
    log_root = gv_logging._current_log_root
    gv_logging.clear_recent_logs()
    yield
    for name, (handlers, level, propagate) in saved.items():
        logger = logging.getLogger(name)
        logger.handlers[:] = handlers
        logger.setLevel(level)
        logger.propagate = propagate
    gv_logging._current_log_file = log_file
    gv_logging._current_log_root = log_root
    gv_logging.clear_recent_logs()


def _unauthorized_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(401, request=request))
    )


def _all_outputs(capsys: pytest.CaptureFixture[str], log_file: Path) -> str:
    return "\n".join(
        [
            capsys.readouterr().out,
            log_file.read_text(encoding="utf-8"),
            json.dumps(gv_logging.get_recent_logs(min_level="DEBUG", limit=500), default=str),
        ]
    )


@pytest.mark.parametrize("as_json", [False, True])
def test_real_httpx_failures_leave_no_token_in_any_log_sink(
    as_json: bool,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    restore_logging: None,
) -> None:
    log_file = tmp_path / "gv.log"
    configure_logging("DEBUG", as_json, log_file=log_file)

    async def scenario() -> None:
        settings = Settings(telegram_bot_token=BOT_TOKEN, telegram_chat_ids=["1"])
        async with _unauthorized_client() as client:
            assert not await TelegramNotifier(settings, client=client).send_message("hi")
            try:
                (await client.get(BOT_URL)).raise_for_status()
            except httpx.HTTPStatusError as exc:
                assert BOT_TOKEN in str(exc)
                logger = logging.getLogger("galleryvault.test")
                logger.warning("polling failed", exc_info=True)
                logger.warning("failed: %s", exc, stack_info=True)
                logger.warning("failed", extra={"error": exc, "url": exc.request.url})
                logger.warning("failed", extra=log_extra(urls=[exc.request.url]))

    asyncio.run(scenario())
    output = _all_outputs(capsys, log_file)

    assert "HTTP Request: GET" in output
    assert "HTTPStatusError" in output
    assert "api.telegram.org/bot***" in output
    assert BOT_SECRET not in output


def test_uvicorn_own_handlers_are_redacted(restore_logging: None) -> None:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(DefaultFormatter("%(levelprefix)s %(message)s", use_colors=False))
    uvicorn_logger = logging.getLogger("uvicorn")
    uvicorn_logger.handlers[:] = [handler]
    uvicorn_logger.propagate = False
    configure_logging("INFO")

    try:
        raise RuntimeError(f"request to {BOT_URL} failed")
    except RuntimeError:
        logging.getLogger("uvicorn.error").exception("Exception in ASGI application")

    assert "Exception in ASGI application" in stream.getvalue()
    assert BOT_SECRET not in stream.getvalue()


def test_httpcore_socks_debug_does_not_print_proxy_password(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], restore_logging: None
) -> None:
    log_file = tmp_path / "gv.log"
    configure_logging("DEBUG", log_file=log_file)
    backend = httpcore.AsyncMockBackend(
        [
            b"\x05\x02",
            b"\x01\x00",
            b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x50",
            b"HTTP/1.1 200 OK\r\n",
            b"Set-Cookie: ipb_pass_hash=" + COOKIE_VALUE.encode() + b"; path=/\r\n",
            b"Content-Length: 0\r\n\r\n",
        ]
    )

    async def scenario() -> None:
        async with httpcore.AsyncSOCKSProxy(
            proxy_url="socks5://127.0.0.1:1080/",
            proxy_auth=(b"proxyuser", PROXY_PASSWORD.encode()),
            network_backend=backend,
        ) as proxy:
            assert (await proxy.request("GET", "http://example.org/")).status == 200

    asyncio.run(scenario())
    output = _all_outputs(capsys, log_file)

    assert "setup_socks5_connection" in output
    assert "Set-Cookie" in output
    assert PROXY_PASSWORD not in output
    assert COOKIE_VALUE not in output


@pytest.mark.parametrize(
    ("raw", "secret"),
    [
        (BOT_URL, BOT_SECRET),
        (f"https://api.telegram.org/file/bot{BOT_TOKEN}/photos/1.jpg", BOT_SECRET),
        (f"https://api.telegram.org/bot123456789%3A{BOT_SECRET}/getMe", BOT_SECRET),
        ("https://api.telegram.org/bot999:cutShortByTruncat", "cutShortByTruncat"),
        (f"bot{BOT_TOKEN}", BOT_SECRET),
        (f"proxy socks5://user:{PROXY_PASSWORD}@10.0.0.1:1080 refused", PROXY_PASSWORD),
        (f"http://user:p@{PROXY_PASSWORD}@proxy.local:3128", PROXY_PASSWORD),
        (f"cookies={{'ipb_pass_hash': '{COOKIE_VALUE}', 'ipb_member_id': '7'}}", COOKIE_VALUE),
        (json.dumps({"igneous": COOKIE_VALUE}), COOKIE_VALUE),
        (f"Settings(telegram_bot_token='x', password='{PROXY_PASSWORD}')", PROXY_PASSWORD),
        (f"Authorization: Bearer {API_TOKEN}", API_TOKEN),
        (f"[(b'Proxy-Authorization', b'Basic {PROXY_PASSWORD}=')]", PROXY_PASSWORD),
    ],
)
def test_credential_shapes_are_masked(raw: str, secret: str) -> None:
    masked = mask_sensitive(raw)
    assert secret not in masked
    assert mask_sensitive(masked) == masked


@pytest.mark.parametrize(
    "clean",
    [
        "https://exhentai.org/g/1234567/0a1b2c3d4e/?p=2&nw=session",
        "https://example.com:8080/users/@handle?q=a@b",
        "socks5://127.0.0.1:1080 connect timeout",
        "mail someone@example.org about https://example.org",
        "gid 12345678: downloaded 24/24 pages at 12:30:00",
        "password must be at least 8 characters",
        "Basic information: token bucket exhausted, bearer unknown",
        "api.telegram.org timed out",
        "{'title': 'a key: value', 'pages': '12'}",
        '{"message": "ipb_pass_hash=***", "level": "INFO"}',
    ],
)
def test_ordinary_text_is_untouched(clean: str) -> None:
    assert mask_sensitive(clean) == clean


def test_old_raw_log_file_is_redacted_on_download_and_hydration(
    tmp_path: Path, restore_logging: None
) -> None:
    log_file = tmp_path / "gv.log"
    log_file.write_text(
        json.dumps({"level": "WARNING", "message": f"url='{BOT_URL}' ipb_pass_hash={COOKIE_VALUE}"})
        + f"\n2026-12-01T00:00:00+08:00 WARNING  old: failed [message='{BOT_URL}']\n",
        encoding="utf-8",
    )
    gv_logging._current_log_file = log_file
    gv_logging._current_log_root = tmp_path
    original = app_state.settings
    app_state.settings = Settings(auth_required=False)
    try:
        response = TestClient(app).get("/api/system/logs/download")
    finally:
        app_state.settings = original
    gv_logging.clear_recent_logs()
    gv_logging.hydrate_recent_logs()
    hydrated = gv_logging.get_recent_logs(min_level="DEBUG", limit=10)

    assert response.status_code == 200
    assert "attachment" in response.headers["content-disposition"]
    assert json.loads(response.text.splitlines()[0])["level"] == "WARNING"
    assert BOT_SECRET not in response.text
    assert COOKIE_VALUE not in response.text
    assert len(hydrated) == 2
    assert BOT_SECRET not in json.dumps(hydrated)


@pytest.mark.parametrize("model", [DownloadAttempt, FavoritesCheckLog])
def test_error_columns_are_redacted_on_write_and_on_read(model: type) -> None:
    engine = create_engine("sqlite://")
    table = model.__table__
    required = (
        {"task_id": 1, "attempt": 1, "status": "failed"}
        if model is DownloadAttempt
        else {"favcat": 0, "discovered_gids": []}
    )
    with engine.begin() as conn:
        table.create(conn)
        conn.execute(insert(table).values(id=1, error_message=f"POST {BOT_URL}", **required))
        stored = conn.execute(text(f"SELECT error_message FROM {table.name}")).scalar_one()
        assert BOT_SECRET not in stored
        conn.execute(
            text(f"UPDATE {table.name} SET error_message = :raw"), {"raw": f"POST {BOT_URL}"}
        )
        assert BOT_SECRET not in conn.execute(select(table.c.error_message)).scalar_one()
    engine.dispose()


def test_every_error_text_column_redacts() -> None:
    columns = [
        DownloadTask.error_message,
        DownloadTask.archive_error,
        GalleryUpdate.error_message,
        FavoritesCheckLog.error_message,
        DownloadAttempt.error_message,
        TaskRun.last_error,
        TaskRun.reason,
    ]
    engine = create_engine("sqlite://")
    for column in columns:
        bind = column.type.bind_processor(engine.dialect)
        assert bind is not None, column
        assert BOT_SECRET not in bind(BOT_URL), column


@pytest.mark.parametrize(
    ("registered", "error"),
    [
        (StarletteHTTPException, HTTPException(status_code=502, detail=f"POST {BOT_URL}")),
        (GalleryVaultError, GalleryVaultError(f"Commit failed: {BOT_URL}")),
    ],
)
def test_api_error_bodies_are_redacted(registered: type, error: Exception) -> None:
    class _Request:
        class url:
            path = "/api/x"

    response = asyncio.run(app.exception_handlers[registered](_Request(), error))
    assert b"detail" in response.body
    assert BOT_SECRET.encode() not in response.body


def test_notifications_telegram_text_and_task_state_are_redacted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "notifications.json"
    monkeypatch.setattr(notifications, "notifications_path", lambda: path)
    notifications.reset_notifications()
    sent: list[bytes] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request.content)
        return httpx.Response(200, json={"ok": True})

    async def scenario() -> None:
        settings = Settings(
            telegram_bot_token=BOT_TOKEN,
            telegram_chat_ids=["1"],
            telegram_notify_level="immediate",
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            notifier = TelegramNotifier(settings, client=client)
            await notifier.record_download_outcome("fail", "title", f"POST {BOT_URL}")
            await notifier.record_archive_outcome("fail", "title", f"POST {BOT_URL}")

    try:
        asyncio.run(scenario())
        stored = path.read_text(encoding="utf-8")
    finally:
        notifications.reset_notifications()
    state: dict[str, object] = {}
    TaskTracker("x", state).update(last_error=f"POST {BOT_URL}")

    assert len(sent) == 2
    assert all(BOT_SECRET.encode() not in body for body in sent)
    assert BOT_SECRET not in stored
    assert BOT_SECRET not in str(state["last_error"])
