"""E-Hentai risk control: IP ban, image quota, GP-gated originals, content warning.

Everything runs through the real client, downloader and retry policy; only the
HTTP transport is replaced.
"""

from __future__ import annotations

import asyncio
import io
import json
import uuid
from collections import Counter
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from PIL import Image
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from galleryvault.app import lifespan
from galleryvault.app.dependencies import get_task_manager
from galleryvault.app.routers import tasks as tasks_router
from galleryvault.app.routers.galleries import detail as gallery_detail
from galleryvault.app.schemas import DownloadOriginalRequest
from galleryvault.app.state import app_state
from galleryvault.config import Settings, get_settings
from galleryvault.db.models import BackgroundJob, DownloadAttempt, Gallery
from galleryvault.db.models import DownloadTask as DownloadTaskModel
from galleryvault.db.repository import BackgroundJobsRepository
from galleryvault.services import (
    download_prepare,
    eh_metadata,
    favorites_worker,
    online_image_cache,
    online_resolve,
    settings_service,
    tag_sync_worker,
)
from galleryvault.services.download import attempt
from galleryvault.services.downloader import Downloader, DownloadTask
from galleryvault.services.eh import cooldown
from galleryvault.services.eh_client import (
    EhClient,
    EhClientError,
    EhGpRequiredError,
    EhQuotaExceededError,
    GalleryGoneError,
)
from galleryvault.services.tag_sync import TagSyncService

# Verbatim from EhPanda's captured ban page (Parser/Other/IPBanned.html).
BAN = (
    "Your IP address has been temporarily banned for excessive pageloads which indicates that "
    "you are using automated mirroring/harvesting software. The ban expires in 59 minutes and "
    "48 seconds"
)
NEED_GP = "Downloading original files of this gallery requires GP, and you do not have enough."
PAGES = 30
TOKEN = "a" * 10
HATH = "https://node.hath.network/x.jpg"
PLACEHOLDER = "https://exhentai.org/img/509.gif"

_buffer = io.BytesIO()
Image.new("RGB", (64, 64), "red").save(_buffer, "GIF")
GIF = _buffer.getvalue()


class FakeSession:
    """A session double: ``async with`` and ``.begin()`` do nothing."""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None

    def begin(self):
        return self


class Site:
    """A scripted ExHentai.

    ``mode``: ``ok``, ``ban``, ``down`` (HTTP 500), ``quota`` (509 placeholder),
    ``needgp``, ``redirect509``, ``limit429`` (/fullimg), ``gdata429``,
    ``subpage429``, ``gone`` (gallery 404, then gdata answers with the ban),
    ``coverban``, ``exchange429``, ``limits429``, ``fav429``, ``rate`` (429 everywhere).
    """

    def __init__(self, mode: str) -> None:
        self.mode = mode
        self.hits: Counter[str] = Counter()
        self.cookies: list[str] = []

    def client(self, **settings: object) -> EhClient:
        config = Settings(
            exhentai_cookies={"ipb_member_id": "1", "ipb_pass_hash": "x"}, **settings
        )
        return EhClient(config, transport=httpx.MockTransport(self))

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.hits["/" + path.split("/")[1]] += 1
        self.cookies.append(request.headers.get("cookie", ""))
        if self.mode == "ban":
            return httpx.Response(200, text=BAN)
        if self.mode == "rate":
            return httpx.Response(429)
        if self.mode == "down":
            return httpx.Response(500)
        if self.mode == "gone":
            return httpx.Response(200, text=BAN) if path == "/api.php" else httpx.Response(404)
        if (self.mode, path) in {
            ("exchange429", "/exchange.php"),
            ("limits429", "/home.php"),
            ("fav429", "/gallerypopups.php"),
        }:
            return httpx.Response(429)
        if self.mode == "coverban":
            if path.startswith("/t/"):
                return httpx.Response(200, text=BAN)
            cover = "url(https://exhentai.org/t/c.jpg)"
            return httpx.Response(200, text=f'<div id="gd1"><div style="background:{cover}">')
        image = PLACEHOLDER if self.mode == "quota" else HATH
        full = (
            '<a href="https://exhentai.org/fullimg/1/1/k/x.jpg">o</a>'
            if self.mode in {"needgp", "redirect509", "limit429"}
            else ""
        )
        if path == "/api.php":
            if json.loads(request.content)["method"] == "gdata":
                if self.mode == "gdata429":
                    return httpx.Response(429)
                count = "200" if self.mode == "subpage429" else "20"
                return httpx.Response(
                    200, json={"gmetadata": [{"gid": 1, "token": TOKEN, "filecount": count}]}
                )
            i3 = f'<img src="{image}" style="x">'
            return httpx.Response(200, json={"i3": i3, "i6": "nl('k-1')", "i7": full})
        if path == "/toplist.php":
            return httpx.Response(200, text="<html></html>")
        if path.startswith("/g/"):
            links = "".join(
                f'<a href="https://exhentai.org/s/{i:010x}/1-{i}">p</a>'
                for i in range(1, PAGES + 1)
            )
            body = f'<h1 id="gn">T</h1>{links}'
            if self.mode == "subpage429" and request.url.params:
                return httpx.Response(429)
            return httpx.Response(200, text="<html></html>" if request.url.params else body)
        if path.startswith("/s/"):
            return httpx.Response(
                200,
                text=f'<img id="img" src="{image}">{full}'
                "<a onclick=\"return nl('k-1')\">r</a><script>var showkey=\"abc\";</script>",
            )
        if path.startswith("/fullimg"):
            if self.mode == "limit429":
                return httpx.Response(429, headers={"Retry-After": "120"})
            if self.mode == "redirect509":
                return httpx.Response(302, headers={"Location": PLACEHOLDER})
            return httpx.Response(200, headers={"content-type": "text/html"}, text=NEED_GP)
        if path.endswith(("509.gif", "x.jpg")):
            return httpx.Response(200, headers={"content-type": "image/gif"}, content=GIF)
        return httpx.Response(404)


async def _download(site: Site, root: Path, quality: str) -> Exception | None:
    async with site.client(download_quality=quality) as client:
        task = DownloadTask(1, TOKEN, "T", id=1, quality=quality)
        try:
            await Downloader(client, root).execute(task)
        except Exception as exc:  # noqa: BLE001 - the test inspects the failure
            return exc
    return None


async def test_ban_page_is_not_a_deleted_gallery_and_stops_traffic() -> None:
    site = Site("ban")
    async with site.client() as client:
        with pytest.raises(EhClientError) as caught:
            await client.fetch_gallery_metadata(1, TOKEN)
        assert not isinstance(caught.value, GalleryGoneError)
        assert type(caught.value).__name__ == "EhBannedError"
        sent = sum(site.hits.values())
        with pytest.raises(EhClientError):
            await client.fetch_gallery_metadata(2, TOKEN)
        assert sum(site.hits.values()) == sent, "requests must stop while banned"


async def test_ban_is_reported_as_ban_by_login_probe_and_search() -> None:
    async with Site("ban").client() as client:
        assert (await client.check_login())[0] == "ip_banned"
        assert (await client.search_galleries()).state == "ip_banned"


async def test_ban_never_confirms_a_favorite_write() -> None:
    async with Site("ban").client() as client:
        assert await client.add_favorites([(1, TOKEN), (2, TOKEN)], 0) == [1, 2]


async def test_ban_never_persists_expunged(monkeypatch: pytest.MonkeyPatch) -> None:
    writes: list[object] = []

    class Session:
        async def execute(self, statement: object) -> None:
            writes.append(statement)

    @asynccontextmanager
    async def transaction(_session: object):
        yield

    monkeypatch.setattr(eh_metadata, "safe_transaction", transaction)
    async with Site("ban").client() as client:
        with pytest.raises(EhClientError):
            await eh_metadata.enrich_html_newer(Session(), 1, TOKEN, client=client)
    assert writes == []


async def test_ban_does_not_report_an_uncached_gallery_as_gone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app_state, "session_factory", None)
    async with Site("ban").client() as client:
        monkeypatch.setattr(app_state, "eh_client", client)
        prepared = await download_prepare.prepare_galleries([(1, TOKEN)])
    assert prepared[0].gone is False


async def test_ban_pause_lasts_until_the_announced_expiry_then_lifts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site("ban")
    async with site.client() as client:
        with pytest.raises(EhClientError):
            await client.fetch_gallery_metadata(1, TOKEN)
        assert 3640 < cooldown.remaining("banned") <= 3648
        later = cooldown.time.time() + 3700
        monkeypatch.setattr(cooldown.time, "time", lambda: later)
        site.mode = "ok"
        assert (await client.fetch_gallery_metadata(1, TOKEN)).title == "T"


async def test_banned_task_waits_for_expiry_without_spending_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = SimpleNamespace(
        id=1, gid=1, token=TOKEN, title="T", status="downloading", retry_count=0,
        max_retries=1, retry_at=None, finished_at=None, error_message=None, updated_at=None,
    )

    class Session(FakeSession):
        async def get(self, *_args: object):
            return row

    async def record_attempt(*_args: object) -> None:
        return None

    monkeypatch.setattr(
        attempt, "DownloadRepository", lambda _s: SimpleNamespace(record_attempt=record_attempt)
    )
    async with Site("ban").client() as client:
        with pytest.raises(EhClientError) as caught:
            await client.fetch_gallery(1, TOKEN)
    await attempt._apply_retry_policy(Session, DownloadTask(1, TOKEN, "T", id=1), caught.value)
    assert (row.status, row.retry_count) == ("pending", 0)
    assert row.retry_at is not None
    assert (row.retry_at - datetime.now(UTC)).total_seconds() > 3500


async def test_banned_tag_sync_is_requeued_not_marked_synced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requeued: list[object] = []
    completed: list[object] = []

    async def requeue(job_type: str, gallery_id: int, *, next_attempt_at=None) -> None:
        requeued.append(next_attempt_at)

    async def complete(*args: object) -> None:
        completed.append(args)

    async with Site("ban").client() as client:

        class Service:
            def __init__(self, *_args: object) -> None: ...

            async def fetch_plan(self, _gallery_id: int):
                return await client.fetch_gallery_metadata(1, TOKEN)

        @asynccontextmanager
        async def session():
            yield None

        monkeypatch.setattr(tag_sync_worker, "TagSyncService", Service)
        monkeypatch.setattr(tag_sync_worker, "GalleryRepository", lambda _s: None)
        monkeypatch.setattr(tag_sync_worker, "requeue_job", requeue)
        monkeypatch.setattr(tag_sync_worker, "complete_job", complete)
        monkeypatch.setattr(app_state, "session_factory", session)
        await tag_sync_worker._sync_one(1, attempts=99)
    assert completed == []
    assert len(requeued) == 1 and requeued[0] > datetime.now(UTC)


async def test_509_stops_the_remaining_pages(tmp_path: Path) -> None:
    site = Site("quota")
    error = await _download(site, tmp_path, "resample")
    assert type(error).__name__ == "EhQuotaExceededError"
    assert site.hits["/api.php"] <= 6, site.hits  # gdata + at most one per page worker

    before = sum(site.hits.values())
    async with site.client() as client:
        with pytest.raises(EhClientError):
            await client.resolve_page(1, SimpleNamespace(url="x", token=TOKEN, index=0))
    assert sum(site.hits.values()) == before, "image resolves must wait out the quota"


async def test_original_needing_gp_is_not_retried(tmp_path: Path) -> None:
    site = Site("needgp")
    error = await _download(site, tmp_path, "original")
    assert error is not None
    assert site.hits["/fullimg"] <= 4, site.hits
    assert attempt._classify_error(error)["not_retryable"] is True


async def test_redirect_to_509_placeholder_is_never_saved(tmp_path: Path) -> None:
    error = await _download(Site("redirect509"), tmp_path, "original")
    assert type(error).__name__ == "EhQuotaExceededError"
    assert list(tmp_path.rglob("*.gif")) == []


async def test_content_warning_is_skipped_by_cookie() -> None:
    site = Site("ok")
    async with site.client() as client:
        await client.fetch_gallery_metadata(1, TOKEN)
    assert "nw=1" in site.cookies[0]


async def test_pause_survives_a_restart(monkeypatch: pytest.MonkeyPatch) -> None:
    saved: dict[str, object] = {}

    async def patch_settings(_repo: object, changes: dict, remove=()) -> None:
        saved.update(changes)

    monkeypatch.setattr("galleryvault.db.repositories.settings.patch_settings", patch_settings)
    monkeypatch.setattr(attempt.wake, "_get_background_session_factory", lambda: FakeSession)
    async with Site("ban").client() as client:
        with pytest.raises(EhClientError):
            await client.fetch_gallery_metadata(1, TOKEN)
    await asyncio.gather(*attempt._cooldown_publishers)
    persisted = dict(saved)

    monkeypatch.setattr(cooldown, "_until", {})  # a new process
    assert cooldown.remaining() == 0
    cooldown.restore(persisted)
    assert cooldown.remaining("banned") > 3500
    cooldown.clear()
    await asyncio.gather(*attempt._cooldown_publishers)
    assert saved["eh_cooldown_banned_until"] == 0


@pytest.mark.parametrize("mode", ["ban", "down"])
async def test_failed_gdata_never_turns_a_tagless_cache_into_a_sync_plan(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    cached = {"category": "Manga", "tags": None}
    gallery = SimpleNamespace(
        id=1, gid=1, token=TOKEN, title="T", title_jpn=None, category="Manga"
    )

    async def get_for_tag_sync(_identifier: int):
        return gallery

    async def metadata_for_gid(_gid: int):
        return cached

    async def metadata_map(_gids: list[int]):
        return {1: cached}

    repository = SimpleNamespace(
        get_for_tag_sync=get_for_tag_sync,
        metadata_for_gid=metadata_for_gid,
        session=SimpleNamespace(scalars=None),
    )
    monkeypatch.setattr(
        eh_metadata, "GalleryRepository", lambda _s: SimpleNamespace(metadata_map=metadata_map)
    )
    async with Site(mode).client() as client:
        with pytest.raises(EhClientError):
            await TagSyncService(client, repository).fetch_plan(1)


@pytest.mark.parametrize(
    ("mode", "expected", "kind"),
    [("ban", "EhBannedError", "banned"), ("limit429", "EhQuotaExceededError", "quota")],
)
async def test_refused_archive_transfer_keeps_the_partial_zip(
    tmp_path: Path, mode: str, expected: str, kind: str
) -> None:
    partial = tmp_path / "archive.zip"
    partial.write_bytes(b"PK-partial")
    path = "fullimg" if mode == "limit429" else "archive"
    async with Site(mode).client() as client:
        with pytest.raises(EhClientError) as caught:
            await client.download_archive(f"https://exhentai.org/{path}/1/k", partial)
    assert type(caught.value).__name__ == expected
    assert partial.read_bytes() == b"PK-partial"
    assert cooldown.remaining(kind) > 0


async def test_fullimg_429_pauses_instead_of_retrying(tmp_path: Path) -> None:
    site = Site("limit429")
    error = await _download(site, tmp_path, "original")
    assert type(error).__name__ == "EhQuotaExceededError"
    assert 100 < cooldown.remaining("quota") <= 120
    assert site.hits["/fullimg"] <= 4, site.hits


@pytest.mark.parametrize(("mode", "most"), [("gdata429", 1), ("subpage429", 7)])
async def test_rate_limited_enumeration_stops_asking(mode: str, most: int) -> None:
    site = Site(mode)
    async with site.client() as client:
        with pytest.raises(EhClientError) as caught:
            await client.fetch_gallery(1, TOKEN)
        await asyncio.sleep(0.05)  # let any orphaned page requests run
    assert type(caught.value).__name__ == "EhQuotaExceededError"
    assert site.hits["/g"] <= most, site.hits


async def test_paused_reader_does_not_fetch_the_preview_page() -> None:
    site = Site("ok")
    cooldown.start(cooldown.QUOTA, 600)
    async with site.client() as client:

        @asynccontextmanager
        async def client_context():
            yield client

        with pytest.raises(online_resolve.OnlineResolveError) as caught:
            await online_resolve.resolve_online_page(
                SimpleNamespace(client_context=client_context), 987654, TOKEN, 1
            )
    assert caught.value.status_code == 429
    assert sum(site.hits.values()) == 0, site.hits


async def test_paused_proxy_download_is_reported_as_image_limit() -> None:
    error = online_image_cache._translate_download_error(cooldown.quota_hit("paused"))
    assert (error.status_code, error.code) == (429, "image_limit")


async def test_toplist_keeps_the_content_warning_cookie() -> None:
    site = Site("ok")
    async with site.client() as client:
        await client.search_galleries(list_type="toplist", tl=11)
    assert "nw=1" in site.cookies[-1]


async def test_resume_does_not_lift_an_ip_ban(monkeypatch: pytest.MonkeyPatch) -> None:
    async def resolve_session(session: object, **_kwargs: object) -> object:
        return session

    async def patch_settings(*_args: object) -> None:
        return None

    @asynccontextmanager
    async def transaction(_session: object):
        yield

    monkeypatch.setattr(tasks_router, "resolve_session", resolve_session)
    monkeypatch.setattr(tasks_router, "patch_settings", patch_settings)
    monkeypatch.setattr(tasks_router, "safe_transaction", transaction)
    monkeypatch.setattr(app_state, "settings", app_state.settings)
    cooldown.start(cooldown.BANNED, 600)
    cooldown.start(cooldown.QUOTA, 600)
    await tasks_router.set_pause({"paused": False}, session=object())
    assert cooldown.remaining("quota") == 0
    assert cooldown.remaining("banned") > 0


@pytest.mark.parametrize(
    ("changed", "builds", "lifted"),
    [
        ({"http_proxy": "http://b:1"}, True, False),
        ({"http_proxy": None}, True, False),
        ({"socks5_proxy": "socks5://b:1"}, True, True),
        ({"socks5_proxy": "socks5://b:1"}, False, False),
    ],
)
async def test_only_an_installed_new_proxy_lifts_an_ip_ban(
    monkeypatch: pytest.MonkeyPatch, changed: dict, builds: bool, lifted: bool
) -> None:
    def build(settings: Settings, **_kwargs: object):
        if not builds:
            raise RuntimeError("cannot build a client for this proxy")
        return SimpleNamespace(settings=settings)

    old = Settings(socks5_proxy="socks5://a:1").model_copy(update={"http_proxy": "http://a:1"})
    new = old.model_copy(update=changed)
    state = SimpleNamespace(
        settings=new, eh_client=SimpleNamespace(settings=old), telegram=None, extra={}
    )
    monkeypatch.setattr(settings_service, "_get_app_state", lambda: state)
    monkeypatch.setattr(settings_service, "EhClient", build)
    cooldown.start(cooldown.BANNED, 600)
    if builds:
        await settings_service.refresh_services()
    else:
        with pytest.raises(RuntimeError):
            await settings_service.refresh_services()
    assert (cooldown.remaining("banned") == 0) is lifted


def _capture_settings(monkeypatch: pytest.MonkeyPatch, delays: list[float]) -> dict:
    saved: dict[str, object] = {}

    async def patch_settings(_repo: object, changes: dict, remove=()) -> None:
        await asyncio.sleep(delays.pop(0) if delays else 0)
        saved.update(changes)

    monkeypatch.setattr("galleryvault.db.repositories.settings.patch_settings", patch_settings)
    monkeypatch.setattr(attempt.wake, "_get_background_session_factory", lambda: FakeSession)
    return saved


async def test_shutdown_waits_for_the_pause_to_be_saved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    saved = _capture_settings(monkeypatch, [0.05])
    cooldown.start(cooldown.BANNED, 600)
    await lifespan.shutdown()
    assert "eh_cooldown_banned_until" in saved


async def test_slow_earlier_write_cannot_shorten_the_saved_pause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    saved = _capture_settings(monkeypatch, [0.05])
    cooldown.start(cooldown.BANNED, 100)
    cooldown.start(cooldown.BANNED, 3600)
    await asyncio.gather(*attempt._cooldown_publishers)
    assert saved["eh_cooldown_banned_until"] - cooldown.time.time() > 3500


async def test_page_in_backoff_gives_up_once_the_task_is_stopped(tmp_path: Path) -> None:
    resolved: list[int] = []
    async with Site("needgp").client() as client:
        resolve = client.resolve_page

        async def resolve_page(gid, page, *args, **kwargs):
            resolved.append(page.index)
            return await resolve(gid, page, *args, **kwargs)

        async def download_image_with_metadata(url: str):
            if not downloads:
                downloads.append(url)
                await asyncio.sleep(0.05)  # fail after another page has stopped the task
                raise EhClientError("node hiccup")
            raise EhGpRequiredError("requires GP")

        downloads: list[str] = []
        client.resolve_page = resolve_page
        client.download_image_with_metadata = download_image_with_metadata
        with pytest.raises(EhClientError):
            await Downloader(client, tmp_path).execute(DownloadTask(1, TOKEN, "T", id=1))
    assert resolved.count(0) == 1, resolved


async def test_ban_while_confirming_a_gone_gallery_is_not_recorded_as_synced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writes: list[str] = []
    requeued: list[object] = []

    async def requeue(job_type: str, gallery_id: int, *, next_attempt_at=None) -> None:
        requeued.append(next_attempt_at)

    async def complete(*_args: object) -> None:
        writes.append("complete")

    class Repository:
        def __init__(self, _session: object) -> None: ...

        async def get_for_tag_sync(self, _gallery_id: int):
            return SimpleNamespace(gid=1, token=TOKEN)

        async def mark_tag_synced(self, *_args: object, **_kwargs: object) -> None:
            writes.append("synced")

        async def mark_tag_not_visible(self, *_args: object) -> None:
            writes.append("not-visible")

    async with Site("gone").client() as client:

        class Service:
            def __init__(self, *_args: object) -> None: ...

            async def fetch_plan(self, _gallery_id: int):
                return await client.fetch_gallery_metadata(1, TOKEN)

        monkeypatch.setattr(tag_sync_worker, "TagSyncService", Service)
        monkeypatch.setattr(tag_sync_worker, "GalleryRepository", Repository)
        monkeypatch.setattr(tag_sync_worker, "requeue_job", requeue)
        monkeypatch.setattr(tag_sync_worker, "complete_job", complete)
        monkeypatch.setattr(app_state, "session_factory", FakeSession)
        monkeypatch.setattr(app_state, "eh_client", client)
        await tag_sync_worker._sync_one(1, attempts=99)
    assert writes == []
    assert len(requeued) == 1 and requeued[0] > datetime.now(UTC)


async def test_ban_page_instead_of_a_cover_is_a_ban() -> None:
    async with Site("coverban").client() as client:
        with pytest.raises(EhClientError) as caught:
            await client.fetch_gallery_cover(1, TOKEN)
    assert type(caught.value).__name__ == "EhBannedError"
    assert cooldown.remaining("banned") > 0


async def test_queued_archive_transfer_is_not_sent_after_a_ban(tmp_path: Path) -> None:
    site = Site("ok")
    async with site.client() as client:
        slots = client._archive_semaphore
        await slots.acquire()
        await slots.acquire()
        queued = asyncio.ensure_future(
            client.download_archive("https://exhentai.org/archive/1/k", tmp_path / "a.zip")
        )
        await asyncio.sleep(0)
        cooldown.start(cooldown.BANNED, 600)
        slots.release()
        slots.release()
        with pytest.raises(EhClientError) as caught:
            await queued
    assert type(caught.value).__name__ == "EhBannedError"
    assert sum(site.hits.values()) == 0, site.hits


async def test_rate_limited_balance_query_never_spends_gp(tmp_path: Path) -> None:
    site = Site("exchange429")
    async with site.client() as client:

        async def fetch_archive_info(_gid: int, _token: str):
            url = "https://exhentai.org/archiver.php?gid=1"
            return SimpleNamespace(
                original_cost=100, resample_cost=100, funds=None,
                original_url=url, resample_url=url,
            )

        client.fetch_archive_info = fetch_archive_info
        task = DownloadTask(1, TOKEN, "T", id=1, mode="gallery_archive")
        with pytest.raises(EhClientError) as caught:
            await Downloader(client, tmp_path).execute(task)
    assert type(caught.value).__name__ == "EhQuotaExceededError"
    assert site.hits["/archiver.php"] == 0, site.hits


async def test_rate_limited_image_limit_query_is_not_repeated() -> None:
    site = Site("limits429")
    async with site.client() as client:
        assert await client.fetch_image_limits() is None
    assert sum(site.hits.values()) == 1, site.hits


async def test_quota_pause_refuses_to_resolve_images_but_still_browses() -> None:
    site = Site("ok")
    cooldown.start(cooldown.QUOTA, 600)
    async with site.client() as client:
        with pytest.raises(EhClientError) as caught:
            await client.fetch_gallery(1, TOKEN, max_pages=1, resolve_urls=True)
        assert type(caught.value).__name__ == "EhQuotaExceededError"
        assert sum(site.hits.values()) == 0, site.hits
        assert (await client.fetch_gallery(1, TOKEN, resolve_urls=False)).pages


async def test_page_resolving_while_the_task_stops_is_not_downloaded(tmp_path: Path) -> None:
    downloads: list[str] = []
    async with Site("needgp").client() as client:
        resolve = client.resolve_page

        async def resolve_page(gid, page, *args, **kwargs):
            resolved = await resolve(gid, page, *args, **kwargs)
            if page.index:
                await asyncio.sleep(0.05)  # still resolving when page 0 fails
            return resolved

        async def download_image_with_metadata(url: str):
            downloads.append(url)
            raise EhGpRequiredError("requires GP")

        client.resolve_page = resolve_page
        client.download_image_with_metadata = download_image_with_metadata
        with pytest.raises(EhClientError):
            await Downloader(client, tmp_path).execute(DownloadTask(1, TOKEN, "T", id=1))
    assert len(downloads) == 1, downloads


async def test_rate_limited_favorite_adds_stop_at_the_first_refusal() -> None:
    site = Site("fav429")
    async with site.client() as client:
        assert await client.add_favorites([(1, TOKEN), (2, TOKEN), (3, TOKEN)], 0) == [1, 2, 3]
    assert sum(site.hits.values()) == 1, site.hits


async def test_rate_limited_gdata_stops_the_remaining_batches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def metadata_map(_gids: list[int]):
        return {}

    monkeypatch.setattr(
        eh_metadata, "GalleryRepository", lambda _s: SimpleNamespace(metadata_map=metadata_map)
    )
    site = Site("gdata429")
    async with site.client() as client:
        await eh_metadata.refresh_gdata(
            SimpleNamespace(), [(1, TOKEN), (2, TOKEN), (3, TOKEN)], client=client, batch_size=1
        )
    assert sum(site.hits.values()) == 1, site.hits


async def test_lifting_a_pause_releases_the_work_it_held(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real PostgreSQL; skipped on hosts where the test database is unreachable."""
    try:
        engine = create_async_engine(get_settings().database_url)
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Database connection unavailable: {exc}")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(attempt.wake, "_get_background_session_factory", lambda: factory)
    monkeypatch.setattr(tag_sync_worker, "_get_background_session_factory", lambda: factory)

    async def keep_settings(*_args: object) -> None:
        return None

    # Leave the shared database's settings and other parked rows alone.
    monkeypatch.setattr("galleryvault.db.repositories.settings.patch_settings", keep_settings)
    monkeypatch.setattr(attempt, "_PARKED_PREFIX", f"test-park-{uuid.uuid4().hex}", raising=False)
    gid = 8_300_000 + uuid.uuid4().int % 100_000
    later = datetime.now(UTC) + timedelta(days=1)
    tasks = [
        DownloadTaskModel(gid=gid + n, token=TOKEN, status="downloading", max_retries=10)
        for n in (0, 1)
    ]
    galleries = [
        Gallery(
            title="T", storage_type="folder", storage_path=f"/nowhere/{gid + n}",
            path_hash=uuid.uuid4().hex, storage_signature="x",
        )
        for n in (0, 1, 2)
    ]
    try:
        async with factory() as session, session.begin():
            session.add_all([*tasks, *galleries])
        parked, backing_off = tasks
        held, deferred, moved_on = (g.id for g in galleries)
        cooldown.start(cooldown.QUOTA, 3600)
        await attempt._apply_retry_policy(
            factory, DownloadTask(gid, TOKEN, "T", id=parked.id), EhQuotaExceededError("limit")
        )
        await tag_sync_worker._hold_for_cooldown(held)
        await tag_sync_worker._hold_for_cooldown(moved_on)
        async with factory() as session, session.begin():
            # Its pause ran out and something else put it off since.
            await BackgroundJobsRepository(session).requeue(
                "tag-sync", moved_on, next_attempt_at=later
            )
            row = await session.get(DownloadTaskModel, backing_off.id)
            row.status, row.retry_at, row.error_message = "pending", later, "node hiccup"
            await BackgroundJobsRepository(session).requeue(
                "tag-sync", deferred, next_attempt_at=later
            )

        cooldown.clear(cooldown.QUOTA)
        await asyncio.gather(*attempt._cooldown_publishers)

        async def due_times() -> dict:
            async with factory() as session:
                rows = await session.execute(
                    select(BackgroundJob.gallery_id, BackgroundJob.next_attempt_at).where(
                        BackgroundJob.gallery_id.in_([held, deferred, moved_on])
                    )
                )
                return dict(rows.all())

        async with factory() as session:
            assert (await session.get(DownloadTaskModel, parked.id)).retry_at is None
            assert (await session.get(DownloadTaskModel, backing_off.id)).retry_at == later
        due = await due_times()
        assert due[held] is None
        assert due[deferred] == later
        assert due[moved_on] == later

        # Lifting the quota pause does not open the site while the IP is banned.
        cooldown.start(cooldown.BANNED, 600)
        await tag_sync_worker._hold_for_cooldown(held)
        cooldown.start(cooldown.QUOTA, 600)
        cooldown.clear(cooldown.QUOTA)
        await asyncio.gather(*attempt._cooldown_publishers)
        assert (await due_times())[held] is not None
    finally:
        async with factory() as session, session.begin():
            ids = [row.id for row in tasks]
            await session.execute(delete(DownloadAttempt).where(DownloadAttempt.task_id.in_(ids)))
            await session.execute(delete(DownloadTaskModel).where(DownloadTaskModel.id.in_(ids)))
            # Jobs go with their gallery (ON DELETE CASCADE).
            await session.execute(
                delete(Gallery).where(Gallery.id.in_([g.id for g in galleries]))
            )
        await engine.dispose()


@pytest.mark.parametrize("mode", ["ban", "gdata429", "covers"])
async def test_favorite_metadata_is_not_stamped_synced_after_a_ban(
    mode: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    applied: list[object] = []

    class Galleries:
        def __init__(self, _session: object) -> None: ...

        async def seed_metadata_from_galleries(self, _favcat: int) -> int:
            return 1

        async def metadata_map(self, _gids: object) -> dict:
            if mode == "covers":  # complete: gdata is not asked
                return {1: {"category": "Manga", "uploader": "u", "posted_at": 1}}
            return {1: {"category": "Manga"}}

        async def null_image_quality_gids(self, _gids: object) -> set:
            return set()

        async def storage_size_map(self, _gids: object) -> dict:
            return {}

        async def apply_cached_metadata(self, **kwargs: object) -> int:
            applied.append(kwargs)
            return 0

    class Favorites:
        def __init__(self, _session: object) -> None: ...

        async def all_gids_for_favcat(self, _favcat: int) -> list:
            return [(1, TOKEN, "")]

    class Session(FakeSession):
        scalars = None  # makes the size sync go through the real refresh_gdata

    async def nothing(*_args: object, **_kwargs: object) -> None:
        return None

    async def during_covers(*_args: object, **_kwargs: object) -> None:
        if mode == "covers":
            cooldown.start(cooldown.BANNED, 600)  # the cover fetch meets the ban
        else:
            cooldown.clear()  # covers took longer than the pause

    monkeypatch.setattr(favorites_worker, "_get_background_session_factory", lambda: Session)
    monkeypatch.setattr(favorites_worker, "GalleryRepository", Galleries)
    monkeypatch.setattr(favorites_worker, "FavoritesRepository", Favorites)
    monkeypatch.setattr(favorites_worker, "remote_cover_data_batch", during_covers)
    monkeypatch.setattr(favorites_worker, "ensure_remote_cover", nothing)
    monkeypatch.setattr(favorites_worker, "_remote_cover_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(eh_metadata, "GalleryRepository", Galleries)
    site = Site("ok" if mode == "covers" else mode)
    async with site.client() as client:
        monkeypatch.setattr(app_state, "eh_client", client)
        await favorites_worker.favorite_size_sync(3)
    assert site.hits["/api.php"] == (0 if mode == "covers" else 1), site.hits
    assert applied == []
    assert get_task_manager().task_history[0]["status"] == "failed"


@pytest.mark.parametrize("workers", [1, 4])
async def test_tag_sync_batch_held_by_a_ban_is_not_recorded_as_success(
    workers: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded: list[str] = []
    claims = [[(1, 0)]]

    async def claim(*_args: object, **_kwargs: object) -> list:
        return claims.pop() if claims else []

    async def nothing(*_args: object, **_kwargs: object) -> int:
        return 0

    def record_task(_name, _started, _completed, status, **_kwargs: object) -> None:
        recorded.append(status)

    state: dict[str, object] = {}
    manager = SimpleNamespace(
        tag_sync_state=state,
        favorites_check_state={},
        is_cancelled=lambda _name: False,
        record_task=record_task,
    )
    async with Site("ban").client() as client:

        class Service:
            def __init__(self, *_args: object) -> None: ...

            async def fetch_plan(self, _gallery_id: int):
                await asyncio.sleep(0.05)  # the ban page takes a while to arrive
                return await client.fetch_gallery_metadata(1, TOKEN)

        monkeypatch.setattr(tag_sync_worker, "TagSyncService", Service)
        monkeypatch.setattr(tag_sync_worker, "GalleryRepository", lambda _s: None)
        monkeypatch.setattr(tag_sync_worker, "claim_jobs", claim)
        monkeypatch.setattr(tag_sync_worker, "jobs_count", nothing)
        monkeypatch.setattr(tag_sync_worker, "requeue_job", nothing)
        monkeypatch.setattr(tag_sync_worker, "_TAG_SYNC_IDLE_SECONDS", 0)
        monkeypatch.setattr(app_state, "task_manager", manager)
        monkeypatch.setattr(app_state, "session_factory", FakeSession)
        monkeypatch.setitem(tag_sync_worker._sync_context, "interval", 0.0)
        monkeypatch.setattr(tag_sync_worker, "_target_tag_sync_concurrency", workers)
        running = [
            asyncio.ensure_future(tag_sync_worker._tag_sync_worker()) for _ in range(workers)
        ]
        monkeypatch.setattr(tag_sync_worker, "_worker_tasks", list(running))
        try:
            async with asyncio.timeout(5):
                while "last_error" not in state or not state["last_error"] or not recorded:
                    await asyncio.sleep(0.01)
        finally:
            for worker in running:
                worker.cancel()
            await asyncio.gather(*running, return_exceptions=True)
    assert recorded == ["failed"]


async def test_client_retired_by_a_proxy_switch_stays_banned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site("ok")
    async with site.client(socks5_proxy="") as older, site.client(socks5_proxy="") as old:
        # ``older`` was retired by an earlier save that kept the proxy.
        new = old.settings.model_copy(update={"socks5_proxy": "socks5://b:1"})
        state = SimpleNamespace(
            settings=new, eh_client=old, telegram=None, extra={},
            eh_client_manager=SimpleNamespace(update_client=lambda _client: None),
        )
        monkeypatch.setattr(settings_service, "_get_app_state", lambda: state)
        cooldown.start(cooldown.BANNED, 600)
        await settings_service.refresh_services()
        assert cooldown.remaining() == 0  # the new exit IP is free to go
        for client in (older, old):
            with pytest.raises(EhClientError) as caught:
                await client.fetch_gallery_metadata(1, TOKEN)
            assert type(caught.value).__name__ == "EhBannedError"

        state.settings, state.eh_client = old.settings, SimpleNamespace(settings=new)
        await settings_service.refresh_services()
        assert cooldown.remaining(cooldown.BANNED) > 0  # back on the banned IP
    assert sum(site.hits.values()) == 0, site.hits


async def test_queued_download_request_rechecks_the_quota(tmp_path: Path) -> None:
    site = Site("ok")
    async with site.client() as client:

        async def lift_slots() -> None:
            await asyncio.sleep(0.05)
            cooldown.start(cooldown.QUOTA, 600)
            for _ in range(6):
                client._semaphore.release()

        async def fetch_archive_info(_gid: int, _token: str):
            for _ in range(6):  # other work holds every page slot
                await client._semaphore.acquire()
            helpers.append(asyncio.ensure_future(lift_slots()))
            url = "https://exhentai.org/archiver.php?gid=1"
            return SimpleNamespace(
                original_cost=1, resample_cost=1, funds=1000, original_url=url, resample_url=url
            )

        helpers: list[asyncio.Future] = []
        client.fetch_archive_info = fetch_archive_info
        task = DownloadTask(1, TOKEN, "T", id=1, mode="gallery_archive")
        with pytest.raises(EhClientError) as caught:
            await Downloader(client, tmp_path).execute(task)
        await asyncio.gather(*helpers)
    assert type(caught.value).__name__ == "EhQuotaExceededError"
    assert site.hits["/archiver.php"] == 0, site.hits


async def test_stopped_download_sends_no_fallback_request(tmp_path: Path) -> None:
    site = Site("needgp")
    async with site.client() as client:
        resolve = client.resolve_page
        first_resolved = asyncio.Event()

        async def resolve_page(gid, page, *args, **kwargs):
            if page.index:
                await first_resolved.wait()  # so these resolve with a showkey
            resolved = await resolve(gid, page, *args, **kwargs)
            first_resolved.set()
            return resolved

        async def showpage(*_args: object):
            await asyncio.sleep(0.05)  # answers after the task has stopped
            raise EhClientError("showpage returned no image")

        async def download_image_with_metadata(_url: str):
            await asyncio.sleep(0.01)
            raise EhGpRequiredError("requires GP")

        client.resolve_page = resolve_page
        client._showpage = showpage
        client.download_image_with_metadata = download_image_with_metadata
        with pytest.raises(EhClientError):
            await Downloader(client, tmp_path).execute(DownloadTask(1, TOKEN, "T", id=1))
    assert site.hits["/s"] == 1, site.hits


async def test_rate_limited_prepare_neither_probes_nor_reports_gone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app_state, "session_factory", None)
    site = Site("rate")
    async with site.client() as client:
        monkeypatch.setattr(app_state, "eh_client", client)
        prepared = await download_prepare.prepare_galleries([(1, TOKEN), (2, TOKEN)])
    assert [item.gone for item in prepared] == [False, False]
    assert sum(site.hits.values()) == 1, site.hits


async def test_failure_arriving_after_the_pause_ended_retries_soon(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = SimpleNamespace(
        id=1, gid=1, token=TOKEN, title="T", status="downloading", retry_count=0,
        max_retries=1, retry_at=None, finished_at=None, error_message=None, updated_at=None,
    )
    requeued: list[datetime] = []

    class Session(FakeSession):
        async def get(self, *_args: object):
            return row

    async def record_attempt(*_args: object) -> None:
        return None

    async def requeue(_job: str, _gallery_id: int, *, next_attempt_at=None) -> None:
        requeued.append(next_attempt_at)

    monkeypatch.setattr(
        attempt, "DownloadRepository", lambda _s: SimpleNamespace(record_attempt=record_attempt)
    )
    monkeypatch.setattr(tag_sync_worker, "requeue_job", requeue)
    await attempt._apply_retry_policy(
        Session, DownloadTask(1, TOKEN, "T", id=1), EhQuotaExceededError("limit")
    )
    await tag_sync_worker._hold_for_cooldown(1)
    soon = datetime.now(UTC) + timedelta(seconds=120)
    assert row.retry_at < soon and requeued[0] < soon


async def test_queued_image_transfer_is_not_sent_after_the_quota_runs_out(
    tmp_path: Path,
) -> None:
    site = Site("ok")
    async with site.client() as client:
        slots, held = client._image_semaphore, 0
        while not slots.locked():  # other work holds every image slot
            await slots.acquire()
            held += 1
        run = asyncio.ensure_future(
            Downloader(client, tmp_path).execute(DownloadTask(1, TOKEN, "T", id=1))
        )
        async with asyncio.timeout(5):
            while not slots._waiters:
                await asyncio.sleep(0.01)
        cooldown.start(cooldown.QUOTA, 600)
        for _ in range(held):
            slots.release()
        with pytest.raises(EhClientError) as caught:
            await run
    assert type(caught.value).__name__ == "EhQuotaExceededError"
    assert site.hits["/x.jpg"] == 0, site.hits


async def test_queued_hath_archive_is_not_sent_for_a_stopped_download(tmp_path: Path) -> None:
    site = Site("ok")
    cooldown.guard.set(lambda: cooldown.raise_if_blocked(cooldown.QUOTA))
    async with site.client() as client:
        cooldown.start(cooldown.QUOTA, 600)
        with pytest.raises(EhClientError) as caught:
            await client.download_archive(
                "https://node.hath.network/archive/1/k", tmp_path / "a.zip"
            )
    assert type(caught.value).__name__ == "EhQuotaExceededError"
    assert sum(site.hits.values()) == 0, site.hits


async def test_unavailable_archive_after_a_rate_limit_does_not_fall_back(
    tmp_path: Path,
) -> None:
    site = Site("exchange429")
    enumerated: list[int] = []  # gallery page requests made before the balance query
    async with site.client() as client:

        async def fetch_archive_info(_gid: int, _token: str):
            enumerated.append(site.hits["/g"])
            return SimpleNamespace(
                original_cost=100, resample_cost=100, funds=None,
                original_url=None, resample_url=None,
            )

        client.fetch_archive_info = fetch_archive_info
        task = DownloadTask(1, TOKEN, "T", id=1, mode="gallery_archive")
        with pytest.raises(EhClientError) as caught:
            await Downloader(client, tmp_path).execute(task)
    assert type(caught.value).__name__ == "EhQuotaExceededError"
    assert [site.hits["/g"]] == enumerated, site.hits  # no page-by-page fallback


async def test_prepare_during_a_quota_pause_asks_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app_state, "session_factory", None)
    site = Site("ok")
    cooldown.start(cooldown.QUOTA, 600)
    async with site.client() as client:
        monkeypatch.setattr(app_state, "eh_client", client)
        prepared = await download_prepare.prepare_galleries([(1, TOKEN)])
    assert [item.gone for item in prepared] == [False]
    assert sum(site.hits.values()) == 0, site.hits


async def test_prepare_on_a_retired_client_does_not_report_gone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app_state, "session_factory", None)
    site = Site("ok")
    async with site.client(socks5_proxy="") as old:
        new = old.settings.model_copy(update={"socks5_proxy": "socks5://b:1"})
        state = SimpleNamespace(
            settings=new, eh_client=old, telegram=None, extra={},
            eh_client_manager=SimpleNamespace(update_client=lambda _client: None),
        )
        monkeypatch.setattr(settings_service, "_get_app_state", lambda: state)
        cooldown.start(cooldown.BANNED, 600)
        await settings_service.refresh_services()  # the proxy changes mid-request
        monkeypatch.setattr(app_state, "eh_client", old)
        prepared = await download_prepare.prepare_galleries([(1, TOKEN)])
    assert [item.gone for item in prepared] == [False]


async def _send_once_the_quota_ran_out(slots: asyncio.Semaphore, start) -> object:
    """Queue ``start()`` behind full ``slots``, hit the quota, then free them."""
    held = 0
    while not slots.locked():
        await slots.acquire()
        held += 1
    run = asyncio.ensure_future(start())
    async with asyncio.timeout(5):
        while not slots._waiters:
            await asyncio.sleep(0.01)
    cooldown.start(cooldown.QUOTA, 600)
    for _ in range(held):
        slots.release()
    return await run


async def test_queued_prepare_lookup_is_not_sent_after_the_quota_runs_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app_state, "session_factory", None)
    site = Site("ok")
    async with site.client() as client:
        monkeypatch.setattr(app_state, "eh_client", client)
        prepared = await _send_once_the_quota_ran_out(
            client._semaphore, lambda: download_prepare.prepare_galleries([(1, TOKEN)])
        )
    assert [item.gone for item in prepared] == [False]
    assert sum(site.hits.values()) == 0, site.hits


async def test_queued_reader_image_is_not_sent_after_the_quota_runs_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def resolved(*_args: object, **_kwargs: object) -> dict:
        return {"url": HATH}  # resolved (or cached) before the quota ran out

    monkeypatch.setattr(online_image_cache, "resolve_online_page", resolved)
    site = Site("ok")
    async with site.client() as client:

        @asynccontextmanager
        async def client_context():
            yield client

        manager = SimpleNamespace(client_context=client_context)
        settings = Settings(thumbnail_cache_dir=str(tmp_path / "thumbs"))
        with pytest.raises(online_image_cache.OnlineResolveError) as caught:
            await _send_once_the_quota_ran_out(
                client._image_semaphore,
                lambda: online_image_cache._download_and_store(manager, 1, TOKEN, 1, settings),
            )
    assert caught.value.code == "image_limit"
    assert sum(site.hits.values()) == 0, site.hits


async def test_queued_original_preflight_is_not_sent_after_the_quota_runs_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site("ok")

    async def same_session(session: object, **_kwargs: object) -> object:
        return session

    async def gallery_row(*_args: object, **_kwargs: object) -> tuple:
        return SimpleNamespace(gid=1, token=TOKEN, title="T", title_jpn=None), None

    async def nothing(*_args: object) -> None:
        return None

    async with site.client() as client:
        helpers = {
            "resolve_session": same_session,
            "_invoke_gallery": gallery_row,
            "get_eh_client": lambda: client,
            "get_session": None,
        }
        monkeypatch.setattr(gallery_detail, "_gal", helpers.__getitem__)
        monkeypatch.setattr(gallery_detail, "release_session", nothing)
        with pytest.raises(HTTPException):
            await _send_once_the_quota_ran_out(
                client._semaphore,
                lambda: gallery_detail.download_gallery_original(
                    1, DownloadOriginalRequest(), session=FakeSession()
                ),
            )
    assert sum(site.hits.values()) == 0, site.hits


async def test_releasing_many_held_jobs_stays_within_the_statement_limit() -> None:
    """Real PostgreSQL; skipped on hosts where the test database is unreachable."""
    try:
        engine = create_async_engine(get_settings().database_url)
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Database connection unavailable: {exc}")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    later = datetime.now(UTC) + timedelta(days=1)
    gallery = Gallery(
        title="T", storage_type="folder", storage_path=f"/nowhere/{uuid.uuid4().hex}",
        path_hash=uuid.uuid4().hex, storage_signature="x",
    )
    try:
        async with factory() as session, session.begin():
            session.add(gallery)
        async with factory() as session, session.begin():
            repo = BackgroundJobsRepository(session)
            await repo.requeue("tag-sync", gallery.id, next_attempt_at=later)
            # More than 32767 bind arguments; the real job sits in the last chunk.
            held = {2_000_000_000 + n: later for n in range(20_000)}
            held[gallery.id] = later
            await repo.release("tag-sync", held)
        async with factory() as session:
            due = await session.scalar(
                select(BackgroundJob.next_attempt_at).where(
                    BackgroundJob.gallery_id == gallery.id
                )
            )
        assert due is None
    finally:
        async with factory() as session, session.begin():
            await session.execute(delete(Gallery).where(Gallery.id == gallery.id))
        await engine.dispose()
