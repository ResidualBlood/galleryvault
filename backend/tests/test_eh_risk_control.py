"""E-Hentai risk control: IP ban, image quota, GP-gated originals, content warning.

Everything runs through the real client, downloader and retry policy; only the
HTTP transport is replaced.
"""

from __future__ import annotations

import asyncio
import io
import json
from collections import Counter
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image

from galleryvault.app.state import app_state
from galleryvault.config import Settings
from galleryvault.services import download_prepare, eh_metadata, tag_sync_worker
from galleryvault.services.download import attempt
from galleryvault.services.downloader import Downloader, DownloadTask
from galleryvault.services.eh_client import EhClient, EhClientError, GalleryGoneError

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


class Site:
    """A scripted ExHentai: ``mode`` is ``ok``/``ban``/``quota``/``needgp``/``redirect509``."""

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
        image = PLACEHOLDER if self.mode == "quota" else HATH
        full = (
            '<a href="https://exhentai.org/fullimg/1/1/k/x.jpg">o</a>'
            if self.mode in {"needgp", "redirect509"}
            else ""
        )
        if path == "/api.php":
            if json.loads(request.content)["method"] == "gdata":
                return httpx.Response(
                    200, json={"gmetadata": [{"gid": 1, "token": TOKEN, "filecount": "20"}]}
                )
            i3 = f'<img src="{image}" style="x">'
            return httpx.Response(200, json={"i3": i3, "i6": "nl('k-1')", "i7": full})
        if path.startswith("/g/"):
            links = "".join(
                f'<a href="https://exhentai.org/s/{i:010x}/1-{i}">p</a>'
                for i in range(1, PAGES + 1)
            )
            body = f'<h1 id="gn">T</h1>{links}'
            return httpx.Response(200, text="<html></html>" if request.url.params else body)
        if path.startswith("/s/"):
            return httpx.Response(
                200,
                text=f'<img id="img" src="{image}">{full}'
                "<a onclick=\"return nl('k-1')\">r</a><script>var showkey=\"abc\";</script>",
            )
        if path.startswith("/fullimg"):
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
    from galleryvault.services.eh import cooldown

    site = Site("ban")
    async with site.client() as client:
        with pytest.raises(EhClientError):
            await client.fetch_gallery_metadata(1, TOKEN)
        assert 3500 < cooldown.remaining("banned") <= 3700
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

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        def begin(self):
            return self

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
    from galleryvault.services.eh import cooldown

    saved: dict[str, object] = {}

    async def patch_settings(_repo: object, changes: dict, remove=()) -> None:
        saved.update(changes)

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        def begin(self):
            return self

    monkeypatch.setattr("galleryvault.db.repositories.settings.patch_settings", patch_settings)
    monkeypatch.setattr(attempt.wake, "_get_background_session_factory", lambda: Session)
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
