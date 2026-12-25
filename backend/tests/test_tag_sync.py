from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from galleryvault.db.models import Gallery
from galleryvault.db.repositories.galleries import GalleryRepository
from galleryvault.scripts.repair_cold_archives import repair_cold_archives
from galleryvault.services.tag_sync import TagSyncResult, TagSyncService


@pytest.mark.asyncio
async def test_gallery_repository_update_titles() -> None:
    gallery = Gallery(
        id=1,
        title="2849972-[Dirty] Old Title",
        title_jpn=None,
    )

    class FakeSession:
        def __init__(self, target_gallery: Gallery):
            self.target = target_gallery
            self.flushed = False

        async def get(self, model, ident):
            if ident == self.target.id:
                return self.target
            return None

        async def flush(self):
            self.flushed = True

    session = FakeSession(gallery)
    repo = GalleryRepository(session)  # type: ignore[arg-type]

    changed = await repo.update_titles(1, "Clean Title", "日文タイトル")
    assert changed is True
    assert gallery.title == "Clean Title"
    assert gallery.title_jpn == "日文タイトル"
    assert session.flushed is True

    session.flushed = False
    changed_again = await repo.update_titles(1, "Clean Title", "日文タイトル")
    assert changed_again is False
    assert session.flushed is False

    changed_num = await repo.update_titles(1, "Clean Title", "2849972")
    assert changed_num is False
    assert gallery.title_jpn == "日文タイトル"

    assert await repo.update_titles(999, "Clean Title", "日文") is False


@pytest.mark.asyncio
async def test_tag_sync_apply_plan_updates_titles() -> None:
    gallery = Gallery(
        id=42,
        gid=2849972,
        token="tok42",  # gitleaks:allow
        title="2849972-[Contaminated] Gallery",
        title_jpn=None,
    )

    class FakeTagRepo:
        def __init__(self, target_gallery: Gallery):
            self.gallery = target_gallery
            self.replace_tags_called = False
            self.updated_titles: tuple[int, str | None, str | None] | None = None

        async def get_for_tag_sync(self, ident: int):
            return self.gallery

        async def replace_tags(self, g, tags, synced_at, category=None):
            self.replace_tags_called = True
            return len(tags)

        async def update_titles(self, gallery_id: int, title: str | None, title_jpn: str | None):
            self.updated_titles = (gallery_id, title, title_jpn)
            return True

        async def upsert_metadata(self, items):
            pass

    fake_repo = FakeTagRepo(gallery)
    fake_client = MagicMock()

    service = TagSyncService(fake_client, fake_repo)  # type: ignore[arg-type]
    plan = {
        "source": "network",
        "gid": 2849972,
        "token": "tok42",  # gitleaks:allow
        "title": "Clean Canonical Title",
        "title_jpn": "純粋な日本語タイトル",
        "category": "Manga",
        "tags": [{"namespace": "artist", "name": "TestArtist"}],
    }

    count = await service.apply_plan(42, plan)
    assert count == 1
    assert fake_repo.replace_tags_called is True
    assert fake_repo.updated_titles == (42, "Clean Canonical Title", "純粋な日本語タイトル")


@pytest.mark.asyncio
async def test_tag_sync_apply_plan_updates_uploader(monkeypatch: pytest.MonkeyPatch) -> None:
    gallery = Gallery(
        id=42,
        gid=2849972,
        token="tok42",
        title="Test Gallery",
        uploader=None,
    )

    upsert_calls: list[list[tuple[int, str]]] = []

    async def fake_upsert_uploader_tag(session, pairs):
        upsert_calls.append(pairs)

    monkeypatch.setattr(
        "galleryvault.db.repositories.galleries._upsert_uploader_tag",
        fake_upsert_uploader_tag,
    )

    fake_session = MagicMock()

    class FakeTagRepo:
        def __init__(self, target_gallery: Gallery):
            self.gallery = target_gallery
            self.session = fake_session

        async def get_for_tag_sync(self, ident: int):
            return self.gallery

        async def replace_tags(self, g, tags, synced_at, category=None):
            return len(tags)

    fake_repo = FakeTagRepo(gallery)
    service = TagSyncService(MagicMock(), fake_repo)  # type: ignore[arg-type]

    plan = {
        "source": "network",
        "gid": 2849972,
        "tags": [],
        "uploader": "  uploader_person  ",
    }
    await service.apply_plan(42, plan)
    assert gallery.uploader == "uploader_person"
    assert upsert_calls == [[(42, "uploader_person")]]

    upsert_calls.clear()
    plan_empty = {
        "source": "cache",
        "gid": 2849972,
        "tags": [],
        "uploader": "   ",
    }
    await service.apply_plan(42, plan_empty)
    assert gallery.uploader == "uploader_person"
    assert upsert_calls == [[(42, "uploader_person")]]

    upsert_calls.clear()
    gallery.uploader = None
    plan_none = {
        "source": "cache",
        "gid": 2849972,
        "tags": [],
        "uploader": None,
    }
    await service.apply_plan(42, plan_none)
    assert gallery.uploader is None
    assert upsert_calls == []


@pytest.mark.asyncio
async def test_tag_sync_sync_updates_titles_from_cache_and_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gallery = Gallery(
        id=10,
        gid=12345,
        token="tok10",
        title="12345-Dirty",
        title_jpn=None,
    )

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def begin(self):
            return self

        async def execute(self, statement):
            return MagicMock()

        async def scalars(self, statement):
            class _Scalars:
                def all(self):
                    return []

            return _Scalars()

        async def flush(self):
            pass

    class FakeSyncRepo:
        def __init__(self, target_gallery: Gallery):
            self.gallery = target_gallery
            self.session = FakeSession()
            self.cached_meta: dict[str, object] | None = None
            self.updated_titles: tuple[int, str | None, str | None] | None = None

        async def get_for_tag_sync(self, ident: int):
            return self.gallery

        async def replace_tags(self, g, tags, synced_at, category=None):
            return len(tags)

        async def update_titles(self, gallery_id: int, title: str | None, title_jpn: str | None):
            self.updated_titles = (gallery_id, title, title_jpn)
            return True

        async def upsert_metadata(self, items):
            pass

        async def metadata_for_gid(self, gid: int):
            return self.cached_meta

    fake_repo = FakeSyncRepo(gallery)

    fake_repo.cached_meta = {
        "gid": 12345,
        "title": "Cached Title",
        "title_jpn": "キャッシュタイトル",
        "tags": [{"namespace": "female", "name": "maid"}],
        "category": "Doujinshi",
    }

    fake_client = MagicMock()
    fake_client.fetch_gallery_metadata = None
    service = TagSyncService(fake_client, fake_repo)  # type: ignore[arg-type]
    res_cache = await service.sync(10)

    assert isinstance(res_cache, TagSyncResult)
    assert res_cache.source == "cache"
    assert fake_repo.updated_titles == (10, "Cached Title", "キャッシュタイトル")

    fake_repo.cached_meta = None
    fake_repo.updated_titles = None

    html_called = False

    async def fake_fetch_gallery_meta(*args, **kwargs):
        nonlocal html_called
        html_called = True
        raise AssertionError("HTML fetch should not be called when gdata succeeds")

    fake_client = MagicMock()
    fake_client.fetch_gallery_metadata = fake_fetch_gallery_meta

    refresh_calls: list[list[tuple[int, str]]] = []

    async def fake_refresh(session, pairs, client=None, force=False):
        refresh_calls.append(list(pairs))
        return {
            12345: {
                "title": "Gdata Network Title",
                "title_jpn": "gdataタイトル",
                "category": "Artist CG",
                "file_size": 1000,
                "file_count": 25,
                "uploader": "test_uploader",
                "parent_gid": 9999,
                "thumb": "https://thumb.url",
                "tags": [("male", "sole male")],
            }
        }

    monkeypatch.setattr("galleryvault.services.tag_sync.refresh_gdata", fake_refresh)

    service_gdata = TagSyncService(fake_client, fake_repo)  # type: ignore[arg-type]
    res_net = await service_gdata.sync(10)
    assert res_net.source == "network"
    assert fake_repo.updated_titles == (10, "Gdata Network Title", "gdataタイトル")
    assert html_called is False
    assert refresh_calls == [[(12345, "tok10")]]


@pytest.mark.asyncio
async def test_tag_sync_fetch_plan_prefers_gdata_and_extracts_all_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gallery = Gallery(
        id=7,
        gid=777,
        token="tok777",
        title="Gallery 777",
    )

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def begin(self):
            return self

    class FakeRepo:
        def __init__(self):
            self.session = FakeSession()
            self.cached = None

        async def get_for_tag_sync(self, ident: int):
            return gallery

        async def metadata_for_gid(self, gid: int):
            return self.cached

    repo = FakeRepo()
    client = MagicMock()
    client.fetch_gallery_metadata = AsyncMock()

    refresh_gdata_calls: list[dict[str, object]] = []

    async def fake_refresh(session, pairs, client=None, force=False):
        refresh_gdata_calls.append({"pairs": list(pairs), "force": force})
        return {
            777: {
                "title": "Gdata Title",
                "title_jpn": "日本語",
                "category": "Manga",
                "file_size": 123456,
                "file_count": 42,
                "uploader": "author_bob",
                "parent_gid": 111,
                "thumb": "https://img.eh/777.jpg",
                "tags": [("artist", "bob"), ("female", "schoolgirl")],
                "rating": 4.8,
                "expunged": False,
            }
        }

    monkeypatch.setattr("galleryvault.services.tag_sync.refresh_gdata", fake_refresh)

    service = TagSyncService(client, repo)  # type: ignore[arg-type]

    plan_net = await service.fetch_plan(7)
    assert plan_net["source"] == "network"
    assert plan_net["uploader"] == "author_bob"
    assert plan_net["parent_gid"] == 111
    assert plan_net["thumb"] == "https://img.eh/777.jpg"
    assert plan_net["file_count"] == 42
    assert client.fetch_gallery_metadata.call_count == 0
    assert len(refresh_gdata_calls) == 1
    assert refresh_gdata_calls[0]["force"] is False

    refresh_gdata_calls.clear()
    repo.cached = {
        "title": "Cached Title",
        "title_jpn": "Cached 日本語",
        "category": "Manga",
        "uploader": "cached_uploader",
        "tags": [("artist", "bob")],
    }
    plan_cache = await service.fetch_plan(7)
    assert plan_cache["source"] == "cache"
    assert plan_cache["uploader"] == "cached_uploader"
    assert len(refresh_gdata_calls) == 0
    assert client.fetch_gallery_metadata.call_count == 0

    plan_forced = await service.fetch_plan(7, force=True)
    assert plan_forced["source"] == "network"
    assert plan_forced["uploader"] == "author_bob"
    assert len(refresh_gdata_calls) == 1
    assert refresh_gdata_calls[0]["force"] is True
    assert client.fetch_gallery_metadata.call_count == 0


@pytest.mark.asyncio
async def test_tag_sync_fetch_plan_preserves_posted_at_from_refresh_gdata_and_int_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime

    gallery = Gallery(id=8, gid=888, token="tok888", title="Gallery 888")
    expected_dt = datetime(2025, 1, 2, 3, 4, 5, tzinfo=UTC)

    class FakeSession:
        async def scalars(self, _stmt):
            class _Empty:
                def all(self):
                    return []

            return _Empty()

    class FakeRepo:
        def __init__(self, with_session: bool) -> None:
            self.session = FakeSession() if with_session else None

        async def get_for_tag_sync(self, ident: int):
            return gallery

        async def metadata_for_gid(self, gid: int):
            return None

    async def fake_refresh(session, pairs, client=None, force=False):
        return {
            888: {
                "title": "Gdata Title",
                "category": "Manga",
                "posted_at": expected_dt,
                "tags": [("artist", "alice")],
            }
        }

    monkeypatch.setattr("galleryvault.services.tag_sync.refresh_gdata", fake_refresh)
    client = MagicMock()
    client.fetch_gmetadata = AsyncMock(
        return_value={
            888: {
                "title": "Raw Gdata Title",
                "category": "Manga",
                "posted": int(expected_dt.timestamp()),
                "tags": [("artist", "alice")],
            }
        }
    )

    plan_from_refresh = await TagSyncService(client, FakeRepo(True)).fetch_plan(8)  # type: ignore[arg-type]
    assert plan_from_refresh["posted_at"] == expected_dt

    from galleryvault.app.state import app_state

    monkeypatch.setattr(app_state, "worker_session_factory", None)
    monkeypatch.setattr(app_state, "session_factory", None)
    plan_from_raw = await TagSyncService(client, FakeRepo(False)).fetch_plan(8)  # type: ignore[arg-type]
    assert plan_from_raw["posted_at"] == expected_dt


@pytest.mark.asyncio
async def test_repair_cold_archives_dry_run_and_execute(tmp_path: Path) -> None:
    cold_root = tmp_path / "cold"
    cbz_dir = cold_root / "cbz" / "12" / "34"
    cbz_dir.mkdir(parents=True)

    gid = 12345
    dirty_filename = f"{gid}-{gid}-Some Title.cbz"
    dirty_file = cbz_dir / dirty_filename
    dirty_file.write_bytes(b"cbz-archive-bytes")

    gallery = Gallery(
        id=1,
        gid=gid,
        title=f"{gid}-Some Title",
        storage_type="cbz",
        storage_path=str(dirty_file),
    )

    class FakeSession:
        def __init__(self, items: list[Gallery]):
            self.items = items
            self.committed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def execute(self, query):
            class _Result:
                def __init__(self, data):
                    self.data = data

                def scalars(self):
                    return self

                def all(self):
                    return self.data

            return _Result(self.items)

        async def get(self, model, ident):
            if model is Gallery:
                return next((g for g in self.items if g.id == ident), None)
            return None

        async def commit(self):
            self.committed = True

        async def rollback(self):
            pass

    def session_factory():
        return FakeSession([gallery])

    summary_dry = await repair_cold_archives(
        session_factory,  # type: ignore[arg-type]
        execute=False,
        cold_root_override=cold_root,
    )
    assert summary_dry["cold_archived"] == 1
    assert summary_dry["double_gid_detected"] == 1
    assert summary_dry["needs_repair"] == 1
    assert summary_dry["repaired"] == 0
    assert dirty_file.exists()

    summary_exec = await repair_cold_archives(
        session_factory,  # type: ignore[arg-type]
        execute=True,
        cold_root_override=cold_root,
    )
    assert summary_exec["repaired"] == 1
    assert not dirty_file.exists()
    assert Path(gallery.storage_path).name == f"{gid}-Some Title.cbz"
    assert Path(gallery.storage_path).exists()
