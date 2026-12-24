from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from galleryvault.config import get_settings
from galleryvault.db.models import BackgroundJob, DownloadTask, Gallery
from galleryvault.db.repositories.settings import SettingsRepository

BACKEND_DIR = Path(__file__).resolve().parents[1]
PASSWORD = "fakeProxyPass42"
BOT_TOKEN = "123456789" + ":" + "AAFakeFakeFakeFakeFakeFakeFake_-x9"
HINT = "代理地址无法解析"
MISSING_SCHEME = f"proxyuser:{PASSWORD}@127.0.0.1:1"
UNENCODED_HASH = f"http://proxyuser:2024#{PASSWORD}@127.0.0.1:1"
PROXY_ENV_NAMES = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "SOCKS5_PROXY", "NO_PROXY")

SERVER_WITH_LOOPBACK_ONLY_NETWORK = """
import sys
record = open(sys.argv[1], "a", buffering=1)
allowed = {"127.0.0.1", "::1", "localhost", "None", *sys.argv[3].split(",")}
def guard(event, args):
    if event == "socket.getaddrinfo":
        host = args[0]
    elif event == "socket.connect" and isinstance(args[1], tuple):
        host = args[1][0]
    else:
        return
    host = host.decode() if isinstance(host, bytes) else str(host)
    if host not in allowed:
        record.write(host + "\\n")
        raise OSError("outbound network is blocked in this test")
sys.addaudithook(guard)
import uvicorn
uvicorn.run("galleryvault.app.main:app", host="127.0.0.1", port=int(sys.argv[2]), loop="asyncio")
"""


def _allowed_db_hosts(database_url: str) -> str:
    host = make_url(database_url).host or "localhost"
    hosts = {host}
    try:
        for info in socket.getaddrinfo(host, None):
            sockaddr = info[4]
            if sockaddr and sockaddr[0]:
                hosts.add(str(sockaddr[0]))
    except OSError:
        pass
    return ",".join(sorted(hosts))


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def _admin(statement: str) -> None:
    engine = create_async_engine(get_settings().database_url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as conn:
            await conn.execute(text(statement))
    finally:
        await engine.dispose()


async def _with_session(url: str, work: Callable[[AsyncSession], Any]) -> Any:
    engine = create_async_engine(url)
    try:
        async with AsyncSession(engine) as session, session.begin():
            return await work(session)
    finally:
        await engine.dispose()


async def _seed(session: AsyncSession, proxy: str) -> None:
    await SettingsRepository(session).patch(
        {
            "http_proxy": proxy,
            "exhentai_cookies": {"ipb_member_id": "1", "ipb_pass_hash": "fake"},
            "telegram_bot_token": BOT_TOKEN,
            "telegram_chat_ids": ["1"],
        }
    )
    gallery = Gallery(
        gid=1, token="abcdef0123", title="t", storage_type="folder", storage_path="/nowhere",
        path_hash="0" * 64,
        storage_signature="0" * 64,
    )
    session.add(gallery)
    await session.flush()
    session.add(BackgroundJob(job_type="tag_sync", gallery_id=gallery.id))
    session.add(DownloadTask(gid=2, token="abcdef0123", status="pending"))


async def _queued_work(session: AsyncSession) -> tuple[str, int, str, int]:
    task = (await session.execute(select(DownloadTask))).scalar_one()
    tag_jobs = select(BackgroundJob).where(BackgroundJob.job_type == "tag_sync")
    job = (await session.execute(tag_jobs)).scalar_one()
    return task.status, task.retry_count, job.status, job.attempts


@pytest.fixture
def database_url() -> Iterator[str]:
    name = f"gv_proxy_{uuid.uuid4().hex[:10]}"
    try:
        asyncio.run(_admin(f"CREATE DATABASE {name}"))
    except OSError as exc:
        pytest.skip(f"Database connection unavailable: {exc}")
    url = make_url(get_settings().database_url).set(database=name)
    rendered = url.render_as_string(hide_password=False)
    try:
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=BACKEND_DIR,
            env={**os.environ, "DATABASE_URL": rendered},
            capture_output=True,
            check=True,
        )
        yield rendered
    finally:
        asyncio.run(_admin(f"DROP DATABASE {name} WITH (FORCE)"))


@dataclass
class Server:
    client: httpx.Client
    console: Path
    attempts: Path

    def outbound_attempts(self) -> list[str]:
        return self.attempts.read_text().split() if self.attempts.exists() else []

    def save(self, changes: dict[str, object]) -> httpx.Response:
        return self.client.post(
            "/api/settings",
            json={**changes, "confirm_security_change": True},
            headers={"X-CSRF-Token": self.client.cookies.get("galleryvault_csrf", "")},
        )

    def login_test(self) -> httpx.Response:
        return self.client.post(
            "/api/settings/exhentai/test",
            headers={"X-CSRF-Token": self.client.cookies.get("galleryvault_csrf", "")},
        )


@pytest.fixture
def start_server(database_url: str, tmp_path: Path) -> Iterator[Callable[[str], Server]]:
    processes: list[subprocess.Popen[bytes]] = []

    def start(proxy: str) -> Server:
        asyncio.run(_with_session(database_url, lambda s: _seed(s, proxy)))
        port = _free_port()
        console, attempts = tmp_path / "console.log", tmp_path / "attempts.log"
        env = {
            key: value
            for key, value in os.environ.items()
            if key.upper() not in PROXY_ENV_NAMES
        }
        env |= {
            "DATABASE_URL": database_url,
            "AUTH_REQUIRED": "false",
            "GALLERYVAULT_ENABLE_WORKERS": "1",
            "THUMBNAIL_CACHE_DIR": str(tmp_path / "cache" / "thumbs"),
            "DOWNLOAD_ROOT": str(tmp_path / "downloads"),
            "LIBRARY_ROOTS": json.dumps([str(tmp_path / "library")]),
        }
        with console.open("wb") as output:
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    SERVER_WITH_LOOPBACK_ONLY_NETWORK,
                    str(attempts),
                    str(port),
                    _allowed_db_hosts(database_url),
                ],
                cwd=BACKEND_DIR,
                env=env,
                stdout=output,
                stderr=subprocess.STDOUT,
            )
        processes.append(process)
        client = httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=30)
        deadline = time.monotonic() + 60
        while True:
            assert process.poll() is None, console.read_text()
            try:
                client.get("/healthz")
                break
            except httpx.ConnectError:
                assert time.monotonic() < deadline, console.read_text()
                time.sleep(0.2)
        return Server(client, console, attempts)

    yield start
    for process in processes:
        process.terminate()
        process.wait(timeout=30)


@pytest.fixture
def recording_proxy() -> Iterator[tuple[int, list[str]]]:
    requested: list[str] = []
    listener = socket.create_server(("127.0.0.1", 0))

    def serve() -> None:
        while True:
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            with connection:
                line = connection.recv(4096).split(b"\r\n", 1)[0].decode(errors="replace")
                requested.append(line)
                connection.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")

    threading.Thread(target=serve, daemon=True).start()
    yield listener.getsockname()[1], requested
    listener.close()


def _wait_for(condition: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + 20
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.2)
    return condition()


@pytest.mark.parametrize("proxy", [MISSING_SCHEME, UNENCODED_HASH])
def test_stored_bad_proxy_boots_blocked_and_recovers_on_save(
    proxy: str,
    database_url: str,
    start_server: Callable[[str], Server],
    recording_proxy: tuple[int, list[str]],
) -> None:
    server = start_server(proxy)
    proxy_port, requested = recording_proxy

    assert server.client.get("/healthz").status_code == 200
    assert server.client.get("/api/settings").json()["http_proxy"] == proxy
    login = server.login_test()
    assert login.status_code != 200
    assert HINT in login.json()["message"]
    notices = server.client.get("/api/notifications").json()["items"]
    assert any(HINT in item["detail"] for item in notices)

    rejected = server.save({"http_proxy": f"other:{PASSWORD}@127.0.0.1:2"})
    assert rejected.status_code == 422
    assert HINT in rejected.json()["detail"]
    assert server.client.get("/api/settings").json()["http_proxy"] == proxy

    time.sleep(3)
    assert asyncio.run(_with_session(database_url, _queued_work)) == ("pending", 0, "pending", 0)
    assert server.outbound_attempts() == []

    assert server.save({"http_proxy": f"http://127.0.0.1:{proxy_port}"}).status_code == 200
    server.login_test()

    assert _wait_for(lambda: any("exhentai.org:443" in line for line in requested)), requested
    assert _wait_for(lambda: any("api.telegram.org:443" in line for line in requested)), requested
    assert server.outbound_attempts() == []
    console = server.console.read_text()
    assert HINT in console
    assert PASSWORD not in console


def test_clearing_a_bad_proxy_takes_effect_without_restart(
    start_server: Callable[[str], Server],
) -> None:
    server = start_server(MISSING_SCHEME)
    assert server.outbound_attempts() == []

    assert server.save({"http_proxy": ""}).status_code == 200
    server.login_test()

    assert server.client.get("/api/settings").json()["http_proxy"] is None
    assert _wait_for(lambda: "exhentai.org" in server.outbound_attempts())
