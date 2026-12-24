from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from galleryvault.app.state import app_state
from galleryvault.services.eh_client import EhChallengeError
from galleryvault.services.favorites import cover_cache as fw

GID = 2_285_141
THUMB = "https://ehgt.org/t/cover.jpg"


class _FailingClient:
    def __init__(self, exc: BaseException | None = None) -> None:
        self.exc = exc or EhChallengeError("challenge page")
        self.download_calls = 0
        self.cover_calls = 0

    @property
    def upstream_calls(self) -> int:
        return self.download_calls + self.cover_calls

    async def download_image(self, url: str) -> bytes:
        self.download_calls += 1
        await asyncio.sleep(0)
        raise self.exc

    async def fetch_gallery_cover(self, gid: int, token: str) -> tuple[bytes, str]:
        self.cover_calls += 1
        raise self.exc


class _SucceedingClient:
    def __init__(self, payload: bytes = b"\xff\xd8\xff\xe0cover") -> None:
        self.payload = payload
        self.download_calls = 0
        self.cover_calls = 0

    @property
    def upstream_calls(self) -> int:
        return self.download_calls + self.cover_calls

    async def download_image(self, url: str) -> bytes:
        self.download_calls += 1
        await asyncio.sleep(0)
        return self.payload

    async def fetch_gallery_cover(self, gid: int, token: str) -> tuple[bytes, str]:
        self.cover_calls += 1
        return self.payload, "image/jpeg"


@pytest.fixture(autouse=True)
def _fast_cover_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fw, "REMOTE_COVER_MIN_INTERVAL", 0.0, raising=False)
    monkeypatch.setattr(fw, "REMOTE_COVER_NEG_TTL_TRANSIENT", 30 * 60.0, raising=False)
    monkeypatch.setattr(fw, "REMOTE_COVER_NEG_TTL_MISSING", 6 * 3600.0, raising=False)
    monkeypatch.setattr(fw, "_get_background_session_factory", lambda: None, raising=False)


def _clock(monkeypatch: pytest.MonkeyPatch, start: float = 1_000.0) -> dict[str, float]:
    now = {"value": start}
    monkeypatch.setattr(fw, "_cover_clock", lambda: now["value"], raising=False)
    return now


async def test_repeated_misses_only_hit_upstream_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _FailingClient()
    monkeypatch.setattr(app_state, "eh_client", client)

    results = [
        await fw.ensure_remote_cover(
            GID, None, cache_dir=tmp_path, source="thumb0", cached_meta={"thumb": THUMB}
        )
        for _ in range(5)
    ]

    assert results == [None] * 5
    assert client.upstream_calls == 1
    assert client.download_calls == 1


async def test_concurrent_same_gid_is_single_flight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _FailingClient()
    monkeypatch.setattr(app_state, "eh_client", client)

    results = await asyncio.gather(
        *[
            fw.ensure_remote_cover(
                GID, None, cache_dir=tmp_path, cached_meta={"thumb": THUMB}
            )
            for _ in range(10)
        ]
    )

    assert results == [None] * 10
    assert client.upstream_calls == 1


async def test_negative_cache_expires_then_retries_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = _clock(monkeypatch)
    client = _FailingClient()
    monkeypatch.setattr(app_state, "eh_client", client)

    first = await fw.ensure_remote_cover(
        GID, None, cache_dir=tmp_path, cached_meta={"thumb": THUMB}
    )
    assert first is None
    assert client.upstream_calls == 1

    now["value"] += 29 * 60.0
    assert await fw.ensure_remote_cover(
        GID, None, cache_dir=tmp_path, cached_meta={"thumb": THUMB}
    ) is None
    assert client.upstream_calls == 1

    now["value"] += 2 * 60.0
    assert await fw.ensure_remote_cover(
        GID, None, cache_dir=tmp_path, cached_meta={"thumb": THUMB}
    ) is None
    assert client.upstream_calls == 2

    assert await fw.ensure_remote_cover(
        GID, None, cache_dir=tmp_path, cached_meta={"thumb": THUMB}
    ) is None
    assert client.upstream_calls == 2


async def test_missing_thumb_uses_long_negative_ttl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from galleryvault.services.eh_client import GalleryGoneError

    now = _clock(monkeypatch)
    client = _FailingClient(GalleryGoneError("no usable thumb"))
    monkeypatch.setattr(app_state, "eh_client", client)

    assert await fw.ensure_remote_cover(
        GID, "tok", cache_dir=tmp_path, cached_meta={"thumb": THUMB}
    ) is None
    assert client.upstream_calls == 2

    now["value"] += 31 * 60.0
    assert await fw.ensure_remote_cover(
        GID, "tok", cache_dir=tmp_path, cached_meta={"thumb": THUMB}
    ) is None
    assert client.upstream_calls == 2

    now["value"] += 6 * 3600.0
    assert await fw.ensure_remote_cover(
        GID, "tok", cache_dir=tmp_path, cached_meta={"thumb": THUMB}
    ) is None
    assert client.upstream_calls == 4


async def test_file_cache_hit_makes_no_upstream_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _SucceedingClient()
    monkeypatch.setattr(app_state, "eh_client", client)

    path = await fw.ensure_remote_cover(
        GID, None, cache_dir=tmp_path, cached_meta={"thumb": THUMB}
    )
    assert path is not None and path.is_file()
    assert client.download_calls == 1

    again = await fw.ensure_remote_cover(
        GID, None, cache_dir=tmp_path, cached_meta={"thumb": THUMB}
    )
    assert again == path
    assert client.upstream_calls == 1


async def test_success_clears_previous_negative_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    failing = _FailingClient()
    monkeypatch.setattr(app_state, "eh_client", failing)
    assert await fw.ensure_remote_cover(
        GID, None, cache_dir=tmp_path, cached_meta={"thumb": THUMB}
    ) is None
    assert failing.upstream_calls == 1

    fw.clear_remote_cover_negative(GID)
    succeeding = _SucceedingClient()
    monkeypatch.setattr(app_state, "eh_client", succeeding)
    path = await fw.ensure_remote_cover(
        GID, None, cache_dir=tmp_path, cached_meta={"thumb": THUMB}
    )
    assert path is not None
    assert getattr(fw, "_cover_neg_cache", {}).get(GID) is None


async def test_cover_endpoint_cache_headers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from galleryvault.app.routers import galleries as galleries_router
    from galleryvault.db.models import Gallery, GalleryPage
    from galleryvault.services.thumbnails import ThumbnailService

    thumb_root = tmp_path / "cache" / "thumbs"
    service = ThumbnailService(thumb_root)
    monkeypatch.setattr(galleries_router, "_get_thumb_service", lambda: service)

    gallery = Gallery(
        id=7, gid=777, token="abc12345", storage_path=str(tmp_path / "g7")
    )
    pages = [
        GalleryPage(gallery_id=7, page_index=0, member_name="01.jpg", media_type="jpg")
    ]

    async def fake_lookup(identifier: int) -> tuple[Gallery, list[GalleryPage]]:
        return gallery, pages

    monkeypatch.setattr(galleries_router, "_gallery", fake_lookup)

    cover = service.remote_cover_dir() / "777.img"
    cover.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 8)

    hit = await galleries_router.get_thumbnail(7, 0)
    assert hit.headers["cache-control"] == "public, max-age=604800"

    cover.unlink()
    monkeypatch.setattr(app_state, "eh_client", None)
    local_page = service.cache_path(7, 0)
    local_page.parent.mkdir(parents=True, exist_ok=True)
    local_page.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 8)

    miss = await galleries_router.get_thumbnail(7, 0)
    assert miss.headers["cache-control"] == "public, max-age=300"


async def test_remote_cover_data_batch_skips_negative_cached_gids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _FailingClient()
    monkeypatch.setattr(app_state, "eh_client", client)
    monkeypatch.setattr(fw, "_remote_cover_cache_dir", lambda: tmp_path)

    meta = {GID: {"thumb": THUMB}}
    first = await fw.remote_cover_data_batch([(GID, "a" * 10)], metadata=meta)
    assert first == {}
    assert client.download_calls == 1

    second = await fw.remote_cover_data_batch([(GID, "a" * 10)], metadata=meta)
    assert second == {}
    assert client.download_calls == 1


async def test_favorite_cover_uses_slot_and_negative_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextlib import asynccontextmanager

    from fastapi import HTTPException

    from galleryvault.app.routers import favorites as favorites_router
    from galleryvault.config import Settings

    slot_entries = 0

    @asynccontextmanager
    async def counting_slot():
        nonlocal slot_entries
        slot_entries += 1
        yield

    monkeypatch.setattr(favorites_router, "_remote_cover_slot", counting_slot, raising=False)
    monkeypatch.setattr(fw, "_remote_cover_slot", counting_slot, raising=False)

    orig_settings = app_state.settings
    orig_client = app_state.eh_client
    client = _FailingClient()
    app_state.eh_client = client
    app_state.settings = Settings(
        auth_required=False,
        thumbnail_cache_dir=str(tmp_path / "thumbs" / "cache.db"),
        exhentai_cookies='{"ipb_member_id": "1", "ipb_pass_hash": "abc"}',
    )

    class _DummySession:
        async def scalar(self, *args, **kwargs):
            return None

        async def scalars(self, *args, **kwargs):
            class _Empty:
                def __iter__(self):
                    return iter(())

                def all(self):
                    return []

            return _Empty()

    async def _dummy_get_session():
        yield _DummySession()

    monkeypatch.setattr(favorites_router, "get_session", _dummy_get_session)
    token = "a" * 10
    try:
        with pytest.raises(HTTPException) as first_exc:
            await favorites_router.favorite_cover(GID, token=token)
        assert first_exc.value.status_code == 404
        assert client.cover_calls == 1
        assert slot_entries == 1
        assert fw._cover_neg_get(GID) is True

        with pytest.raises(HTTPException) as second_exc:
            await favorites_router.favorite_cover(GID, token=token)
        assert second_exc.value.status_code == 404
        assert client.cover_calls == 1
        assert slot_entries == 1
    finally:
        app_state.settings = orig_settings
        app_state.eh_client = orig_client


def test_cover_failure_ttl_distinguishes_missing_from_transient() -> None:
    from galleryvault.services.eh_client import (
        EhAuthRequiredError,
        EhClientError,
        GalleryGoneError,
    )

    assert fw._cover_failure_ttl(None) == fw.REMOTE_COVER_NEG_TTL_MISSING
    assert fw._cover_failure_ttl(GalleryGoneError("gone")) == fw.REMOTE_COVER_NEG_TTL_MISSING
    assert (
        fw._cover_failure_ttl(EhClientError("ExHentai returned HTTP 404"))
        == fw.REMOTE_COVER_NEG_TTL_MISSING
    )
    assert (
        fw._cover_failure_ttl(EhClientError("ExHentai returned HTTP 410"))
        == fw.REMOTE_COVER_NEG_TTL_MISSING
    )

    assert (
        fw._cover_failure_ttl(EhClientError("ExHentai returned HTTP 503"))
        == fw.REMOTE_COVER_NEG_TTL_TRANSIENT
    )
    assert (
        fw._cover_failure_ttl(EhClientError("ExHentai request failed"))
        == fw.REMOTE_COVER_NEG_TTL_TRANSIENT
    )
    assert (
        fw._cover_failure_ttl(EhClientError("ExHentai authentication is required or expired"))
        == fw.REMOTE_COVER_NEG_TTL_TRANSIENT
    )
    assert (
        fw._cover_failure_ttl(EhAuthRequiredError("expired"))
        == fw.REMOTE_COVER_NEG_TTL_TRANSIENT
    )
    assert fw._cover_failure_ttl(TimeoutError("timed out")) == fw.REMOTE_COVER_NEG_TTL_TRANSIENT
    assert fw._cover_failure_ttl(OSError("conn refused")) == fw.REMOTE_COVER_NEG_TTL_TRANSIENT


def test_updating_proxy_or_cookies_clears_remote_cover_negative_cache() -> None:
    from galleryvault.services.settings_service import update_runtime_settings

    fw._cover_neg_set(GID, fw.REMOTE_COVER_NEG_TTL_TRANSIENT)
    assert fw._cover_neg_get(GID) is True
    update_runtime_settings({"http_proxy": "http://127.0.0.1:8080"})
    assert fw._cover_neg_get(GID) is False

    fw._cover_neg_set(GID, fw.REMOTE_COVER_NEG_TTL_TRANSIENT)
    assert fw._cover_neg_get(GID) is True
    update_runtime_settings(
        {"exhentai_cookies": {"ipb_member_id": "1", "ipb_pass_hash": "abc"}}
    )
    assert fw._cover_neg_get(GID) is False
